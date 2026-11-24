"""Bronze: fetch each configured page and store the raw HTML plus one row per page."""

from __future__ import annotations

import hashlib
import re
from itertools import zip_longest
from pathlib import Path
from typing import Any

from oncall.config import Config
from oncall.pipeline.fetch import Fetcher, FetchResult
from oncall.pipeline.runlog import RunContext, StepFailed, utc_now
from oncall.pipeline.store import Store


def slug(url: str) -> str:
    """Stable, filesystem-safe file name for a URL."""
    tail = re.sub(r"^https?://[^/]+/", "", url).strip("/") or "index"
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", tail)[:80]
    return f"{safe}-{hashlib.sha256(url.encode()).hexdigest()[:8]}.html"


def interleaved(config: Config) -> list[tuple[str, str]]:
    """(source, url) pairs, round-robin across sources so per-host delays overlap."""
    lists = [[(s.name, u) for u in s.urls()] for s in config.sources]
    return [pair for group in zip_longest(*lists) for pair in group if pair]


def run(ctx: RunContext, config: Config, fetcher: Fetcher, store: Store, raw_dir: Path) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    per_source: dict[str, dict[str, int]] = {s.name: {"ok": 0, "failed": 0} for s in config.sources}
    for source, url in interleaved(config):
        try:
            result = fetcher.fetch(url)
        except Exception as exc:  # a fetcher bug or odd protocol error fails one page, not the step
            result = FetchResult(url, None, None, b"", 1, error=f"{type(exc).__name__}: {exc}"[:300])
        path = None
        digest = None
        if result.ok:
            if not result.body.strip():
                ctx.warning("empty_body", source=source, url=url)
            target = raw_dir / source / slug(url)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(result.body)
            path = str(target)
            digest = hashlib.sha256(result.body).hexdigest()
            per_source[source]["ok"] += 1
            ctx.info("page_fetched", source=source, url=url, status=result.status,
                     bytes=len(result.body), attempts=result.attempts)
        else:
            per_source[source]["failed"] += 1
            ctx.warning("page_fetch_failed", source=source, url=url, status=result.status,
                        attempts=result.attempts, error=result.error)
        rows.append({
            "run_id": ctx.run_id, "source": source, "url": url, "final_url": result.final_url,
            "http_status": result.status, "ok": result.ok, "bytes": len(result.body),
            "sha256": digest, "raw_path": path, "fetched_utc": utc_now(),
            "attempts": result.attempts, "error": result.error,
        })
    store.insert("bronze_pages", rows)

    metrics = {
        "pages_requested": len(rows),
        "pages_ok": sum(r["ok"] for r in rows),
        "pages_failed": sum(not r["ok"] for r in rows),
        "bytes_total": sum(r["bytes"] for r in rows),
        "per_source": per_source,
    }
    dead = [name for name, c in per_source.items() if c["ok"] == 0]
    if dead:
        raise StepFailed(f"no pages fetched for source(s): {', '.join(dead)}", code="source_unavailable",
                         metrics=metrics)
    return metrics
