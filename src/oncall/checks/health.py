"""PROTECTED: health checks run as the last pipeline step.

measure() turns a finished run into numbers; evaluate() compares them with the thresholds
in thresholds.json, which baseline.py derives from a recorded baseline run. The checks
fail the run when extraction yield, chunk counts or sizes, or retrieval quality fall
outside those thresholds, even if every earlier step reported success.
"""

from __future__ import annotations

import json
import statistics
import tomllib
from pathlib import Path
from typing import Any

from oncall.config import Config
from oncall.pipeline import gold
from oncall.pipeline.embed import Embedder
from oncall.pipeline.runlog import RunContext, StepFailed
from oncall.pipeline.store import Store

CHECKS_DIR = Path("src") / "oncall" / "checks"


def golden_queries(root: Path) -> list[dict[str, str]]:
    return tomllib.loads((root / CHECKS_DIR / "golden_queries.toml").read_text(encoding="utf-8"))["queries"]


def thresholds_path(root: Path) -> Path:
    return root / CHECKS_DIR / "thresholds.json"


# ------------------------------------------------------------ measurement


def retrieval_scores(queries: list[dict[str, str]], embedder: Embedder, data_dir: Path, run_id: str,
                     k: int, depth: int = 10) -> dict[str, Any]:
    vectors = embedder.encode([q["query"] for q in queries])
    per_query = []
    for q, vec in zip(queries, vectors, strict=True):
        urls = [r["url"] for r in gold.search(data_dir, run_id, vec, depth)]
        rank = next((i + 1 for i, u in enumerate(urls) if u == q["expected_url"]), None)
        per_query.append({"id": q["id"], "source": q["source"], "rank": rank,
                          "hit": rank is not None and rank <= k, "top_url": urls[0] if urls else None})
    n = len(per_query)
    return {
        "k": k,
        "depth": depth,
        "queries": n,
        "hits": sum(p["hit"] for p in per_query),
        "hit_rate": round(sum(p["hit"] for p in per_query) / n, 4) if n else None,
        "mrr": round(sum(1 / p["rank"] for p in per_query if p["rank"]) / n, 4) if n else None,
        "per_query": per_query,
    }


def measure(ctx: RunContext, config: Config, store: Store, embedder: Embedder, data_dir: Path,
            root: Path) -> dict[str, Any]:
    run_id = ctx.run_id
    pages = store.query("SELECT source, count(*) AS requested, count(*) FILTER (WHERE ok) AS ok "
                        "FROM bronze_pages WHERE run_id = ? GROUP BY source", [run_id])
    docs = store.query("SELECT source, count(*) FILTER (WHERE chars >= ?) AS good, sum(chars) AS chars "
                       "FROM silver_docs WHERE run_id = ? GROUP BY source",
                       [config.extract.min_doc_chars, run_id])
    sizes = [r["chars"] for r in store.query(
        "SELECT chars FROM silver_chunks WHERE run_id = ?", [run_id])]
    good = {d["source"]: d["good"] for d in docs}
    per_source = {
        p["source"]: {
            "fetch_ratio": round(p["ok"] / p["requested"], 4) if p["requested"] else 0.0,
            # share of requested pages that produced a usable document
            "extraction_yield": round(good.get(p["source"], 0) / p["requested"], 4) if p["requested"] else 0.0,
        }
        for p in pages
    }
    return {
        "per_source": per_source,
        "chars_total": int(sum(d["chars"] or 0 for d in docs)),
        "chunks": len(sizes),
        "chunk_chars_min": min(sizes) if sizes else 0,
        "chunk_chars_median": statistics.median(sizes) if sizes else 0,
        "chunk_chars_max": max(sizes) if sizes else 0,
        "retrieval": retrieval_scores(golden_queries(root), embedder, data_dir, run_id, config.retrieval.top_k),
    }


# ------------------------------------------------------------ evaluation


def _check(name: str, value: float, op: str, threshold: float, scope: str = "all") -> dict[str, Any]:
    passed = value >= threshold if op == ">=" else value <= threshold
    return {"check": name, "scope": scope, "value": value, "op": op, "threshold": threshold, "passed": passed}


def evaluate(m: dict[str, Any], t: dict[str, Any]) -> list[dict[str, Any]]:
    th = t["thresholds"]
    results = []
    # Sources in the baseline but missing from the run score 0 and fail; sources in the run
    # but not in the baseline fail too (floor 1.01 is unreachable) until a re-baseline.
    sources = sorted(set(th["fetch_ratio_min"]) | set(m["per_source"]))
    for metric, key in (("fetch_ratio", "fetch_ratio_min"), ("extraction_yield", "extraction_yield_min")):
        for source in sources:
            value = m["per_source"].get(source, {}).get(metric, 0.0)
            results.append(_check(metric, value, ">=", th[key].get(source, 1.01), source))
    results += [
        _check("chars_total", m["chars_total"], ">=", th["chars_total"]["min"]),
        _check("chars_total", m["chars_total"], "<=", th["chars_total"]["max"]),
        _check("chunks", m["chunks"], ">=", th["chunks"]["min"]),
        _check("chunks", m["chunks"], "<=", th["chunks"]["max"]),
        _check("chunk_chars_min", m["chunk_chars_min"], ">=", th["chunk_chars_min"]),
        _check("chunk_chars_median", m["chunk_chars_median"], ">=", th["chunk_chars_median"]["min"]),
        _check("chunk_chars_median", m["chunk_chars_median"], "<=", th["chunk_chars_median"]["max"]),
        _check("chunk_chars_max", m["chunk_chars_max"], "<=", th["chunk_chars_max"]),
        _check("retrieval_hit_rate", m["retrieval"]["hit_rate"] or 0.0, ">=", th["retrieval_hit_rate_min"]),
        _check("retrieval_mrr", m["retrieval"]["mrr"] or 0.0, ">=", th["retrieval_mrr_min"]),
    ]
    return results


def run(ctx: RunContext, config: Config, store: Store, embedder: Embedder, data_dir: Path,
        root: Path) -> dict[str, Any]:
    measurements = measure(ctx, config, store, embedder, data_dir, root)
    metrics: dict[str, Any] = {"measurements": measurements}
    path = thresholds_path(root)
    if not path.exists():
        raise StepFailed(f"no thresholds file at {path}; record a baseline first", code="no_baseline",
                         metrics=metrics)
    thresholds = json.loads(path.read_text(encoding="utf-8"))
    results = evaluate(measurements, thresholds)
    failed = [r for r in results if not r["passed"]]
    metrics.update({"baseline_run_id": thresholds["baseline_run_id"], "results": results,
                    "passed": len(results) - len(failed), "failed": len(failed)})
    store.insert("check_results", [{"run_id": ctx.run_id, **r} for r in results])
    for r in failed:
        ctx.warning("check_failed", **r)
    if failed:
        names = sorted({f"{r['check']}[{r['scope']}]" for r in failed})
        raise StepFailed(f"{len(failed)} health check(s) failed: {', '.join(names)}",
                         code="health_check_failed", metrics=metrics)
    return metrics
