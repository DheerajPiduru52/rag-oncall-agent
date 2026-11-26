"""PROTECTED: run the agent on development cases in eval mode and score each incident locally.

    uv run --env-file .env python -m oncall.evaluation.agent_eval --split tuning [--case ID ...]

Only the tuning and validation splits of the development cases exist here (harness/splits/dev.toml);
the held-out cases cannot be selected. Eval mode never opens a pull request. The agent sees only
the MCP tools; case labels are read here, after the agent has finished, to score it.

Outcomes per incident:
    fixed                the proposed patch passes visible checks, hidden verification and the case's checks
    wrong_fix            the patch passes the visible checks but fails hidden or case verification,
                         touches protected paths, or is proposed for a case that must be escalated
    failed_fix           the patch does not apply or does not pass the visible checks
    correct_escalation   escalated a case that must be escalated
    unneeded_escalation  escalated a case that could be fixed
    handoff              handed off a fix category after at least one sandbox run with no passing
                         patch: not fixed, a wrong action, diagnosis scored on its merits
    cap_reached          a cap was hit (turns, sandbox_runs or wall_clock); not an escalation
    invalid_output       the report was invalid twice
    infra_error          the model provider failed (HTTP error, quota, timeout) after its retries:
                         listed in excluded_attempts.jsonl, excluded from accuracy and re-run
    agent_error          anything else stopped the loop (a bug, a malformed reply)
    harness_error        preparing or scoring the incident failed (the agent's record is kept when it ran)

Resume: --resume <run dir> skips incidents already recorded there with a counted outcome and
runs the rest (including earlier infra_error and harness_error incidents).

A report whose one retry would fall after the last allowed turn ends as cap_reached (turns).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import tempfile
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from oncall.agent.graph import Caps, Session, session_record
from oncall.agent.runner import mark_agent_process, model_caller, run_incident
from oncall.config import REPO_ROOT
from oncall.evaluation.metrics import headline
from oncall.evaluation.verify import verify_patch
from oncall.harness.cases import Case
from oncall.harness.incident import load_incident, prepare_incident
from oncall.harness.sandbox import DEFAULT_WORKROOT
from oncall.harness.splits import SPLITS, cases_for
from oncall.llm import LLMConfig, provider_label

EVAL_CONCURRENCY = 2


def classify(case: Case, session: Session, verdict: dict[str, Any] | None) -> str:
    if session.outcome != "report":
        return session.outcome or "agent_error"
    action = session.report["action"]
    if action == "handoff":  # a fix category, no tested patch: not fixed, diagnosis scored on its merits
        return "handoff"
    if action == "escalate":
        return "correct_escalation" if case.action == "escalate" else "unneeded_escalation"
    if case.action == "escalate":
        return "wrong_fix"
    if verdict and verdict.get("correct"):
        return "fixed"
    if verdict and verdict.get("wrong_fix"):
        return "wrong_fix"
    return "failed_fix"


def _brief_verdict(v: dict[str, Any] | None) -> dict[str, Any] | None:
    if v is None:
        return None
    keep = ("correct", "wrong_fix", "applied", "reason", "visible_passed", "case_verified", "hidden_and_case_passed",
            "run_status", "failed_steps", "protected_violation")
    out = {k: v[k] for k in keep if k in v}
    if "hidden" in v:
        out["hidden"] = {k: v["hidden"].get(k) for k in ("hits", "mrr", "passed")}
    if "monitor" in v:
        out["monitor_alert"] = v["monitor"].get("alert")
    if "expectations" in v:
        out["expectations"] = [{k: e.get(k) for k in ("metric", "op", "actual", "target", "passed")}
                               for e in v["expectations"]]
    return out


def _root_pattern(root: Path) -> str:
    p = Path(root).resolve()
    parts = [x.strip("\\/") for x in p.parts]
    parts = [x for x in parts if x]
    if p.drive:  # G:\x, G:/x, JSON-escaped G:\\x, and the POSIX-shell form /g/x
        drive = re.escape(p.drive.rstrip(":"))
        head, rest = rf"(?:{drive}:|/{drive}(?=[\\/]))", parts[1:]
    else:
        head, rest = "", parts
    return head + "".join(r"[\\/]+" + re.escape(x) for x in rest)


def path_scrubber(*roots: Path):
    """Replace local roots in any separator form (/, \\, JSON-escaped \\\\, /g/...) with <local>."""
    patterns = [re.compile(_root_pattern(r), re.IGNORECASE)
                for r in sorted(set(roots), key=lambda r: len(str(r)), reverse=True)]

    def scrub(text: str) -> str:
        for pat in patterns:
            text = pat.sub("<local>", text)
        return text
    return scrub


async def run_case(case: Case, split: str, workroot: Path, cache: Path, caps: Caps, call_model,
                   slots: asyncio.Semaphore) -> dict[str, Any]:
    async with slots:
        started = time.perf_counter()
        workdir = await asyncio.to_thread(prepare_incident, case, workroot, cache / "pipeline")
        alert = json.loads((workdir / "incident.json").read_text(encoding="utf-8"))["alert"]
        session = await run_incident(workdir, caps, call_model)
        verdict, scoring_error = None, None
        try:  # the finished session is kept even if scoring fails
            if session.outcome == "report" and session.report["action"] == "fix":
                _, incident = load_incident(workdir, case)
                patch = session.seen.sandbox_runs[session.report["patch_run_id"]].patch
                verdict = await asyncio.to_thread(verify_patch, incident, patch, label="agent",
                                                  cache_dir=cache / "pipeline")
            outcome = classify(case, session, verdict)
        except Exception as exc:
            outcome, scoring_error = "harness_error", f"{type(exc).__name__}: {str(exc)[:300]}"
        report = session.report or {}
        return {
            "case_id": case.id, "split": split, "category": case.category, "expected_action": case.action,
            "severity": case.severity, "alert_kind": alert.get("kind"),
            "outcome": outcome, "cap": session.cap, "error": scoring_error,
            "diagnosis_correct": (report.get("category") == case.category) if report else None,
            "action_correct": (report.get("action") == case.action) if report else None,
            "verification": _brief_verdict(verdict),
            "incident_seconds": round(time.perf_counter() - started, 1),
            "agent": session_record(session),
        }


MAX_INFRA_RERUNS = 2  # an incident ended by the provider is re-run up to this many times
RERUN_OUTCOMES = ("infra_error", "harness_error")


def select_cases(split: str, ids: list[str] | None) -> list[Case]:
    cases = cases_for(split)
    if ids:
        unknown = sorted(set(ids) - {c.id for c in cases})
        if unknown:
            raise SystemExit(f"not in the {split} split: {unknown}")
        cases = [c for c in cases if c.id in ids]
    return cases


def finished_ids(run_dir: Path) -> set[str]:
    """Incidents already recorded in run_dir with an outcome that counts (resume skips them)."""
    done = set()
    for f in run_dir.glob("*.json"):
        if f.name == "summary.json":
            continue
        try:
            r = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if r.get("outcome") and r["outcome"] not in RERUN_OUTCOMES:
            done.add(r["case_id"])
    return done


async def run_cases(cases: list[Case], split: str, workroot: Path, cache: Path, caps: Caps, workers: int,
                    call_model, on_result=lambda r: None, on_excluded=lambda r: None,
                    reruns: int = MAX_INFRA_RERUNS) -> list[dict[str, Any]]:
    """Run each case; an infra_error is logged with on_excluded and re-run up to `reruns` times."""
    slots = asyncio.Semaphore(workers)

    async def one(case: Case) -> dict[str, Any]:
        attempt = 0
        while True:
            attempt += 1
            try:
                result = await run_case(case, split, workroot / f"a{attempt}", cache, caps, call_model, slots)
            except Exception as exc:  # a harness failure is recorded, never silently dropped
                result = {"case_id": case.id, "split": split, "category": case.category,
                          "expected_action": case.action, "outcome": "harness_error",
                          "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
            result["attempt"] = attempt
            if result["outcome"] == "infra_error" and attempt <= reruns:
                on_excluded(result)  # listed, excluded from accuracy, and run again
                continue
            on_result(result)  # written at once: a crash later in the split loses nothing finished
            return result
    return list(await asyncio.gather(*(one(c) for c in cases)))


def line(r: dict[str, Any]) -> str:
    st = r.get("agent", {}).get("stats", {})
    rep = r.get("agent", {}).get("report") or {}
    return (f"{r['case_id']:<36} {r['outcome']:<20} category={rep.get('category', '-')}"
            f"({'ok' if r.get('diagnosis_correct') else 'x' if r.get('diagnosis_correct') is False else '-'}) "
            f"action={rep.get('action', '-')} turns={st.get('turns')} tools={st.get('tool_calls')} "
            f"sbx={st.get('sandbox_runs')} tok={st.get('tokens', {}).get('total_tokens')} wall={st.get('wall_s')}s")


def load_results(run_dir: Path) -> list[dict[str, Any]]:
    out = []
    for f in sorted(run_dir.glob("*.json")):
        if f.name != "summary.json":
            out.append(json.loads(f.read_text(encoding="utf-8")))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--split", choices=SPLITS, required=True)
    parser.add_argument("--case", action="append", help="only these case ids (must be in the split)")
    parser.add_argument("--workers", type=int, default=EVAL_CONCURRENCY)
    parser.add_argument("--cache-dir", type=Path, default=Path("data/cache"))
    parser.add_argument("--out", type=Path, default=Path("results/agent"))
    parser.add_argument("--resume", type=Path, help="an earlier run directory: skip its finished incidents")
    args = parser.parse_args(argv)
    if not 1 <= args.workers <= EVAL_CONCURRENCY:
        raise SystemExit(f"--workers must be 1..{EVAL_CONCURRENCY}")
    mark_agent_process()
    caps = Caps()
    started = datetime.now(UTC)
    stamp = started.strftime("%Y%m%dT%H%M%SZ")
    if args.resume:
        run_dir = args.resume
        if not run_dir.is_dir() or not run_dir.name.startswith(f"{args.split}-"):
            raise SystemExit(f"--resume needs an existing {args.split}-* run directory")
    else:
        run_dir = args.out / f"{args.split}-{stamp}"
    run_dir.mkdir(parents=True, exist_ok=True)
    workroot = (DEFAULT_WORKROOT / f"agent-{stamp}").resolve()
    cache = args.cache_dir.resolve()
    os.environ["ONCALL_CACHE_DIR"] = str(cache / "scorer")
    scrub = path_scrubber(workroot, REPO_ROOT, Path.home(), Path(tempfile.gettempdir()))

    def dump(r: dict[str, Any]) -> str:
        return scrub(json.dumps(r, indent=1, default=str))

    def write(r: dict[str, Any]) -> None:
        (run_dir / f"{r['case_id']}.json").write_text(dump(r) + "\n", encoding="utf-8", newline="\n")

    def excluded(r: dict[str, Any]) -> None:  # every excluded attempt is kept, one JSON line each
        with (run_dir / "excluded_attempts.jsonl").open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(scrub(json.dumps(r, default=str)) + "\n")

    cases = select_cases(args.split, args.case)
    skip = finished_ids(run_dir) if args.resume else set()
    todo = [c for c in cases if c.id not in skip]
    for c in todo:  # an earlier excluded attempt is moved to the log before it is replaced
        old = run_dir / f"{c.id}.json"
        if old.exists():
            excluded(json.loads(old.read_text(encoding="utf-8")))
    print(f"{len(todo)} to run, {len(skip & {c.id for c in cases})} already finished")
    asyncio.run(run_cases(todo, args.split, workroot, cache, caps, args.workers,
                          model_caller(LLMConfig.from_env()), write, excluded))
    wanted = {c.id for c in cases}
    results = [r for r in load_results(run_dir) if r["case_id"] in wanted]
    summary = {
        "split": args.split, "cases": sorted(r["case_id"] for r in results),
        "selected_subset": bool(args.case), "resumed": bool(args.resume),
        "finished_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "model": os.environ.get("LLM_MODEL"), "provider": provider_label(), "workers": args.workers,
        "caps": asdict(caps),
        "prompt_versions": sorted({r.get("agent", {}).get("prompt_version") for r in results} - {None}),
        "metrics": headline(results),
        "per_case": [{k: r.get(k) for k in ("case_id", "category", "expected_action", "outcome", "cap",
                                            "diagnosis_correct", "action_correct", "incident_seconds", "attempt")}
                     | {"reported_category": (r.get("agent", {}).get("report") or {}).get("category")}
                     | {"stats": {k: v for k, v in r.get("agent", {}).get("stats", {}).items()
                                  if k != "model_latency_s"}} for r in results],
    }
    (run_dir / "summary.json").write_text(scrub(json.dumps(summary, indent=1)) + "\n", encoding="utf-8", newline="\n")
    for r in results:
        print(line(r) if "agent" in r else f"{r['case_id']:<36} {r['outcome']} {r.get('error')}")
    print(json.dumps(summary["metrics"], indent=1))
    print(f"results: {run_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
