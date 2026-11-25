"""PROTECTED: the retrieval monitor, the incident signal for drops the visible checks miss.

The agent (through the MCP server, Day 5) may call score_run() and alert_for_run() and gets
aggregates only: hits, query count, MRR and the recorded baseline. It never sees the queries,
per-query ranks or URLs. The scorer's hidden set (eval/) is separate and never exposed.
This package is excluded from incident sandboxes, so pipeline code cannot read it either.

A monitor alert fires when a run loses more than one monitor query or more than 1/n of MRR
against the recorded baseline (fixture runs are deterministic).
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

from oncall.checks.health import load_golden, score_queries
from oncall.pipeline.embed import Embedder

PACKAGE_DIR = Path(__file__).resolve().parent
MARGIN_QUERIES = 1


def _queries() -> list[dict[str, str]]:
    raw = tomllib.loads((PACKAGE_DIR / "queries.toml").read_text(encoding="utf-8"))["queries"]
    return [q | {"source": q.get("source", "")} for q in raw]


def baseline() -> dict[str, Any]:
    return json.loads((PACKAGE_DIR / "baseline.json").read_text(encoding="utf-8"))


def _score(repo_root: Path, embedder: Embedder, data_dir: Path, run_id: str) -> dict[str, Any]:
    settings = load_golden(repo_root)["settings"]
    return score_queries(_queries(), embedder, data_dir, run_id, settings["k"], settings["depth"])


def score_run(repo_root: Path, embedder: Embedder, data_dir: Path, run_id: str) -> dict[str, Any]:
    """Aggregate only. Errors (no vector table, wrong vector width) come back as a zero score."""
    try:
        r = _score(repo_root, embedder, data_dir, run_id)
        return {"hits": r["hits"], "queries": r["queries"], "mrr": r["mrr"]}
    except Exception as exc:
        return {"hits": 0, "queries": len(_queries()), "mrr": 0.0, "error": type(exc).__name__}


def alert_for_run(repo_root: Path, embedder: Embedder, data_dir: Path, run_id: str) -> dict[str, Any]:
    b = baseline()
    s = score_run(repo_root, embedder, data_dir, run_id)
    hits_min, mrr_min = b["hits_min"], b["mrr_min"]
    firing = s["hits"] < hits_min or s["mrr"] < mrr_min
    return {"alert": "retrieval_monitor_drop" if firing else None, "score": s,
            "baseline": {"hits": b["hits"], "queries": b["queries"], "mrr": b["mrr"]},
            "floor": {"hits_min": hits_min, "mrr_min": mrr_min}}


def record_baseline(repo_root: Path, embedder: Embedder, data_dir: Path, run_id: str) -> dict[str, Any]:
    r = _score(repo_root, embedder, data_dir, run_id)
    n = r["queries"]
    doc = {"baseline_run_id": run_id, "model": embedder.name, "hits": r["hits"], "queries": n, "mrr": r["mrr"],
           "rule": f"alert when hits < baseline - {MARGIN_QUERIES} or MRR < baseline MRR - 1/{n}",
           "hits_min": r["hits"] - MARGIN_QUERIES, "mrr_min": round(r["mrr"] - 1 / n, 4)}
    (PACKAGE_DIR / "baseline.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8", newline="\n")
    return doc
