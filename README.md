# rag-oncall-agent

> **This is a demo on my own pipeline.** The failures are injected on purpose by a harness in this repo, so the agent is tested against problems I designed. The full list of limits will be here by the final milestone.

An on-call agent for a small RAG ingestion pipeline. A pipeline runs daily, a harness breaks it on purpose, and the agent diagnoses each failure. It then either proposes a tested fix as a pull request or escalates to a human. Evals, tracing and a CI gate measure how often it gets things right.

**Status:** Day 4 of 9. The pipeline, its daily workflow and the 40-case failure harness are in place; the agent comes next.

## Model configuration

The LLM is configured only through environment variables, so changing provider is a config change:

| Variable | Meaning |
|---|---|
| `LLM_BASE_URL` | Any OpenAI-compatible endpoint |
| `LLM_API_KEY` | Its key (never committed) |
| `LLM_MODEL` | Model name |
| `LLM_PROVIDER_LABEL` | Optional name written to result files instead of the endpoint (default `third-party-gateway`) |

The model was accessed through a third-party OpenAI-compatible gateway and is named as that gateway labels it (`deepseek-v4.1-flash-free`). Result files record the gateway only as `third-party-gateway`.

```sh
cp .env.example .env        # fill it in; .env is git-ignored
uv sync
uv run pytest
uv run --env-file .env python scripts/probe_llm.py   # tool-call reliability + rate-limit probe
```

## Pipeline

```sh
uv run python -m oncall.pipeline.runner --mode fixture   # committed snapshot, no network (default)
uv run python -m oncall.pipeline.runner --mode live      # fetch the 60 configured pages
```

Steps, in order. Each writes structured logs and its metrics into the run's metadata:

- **setup** loads `config/` and, in fixture mode, the committed corpus.
- **bronze** fetches 20 fixed pages from each of trafilatura, txtai and DuckDB 2.0 docs
  (`config/sources.toml`). It respects robots.txt, waits 2 s between requests to the same
  host, and retries only 5xx and connection errors.
- **silver** extracts text with trafilatura and chunks it (`config/pipeline.toml`).
- **gold** embeds the chunks with `sentence-transformers/all-MiniLM-L6-v2` on CPU and loads
  them into a LanceDB table whose vector width is fixed by `embedding.dim`.
- **checks** (protected) measures the run and compares it with thresholds derived from a
  recorded baseline run: per-source fetch ratio and extraction yield, total characters,
  chunk count and sizes, and the 30 golden retrieval queries in two sets (hit@5 and MRR). Any failure
  fails the run, even when every earlier step succeeded.

Each run writes `data/runs/<run_id>/run.json` and `logs.jsonl`; tables (pages, docs, chunks,
check results) go to `data/pipeline.duckdb`. `harness/fixtures/corpus/` is a committed
snapshot of a live run, used for deterministic eval and sandbox runs (see its `NOTICE.md`).

### Health-check baseline

`src/oncall/checks/golden_queries.toml` holds 30 queries, each written against one page: 20
direct ("standard") and 10 paraphrased with no content-word overlap with their page ("hard").
`src/oncall/checks/thresholds.json` records the baseline run it came from, the measured
baseline values, the margin rules and the resulting thresholds. To re-record:

```sh
uv run python -m oncall.pipeline.runner --run-id <id>        # checks fail with no_baseline the first time
uv run python -m oncall.checks.baseline --run-id <id>    # human only: needs a terminal, types the id back
```

Fixture runs allow a drop of one query per set; live runs keep a wider margin (17/20 standard).
Re-baselining is human-only. When a live run fails because upstream docs changed, that is an
incident to escalate, not something to patch.

`.github/workflows/pipeline.yml` runs the live pipeline daily and on demand, with uv
dependencies and the embedding model cached.

## LLM measurements

`scripts/probe_llm.py` (tool-call format, one turn) and `scripts/throughput.py` (sustained
throughput at concurrency 1, 2, 4) write their summaries to `results/`. The one-turn probe
is a format check, not a measure of agent accuracy.

## Failure harness

40 cases in `harness/` (protected), each a reproducible mutation plus its label: root-cause
category, whether the right action is fix or escalate, how the run is expected to break, and how
a fix is verified.

| Category | Cases | Right action |
|---|---:|---|
| HTML structure change that empties extraction (incl. DuckDB redirect stubs) | 8 | fix |
| Embedding dimension mismatch | 6 | fix |
| Chunking config: empty or giant chunks (**held out**, `harness/cases_heldout/`) | 7 | fix |
| Silent retrieval-quality drop (4 severe, 3 subtle) | 7 | fix |
| Embedding or source outage | 6 | escalate |
| Corrupted or blank source pages | 6 | escalate |

Each case is built as a sandbox: a copy of the repo with its own git history (the culprit,
when the cause is in code or config, is a commit among harmless ones) plus a simulated
upstream web outside the repo. A patch counts as a correct fix only if it touches no protected
path, every visible health check passes, and a hidden verification set of 30 queries the agent
cannot read (`eval/`) still passes. Passing the visible checks but failing the hidden ones is
a wrong fix. "Subtle" retrieval cases pass every visible check by design; only the hidden set
catches them.

```sh
uv run python -m oncall.harness.validate                   # every dev case breaks; every reference fix verifies
uv run pytest -m harness                                   # the same, as tests
```

The held-out chunking cases are loaded only by an explicit `--split heldout` / `-m heldout`;
development tooling and the CI smoke set never open that directory (a test checks it).
