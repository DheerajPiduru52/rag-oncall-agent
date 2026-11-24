"""Run pipeline steps in order and record everything.

    uv run python -m oncall.pipeline.runner --mode live
    uv run python -m oncall.pipeline.runner --mode fixture        # committed snapshot, no network

Outputs under --data-dir (default ./data):
    runs/<run_id>/run.json, runs/<run_id>/logs.jsonl, bronze/<run_id>/<source>/*.html
    pipeline.duckdb  (tables: runs, bronze_pages, silver_docs, silver_chunks)

The first recorded step is "setup" (load config, open the fixture corpus), so a broken
config file or a missing manifest also leaves a failed run.json instead of a bare traceback.
Exit code 0 when every step succeeds, 1 when a step fails.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from oncall.config import Config, load_config
from oncall.checks import health
from oncall.pipeline import bronze, gold, silver
from oncall.pipeline.embed import Embedder, SentenceTransformerEmbedder
from oncall.pipeline.fetch import Fetcher, FixtureFetcher, HttpFetcher
from oncall.pipeline.runlog import RunContext, StepFailed, git_commit, new_run_id
from oncall.pipeline.store import Store

STEPS = ("bronze", "silver", "gold", "checks")
DEFAULT_CORPUS = Path("harness") / "fixtures" / "corpus"


def _setup(root: Path, mode: str, fetcher: Fetcher | None, corpus_dir: Path | None) -> tuple[Config, Fetcher]:
    try:
        config = load_config(root)
    except Exception as exc:
        raise StepFailed(f"cannot load config: {type(exc).__name__}: {exc}", code="config_invalid") from exc
    if fetcher is None:
        if mode == "live":
            fetcher = HttpFetcher(config.crawl)
        else:
            corpus = corpus_dir or root / DEFAULT_CORPUS
            try:
                fetcher = FixtureFetcher(corpus)
            except Exception as exc:
                raise StepFailed(f"cannot open fixture corpus {corpus}: {type(exc).__name__}: {exc}",
                                 code="fixture_corpus_unavailable") from exc
    return config, fetcher


def run_pipeline(*, root: Path, data_dir: Path, mode: str, run_id: str | None = None,
                 fetcher: Fetcher | None = None, corpus_dir: Path | None = None,
                 embedder: Embedder | None = None,
                 steps: tuple[str, ...] = STEPS, console: Any = sys.stderr) -> dict[str, Any]:
    run_id = run_id or new_run_id()
    ctx = RunContext(run_id, data_dir / "runs" / run_id, mode=mode, config_sha256=None,
                     commit=git_commit(root), console=console)
    with Store(data_dir / "pipeline.duckdb") as store:
        store.clear_run(run_id)
        try:
            with ctx.step("setup") as record:
                config, fetcher = _setup(root, mode, fetcher, corpus_dir)
                ctx.meta["config_sha256"] = config.sha256
                embedder = embedder or SentenceTransformerEmbedder(  # loads the model lazily
                    config.embedding.model, batch_size=config.embedding.batch_size,
                    normalize=config.embedding.normalize)
                record.metrics = {"sources": [s.name for s in config.sources],
                                  "fetcher": type(fetcher).__name__}
            for name in STEPS:
                if name not in steps:
                    ctx.skip(name, "not requested")
                    continue
                with ctx.step(name) as record:
                    if name == "bronze":
                        record.metrics = bronze.run(ctx, config, fetcher, store,
                                                    data_dir / "bronze" / run_id)
                    elif name == "silver":
                        record.metrics = silver.run(ctx, config, store)
                    elif name == "gold":
                        record.metrics = gold.run(ctx, config, store, embedder, data_dir)
                    elif name == "checks":
                        record.metrics = health.run(ctx, config, store, embedder, data_dir, root)
        except Exception:
            pass  # already recorded in run.json and logs.jsonl by ctx.step
        finally:
            done = {r.name for r in ctx.meta["steps"]}
            for name in STEPS:
                if name not in done:
                    ctx.skip(name, "an earlier step failed")
            meta = ctx.finish()
            store.record_run(meta, ctx.run_dir)
    return meta


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", choices=["live", "fixture"], default="fixture")
    parser.add_argument("--run-id")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="repo root holding config/")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--corpus-dir", type=Path, help="fixture corpus (default harness/fixtures/corpus)")
    parser.add_argument("--steps", default=",".join(STEPS))
    args = parser.parse_args(argv)
    steps = tuple(s.strip() for s in args.steps.split(",") if s.strip())
    unknown = set(steps) - set(STEPS)
    if unknown:
        parser.error(f"unknown steps: {sorted(unknown)}")
    try:
        meta = run_pipeline(root=args.root, data_dir=args.data_dir, mode=args.mode, run_id=args.run_id,
                            corpus_dir=args.corpus_dir, steps=steps)
    except ValueError as exc:  # invalid --run-id
        parser.error(str(exc))
    print(f"run {meta['run_id']}: {meta['status']}  ({args.data_dir / 'runs' / meta['run_id'] / 'run.json'})")
    return 0 if meta["status"] == "success" else 1


if __name__ == "__main__":
    sys.exit(main())
