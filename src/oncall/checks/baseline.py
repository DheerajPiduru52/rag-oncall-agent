"""PROTECTED: derive thresholds.json from the measurements of a recorded baseline run.

    uv run python -m oncall.checks.baseline --run-id <run id>

The run's checks step must have measured everything (it fails with no_baseline on the very
first run, but its measurements are still in run.json). Every threshold is the baseline
value with a fixed, documented margin; RULES below is written into the file next to them.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

from oncall.checks.health import thresholds_path
from oncall.pipeline.runlog import utc_now

RULES = {
    "fetch_ratio_min": "per source: baseline - 0.10",
    "extraction_yield_min": "per source: baseline - 0.10",
    "chars_total": "baseline x [0.75, 1.25]",
    "chunks": "baseline x [0.75, 1.25], rounded outward",
    "chunk_chars_min": "1 (no empty chunks)",
    "chunk_chars_median": "baseline x [0.5, 1.5]",
    "chunk_chars_max": "baseline x 1.25, rounded up",
    "retrieval_hit_rate_min": "baseline - 0.15 (3 of 20 queries)",
    "retrieval_mrr_min": "baseline - 0.15",
}


def derive(m: dict[str, Any]) -> dict[str, Any]:
    r = m["retrieval"]
    return {
        "fetch_ratio_min": {s: round(v["fetch_ratio"] - 0.10, 4) for s, v in m["per_source"].items()},
        "extraction_yield_min": {s: round(v["extraction_yield"] - 0.10, 4) for s, v in m["per_source"].items()},
        "chars_total": {"min": math.floor(m["chars_total"] * 0.75), "max": math.ceil(m["chars_total"] * 1.25)},
        "chunks": {"min": math.floor(m["chunks"] * 0.75), "max": math.ceil(m["chunks"] * 1.25)},
        "chunk_chars_min": 1,
        "chunk_chars_median": {"min": round(m["chunk_chars_median"] * 0.5, 1),
                               "max": round(m["chunk_chars_median"] * 1.5, 1)},
        "chunk_chars_max": math.ceil(m["chunk_chars_max"] * 1.25),
        "retrieval_hit_rate_min": round(r["hit_rate"] - 0.15, 4),
        "retrieval_mrr_min": round(r["mrr"] - 0.15, 4),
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
        "baseline": {k: v for k, v in measurements.items() if k != "retrieval"}
        | {"retrieval": {k: v for k, v in measurements["retrieval"].items()}},
        "thresholds": derive(measurements),
    }
    out.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8", newline="\n")
    return doc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    doc = record(args.data_dir / "runs" / args.run_id / "run.json", thresholds_path(args.root))
    r = doc["baseline"]["retrieval"]
    print(f"baseline {doc['baseline_run_id']}: hit@{r['k']} {r['hits']}/{r['queries']}, mrr {r['mrr']}")
    print(json.dumps(doc["thresholds"], indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
