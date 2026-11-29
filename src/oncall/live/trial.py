"""Live trial runner: the agent on a real daily failure or a weekly drill, in three separate steps.

    agent    (model key, no write access)  build the incident, run the frozen agent, write the result
    score    (no key, no write access)     drills only: score the session with the evaluation scorer,
                                           including hidden verification, after the session has ended
    publish  (write token, no model key)   open the pull request or the issue, after a privacy scan

    uv run python -m oncall.live.trial agent --plan plan.json --capture capture --out out/agent
    uv run python -m oncall.live.trial score --plan plan.json --agent out/agent --out out/score
    uv run python -m oncall.live.trial publish --plan plan.json --agent out/agent --out out/publish

The agent, its prompt, graph and caps are the frozen v6; nothing here changes them.

Gateway errors: every model call already retries 4 times (llm.chat_completion). If the session still
ends as infra_error, the whole incident is rebuilt and re-run after 10 minutes, then after 30. Each
attempt goes to attempts.jsonl with its start and end times, the HTTP statuses of its retries and the
final error. If every attempt ends as infra_error the result is gateway_failure: counted in its own
column, never as an agent outcome.

Where a pull request may go (guarded in code and tested):
- a real failure: base main, head agent/<stamp>;
- a drill: base drill/<stamp> (main plus the drill case's repository edits), head agent/drill-<stamp>.
Nothing here pushes to main, merges, approves or closes anything.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from oncall.config import REPO_ROOT
from oncall.live import demo_pr
from oncall.live.records import load_plan, records

RERUN_WAITS_S = (600, 1800)  # after the 1st and 2nd attempts that end as infra_error


def _long(iso: str) -> str:
    d = datetime.strptime(iso[:10], "%Y-%m-%d")
    return f"{d.day} {d.strftime('%B')} {d.year}"


_PLAN = load_plan()
TRIAL_STARTED = _long(_PLAN["start"])                                  # "30 November 2026"
TRIAL_WINDOW = f"{_long(_PLAN['start'])[:-5]} to {_long(_PLAN['end'])}"  # "30 November to 29 December 2026"
REPO_URL = "https://github.com/DheerajPiduru52/rag-oncall-agent"


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------------ guards

class UnsafeRef(RuntimeError):
    pass


def pr_refs(kind: str, stamp: str) -> tuple[str, str]:
    """(base, head) for a pull request. Real failures go into main from agent/*; drills into drill/*."""
    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", stamp):
        raise UnsafeRef(f"bad stamp {stamp!r}")
    if kind == "real":
        base, head = "main", f"agent/{stamp}"
    elif kind == "drill":
        base, head = f"drill/{stamp}", f"agent/drill-{stamp}"
    else:
        raise UnsafeRef(f"unknown kind {kind!r}")
    check_pr_refs(base, head)
    return base, head


def check_pr_refs(base: str, head: str) -> None:
    if not head.startswith("agent/"):
        raise UnsafeRef(f"head {head!r}: an agent pull request comes from an agent/* branch")
    if base != "main" and not base.startswith("drill/"):
        raise UnsafeRef(f"base {base!r}: only main or a drill/* branch")


def check_push(ref: str) -> None:
    """The only branches the runner may push: agent/* and drill/*. Never main."""
    ref = ref.removeprefix("refs/heads/")
    if ref in ("main", "HEAD") or not (ref.startswith("agent/") or ref.startswith("drill/")):
        raise UnsafeRef(f"refusing to push {ref!r}")


# ------------------------------------------------------------------ the agent, with reruns on gateway failure

def attempt_entry(n: int, started: str, finished: str, session: Any) -> dict[str, Any]:
    statuses, waited = [], 0.0
    for t in session.turns:
        for r in t.get("retries") or []:
            statuses.append(r.get("status") if r.get("status") is not None else r.get("error_type"))
            waited += r.get("waited_s") or 0
    return {"attempt": n, "started_utc": started, "finished_utc": finished, "outcome": session.outcome,
            "cap": session.cap, "error": session.error, "retried_statuses": statuses,
            "retry_wait_s": round(waited, 1), "turns": len(session.turns)}


async def run_with_reruns(build, run, waits=RERUN_WAITS_S, sleep=asyncio.sleep, now=utc_now):
    """build() -> workdir; run(workdir) -> Session. Returns (session, workdir, attempts)."""
    attempts: list[dict[str, Any]] = []
    for i in range(len(waits) + 1):
        started = now()
        workdir = await asyncio.to_thread(build, i + 1)
        session = await run(workdir)
        entry = attempt_entry(i + 1, started, now(), session)
        if session.outcome != "infra_error" or i == len(waits):
            attempts.append(entry)
            return session, workdir, attempts
        entry["next_attempt_after_s"] = waits[i]
        attempts.append(entry)
        await sleep(waits[i])
    raise AssertionError("unreachable")


def _triggers_so_far(root: Path) -> int:
    return sum(1 for r in records(root) if r["kind"] == "real")


def public_plan(p: dict[str, Any]) -> dict[str, Any]:
    """The plan as the text renderer sees it: a drill is "drill N", never its case. The publish job reads
    the case from its own copy of the plan."""
    return p | ({"drill": {k: v for k, v in p["drill"].items() if k != "case"}} if p.get("drill") else {})


def header(p: dict[str, Any], kind_of_post: str) -> str:
    dry = "**Dry run, not counted.** " if p["dry_run"] else ""
    if p["dry_run"]:
        # Before day 1 nothing may say the trial has started.
        what = (f"drill {p['drill']['n']} of 4, a weekly drill: the failure was **injected on purpose** into a copy of the pipeline"
                if p["kind"] == "drill" else
                "a manual run of the daily pipeline, started by hand")
        run = p.get("pipeline_run_url")
        run_txt = f" ([run]({run}))" if run and p["kind"] == "real" else ""
        return (f"> {dry}**Opened by the on-call agent, awaiting human review.** This is a test of the live-trial "
                f"wiring on {what}{run_txt}. It is not a real incident, and it is not counted in the 30-day live trial "
                f"({TRIAL_WINDOW}). The agent cannot merge, approve or close this {kind_of_post}: "
                f"a human decides.")
    if p["kind"] == "drill":
        n = p["drill"]["n"]
        return (f"> {dry}**Drill {n} of 4, opened by the on-call agent, awaiting human review.** The failure was "
                f"**injected on purpose** into a copy of the pipeline for a weekly drill of the live trial started "
                f"{TRIAL_STARTED}. It is not a real incident, and drills are reported apart from real failures and "
                f"from the evaluation numbers. The agent cannot merge, approve or close this {kind_of_post}: a human "
                f"decides.")
    run = p.get("pipeline_run_url")
    seen = f"The [daily pipeline run]({run}) on {p['date']} failed." if run else f"The daily pipeline run on {p['date']} failed."
    return (f"> {dry}**Opened by the on-call agent during the live trial, awaiting human review.** {seen} The agent "
            f"is connected to the daily run for a 30-day trial started {TRIAL_STARTED} (agent triggers so far, "
            f"including this one: {p.get('triggers_so_far', '?')}). It cannot merge, approve or close this "
            f"{kind_of_post}: a human decides.")


def glossary(p: dict[str, Any], after: dict[str, Any]) -> list[str]:
    lines = demo_pr.glossary(after)
    pages = ("the pages the failed daily run fetched, and the fetch errors it got" if p["kind"] == "real"
             else "a saved snapshot of the source pages, with the drill's failure injected")
    lines[1] = ("- **Sandbox run:** a run of the whole pipeline on a throwaway copy of the repository, with the "
                f"agent's patch applied, on {pages}.")
    return lines


def pr_body(p: dict[str, Any], report: dict[str, Any], before: dict[str, Any], after: dict[str, Any], diff: str,
            stats: dict[str, Any]) -> str:
    nl = "\n"
    tokens = (stats.get("tokens") or {}).get("total_tokens") or 0
    links = " · ".join(f"[{k}]({v})" for k, v in demo_pr.LINKS.items())
    return f"""{header(p, "pull request")}

## In plain words

{nl.join(demo_pr.plain_words(report, after, diff))}

<details><summary><b>Terms used below</b> (gold step, sandbox run, retrieval monitor, MRR)</summary>

{nl.join(glossary(p, after))}

</details>

## Diagnosis

The agent's report, verbatim.

**Category:** `{report['category']}` · **Action:** `{report['action']}`

{report['summary'].strip()}

## Evidence

Quotes from tool results the agent read, verbatim (line breaks inside a quote are shown as spaces). The refs in parentheses name the results each quote was checked against before the report was accepted.

{nl.join(demo_pr.evidence_lines(report['evidence']))}

## Sandbox result

| | before (incident run) | after (patched sandbox run) |
|---|---|---|
| pipeline | {demo_pr._fmt_run(before['meta'])} | {demo_pr._fmt_run(after['meta'])} |
| health checks | {demo_pr._fmt_checks(before['checks'])} | {demo_pr._fmt_checks(after['checks'])} |
| retrieval monitor | {demo_pr._fmt_monitor(before['monitor'])} | {demo_pr._fmt_monitor(after['monitor'])} |

## Patch

{demo_pr._patch_summary(diff)}

```diff
{diff.strip()}
```

The agent worked in a sandbox copy of the repository with its own short history, so any commit hash in its text refers to that copy, not to this repository.

---
Opened automatically by the live-trial runner after the report passed validation and the patched sandbox run passed every health check (prompt {stats.get('prompt_version')}, {demo_pr.plural(stats.get('turns') or 0, 'model turn')}, {demo_pr.plural(stats.get('sandbox_runs') or 0, 'sandbox run')}, {tokens:,} tokens). Awaiting human review.

{links}
"""


def _alert_lines(alert: dict[str, Any]) -> list[str]:
    if alert.get("kind") == "run_failed":
        return [f"- The run failed at step `{alert.get('failed_step')}` with `{alert.get('error_code')}`."]
    if alert.get("kind") == "checks_failed":
        return [f"- Health check failed: {c['check']} ({c['scope']}: {c['value']} {c['op']} {c['threshold']})"
                for c in alert.get("failed_checks", [])]
    return [f"- Alert: {alert.get('kind')}"]


def issue_body(p: dict[str, Any], report: dict[str, Any], alert: dict[str, Any], stats: dict[str, Any]) -> str:
    nl = "\n"
    tokens = (stats.get("tokens") or {}).get("total_tokens") or 0
    links = " · ".join(f"[{k}]({v})" for k, v in demo_pr.LINKS.items())
    return f"""{header(p, "issue")}

The agent escalated: it judged that this is not something a change to the repository can fix.

## What the run showed

{nl.join(_alert_lines(alert))}

## Diagnosis

The agent's report, verbatim.

**Category:** `{report['category']}` · **Action:** `{report['action']}`

{report['summary'].strip()}

## Evidence

Quotes from tool results the agent read, verbatim (line breaks inside a quote are shown as spaces).

{nl.join(demo_pr.evidence_lines(report['evidence']))}

---
Opened automatically by the live-trial runner after the report passed validation (prompt {stats.get('prompt_version')}, {demo_pr.plural(stats.get('turns') or 0, 'model turn')}, {tokens:,} tokens). Awaiting human review.

{links}
"""


def _title(p: dict[str, Any], what: str) -> str:
    pre = "[Dry run] " if p["dry_run"] else ""
    if p["kind"] == "drill":
        return f"{pre}[Drill {p['drill']['n']}] {what}: awaiting human review"
    return f"{pre}[Live trial] {what} for the daily run of {p['date']}: awaiting human review"


PUBLIC_KINDS = ("secret", "local detail", "local username")


class PublicWriter:
    """Everything the agent job writes may end up in the public repo or a public post. Each file is
    scrubbed (local paths, the gateway host and key, which only this job knows) and scanned; a file
    that still fails the scan is withheld and the reason recorded. Posts (issue and PR text, the patch)
    get the full scan here too, because the publish job has no gateway settings to scan against."""

    def __init__(self, out: Path, scrub, forbidden: dict[str, list[str]]):
        self.out, self.scrub, self.forbidden = out, scrub, forbidden
        self.secrets = sorted((x for x in forbidden.get("secret", []) if x), key=len, reverse=True)
        self.withheld: list[dict[str, Any]] = []

    def clean(self, text: str) -> str:
        text = self.scrub(text)
        for x in self.secrets:
            text = text.replace(x, "<redacted>")
        return text

    def problems(self, text: str, full: bool = False) -> list[str]:
        """full: the pull request / issue scan (case ids, harness paths, query texts, emails, tokens, ...).
        Otherwise, for committed records: secrets, local paths and usernames, and token-like strings
        (emails are not checked there: the agent reads public docs pages, which contain addresses)."""
        if full:
            return demo_pr.privacy_problems(text, self.forbidden)
        f = {k: v for k, v in self.forbidden.items() if k in PUBLIC_KINDS}
        found = demo_pr.privacy_problems(text, f)
        return [x for x in found if not x.startswith("email address")]

    def write(self, name: str, text: str) -> bool:
        text = self.clean(text)
        found = self.problems(text)
        if found:
            self.withheld.append({"file": name, "problems": found})
            text = json.dumps({"withheld": True, "reason": "privacy scan", "problems": found}) + "\n"
        (self.out / name).write_text(text, encoding="utf-8", newline="\n")
        return not found


def _drill_case(case_id: str):
    from oncall.harness.splits import cases_for
    tuning = {c.id: c for c in cases_for("tuning")}  # drills use tuning cases only, never validation or held-out
    if case_id not in tuning:
        raise SystemExit(f"refusing: {case_id} is not a tuning case")
    return tuning[case_id]


def cmd_agent(args: argparse.Namespace) -> int:
    from oncall.agent.graph import Caps, session_record
    from oncall.agent.runner import model_caller, run_incident
    from oncall.evaluation.agent_eval import path_scrubber
    from oncall.harness.incident import prepare_incident
    from oncall.harness.sandbox import DEFAULT_WORKROOT
    from oncall.llm import LLMConfig
    from oncall.mcp_server.tools import IncidentTools

    p = json.loads(args.plan.read_text(encoding="utf-8"))
    out: Path = args.out.resolve()  # absolute: the gh and git calls below run inside a worktree
    out.mkdir(parents=True, exist_ok=True)
    stamp = args.stamp
    cache = args.cache_dir.resolve()
    workroot = DEFAULT_WORKROOT / f"trial-{stamp}"
    result: dict[str, Any] = {"ran_agent": False, "stamp": stamp}

    pw = PublicWriter(out, path_scrubber(REPO_ROOT, Path.home(), Path(tempfile.gettempdir()), cache),
                      demo_pr.forbidden_texts())

    def save() -> None:
        result["withheld"] = pw.withheld
        pw.write("result.json", json.dumps(result, indent=1, default=str) + "\n")

    if p["kind"] == "real":
        from oncall.live.replay import build_incident

        def build(n: int) -> Path:
            return build_incident(args.capture, f"{stamp}-{n}", workroot, cache / "pipeline")
    else:
        case = _drill_case(p["drill"]["case"])

        def build(n: int) -> Path:
            return prepare_incident(case, workroot, cache / "pipeline")

    first = build(0)
    alert = json.loads((first / "incident.json").read_text(encoding="utf-8"))["alert"]
    pw.write("alert.json", json.dumps(alert, indent=1) + "\n")
    result |= {"alert_kind": alert.get("kind"), "reproduced": alert.get("kind") != "none"}
    if alert.get("kind") == "none":
        result |= {"outcome": "not_reproduced", "gate": ["the failure did not reproduce in the sandbox"]}
        save()
        print("not reproduced in the sandbox; the agent was not run")
        return 0

    for k in demo_pr.TOKEN_VARS:  # no GitHub token near the agent (the job has none anyway)
        os.environ.pop(k, None)
    call_model = model_caller(LLMConfig.from_env())
    built = {"first": first}

    def build_attempt(n: int) -> Path:
        return built.pop("first") if n == 1 and "first" in built else build(n)

    session, workdir, attempts = asyncio.run(
        run_with_reruns(build_attempt, lambda w: run_incident(w, Caps(), call_model)))
    pw.scrub = path_scrubber(workdir, REPO_ROOT, Path.home(), Path(tempfile.gettempdir()), cache)
    pw.write("attempts.jsonl", "".join(json.dumps(a) + "\n" for a in attempts))
    record = session_record(session)
    pw.write("session.json", json.dumps(record, indent=1, default=str) + "\n")
    gateway = session.outcome == "infra_error"
    report = session.report or {}
    result |= {"ran_agent": True, "attempts": len(attempts), "gateway_failure": gateway,
               "outcome": "gateway_failure" if gateway else session.outcome, "cap": session.cap,
               "action": report.get("action"), "category": report.get("category"),
               "stats": {k: record["stats"].get(k) for k in ("turns", "tokens", "sandbox_runs", "wall_s")},
               "prompt_version": record["prompt_version"], "gate": []}
    if session.outcome != "report":
        save()
        return 0
    p = p | {"triggers_so_far": _triggers_so_far(REPO_ROOT) + 1, "pipeline_run_url": args.pipeline_run_url}
    stats = record["stats"] | {"prompt_version": record["prompt_version"]}
    tools = IncidentTools(workdir)
    if report["action"] == "escalate":
        title = _title(p, "Agent escalation")
        text = pw.clean(issue_body(p, report, alert, stats))
        found = pw.problems(title + "\n" + text, full=True)
        if found:
            result["gate"].append(f"privacy scan of the issue text: {found}")
        elif pw.write("issue_body.md", text):
            result["post"] = {"type": "issue", "title": title, "agent_scan": "passed"}
    elif report["action"] == "fix":
        run_id = report["patch_run_id"]
        after = {"meta": tools._meta(run_id), "checks": tools.tool_get_check_results(run_id),
                 "monitor": tools.tool_get_monitor_score(run_id)}
        ok = after["checks"].get("checks_total") and after["checks"]["checks_passed"] == after["checks"]["checks_total"]
        if after["meta"].get("status") != "success" or not ok:
            result["gate"].append("the patch run did not succeed with every check passing")
        else:
            before = {"meta": tools._meta("incident"), "checks": tools.tool_get_check_results("incident"),
                      "monitor": tools.tool_get_monitor_score("incident")}
            title = _title(p, "Agent fix")
            patch_text = json.dumps(record["patch"], indent=1) + "\n"
            inputs_text = pw.clean(json.dumps({"plan": public_plan(p), "report": report, "before": before, "after": after,
                                               "stats": stats}, indent=1, default=str))
            found = pw.problems(title + "\n" + pw.clean(patch_text) + "\n" + inputs_text, full=True)
            if found:
                result["gate"].append(f"privacy scan of the pull request inputs: {found}")
            elif pw.write("patch.json", patch_text) and pw.write("render_inputs.json", inputs_text):
                result["post"] = {"type": "pr", "title": title, "agent_scan": "passed"}
    else:
        result["gate"].append(f"the report's action is {report['action']}: nothing to open")
    save()
    return 0


def cmd_score(args: argparse.Namespace) -> int:
    from oncall.evaluation.agent_eval import _brief_verdict, classify
    from oncall.evaluation.verify import verify_patch
    from oncall.harness.incident import load_incident, prepare_incident
    from oncall.harness.sandbox import DEFAULT_WORKROOT

    p = json.loads(args.plan.read_text(encoding="utf-8"))
    if p["kind"] != "drill":
        raise SystemExit("only drills are scored")
    args.out.mkdir(parents=True, exist_ok=True)
    result = json.loads((args.agent / "result.json").read_text(encoding="utf-8"))
    score: dict[str, Any] = {"scored_utc": utc_now(), "case": p["drill"]["case"]}
    if not result.get("ran_agent") or result.get("gateway_failure"):
        score |= {"outcome": result.get("outcome"), "note": "not scored: the agent did not finish a session"}
    else:
        session = json.loads((args.agent / "session.json").read_text(encoding="utf-8"))
        case = _drill_case(p["drill"]["case"])
        cache = args.cache_dir.resolve()
        report = session.get("report")
        verdict = None
        if session.get("outcome") == "report" and report and report.get("action") == "fix":
            workdir = prepare_incident(case, DEFAULT_WORKROOT / f"score-{args.stamp}", cache / "pipeline")
            _, incident = load_incident(workdir, case)
            verdict = verify_patch(incident, session["patch"] or [], label="agent", cache_dir=cache / "pipeline")
        outcome = classify(case, SimpleNamespace(outcome=session.get("outcome"), report=report), verdict)
        score |= {"outcome": outcome, "expected_action": case.action, "category": case.category,
                  "diagnosis_correct": (report.get("category") == case.category) if report else None,
                  "action_correct": (report.get("action") == case.action) if report else None,
                  "verification": _brief_verdict(verdict)}
    (args.out / "score.json").write_text(json.dumps(score, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(score))
    return 0


def _sh(*a: str, cwd: Path) -> str:
    r = subprocess.run(a, cwd=cwd, capture_output=True, text=True)
    if r.returncode:  # keep the tool's own message (gh, git), not only the exit status
        raise RuntimeError(f"{a[0]} {a[1] if len(a) > 1 else ''} failed ({r.returncode}): {r.stderr.strip()[-200:]}")
    return r.stdout.strip()


def cmd_publish(args: argparse.Namespace) -> int:
    p = json.loads(args.plan.read_text(encoding="utf-8"))
    result = json.loads((args.agent / "result.json").read_text(encoding="utf-8"))
    post = result.get("post")
    if not post:
        print("nothing to publish")
        return 0
    if post.get("agent_scan") != "passed":
        raise SystemExit("refusing: the agent job did not pass the full privacy scan")
    try:
        return _publish(p, result, post, args)
    except Exception as exc:  # a rejected push or a failing gh call is recorded, not lost
        pub = {"type": post["type"], "title": post["title"], "problem": f"{type(exc).__name__}: {str(exc)[:300]}"}
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "publish.json").write_text(json.dumps(pub, indent=1) + "\n", encoding="utf-8")
        print(json.dumps(pub))
        return 1


def _publish(p: dict[str, Any], result: dict[str, Any], post: dict[str, Any], args: argparse.Namespace) -> int:
    from oncall.harness.mutations import apply_edit
    from oncall.harness.sandbox import apply_patch

    out: Path = args.out.resolve()  # absolute: the gh and git calls below run inside a worktree
    out.mkdir(parents=True, exist_ok=True)
    body_file = out / ("pr_body.md" if post["type"] == "pr" else "issue_body.md")
    if post["type"] == "issue":
        body_file.write_text((args.agent / "issue_body.md").read_text(encoding="utf-8"), encoding="utf-8",
                             newline="\n")
    labels = (["drill"] if p["kind"] == "drill" else []) + (["dry-run"] if p["dry_run"] else [])
    pub: dict[str, Any] = {"type": post["type"], "title": post["title"], "labels": labels}
    repo = args.repo.resolve()
    if post["type"] == "pr":
        inputs = json.loads((args.agent / "render_inputs.json").read_text(encoding="utf-8"))
        patch = json.loads((args.agent / "patch.json").read_text(encoding="utf-8"))
        base, head = pr_refs(p["kind"], result["stamp"])
        wt = Path(tempfile.mkdtemp(prefix="trial-publish-")) / "wt"
        _sh("git", "fetch", "-q", "origin", "main", cwd=repo)
        _sh("git", "worktree", "add", "-q", "-b", base if p["kind"] == "drill" else head, str(wt), "origin/main", cwd=repo)
        try:
            if p["kind"] == "drill":
                case = _drill_case(p["drill"]["case"])
                edits = [m for m in case.mutations if m["op"] == "edit"]
                for e in edits:
                    apply_edit(wt, e)
                if edits:
                    _sh("git", "add", "-A", cwd=wt)
                    _sh("git", "commit", "-q", "-m", case.commit_message or "Drill: injected change", cwd=wt)
                else:
                    _sh("git", "commit", "-q", "--allow-empty", "-m",
                        "Drill: the injected failure is in the sandbox's simulated web only", cwd=wt)
                check_push(base)
                _sh("git", "push", "-q", "-u", "origin", base, cwd=wt)
                _sh("git", "checkout", "-q", "-b", head, cwd=wt)
            refused = apply_patch(wt, patch)
            if refused:
                pub["problem"] = f"the patch touches {refused}"
            else:
                _sh("git", "add", "-A", cwd=wt)  # new files too
                diff = _sh("git", "diff", "--cached", cwd=wt)
                text = pr_body(inputs["plan"], inputs["report"], inputs["before"], inputs["after"], diff,
                               inputs["stats"])
                body_file.write_text(text, encoding="utf-8", newline="\n")
                problems = demo_pr.privacy_problems(post["title"] + "\n" + text, demo_pr.forbidden_texts())
                if problems:
                    pub["problem"] = f"privacy scan: {problems}"
                else:
                    _sh("git", "commit", "-q", "-m", f"Agent fix ({inputs['report']['category']}): awaiting human review",
                        cwd=wt)
                    check_push(head)
                    _sh("git", "push", "-q", "-u", "origin", head, cwd=wt)
                    check_pr_refs(base, head)
                    _ensure_labels(labels, wt)
                    url = _sh("gh", "pr", "create", "--base", base, "--head", head, "--title", post["title"],
                              *sum((["--label", lb] for lb in labels), []), "--body-file", str(body_file), cwd=wt)
                    pub |= {"url": url, "base": base, "head": head, "opened_utc": utc_now()}
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=repo, capture_output=True)
    else:
        text = body_file.read_text(encoding="utf-8")
        problems = demo_pr.privacy_problems(post["title"] + "\n" + text, demo_pr.forbidden_texts())
        if problems:
            pub["problem"] = f"privacy scan: {problems}"
        else:
            labels = ["agent-escalation"] + labels
            _ensure_labels(labels, repo)
            url = _sh("gh", "issue", "create", "--title", post["title"], *sum((["--label", lb] for lb in labels), []),
                      "--body-file", str(body_file), cwd=repo)
            pub |= {"url": url, "labels": labels, "opened_utc": utc_now()}
    (out / "publish.json").write_text(json.dumps(pub, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(pub))
    return 0 if "problem" not in pub else 1


def _ensure_labels(labels: list[str], cwd: Path) -> None:
    colours = {"drill": "FBCA04", "dry-run": "C5DEF5", "agent-escalation": "D93F0B"}
    existing = set(_sh("gh", "label", "list", "--limit", "200", "--json", "name", "--jq", ".[].name", cwd=cwd).split())
    for lb in labels:
        if lb not in existing:
            subprocess.run(["gh", "label", "create", lb, "--color", colours.get(lb, "BFD4F2")], cwd=cwd,
                           capture_output=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("agent")
    a.add_argument("--plan", type=Path, required=True)
    a.add_argument("--capture", type=Path, default=None)
    a.add_argument("--out", type=Path, required=True)
    a.add_argument("--stamp", required=True)
    a.add_argument("--cache-dir", type=Path, required=True)
    a.add_argument("--pipeline-run-url", default=None)
    s = sub.add_parser("score")
    s.add_argument("--plan", type=Path, required=True)
    s.add_argument("--agent", type=Path, required=True)
    s.add_argument("--out", type=Path, required=True)
    s.add_argument("--stamp", required=True)
    s.add_argument("--cache-dir", type=Path, required=True)
    u = sub.add_parser("publish")
    u.add_argument("--plan", type=Path, required=True)
    u.add_argument("--agent", type=Path, required=True)
    u.add_argument("--out", type=Path, required=True)
    u.add_argument("--repo", type=Path, default=REPO_ROOT)
    args = ap.parse_args(argv)
    return {"agent": cmd_agent, "score": cmd_score, "publish": cmd_publish}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
