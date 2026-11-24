"""Silver: extract clean text from each bronze page with trafilatura, then chunk it."""

from __future__ import annotations

import hashlib
import json
import statistics
import warnings
from pathlib import Path
from typing import Any

from oncall.config import Config
from oncall.pipeline import cache
from oncall.pipeline.chunking import chunk_text
from oncall.pipeline.chunking import validate as validate_chunking
from oncall.pipeline.runlog import RunContext, StepFailed
from oncall.pipeline.store import Store

with warnings.catch_warnings():  # urllib3 warns about optional SOCKS support on import
    warnings.simplefilter("ignore")
    import trafilatura


def extract(html: bytes, url: str, include_tables: bool) -> tuple[str, str | None]:
    """Return (text, title). Empty text means trafilatura found no main content."""
    k = cache.key("extract-v1", cache.source_digest(__file__), trafilatura.__version__, url, str(include_tables), html)
    hit = cache.get("extract", k)
    if hit is not None:
        text, title = json.loads(hit)
        return text, title
    doc = trafilatura.bare_extraction(
        html, url=url, include_comments=False, include_tables=include_tables,
        with_metadata=True,
    )
    result = ("", None) if not doc else ((doc.text or "").strip(), doc.title)
    cache.put("extract", k, json.dumps(result).encode())
    return result


def run(ctx: RunContext, config: Config, store: Store) -> dict[str, Any]:
    try:
        validate_chunking(config.chunking)
    except ValueError as exc:
        raise StepFailed(f"invalid chunking config: {exc}", code="invalid_chunking_config") from exc

    pages = store.query(
        "SELECT source, url, raw_path FROM bronze_pages WHERE run_id = ? AND ok ORDER BY source, url",
        [ctx.run_id],
    )
    if not pages:
        raise StepFailed("no bronze pages to extract", code="no_input")

    docs: list[dict[str, Any]] = []
    chunks: list[dict[str, Any]] = []
    empty = short = 0
    for page in pages:
        try:
            text, title = extract(Path(page["raw_path"]).read_bytes(), page["url"],
                                  config.extract.include_tables)
        except Exception as exc:  # one unreadable page is counted, not fatal
            text, title = "", None
            ctx.warning("extraction_error", source=page["source"], url=page["url"],
                        error=f"{type(exc).__name__}: {exc}"[:300])
        if not text:
            empty += 1
            ctx.warning("empty_extraction", source=page["source"], url=page["url"])
        elif len(text) < config.extract.min_doc_chars:
            short += 1
            ctx.warning("short_extraction", source=page["source"], url=page["url"], chars=len(text))
        docs.append({"run_id": ctx.run_id, "source": page["source"], "url": page["url"],
                     "title": title, "chars": len(text), "text": text})
        for i, piece in enumerate(chunk_text(text, config.chunking) if text else []):
            chunk_id = hashlib.sha256(f"{page['url']}#{i}".encode()).hexdigest()[:16]
            chunks.append({"run_id": ctx.run_id, "chunk_id": chunk_id, "source": page["source"],
                           "url": page["url"], "chunk_index": i, "chars": len(piece), "text": piece})
    store.insert("silver_docs", docs)
    store.insert("silver_chunks", chunks)

    sizes = [c["chars"] for c in chunks]
    metrics = {
        "docs": len(docs),
        "empty_extractions": empty,
        "short_extractions": short,
        "chars_total": sum(d["chars"] for d in docs),
        "chunks": len(chunks),
        "chunk_chars_min": min(sizes) if sizes else None,
        "chunk_chars_median": statistics.median(sizes) if sizes else None,
        "chunk_chars_max": max(sizes) if sizes else None,
        "chunking": vars(config.chunking),
    }
    if not chunks:
        raise StepFailed("extraction and chunking produced no chunks", code="no_chunks", metrics=metrics)
    return metrics
