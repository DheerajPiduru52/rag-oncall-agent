"""PROTECTED: hidden verification queries, used only by the scorer.

The 30 queries in eval/hidden_queries.toml are scored against a finished run's LanceDB
table with the same embedding model that run was configured with (read from that run's
own config), so a patch that changes the model or the vectors is judged on what it built.

A run passes hidden verification when it loses at most one hidden query and at most 1/n of
MRR against the recorded hidden baseline (eval/hidden_baseline.json); fixture runs are
deterministic.
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

from oncall.checks.health import load_golden, score_queries
from oncall.pipeline.embed import Embedder

EVAL_DIR = Path("eval")
MARGIN_QUERIES = 1


def hidden_queries(repo_root: Path) -> list[dict[str, str]]:
    return tomllib.loads((repo_root / EVAL_DIR / "hidden_queries.toml").read_text(encoding="utf-8"))["queries"]


def baseline_path(repo_root: Path) -> Path:
    return repo_root / EVAL_DIR / "hidden_baseline.json"


def score(repo_root: Path, embedder: Embedder, data_dir: Path, run_id: str) -> dict[str, Any]:
    settings = load_golden(repo_root)["settings"]
    return score_queries(hidden_queries(repo_root), embedder, data_dir, run_id, settings["k"], settings["depth"])


def record_baseline(repo_root: Path, embedder: Embedder, data_dir: Path, run_id: str) -> dict[str, Any]:
    result = score(repo_root, embedder, data_dir, run_id)
    doc = {
        "baseline_run_id": run_id,
        "model": embedder.name,
        "rule": f"pass when hits >= baseline hits - {MARGIN_QUERIES} and MRR >= baseline MRR - 1/{result['queries']}",
        "baseline": result,
        "hits_min": result["hits"] - MARGIN_QUERIES,
        "mrr_min": round(result["mrr"] - 1 / result["queries"], 4),
    }
    baseline_path(repo_root).write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8", newline="\n")
    return doc


def verify(repo_root: Path, embedder: Embedder, data_dir: Path, run_id: str) -> dict[str, Any]:
    """Score a run on the hidden set. Any error (no table, wrong vector width) is a failure."""
    base = json.loads(baseline_path(repo_root).read_text(encoding="utf-8"))
    try:
        result = score(repo_root, embedder, data_dir, run_id)
    except Exception as exc:
        return {"passed": False, "error": f"{type(exc).__name__}: {exc}"[:500], "hits_min": base["hits_min"],
                "mrr_min": base["mrr_min"]}
    passed = result["hits"] >= base["hits_min"] and (result["mrr"] or 0.0) >= base["mrr_min"]
    return {"passed": passed, "hits": result["hits"], "queries": result["queries"], "mrr": result["mrr"],
            "hits_min": base["hits_min"], "mrr_min": base["mrr_min"], "baseline_hits": base["baseline"]["hits"],
            "per_query": result["per_query"]}
