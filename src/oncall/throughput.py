"""Measure completed requests per minute at several concurrency levels.

Usage:
    uv run --env-file .env python scripts/throughput.py [--levels 1,2,4] [--requests 20]
        [--cooldown 10] [--max-tokens 200] [--out results/throughput]

Each level sends the same request (the probe's system prompt and its html_change scenario,
with the probe's tools) `--requests` times through at most `level` workers, using
llm.chat_completion so retries are recorded. Levels never exceed llm.MAX_CONCURRENCY.

Every number in the summary is counted from the recorded requests. Nothing is estimated.
"""

from __future__ import annotations

import argparse
import json
import statistics
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import openai

from urllib.parse import urlparse

from oncall import probe
from oncall.llm import MAX_CONCURRENCY, LLMConfig, provider_label, chat_completion, make_client

SCENARIO = next(s for s in probe.SCENARIOS if s.id == "html_change")


def parse_levels(text: str) -> list[int]:
    try:
        levels = [int(part) for part in text.split(",") if part.strip()]
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not a comma-separated list of integers: {text!r}") from exc
    if not levels:
        raise argparse.ArgumentTypeError("no levels given")
    bad = [n for n in levels if not 1 <= n <= MAX_CONCURRENCY]
    if bad:
        raise argparse.ArgumentTypeError(f"levels must be between 1 and {MAX_CONCURRENCY}, got {bad}")
    return levels


# ---------------------------------------------------------------- running a level


def run_level(
    client: openai.OpenAI,
    model: str,
    level: int,
    n_requests: int,
    *,
    max_tokens: int,
    secrets: tuple[str, ...] = (),
    sink: Callable[[dict[str, Any]], None] = lambda record: None,
    sleep: Callable[[float], None] = time.sleep,
) -> list[dict[str, Any]]:
    """Send n_requests through `level` workers. Returns one record per request."""
    if not 1 <= level <= MAX_CONCURRENCY:
        raise ValueError(f"level must be between 1 and {MAX_CONCURRENCY}, got {level}")
    level_start = time.perf_counter()

    def one(i: int) -> dict[str, Any]:
        start = time.perf_counter()
        record: dict[str, Any] = {"level": level, "index": i, "start_s": round(start - level_start, 3)}
        try:
            result = chat_completion(
                client,
                secrets=secrets,
                sleep=sleep,
                model=model,
                messages=[
                    {"role": "system", "content": probe.SYSTEM_PROMPT},
                    {"role": "user", "content": SCENARIO.user},
                ],
                tools=probe.TOOLS,
                tool_choice="auto",
                temperature=0,
                max_tokens=max_tokens,
            )
            usage = result.response.usage
            record.update(
                ok=True, http_status=result.status_code, error_type=None, error=None,
                attempts=result.attempts, retries=result.retries,
                latency_s=result.latency_s, total_s=result.total_s,
                prompt_tokens=usage.prompt_tokens if usage else None,
                completion_tokens=usage.completion_tokens if usage else None,
            )
        except Exception as exc:  # record every failure; never lose the run
            record.update(
                ok=False,
                http_status=getattr(exc, "status_code", None),
                error_type=type(exc).__name__,
                error=probe.scrub(str(exc)[:300], secrets),
                attempts=getattr(exc, "oncall_attempts", 1),
                retries=getattr(exc, "oncall_retries", []),
                latency_s=None, total_s=round(time.perf_counter() - start, 3),
                prompt_tokens=None, completion_tokens=None,
            )
        record["end_s"] = round(time.perf_counter() - level_start, 3)
        sink(record)
        return record

    with ThreadPoolExecutor(max_workers=level) as pool:
        return list(pool.map(one, range(n_requests)))


# ---------------------------------------------------------------- summary


def summarise_level(records: list[dict[str, Any]], max_tokens: int | None = None) -> dict[str, Any]:
    ok = [r for r in records if r["ok"]]
    latencies = [r["latency_s"] for r in ok if r["latency_s"] is not None]
    totals = [r["total_s"] for r in records if r.get("total_s") is not None]
    wall = (max(r["end_s"] for r in records) - min(r["start_s"] for r in records)) if records else 0.0
    retries_by_status: dict[str, int] = {}
    errors_by_type: dict[str, int] = {}
    for r in records:
        for retry in r["retries"]:
            key = str(retry["status"])
            retries_by_status[key] = retries_by_status.get(key, 0) + 1
        if not r["ok"]:
            errors_by_type[r["error_type"]] = errors_by_type.get(r["error_type"], 0) + 1
    return {
        "requests": len(records),
        "ok": len(ok),
        "wall_clock_s": round(wall, 3),
        "completed_per_minute": round(len(ok) / wall * 60, 2) if wall > 0 else None,
        "latency_s": {
            "n": len(latencies),
            "method": "nearest-rank; the successful attempt only, excluding earlier failed attempts and waits",
            "median": round(statistics.median(latencies), 3) if latencies else None,
            "p90": probe.nearest_rank(latencies, 90),
            "max": max(latencies) if latencies else None,
        },
        "total_s": {
            "n": len(totals),
            "method": "nearest-rank; whole request including retries and backoff waits",
            "median": round(statistics.median(totals), 3) if totals else None,
            "p90": probe.nearest_rank(totals, 90),
            "max": max(totals) if totals else None,
        },
        "retries_total": sum(len(r["retries"]) for r in records),
        "retries_by_status": retries_by_status,
        "errors_by_type": errors_by_type,
        "tokens": {
            "prompt_total": sum(r["prompt_tokens"] or 0 for r in ok),
            "completion_total": sum(r["completion_tokens"] or 0 for r in ok),
            "max_tokens": max_tokens,
            "replies_at_max_tokens": (sum(r["completion_tokens"] == max_tokens for r in ok)
                                      if max_tokens else None),
        },
    }


def summarise(per_level: dict[int, list[dict[str, Any]]], max_tokens: int | None = None) -> dict[str, Any]:
    levels = {str(level): summarise_level(records, max_tokens) for level, records in per_level.items()}
    base = levels.get("1", {}).get("completed_per_minute")
    speedup = {
        level: (round(s["completed_per_minute"] / base, 2) if base and s["completed_per_minute"] else None)
        for level, s in levels.items()
    }
    return {"levels": levels, "observed_speedup_vs_c1": speedup}


def print_table(summary: dict[str, Any]) -> None:
    def cell(value: Any) -> Any:
        return "n/a" if value is None else value

    print(f"\n{'conc':>4} {'reqs':>5} {'ok':>4} {'wall_s':>8} {'ok/min':>8} {'p50_s':>7} {'p90_s':>7} "
          f"{'max_s':>7} {'retries':>7} {'speedup':>8}")
    for level, s in summary["levels"].items():
        lat = s["latency_s"]
        print(f"{level:>4} {s['requests']:>5} {s['ok']:>4} {s['wall_clock_s']:>8} "
              f"{cell(s['completed_per_minute']):>8} {cell(lat['median']):>7} {cell(lat['p90']):>7} "
              f"{cell(lat['max']):>7} {s['retries_total']:>7} "
              f"{cell(summary['observed_speedup_vs_c1'][level]):>8}")
        if s["errors_by_type"]:
            print(f"       errors: {s['errors_by_type']}")


def resummarise(raw_path: Path, out_dir: Path) -> int:
    """Rebuild throughput-<stamp>.json from the raw records of the same run. Meta is kept."""
    stamp = raw_path.stem.removeprefix("throughput-")
    summary_path = out_dir / f"throughput-{stamp}.json"
    existing = json.loads(summary_path.read_text(encoding="utf-8"))
    per_level: dict[int, list[dict[str, Any]]] = {}
    for line in raw_path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        per_level.setdefault(record["level"], []).append(record)
    meta = existing["meta"]
    meta["settings"] = {k: (v.replace("\\", "/") if isinstance(v, str) else v)
                        for k, v in meta["settings"].items()}
    meta["summary_recomputed_from_raw_utc"] = datetime.now(UTC).isoformat(timespec="seconds")
    summary = summarise(per_level, meta["settings"].get("max_tokens"))
    summary_path.write_text(json.dumps({"meta": meta, "summary": summary}, indent=2), encoding="utf-8")
    print_table(summary)
    print(f"\nSummary rewritten: {summary_path}")
    return 0


# ---------------------------------------------------------------- entry point


def main(argv: list[str] | None = None, *, sleep: Callable[[float], None] = time.sleep) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--levels", type=parse_levels, default=[1, 2, 4],
                        help=f"comma-separated concurrency levels, each 1-{MAX_CONCURRENCY}")
    parser.add_argument("--requests", type=int, default=20, help="requests per level")
    parser.add_argument("--cooldown", type=float, default=10.0, help="seconds between levels")
    parser.add_argument("--max-tokens", type=int, default=200)
    parser.add_argument("--out", type=Path, default=Path("results/throughput"))
    parser.add_argument("--from-raw", type=Path,
                        help="recompute the summary of an earlier run from its raw JSONL (no requests sent)")
    args = parser.parse_args(argv)
    if args.from_raw:
        return resummarise(args.from_raw, args.out)
    if args.requests < 1:
        parser.error("--requests must be at least 1")

    config = LLMConfig.from_env()
    secrets = (config.api_key, urlparse(config.base_url).hostname or "")  # keep both out of raw files
    client = make_client(config, max_retries=0, timeout=120)
    host = provider_label()
    started = datetime.now(UTC)
    stamp = started.strftime("%Y%m%dT%H%M%SZ")
    raw_dir = args.out / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_path = raw_dir / f"throughput-{stamp}.jsonl"
    print(f"Throughput of {config.model} at {host}: levels {args.levels}, {args.requests} requests each")

    lock = threading.Lock()
    per_level: dict[int, list[dict[str, Any]]] = {}
    with raw_path.open("w", encoding="utf-8") as fh:
        def sink(record: dict[str, Any]) -> None:
            with lock:
                fh.write(json.dumps(record) + "\n")
                fh.flush()

        for n, level in enumerate(args.levels):
            if n:
                sleep(args.cooldown)
            print(f"  level {level} ...", flush=True)
            per_level[level] = run_level(client, config.model, level, args.requests,
                                         max_tokens=args.max_tokens, secrets=secrets, sink=sink)

    summary = summarise(per_level, args.max_tokens)
    finished = datetime.now(UTC)
    meta = {
        "model": config.model,
        "endpoint_label": host,
        "started_utc": started.isoformat(timespec="seconds"),
        "finished_utc": finished.isoformat(timespec="seconds"),
        "settings": {k: (v.as_posix() if isinstance(v, Path) else v) for k, v in vars(args).items()},
    }
    summary_path = args.out / f"throughput-{stamp}.json"
    summary_path.write_text(json.dumps({"meta": meta, "summary": summary}, indent=2), encoding="utf-8")
    print_table(summary)
    print(f"\nSummary: {summary_path}\nRaw records: {raw_path}  (git-ignored)")
    return 0
