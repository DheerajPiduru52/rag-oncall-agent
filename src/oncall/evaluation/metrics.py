"""PROTECTED: headline metrics over scored incidents (definitions pre-registered in PROTOCOL.md).

Every rate is reported as {k, n, rate}. Incidents ended by infra_error (provider failure) or
harness_error are excluded from every metric and listed separately.
"""

from __future__ import annotations

import os
import statistics
from typing import Any

EXCLUDED = ("infra_error", "harness_error")


def ratio(k: int, n: int) -> dict[str, Any]:
    return {"k": k, "n": n, "rate": round(k / n, 4) if n else None}


def _spread(values: list[float]) -> dict[str, Any] | None:
    if not values:
        return None
    return {"mean": round(statistics.fmean(values), 1), "median": round(statistics.median(values), 1),
            "min": min(values), "max": max(values)}


def cost_per_incident(tokens: dict[str, Any]) -> float | None:
    """Only from configured prices (USD per million tokens); never assumed."""
    p_in, p_out = os.environ.get("LLM_PRICE_IN_PER_MTOK"), os.environ.get("LLM_PRICE_OUT_PER_MTOK")
    if not (p_in and p_out):
        return None
    return round(tokens.get("prompt_tokens", 0) / 1e6 * float(p_in)
                 + tokens.get("completion_tokens", 0) / 1e6 * float(p_out), 6)


def headline(results: list[dict[str, Any]]) -> dict[str, Any]:
    scored = [r for r in results if r["outcome"] not in EXCLUDED]
    fix_cases = [r for r in scored if r["expected_action"] == "fix"]
    esc_cases = [r for r in scored if r["expected_action"] == "escalate"]
    count = lambda rs, outcome: sum(1 for r in rs if r["outcome"] == outcome)  # noqa: E731
    stats = [r.get("agent", {}).get("stats", {}) for r in scored]
    tokens = [s["tokens"]["total_tokens"] for s in stats if s.get("tokens")]
    costs = [cost_per_incident(s["tokens"]) for s in stats if s.get("tokens")]
    caps: dict[str, int] = {}
    for r in scored:
        if r["outcome"] == "cap_reached":
            caps[r.get("cap") or "?"] = caps.get(r.get("cap") or "?", 0) + 1
    outcomes: dict[str, int] = {}
    for r in results:
        outcomes[r["outcome"]] = outcomes.get(r["outcome"], 0) + 1
    return {
        "incidents": len(results), "scored": len(scored),
        "excluded": [{"case_id": r["case_id"], "outcome": r["outcome"], "error": r.get("error")}
                     for r in results if r["outcome"] in EXCLUDED],
        "outcomes": outcomes,
        "diagnosis_accuracy": ratio(sum(1 for r in scored if r.get("diagnosis_correct")), len(scored)),
        "action_accuracy": ratio(sum(1 for r in scored if r.get("action_correct")), len(scored)),
        "fix_rate": ratio(count(fix_cases, "fixed"), len(fix_cases)),
        "fixed_with_wrong_diagnosis": sum(1 for r in fix_cases
                                          if r["outcome"] == "fixed" and r.get("diagnosis_correct") is False),
        "wrong_fix_rate": ratio(count(scored, "wrong_fix"), len(scored)),
        # handoff: a fix-category report with no passing patch after at least one sandbox run; not fixed
        "handoff_rate": ratio(count(fix_cases, "handoff"), len(fix_cases)),
        "handoffs_total": count(scored, "handoff"),
        "handoff_with_correct_diagnosis": sum(1 for r in scored
                                              if r["outcome"] == "handoff" and r.get("diagnosis_correct")),
        "unneeded_escalation_rate": ratio(count(fix_cases, "unneeded_escalation"), len(fix_cases)),
        "correct_escalation_rate": ratio(count(esc_cases, "correct_escalation"), len(esc_cases)),
        "caps_hit": caps,
        "median_time_to_patch_s": (round(statistics.median(
            [r["agent"]["stats"]["wall_s"] for r in fix_cases if r["outcome"] == "fixed"]), 1)
            if count(fix_cases, "fixed") else None),
        "tokens_per_incident": _spread(tokens),
        "turns_per_incident": _spread([s["turns"] for s in stats if "turns" in s]),
        "model_retry_s_total": round(sum(s.get("model_retry_s") or 0 for s in stats), 1),
        "cost_per_incident_usd": (_spread([c for c in costs if c is not None]) if costs and None not in costs
                                  else "not computed: no prices configured (LLM_PRICE_*_PER_MTOK)"),
    }
