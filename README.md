# rag-oncall-agent

> **This is a demo on my own pipeline.** The failures are injected on purpose by a harness in this repo, so the agent is tested against problems I designed. The full list of limits will be here by the final milestone.

An on-call agent for a small RAG ingestion pipeline. A pipeline runs daily, a harness breaks it on purpose, and the agent diagnoses each failure. It then either proposes a tested fix as a pull request or escalates to a human. Evals, tracing and a CI gate measure how often it gets things right.

**Status:** Day 2 of 9. LLM probe, throughput measurement, and the bronze and silver pipeline steps are in place.

## Model configuration

The LLM is configured only through environment variables, so changing provider is a config change:

| Variable | Meaning |
|---|---|
| `LLM_BASE_URL` | Any OpenAI-compatible endpoint |
| `LLM_API_KEY` | Its key (never committed) |
| `LLM_MODEL` | Model name |

```sh
cp .env.example .env        # fill it in; .env is git-ignored
uv sync
uv run pytest
uv run --env-file .env python scripts/probe_llm.py   # tool-call reliability + rate-limit probe
```

The probe writes a summary to `results/probe/probe-<timestamp>.json`. Full replies go to `results/probe/raw/`, which is git-ignored.

## Pipeline (bronze and silver so far)

```sh
uv run python -m oncall.pipeline.runner --mode fixture   # committed snapshot, no network (default)
uv run python -m oncall.pipeline.runner --mode live      # fetch the 60 configured pages
```

- **Bronze** fetches 20 fixed pages from each of trafilatura, txtai and DuckDB 2.0 docs
  (`config/sources.toml`). It respects robots.txt, waits 2 s between requests to the same
  host, and retries only 5xx and connection errors.
- **Silver** extracts text with trafilatura and chunks it (`config/pipeline.toml`).
- Each run writes `data/runs/<run_id>/run.json` (metadata, per-step status, metrics and
  errors) and `logs.jsonl` (one JSON object per event). Tables go to `data/pipeline.duckdb`.
- `harness/fixtures/corpus/` is a committed snapshot of a live run, used for deterministic
  eval and sandbox runs. See its `NOTICE.md` for attribution and licences.

## LLM measurements

`scripts/probe_llm.py` (tool-call format, one turn) and `scripts/throughput.py` (sustained
throughput at concurrency 1, 2, 4) write their summaries to `results/`. The one-turn probe
is a format check, not a measure of agent accuracy.
