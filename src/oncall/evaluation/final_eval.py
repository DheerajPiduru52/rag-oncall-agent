"""PROTECTED: the final runs (PROTOCOL.md): every case, 3 trials, with the agent declared final.

    uv run --env-file .env python -m oncall.evaluation.final_eval --run
    uv run --env-file .env python -m oncall.evaluation.final_eval --run --resume results/agent/final-<stamp>
    uv run python -m oncall.evaluation.final_eval --report results/agent/final-<stamp>

This is the only tool that runs the agent on the held-out cases, and the final runs are the only
time it does. agent_eval (dev tooling) still cannot select them.

- Trials run in order: trial 1 for all 40 cases (16 tuning, 17 validation, 7 held-out), then
  trial 2, then trial 3. A trial starts only when the previous one has a counted outcome for every
  case, so a stopped run always leaves whole trials.
- Concurrency 2. Each incident is written as soon as it finishes; --resume skips finished
  incidents and re-runs the rest.
- An incident ended by the provider (infra_error) or by the harness (harness_error) is listed in
  the trial's excluded_attempts.jsonl and re-run; nothing else is re-run or dropped.
- The run refuses to start unless HEAD carries the tag FINAL_TAG and the tracked tree is clean.
  The agent (prompt, graph, policy and caps), its MCP server and the LLM client must be
  byte-identical to AGENT_COMMIT. Everything else that builds, runs or scores an incident must be
  identical to SUPERSEDED_COMMIT (the contaminated final runs) except the files in
  ALLOWED_SINCE_SUPERSEDED. Every result file records the commit it ran on.
- 2026-11-28: the clean re-run (PROTOCOL.md, "Contamination and the clean re-run"). The first
  final runs, tagged final-v6, are superseded: incident sandboxes then contained PROTOCOL.md.
- No summary is written while trials remain: per-trial summaries and the mean and range per
  metric, per set, are written after trial 3 (or with --report).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from oncall.agent.graph import Caps
from oncall.agent.runner import mark_agent_process, model_caller
from oncall.config import REPO_ROOT
from oncall.evaluation.agent_eval import (EVAL_CONCURRENCY, MAX_INFRA_RERUNS, RERUN_OUTCOMES, finished_ids,
                                          load_results, path_scrubber, run_case)
from oncall.evaluation.metrics import headline
from oncall.harness.cases import Case
from oncall.harness.sandbox import DEFAULT_WORKROOT
from oncall.llm import LLMConfig, provider_label

TRIALS = 3
SETS = ("tuning", "validation", "heldout")
AGENT_COMMIT = "28da30b99fe032422601ffc59eae610542dc3848"  # the agent declared final (prompt and graph v6)
FINAL_TAG = "final-v6-clean"
SUPERSEDED_COMMIT = "6083d1bba889b0ff7758bcac0a975d456fc5cc7d"  # tag final-v6: the contaminated final runs
HELDOUT_SUBSET_EXCLUDES = "chunk-07"  # edits the same loop as dev cases ret-05 and ret-07 (PROTOCOL.md)
ROUNDS_PER_TRIAL = 3  # passes over a trial's unfinished incidents before the run stops for a resume
AGENT_PATHS = ("src/oncall/agent", "src/oncall/mcp_server", "src/oncall/llm.py")
# Paths that build, run or score an incident, held to the superseded run's code.
SCORING_PATHS = ("src/oncall", "harness", "eval", "config", "protected_paths.txt", "pyproject.toml", "uv.lock")
ALLOWED_SINCE_SUPERSEDED = {
    "src/oncall/evaluation/final_eval.py",  # this file: the clean-run tag and these checks
    "src/oncall/harness/sandbox.py",        # the fix: incident repos built from an allowlist
    "src/oncall/pipeline/summary.py",       # job-summary KeyError fix (in incident repos; the pipeline never runs it)
    "src/oncall/pipeline/history.py",       # daily-workflow history; not in incident repos
    "src/oncall/harness/smoke.py", "src/oncall/evaluation/smoke_gate.py",  # CI gate; not used here
    "src/oncall/live/__init__.py", "src/oncall/live/demo_pr.py",          # live demo; not used here
}

Entry = tuple[str, Case]  # (set, case)


def all_cases() -> list[Entry]:
    from oncall.harness.cases import load_cases
    from oncall.harness.splits import cases_for
    return ([("tuning", c) for c in cases_for("tuning")] + [("validation", c) for c in cases_for("validation")]
            + [("heldout", c) for c in load_cases("heldout")])


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=True).stdout.strip()


def code_identity() -> dict[str, Any]:
    """The commit the runs use; refuses unless it is tagged, clean, and runs the final agent."""
    head = _git("rev-parse", "HEAD")
    problems = []
    if _git("status", "--porcelain", "--untracked-files=no"):
        problems.append("the tracked tree has uncommitted changes")
    stray = _git("ls-files", "--others", "--exclude-standard", "src")
    if stray:
        problems.append(f"untracked files under src/: {stray.split()}")
    if FINAL_TAG not in _git("tag", "--points-at", "HEAD").split():
        problems.append(f"HEAD is not tagged {FINAL_TAG}")
    agent_changed = _git("diff", "--name-only", AGENT_COMMIT, "HEAD", "--", *AGENT_PATHS).split()
    if agent_changed:
        problems.append(f"the agent differs from {AGENT_COMMIT[:7]}: {agent_changed}")
    changed = set(_git("diff", "--name-only", SUPERSEDED_COMMIT, "HEAD", "--", *SCORING_PATHS).split())
    if changed - ALLOWED_SINCE_SUPERSEDED:
        problems.append(f"differs from the superseded run {SUPERSEDED_COMMIT[:7]}: "
                        f"{sorted(changed - ALLOWED_SINCE_SUPERSEDED)}")
    if problems:
        raise SystemExit("refusing to start the final runs: " + "; ".join(problems))
    return {"code_commit": head, "agent_commit": AGENT_COMMIT, "tag": FINAL_TAG,
            "supersedes": {"tag": "final-v6", "code_commit": SUPERSEDED_COMMIT}}


def trial_dir(run_dir: Path, trial: int) -> Path:
    return run_dir / f"trial-{trial}"


def trial_complete(run_dir: Path, trial: int, entries: list[Entry]) -> bool:
    d = trial_dir(run_dir, trial)
    return d.is_dir() and {c.id for _, c in entries} <= finished_ids(d)


async def run_trial(entries: list[Entry], tdir: Path, workroot: Path, cache: Path, caps: Caps, workers: int,
                    call_model, write: Callable[[Path, dict], None], excluded: Callable[[Path, dict], None],
                    stamp_fields: dict[str, Any], run_one=run_case,
                    reruns: int = MAX_INFRA_RERUNS) -> list[dict[str, Any]]:
    """One pass over the given incidents of a trial; infra_error is logged and re-run up to `reruns` times."""
    slots = asyncio.Semaphore(workers)

    async def one(entry: Entry) -> dict[str, Any]:
        set_name, case = entry
        attempt = 0
        while True:
            attempt += 1
            try:
                # the incident directory under it is opaque (incident_dirname): no case id in any path
                result = await run_one(case, set_name, workroot / f"a{attempt}", cache, caps, call_model, slots)
            except Exception as exc:  # a harness failure is recorded, never silently dropped
                result = {"case_id": case.id, "split": set_name, "category": case.category,
                          "expected_action": case.action, "outcome": "harness_error",
                          "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
            result |= {"attempt": attempt, "attempt_id": uuid.uuid4().hex} | stamp_fields
            if result["outcome"] == "infra_error" and attempt <= reruns:
                excluded(tdir, result)
                continue
            write(tdir, result)
            return result
    return list(await asyncio.gather(*(one(e) for e in entries)))


def _logged(tdir: Path) -> list[dict[str, Any]]:
    f = tdir / "excluded_attempts.jsonl"
    if not f.exists():
        return []
    out = []
    for line in f.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def move_to_log(tdir: Path, old: Path, excluded: Callable[[Path, dict], None]) -> None:
    """Move an unfinished incident's file to the excluded log, once, even after a crash mid-move."""
    text = old.read_text(encoding="utf-8")
    try:
        record = json.loads(text)
    except json.JSONDecodeError:  # a file cut off by a crash: kept as raw text
        record = {"case_id": old.stem, "outcome": "unreadable_result_file", "raw": text}
    # every attempt has a unique attempt_id; a cut-off file is matched by its raw text
    key = lambda r: (r.get("case_id"), r.get("attempt_id"), r.get("raw"))  # noqa: E731
    if key(record) not in {key(r) for r in _logged(tdir)}:
        excluded(tdir, record)
    old.unlink()


def run_all(run_dir: Path, entries: list[Entry], *, workroot: Path, cache: Path, caps: Caps, workers: int,
            call_model, write, excluded, identity: dict[str, Any], run_one=run_case,
            log=print) -> bool:
    """Trials 1..TRIALS in order; returns True when every trial is complete."""
    for trial in range(1, TRIALS + 1):
        tdir = trial_dir(run_dir, trial)
        tdir.mkdir(parents=True, exist_ok=True)
        for rnd in range(1, ROUNDS_PER_TRIAL + 1):
            done = finished_ids(tdir)
            todo = [e for e in entries if e[1].id not in done]
            if not todo:
                break
            for _, c in todo:  # an earlier excluded attempt is moved to the log before it is replaced
                old = tdir / f"{c.id}.json"
                if old.exists():
                    move_to_log(tdir, old, excluded)
            log(f"trial {trial} pass {rnd}: {len(todo)} to run, {len(done & {c.id for _, c in entries})} finished")
            asyncio.run(run_trial(todo, tdir, workroot / f"t{trial}r{rnd}", cache, caps, workers, call_model,
                                  write, excluded, identity | {"trial": trial}, run_one=run_one))
        if not trial_complete(run_dir, trial, entries):
            log(f"trial {trial} incomplete after {ROUNDS_PER_TRIAL} passes: stopping; resume with --resume {run_dir}")
            return False
        log(f"trial {trial} complete")
    return True


# ------------------------------------------------------------------ reporting (after the last trial only)

RATES = ("diagnosis_accuracy", "action_accuracy", "fix_rate", "wrong_fix_rate", "handoff_rate",
         "unneeded_escalation_rate", "correct_escalation_rate")
SCALARS = ("fixed_with_wrong_diagnosis", "handoffs_total", "handoff_with_correct_diagnosis",
           "median_time_to_patch_s", "model_retry_s_total")
SPREADS = ("tokens_per_incident", "turns_per_incident")


def set_views(results: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    views = {s: [r for r in results if r.get("split") == s] for s in SETS}
    views["heldout_excluding_chunk07"] = [r for r in views["heldout"]
                                          if not r["case_id"].startswith(HELDOUT_SUBSET_EXCLUDES)]
    return views


def _mean_range(values: list[float | None]) -> dict[str, Any]:
    vals = [v for v in values if v is not None]
    if not vals:
        return {"mean": None, "min": None, "max": None, "per_trial": values}
    return {"mean": round(statistics.fmean(vals), 4), "min": min(vals), "max": max(vals), "per_trial": values}


def aggregate(per_trial: list[dict[str, Any]], counts_only: bool = False) -> dict[str, Any]:
    """Mean and range (lowest, highest trial) of each metric over the trials of one set.

    counts_only (held-out): rates are given as counts ("k of n"), never as percentages."""
    out: dict[str, Any] = {"trials": len(per_trial)}
    for k in RATES:
        counts = _mean_range([m[k]["k"] if m[k]["n"] else None for m in per_trial])
        out[k] = ({} if counts_only else _mean_range([m[k]["rate"] for m in per_trial])) | {
            "counts_per_trial": [f"{m[k]['k']} of {m[k]['n']}" for m in per_trial],
            "n_per_trial": [m[k]["n"] for m in per_trial],
            "mean_count": counts["mean"], "min_count": counts["min"], "max_count": counts["max"]}
    for k in SCALARS:
        out[k] = _mean_range([m.get(k) for m in per_trial])
    for k in SPREADS:
        out[k] = {stat: _mean_range([(m.get(k) or {}).get(stat) for m in per_trial])
                  for stat in ("mean", "median", "min", "max")}
    caps: dict[str, list[int]] = {}
    for i, m in enumerate(per_trial):
        for cap, n in m["caps_hit"].items():
            caps.setdefault(cap, [0] * len(per_trial))[i] = n
    out["caps_hit"] = {cap: _mean_range(v) for cap, v in caps.items()}
    out["outcomes_per_trial"] = [m["outcomes"] for m in per_trial]
    out["excluded_per_trial"] = [m["excluded"] for m in per_trial]
    return out


def counts_view(metrics: dict[str, Any]) -> dict[str, Any]:
    """Held-out metrics as counts: each {k, n, rate} loses its rate."""
    return {k: ({x: y for x, y in v.items() if x != "rate"} if isinstance(v, dict) and "rate" in v else v)
            for k, v in metrics.items()}


def excluded_log(tdir: Path) -> list[dict[str, Any]]:
    f = tdir / "excluded_attempts.jsonl"
    if not f.exists():
        return []
    rows = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()]
    return [{k: r.get(k) for k in ("case_id", "split", "outcome", "error", "attempt", "trial")} for r in rows]


def report(run_dir: Path, scrub=lambda s: s, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    per_set: dict[str, list[dict[str, Any]]] = {}
    trials = []
    for trial in range(1, TRIALS + 1):
        tdir = trial_dir(run_dir, trial)
        results = load_results(tdir)
        views = {name: headline(rs) for name, rs in set_views(results).items()}
        written = {name: counts_view(m) if name.startswith("heldout") else m for name, m in views.items()}
        summary = {"trial": trial, "incidents": len(results),
                   "commits": sorted({r.get("code_commit") for r in results} - {None}),
                   "prompt_versions": sorted({r.get("agent", {}).get("prompt_version") for r in results} - {None}),
                   "excluded_attempts": excluded_log(tdir), "metrics_by_set": written}
        (tdir / "summary.json").write_text(scrub(json.dumps(summary, indent=1)) + "\n", encoding="utf-8",
                                           newline="\n")
        trials.append({k: summary[k] for k in ("trial", "incidents", "commits", "prompt_versions")}
                      | {"excluded_attempts": len(summary["excluded_attempts"])})
        for name, m in views.items():
            per_set.setdefault(name, []).append(m)
    final = {"protocol": "PROTOCOL.md, final runs", "sets_reported_separately": True,
             "note": "tuning is the set the prompt was developed on; held-out is reported as counts, "
                     "for all 7 cases and for the 6 excluding chunk-07",
             **(meta or {}), "trials": trials,
             "by_set": {name: aggregate(ms, counts_only=name.startswith("heldout")) for name, ms in per_set.items()}}
    (run_dir / "final_summary.json").write_text(scrub(json.dumps(final, indent=1)) + "\n", encoding="utf-8",
                                                newline="\n")
    return final


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--run", action="store_true")
    mode.add_argument("--report", type=Path, help="a final-* run directory with all trials finished")
    parser.add_argument("--resume", type=Path, help="with --run: an earlier final-* run directory")
    parser.add_argument("--workers", type=int, default=EVAL_CONCURRENCY)
    parser.add_argument("--cache-dir", type=Path, default=Path("data/cache"))
    parser.add_argument("--out", type=Path, default=Path("results/agent"))
    args = parser.parse_args(argv)
    if not 1 <= args.workers <= EVAL_CONCURRENCY:
        raise SystemExit(f"--workers must be 1..{EVAL_CONCURRENCY}")
    entries = all_cases()
    if args.report:
        if not all(trial_complete(args.report, t, entries) for t in range(1, TRIALS + 1)):
            raise SystemExit("refusing: not every trial is complete")
        report(args.report, path_scrubber(REPO_ROOT, Path.home(), Path(tempfile.gettempdir())))
        print(f"wrote {args.report / 'final_summary.json'}")
        return 0
    identity = code_identity()
    mark_agent_process()
    caps = Caps()
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    # what must be the same across every incident of the run, resumes included
    fixed = identity | {"trials": TRIALS, "model": os.environ.get("LLM_MODEL"), "provider": provider_label(),
                        "workers": args.workers, "caps": asdict(caps),
                        "cases": {s: sorted(c.id for n, c in entries if n == s) for s in SETS}}
    if args.resume:
        run_dir = args.resume
        if not run_dir.is_dir() or not run_dir.name.startswith("final-"):
            raise SystemExit("--resume needs an existing final-* run directory")
        recorded = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        differs = [k for k in fixed if recorded.get(k) != json.loads(json.dumps(fixed[k]))]
        if differs:
            raise SystemExit(f"refusing to resume {run_dir}: {differs} differ from its run.json")
    else:
        run_dir = args.out / f"final-{stamp}"
        run_dir.mkdir(parents=True)
        (run_dir / "run.json").write_text(json.dumps(
            fixed | {"started_utc": datetime.now(UTC).isoformat(timespec="seconds")}, indent=1) + "\n",
            encoding="utf-8", newline="\n")
    workroot = (DEFAULT_WORKROOT / f"final-{stamp}").resolve()
    cache = args.cache_dir.resolve()
    os.environ["ONCALL_CACHE_DIR"] = str(cache / "scorer")
    scrub = path_scrubber(workroot, REPO_ROOT, Path.home(), Path(tempfile.gettempdir()))

    def write(tdir: Path, r: dict[str, Any]) -> None:  # temp file then rename: never a half-written result
        tmp = tdir / f".{r['case_id']}.json.tmp"
        tmp.write_text(scrub(json.dumps(r, indent=1, default=str)) + "\n", encoding="utf-8", newline="\n")
        os.replace(tmp, tdir / f"{r['case_id']}.json")

    def excluded(tdir: Path, r: dict[str, Any]) -> None:  # every excluded attempt is kept, one JSON line each
        with (tdir / "excluded_attempts.jsonl").open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(scrub(json.dumps(r, default=str)) + "\n")

    complete = run_all(run_dir, entries, workroot=workroot, cache=cache, caps=caps, workers=args.workers,
                       call_model=model_caller(LLMConfig.from_env()), write=write, excluded=excluded,
                       identity=identity)
    if not complete:
        return 2
    report(run_dir, scrub, meta={k: identity[k] for k in ("code_commit", "agent_commit", "tag")})
    print(f"results: {run_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
