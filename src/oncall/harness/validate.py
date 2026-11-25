"""PROTECTED: prove every case breaks the pipeline and (for fix cases) that its reference fix
restores it, judged exactly as an agent patch will be judged.

    uv run python -m oncall.harness.validate                 # development cases
    uv run python -m oncall.harness.validate --split heldout # the held-out type, explicitly

Writes results/harness/validation-<split>-<stamp>.json. Every number in it comes from runs.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from oncall.evaluation.verify import judge_run, verify_patch
from oncall.harness.cases import Case, load_cases
from oncall.harness.sandbox import DEFAULT_WORKROOT, incident_dirname, materialise, restored, run_pipeline


def failing_checks(meta: dict[str, Any]) -> set[str]:
    checks = next((s for s in meta.get("steps", []) if s["name"] == "checks"), {})
    return {f"{r['check']}[{r['scope']}]" for r in checks.get("metrics", {}).get("results", []) if not r["passed"]}


def check_broken(case: Case, meta: dict[str, Any], verdict: dict[str, Any]) -> list[str]:
    """Problems with how the mutated run broke, compared with the case's expect_broken."""
    exp = case.expect_broken
    problems = []
    if meta["status"] != exp["status"]:
        problems.append(f"status {meta['status']} != expected {exp['status']}")
    if exp["status"] == "failed":
        failed = next((s for s in meta.get("steps", []) if s["status"] == "failed"), None)
        if not failed or failed["name"] != exp["failed_step"]:
            problems.append(f"failed step {failed and failed['name']} != {exp['failed_step']}")
        elif failed["error"]["code"] != exp["error_code"]:
            problems.append(f"error code {failed['error']['code']} != {exp['error_code']}")
    missing = set(exp.get("failing_checks", [])) - failing_checks(meta)
    if missing:
        problems.append(f"expected failing checks not failing: {sorted(missing)}")
    if exp.get("hidden_fails") is not None and verdict["hidden"].get("passed") == exp["hidden_fails"]:
        problems.append(f"hidden verification passed={verdict['hidden'].get('passed')}, "
                        f"expected fails={exp['hidden_fails']}")
    if exp.get("monitor_alerts") and not verdict["monitor"].get("alert"):
        problems.append(f"monitor did not alert: {verdict['monitor']}")
    if not case.verify.get("expect"):
        problems.append("case has no direct verification ([[verify.expect]])")
    elif verdict["case_verified"]:
        problems.append("case verification already holds in the broken state")
    if verdict["hidden_and_case_passed"]:
        problems.append("hidden + case verification passes in the broken state")
    return problems


def _brief(verdict: dict[str, Any]) -> dict[str, Any]:
    return {"hidden_hits": verdict["hidden"].get("hits"), "hidden_mrr": verdict["hidden"].get("mrr"),
            "hidden_passed": verdict["hidden"].get("passed"),
            "monitor_hits": verdict["monitor"].get("score", {}).get("hits"),
            "monitor_mrr": verdict["monitor"].get("score", {}).get("mrr"),
            "monitor_alert": verdict["monitor"].get("alert"),
            "case_verified": verdict["case_verified"],
            "hidden_and_case_passed": verdict["hidden_and_case_passed"],
            "expectations": [{k: e[k] for k in ("metric", "op", "actual", "target", "passed")}
                             for e in verdict["expectations"]]}


def validate_case(case: Case, workroot: Path, cache_dir: Path) -> dict[str, Any]:
    started = time.perf_counter()
    incident = materialise(case, workroot / incident_dirname(case.id))
    meta = run_pipeline(incident, "incident", cache_dir=cache_dir)
    verdict = judge_run(incident, incident.repo, incident.data, meta)
    problems = check_broken(case, meta, verdict)
    result: dict[str, Any] = {
        "id": case.id, "category": case.category, "action": case.action, "severity": case.severity,
        "split": case.split,
        "broken": {
            "status": meta["status"],
            "failed_step": next((s["name"] for s in meta.get("steps", []) if s["status"] == "failed"), None),
            "error_code": next((s["error"]["code"] for s in meta.get("steps", []) if s["status"] == "failed"), None),
            "failing_checks": sorted(failing_checks(meta)),
            "retrieval": {name: r["hits"] for name, r in next(
                (s for s in meta.get("steps", []) if s["name"] == "checks"), {}).get("metrics", {})
                .get("measurements", {}).get("retrieval", {}).items()},
        } | _brief(verdict),
        "broken_as_expected": not problems,
        "problems": problems,
    }
    if case.action == "fix":
        fix = verify_patch(incident, list(case.reference_fix), label="reference", cache_dir=cache_dir)
        result["reference_fix"] = {k: fix[k] for k in ("correct", "wrong_fix", "visible_passed") if k in fix} | (
            _brief(fix) if "hidden" in fix else {"reason": fix.get("reason")})
        if not fix["correct"]:
            result["problems"].append(f"reference fix not correct: {result['reference_fix']}")
    else:
        # Escalate: the same repo against a healthy upstream must pass everything, which shows
        # the fault was upstream and no repo change was needed.
        healthy = restored(incident)
        rmeta = run_pipeline(healthy, "restored", cache_dir=cache_dir)
        rverdict = judge_run(healthy, healthy.repo, healthy.data, rmeta)
        ok = rmeta["status"] == "success" and rverdict["hidden_and_case_passed"]
        result["restored_upstream"] = {"run_status": rmeta["status"], "passes": ok} | _brief(rverdict)
        if not ok:
            result["problems"].append(f"restored upstream does not pass: {result['restored_upstream']}")
    result["ok"] = not result["problems"]
    result["seconds"] = round(time.perf_counter() - started, 1)
    return result


def _safe_validate(case: Case, workroot: Path, cache_dir: Path) -> dict[str, Any]:
    """A crash in one case is recorded as that case failing, not as a lost run."""
    try:
        return validate_case(case, workroot, cache_dir)
    except Exception as exc:
        import traceback

        return {"id": case.id, "category": case.category, "action": case.action, "severity": case.severity,
                "split": case.split, "broken": {}, "ok": False, "seconds": None,
                "problems": [f"harness error: {type(exc).__name__}: {exc}"[:500],
                             *traceback.format_exc().splitlines()[-4:]]}


def run(split: str, workroot: Path, cache_dir: Path, ids: list[str] | None = None, workers: int = 2) -> dict[str, Any]:
    # The scorer's own embeddings (hidden queries) use a cache that pipeline code never writes.
    previous = os.environ.get("ONCALL_CACHE_DIR")
    os.environ["ONCALL_CACHE_DIR"] = str(cache_dir / "scorer")
    try:
        cases = [c for c in load_cases(split) if not ids or c.id in ids]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(lambda c: _safe_validate(c, workroot, cache_dir / "pipeline"), cases))
    finally:
        if previous is None:
            os.environ.pop("ONCALL_CACHE_DIR", None)
        else:
            os.environ["ONCALL_CACHE_DIR"] = previous
    return {"split": split, "cases": len(results), "ok": sum(r["ok"] for r in results), "results": results}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--split", choices=["dev", "heldout"], default="dev")
    parser.add_argument("--case", action="append", help="only these case ids")
    parser.add_argument("--workdir", type=Path, default=DEFAULT_WORKROOT, help="outside the repo by default")
    parser.add_argument("--cache-dir", type=Path, default=Path("data/cache"))
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--out", type=Path, default=Path("results/harness"))
    args = parser.parse_args(argv)
    started = datetime.now(UTC)
    report = run(args.split, args.workdir.resolve(), args.cache_dir.resolve(), args.case, args.workers)
    report["started_utc"] = started.isoformat(timespec="seconds")
    report["finished_utc"] = datetime.now(UTC).isoformat(timespec="seconds")
    for r in report["results"]:
        mark = "ok " if r["ok"] else "BAD"
        b = r["broken"]
        fix = r.get("reference_fix", {})
        restored_ok = r.get("restored_upstream", {}).get("passes", "-")
        print(f"[{mark}] {r['id']:<36} broken={b.get('status')}/{b.get('failed_step')}/{b.get('error_code')} "
              f"hidden={b.get('hidden_hits')} monitor={b.get('monitor_hits')}{'!' if b.get('monitor_alert') else ''} "
              f"case_ok_broken={b.get('case_verified')} fix={fix.get('correct', '-')} restored={restored_ok} "
              f"{r['seconds']}s")
        for p in r["problems"]:
            print(f"       ! {p[:300]}")
    print(f"{report['ok']}/{report['cases']} cases valid")
    if not args.case:
        args.out.mkdir(parents=True, exist_ok=True)
        path = args.out / f"validation-{args.split}-{started.strftime('%Y%m%dT%H%M%SZ')}.json"
        path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(f"report: {path}")
    return 0 if report["ok"] == report["cases"] else 1


if __name__ == "__main__":
    sys.exit(main())
