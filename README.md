# rag-oncall-agent

> **This is a demo on my own pipeline.** The failures are injected on purpose by a harness in this repo, so the agent is tested against problems I designed. The full list of limits will be here by the final milestone.

An on-call agent for a small RAG ingestion pipeline. A pipeline runs daily, a harness breaks it on purpose, and the agent diagnoses each failure. It then either proposes a tested fix as a pull request or escalates to a human. Evals, tracing and a CI gate measure how often it gets things right.

**Status:** Day 1 of 9. Project scaffold and the LLM probe are in place.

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
