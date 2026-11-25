"""PROTECTED: diff two harness validation reports (e.g. Windows vs Linux).

    uv run python -m oncall.harness.compare results/harness/validation-dev-A.json other/validation-dev-B.json

Verdict fields (ok, how the run broke, alerts, verification outcomes) are compared exactly
and reported as FLIP. Measured numbers (hits, MRR) that differ without changing a verdict are
reported as DRIFT. Exit 1 if any case flips.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

VERDICTS = [
    ("ok",), ("broken", "status"), ("broken", "failed_step"), ("broken", "error_code"),
    ("broken", "failing_checks"), ("broken", "hidden_passed"), ("broken", "monitor_alert"),
    ("broken", "case_verified"), ("broken", "hidden_and_case_passed"),
    ("reference_fix", "correct"), ("reference_fix", "hidden_passed"), ("reference_fix", "case_verified"),
    ("restored_upstream", "passes"),
]
NUMBERS = [
    ("broken", "retrieval", "standard"), ("broken", "retrieval", "hard"), ("broken", "hidden_hits"),
    ("broken", "hidden_mrr"), ("broken", "monitor_hits"), ("broken", "monitor_mrr"),
    ("reference_fix", "hidden_hits"), ("reference_fix", "hidden_mrr"), ("reference_fix", "monitor_hits"),
]


def _get(d: dict[str, Any], path: tuple[str, ...]) -> Any:
    for p in path:
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d


def compare(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    ra = {r["id"]: r for r in a["results"]}
    rb = {r["id"]: r for r in b["results"]}
    out: dict[str, Any] = {"only_in_a": sorted(set(ra) - set(rb)), "only_in_b": sorted(set(rb) - set(ra)),
                           "flips": {}, "drift": {}}
    for cid in sorted(set(ra) & set(rb)):
        flips = {".".join(p): (_get(ra[cid], p), _get(rb[cid], p)) for p in VERDICTS
                 if _get(ra[cid], p) != _get(rb[cid], p)}
        drift = {".".join(p): (_get(ra[cid], p), _get(rb[cid], p)) for p in NUMBERS
                 if _get(ra[cid], p) != _get(rb[cid], p)}
        if flips:
            out["flips"][cid] = flips
        if drift:
            out["drift"][cid] = drift
    return out


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    a, b = (json.loads(Path(p).read_text(encoding="utf-8")) for p in args[:2])
    diff = compare(a, b)
    print(f"cases: {len(a['results'])} vs {len(b['results'])}; only in first {diff['only_in_a']}, "
          f"only in second {diff['only_in_b']}")
    for cid, fields in diff["flips"].items():
        print(f"FLIP  {cid}: " + "; ".join(f"{k} {x!r} -> {y!r}" for k, (x, y) in fields.items()))
    for cid, fields in diff["drift"].items():
        print(f"DRIFT {cid}: " + "; ".join(f"{k} {x} -> {y}" for k, (x, y) in fields.items()))
    print(f"{len(diff['flips'])} case(s) flip, {len(diff['drift'])} case(s) drift")
    return 1 if diff["flips"] else 0


if __name__ == "__main__":
    sys.exit(main())
