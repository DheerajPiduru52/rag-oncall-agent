"""PROTECTED, HUMAN ONLY: derive thresholds.json from a recorded baseline run.

    uv run python -m oncall.checks.baseline --run-id <run id>

Re-baselining changes what "healthy" means, so only a person may do it. The script refuses
to run without an interactive terminal, refuses when ONCALL_AGENT is set (the agent's
runtime sets it), and asks the operator to type the run id back. The on-call agent may
recommend a re-baseline in an escalation (for example when upstream docs changed and a
live run drifted) but can never run this script; such a drift is a real incident, not
something to patch.

The run's checks step must have measured everything (it fails with no_baseline on the very
first run, but its measurements are still in run.json). Every threshold is the baseline
value with a fixed, documented margin; RULES and the reasons are written next to them.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path
from typing import Any

from oncall.checks.health import QUERY_SETS, thresholds_path
from oncall.pipeline.runlog import utc_now

LIVE_RETRIEVAL_MARGIN = 0.15  # share of a query set that may be lost in live mode, rounded down

RULES = {
    "fetch_ratio_min": "per source: baseline - 0.10",
    "extraction_yield_min": "per source: baseline - 0.10",
    "chars_total": "baseline x [0.75, 1.25]",
    "chunks": "baseline x [0.75, 1.25], rounded outward",
    "chunk_chars_min": "1 (no empty chunks)",
    "chunk_chars_median": "baseline x [0.5, 1.5]",
    "chunk_chars_max": "baseline x 1.25, rounded up",
    "retrieval.fixture": "per set: hits >= baseline hits - 1; MRR >= baseline MRR - 1/queries",
    "retrieval.live": "per set: hits >= baseline hits - floor(0.15 x queries); MRR >= baseline MRR - 0.15",
    "page_length.fixture": "per source: share of pages whose chars are within [0.8, 1.25] x their baseline chars "
                           ">= 0.9",
    "page_length.live": "per source: share of pages whose chars are within [0.5, 2.0] x their baseline chars >= 0.9",
}
REASONS = {
    "retrieval.fixture": "Fixture runs (eval, sandbox) use the committed corpus and are deterministic, "
                         "so any loss beyond one query per set is a real regression.",
    "retrieval.live": "Live runs fetch current upstream docs, which change; a wider margin "
                      "(3 of 20 standard, 1 of 10 hard) avoids paging on small upstream edits. "
                      "A larger drift is a real incident to escalate, and may call for a human re-baseline.",
    "page_length": "extraction_yield only asks whether a page produced >= min_doc_chars; a page whose content "
                   "vanished can still yield a few hundred characters of navigation. Comparing each page with "
                   "its own baseline length catches that. Live docs are edited upstream, so the live band is wider.",
}


def derive(m: dict[str, Any]) -> dict[str, Any]:
    retrieval = {}
    for name in QUERY_SETS:
        r = m["retrieval"][name]
        n = r["queries"]
        retrieval[name] = {
            "fixture": {"hits_min": r["hits"] - 1, "mrr_min": round(r["mrr"] - 1 / n, 4)},
            "live": {"hits_min": r["hits"] - math.floor(LIVE_RETRIEVAL_MARGIN * n),
                     "mrr_min": round(r["mrr"] - LIVE_RETRIEVAL_MARGIN, 4)},
        }
    return {
        "fetch_ratio_min": {s: round(v["fetch_ratio"] - 0.10, 4) for s, v in m["per_source"].items()},
        "extraction_yield_min": {s: round(v["extraction_yield"] - 0.10, 4) for s, v in m["per_source"].items()},
        "chars_total": {"min": math.floor(m["chars_total"] * 0.75), "max": math.ceil(m["chars_total"] * 1.25)},
        "chunks": {"min": math.floor(m["chunks"] * 0.75), "max": math.ceil(m["chunks"] * 1.25)},
        "chunk_chars_min": 1,
        "chunk_chars_median": {"min": round(m["chunk_chars_median"] * 0.5, 1),
                               "max": round(m["chunk_chars_median"] * 1.5, 1)},
        "chunk_chars_max": math.ceil(m["chunk_chars_max"] * 1.25),
        "retrieval": retrieval,
        "page_length": {
            "fixture": {"band": [0.8, 1.25], "ok_share_min": {s: 0.9 for s in m["per_source"]}},
            "live": {"band": [0.5, 2.0], "ok_share_min": {s: 0.9 for s in m["per_source"]}},
        },
    }


def record(run_json: Path, out: Path) -> dict[str, Any]:
    meta = json.loads(run_json.read_text(encoding="utf-8"))
    checks = next((s for s in meta["steps"] if s["name"] == "checks"), None)
    if not checks or "measurements" not in checks.get("metrics", {}):
        raise SystemExit(f"{run_json} has no checks measurements")
    for name in ("bronze", "silver", "gold"):
        step = next(s for s in meta["steps"] if s["name"] == name)
        if step["status"] != "success":
            raise SystemExit(f"baseline run must have a successful {name} step, got {step['status']}")
    measurements = checks["metrics"]["measurements"]
    doc = {
        "baseline_run_id": meta["run_id"],
        "baseline_mode": meta["mode"],
        "baseline_git_commit": meta["git_commit"],
        "baseline_config_sha256": meta["config_sha256"],
        "recorded_utc": utc_now(),
        "rules": RULES,
        "reasons": REASONS,
        "baseline": measurements,
        "thresholds": derive(measurements),
    }
    out.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8", newline="\n")
    return doc


def require_human(run_id: str, *, env=os.environ, stdin=sys.stdin, ask=input) -> None:
    if env.get("ONCALL_AGENT"):
        raise SystemExit("refusing: re-baselining is human-only and ONCALL_AGENT is set")
    if not stdin.isatty():
        raise SystemExit("refusing: re-baselining is human-only and needs an interactive terminal")
    if ask(f"Type the run id ({run_id}) to record it as the new baseline: ").strip() != run_id:
        raise SystemExit("run id did not match; nothing written")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    require_human(args.run_id)
    doc = record(args.data_dir / "runs" / args.run_id / "run.json", thresholds_path(args.root))
    for name, r in doc["baseline"]["retrieval"].items():
        print(f"baseline {doc['baseline_run_id']} {name}: hit@{r['k']} {r['hits']}/{r['queries']}, mrr {r['mrr']}")
    print(json.dumps(doc["thresholds"], indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
