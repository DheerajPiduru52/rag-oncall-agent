"""PROTECTED: health checks run as the last pipeline step.

measure() turns a finished run into numbers; evaluate() compares them with the thresholds
in thresholds.json, which baseline.py derives from a recorded baseline run. The checks
fail the run when extraction yield, chunk counts or sizes, or retrieval quality fall
outside those thresholds, even if every earlier step reported success.

Retrieval thresholds depend on the run mode: fixture runs are deterministic, so they allow
a drop of one query per set; live runs allow the wider margin recorded in thresholds.json.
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
QUERY_SETS = ("standard", "hard")


def load_golden(root: Path) -> dict[str, Any]:
    return tomllib.loads((root / CHECKS_DIR / "golden_queries.toml").read_text(encoding="utf-8"))


def golden_queries(root: Path) -> list[dict[str, str]]:
    return [q | {"set": q.get("set", "standard")} for q in load_golden(root)["queries"]]


def thresholds_path(root: Path) -> Path:
    return root / CHECKS_DIR / "thresholds.json"


# ------------------------------------------------------------ measurement


def score_queries(queries: list[dict[str, str]], embedder: Embedder, data_dir: Path, run_id: str,
                  k: int, depth: int) -> dict[str, Any]:
    """Hit@k and MRR@depth for one query set against a run's LanceDB table."""
    vectors = embedder.encode([q["query"] for q in queries]) if queries else []
    per_query = []
    for q, vec in zip(queries, vectors, strict=True):
        urls = [r["url"] for r in gold.search(data_dir, run_id, vec, depth)]
        rank = next((i + 1 for i, u in enumerate(urls) if u == q["expected_url"]), None)
        per_query.append({"id": q["id"], "source": q["source"], "rank": rank,
                          "hit": rank is not None and rank <= k, "top_url": urls[0] if urls else None})
    n = len(per_query)
    hits = sum(p["hit"] for p in per_query)
    return {
        "k": k, "depth": depth, "queries": n, "hits": hits,
        "hit_rate": round(hits / n, 4) if n else None,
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
    sizes = [r["chars"] for r in store.query("SELECT chars FROM silver_chunks WHERE run_id = ?", [run_id])]
    good = {d["source"]: d["good"] for d in docs}
    per_source = {
        p["source"]: {
            "fetch_ratio": round(p["ok"] / p["requested"], 4) if p["requested"] else 0.0,
            # share of requested pages that produced a usable document
            "extraction_yield": round(good.get(p["source"], 0) / p["requested"], 4) if p["requested"] else 0.0,
        }
        for p in pages
    }
    per_page = {r["url"]: {"source": r["source"], "chars": r["chars"]} for r in store.query(
        "SELECT url, source, chars FROM silver_docs WHERE run_id = ? ORDER BY url", [run_id])}
    golden = load_golden(root)
    settings = golden["settings"]
    queries = golden_queries(root)
    return {
        "per_source": per_source,
        "per_page": per_page,
        "chars_total": int(sum(d["chars"] or 0 for d in docs)),
        "chunks": len(sizes),
        "chunk_chars_min": min(sizes) if sizes else 0,
        "chunk_chars_median": statistics.median(sizes) if sizes else 0,
        "chunk_chars_max": max(sizes) if sizes else 0,
        "retrieval": {
            name: score_queries([q for q in queries if q["set"] == name], embedder, data_dir, run_id,
                                settings["k"], settings["depth"])
            for name in QUERY_SETS
        },
    }


# ------------------------------------------------------------ evaluation


def _check(name: str, value: float, op: str, threshold: float, scope: str = "all") -> dict[str, Any]:
    passed = value >= threshold if op == ">=" else value <= threshold
    return {"check": name, "scope": scope, "value": value, "op": op, "threshold": threshold, "passed": passed}


def evaluate(m: dict[str, Any], t: dict[str, Any], mode: str = "fixture") -> list[dict[str, Any]]:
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
    ]
    retrieval_mode = "fixture" if mode != "live" else "live"
    # Per page: is each page's extracted length near its baseline length? A page that falls
    # back to navigation text passes extraction_yield but fails here.
    pl = th["page_length"][retrieval_mode]
    lo, hi = pl["band"]
    base_pages = t["baseline"]["per_page"]
    run_pages = m.get("per_page", {})
    for source in sorted(set(pl["ok_share_min"]) | {p["source"] for p in run_pages.values()}):
        urls = [u for u, p in base_pages.items() if p["source"] == source]
        ok = sum(1 for u in urls if u in run_pages
                 and lo * base_pages[u]["chars"] <= run_pages[u]["chars"] <= hi * base_pages[u]["chars"])
        share = round(ok / len(urls), 4) if urls else 0.0
        results.append(_check("page_length_ok", share, ">=", pl["ok_share_min"].get(source, 1.01), source))
    for name in QUERY_SETS:
        floors = th["retrieval"][name][retrieval_mode]
        r = m["retrieval"][name]
        results.append(_check("retrieval_hits", r["hits"], ">=", floors["hits_min"], name))
        results.append(_check("retrieval_mrr", r["mrr"] or 0.0, ">=", floors["mrr_min"], name))
    return results


def run(ctx: RunContext, config: Config, store: Store, embedder: Embedder, data_dir: Path,
        root: Path) -> dict[str, Any]:
    measurements = measure(ctx, config, store, embedder, data_dir, root)
    metrics: dict[str, Any] = {"measurements": measurements}
    path = thresholds_path(root)
    if not path.exists():
        raise StepFailed(f"no thresholds file at {path}; record a baseline first", code="no_baseline",
                         metrics=metrics)
    try:
        thresholds = json.loads(path.read_text(encoding="utf-8"))
        results = evaluate(measurements, thresholds, ctx.meta["mode"])
    except (KeyError, TypeError, ValueError) as exc:
        raise StepFailed(f"thresholds file {path} is unreadable or out of date: {type(exc).__name__}: {exc}",
                         code="thresholds_invalid", metrics=metrics) from exc
    failed = [r for r in results if not r["passed"]]
    metrics.update({"baseline_run_id": thresholds["baseline_run_id"], "threshold_mode": ctx.meta["mode"],
                    "results": results, "passed": len(results) - len(failed), "failed": len(failed)})
    store.insert("check_results", [{"run_id": ctx.run_id, **r} for r in results])
    for r in failed:
        ctx.warning("check_failed", **r)
    if failed:
        names = sorted({f"{r['check']}[{r['scope']}]" for r in failed})
        raise StepFailed(f"{len(failed)} health check(s) failed: {', '.join(names)}",
                         code="health_check_failed", metrics=metrics)
    return metrics
