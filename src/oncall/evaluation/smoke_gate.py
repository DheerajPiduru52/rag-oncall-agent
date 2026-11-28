"""PROTECTED: the CI agent gate over one smoke run (eval.yml).

    uv run --env-file .env python -m oncall.evaluation.agent_eval --split tuning \
        --case dim-03-dim-typo-256 --case ... --out results/smoke
    uv run python -m oncall.evaluation.smoke_gate results/smoke/tuning-<stamp>

The gate fails (exit 1) on any of:
- a wrong fix;
- a harness error;
- fewer than FLOOR correct outcomes (fixed for a fix case, correct_escalation for an escalate case);
- an incident still ended by the provider after agent_eval's re-runs (infra_error). This fails as
  inconclusive, not as an agent regression.

Every smoke case must be present exactly once.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from oncall.evaluation.agent_eval import load_results
from oncall.harness.smoke import SMOKE_CASE_IDS

# 3 of 4: see docs/REPORT.md ("CI agent gate") for how the floor follows from the final runs.
FLOOR = 3
CORRECT = {"fix": "fixed", "escalate": "correct_escalation"}


def gate(results: list[dict[str, Any]]) -> tuple[bool, list[str], dict[str, Any]]:
    by_id = {r["case_id"]: r for r in results}
    problems = []
    missing = [c for c in SMOKE_CASE_IDS if c not in by_id]
    if missing:
        problems.append(f"missing smoke cases: {missing}")
    extra = sorted(set(by_id) - set(SMOKE_CASE_IDS))
    if extra:
        problems.append(f"not smoke cases: {extra}")
    rs = [by_id[c] for c in SMOKE_CASE_IDS if c in by_id]
    correct = [r["case_id"] for r in rs if r["outcome"] == CORRECT.get(r["expected_action"])]
    wrong = [r["case_id"] for r in rs if r["outcome"] == "wrong_fix"]
    harness = [r["case_id"] for r in rs if r["outcome"] == "harness_error"]
    infra = [r["case_id"] for r in rs if r["outcome"] == "infra_error"]
    if wrong:
        problems.append(f"wrong fix: {wrong}")
    if harness:
        problems.append(f"harness error: {harness}")
    if infra:
        problems.append(f"inconclusive: the model provider failed after re-runs: {infra}")
    if len(correct) < FLOOR:
        problems.append(f"{len(correct)} of {len(SMOKE_CASE_IDS)} correct, below the floor of {FLOOR}")
    stats = {"correct": len(correct), "of": len(SMOKE_CASE_IDS), "floor": FLOOR,
             "wrong_fixes": len(wrong), "harness_errors": len(harness), "infra_errors": len(infra)}
    return not problems, problems, stats


def markdown(results: list[dict[str, Any]], ok: bool, problems: list[str], stats: dict[str, Any]) -> str:
    lines = [f"## Agent smoke gate: {'PASS' if ok else 'FAIL'}", "",
             f"{stats['correct']} of {stats['of']} correct (floor {stats['floor']}); "
             f"wrong fixes {stats['wrong_fixes']}; harness errors {stats['harness_errors']}; "
             f"provider failures after re-runs {stats['infra_errors']}", "",
             "| case | expected | outcome | category reported | turns | tokens | wall s |", "|---|---|---|---|---|---|---|"]
    for r in sorted(results, key=lambda r: r["case_id"]):
        st = r.get("agent", {}).get("stats", {})
        rep = r.get("agent", {}).get("report") or {}
        lines.append(f"| {r['case_id']} | {r['expected_action']} | {r['outcome']} | {rep.get('category', '-')} | "
                     f"{st.get('turns', '-')} | {(st.get('tokens') or {}).get('total_tokens', '-')} | "
                     f"{st.get('wall_s', '-')} |")
    lines += [""] + [f"- {p}" for p in problems]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        raise SystemExit("usage: python -m oncall.evaluation.smoke_gate <agent_eval run dir>")
    results = load_results(Path(args[0]))
    ok, problems, stats = gate(results)
    text = markdown(results, ok, problems, stats)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(text)
    print(json.dumps(stats))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
