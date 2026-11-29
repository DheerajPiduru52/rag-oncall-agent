# rag-oncall-agent

An LLM on-call agent for a small RAG ingestion pipeline. Given a failed run, it works out why, then
either proposes a tested fix for a human to review or escalates. It is evaluated on 40 failures
injected into the pipeline. The pipeline itself runs daily, and a 30-day live trial runs from
30 November to 29 December 2026 with the agent connected to that run; counts are on the
[scoreboard](https://dheerajpiduru52.github.io/rag-oncall-agent/), and what is counted was fixed in advance in
[docs/LIVE_TRIAL.md](docs/LIVE_TRIAL.md).

By Dheeraj Piduru · [Portfolio](https://dheerajpiduru.online) ·
[LinkedIn](https://www.linkedin.com/in/dheerajrahulreddypiduru/) ·
[GitHub](https://github.com/DheerajPiduru52)

[![daily pipeline](https://github.com/DheerajPiduru52/rag-oncall-agent/actions/workflows/pipeline.yml/badge.svg)](https://github.com/DheerajPiduru52/rag-oncall-agent/actions/workflows/pipeline.yml)

**Scoreboard:** [dheerajpiduru52.github.io/rag-oncall-agent](https://dheerajpiduru52.github.io/rag-oncall-agent/) ·
**Demo pull request:** [#1](https://github.com/DheerajPiduru52/rag-oncall-agent/pull/1) ·
**Full report:** [docs/REPORT.md](docs/REPORT.md)

## How it fits together

**What is evaluated:** 40 injected failures, 3 trials each.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/evaluated-dark.svg">
  <img alt="What is evaluated: the harness injects a failure, which raises an alert; the agent investigates, commits a hypothesis, acts and reports, using MCP tools and a sandbox; the fix, escalation or handoff is scored, including hidden verification." src="docs/evaluated-light.svg">
</picture>

<details>
<summary>Diagram as text (Mermaid)</summary>

```mermaid
flowchart TB
  H["Harness injects<br/>a failure"] --> A["Alert"]
  A --> G["Agent<br/>investigate<br/>commit hypothesis<br/>act<br/>report"]
  T["MCP tools"] <--> G
  S["Sandbox"] <--> G
  G --> O["Fix, escalation<br/>or handoff"]
  O --> SC["Scored, incl.<br/>hidden verification"]
```

</details>

**What runs daily**, on GitHub Actions. A 30-day live trial runs from 30 November to 29 December
2026, with the agent connected to this run; counts are on the [scoreboard](https://dheerajpiduru52.github.io/rag-oncall-agent/).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/daily-dark.svg">
  <img alt="What runs daily: the pipeline run, its checks and the run history. During the 30-day live trial, 30 November to 29 December 2026, a run whose pipeline fails goes to the agent, which opens a pull request or an issue for human review." src="docs/daily-light.svg">
</picture>

<details>
<summary>Diagram as text (Mermaid)</summary>

```mermaid
flowchart TB
  P["Pipeline run"] --> C["Checks"] --> R["Run history"]
  C -- "if the pipeline fails<br/>(trial 30 Nov to 29 Dec 2026)" --> A["Agent"] --> O["Pull request or issue"] --> HR["Human review"]
```

</details>

## Results

Final evaluation: 3 trials of each of 40 failure cases. The prompt was tuned on 16 cases and never
on the 17 validation cases, so validation is the number to read. The 7 held-out cases are a failure
type it was never developed on.

<!-- generated:headline -->
| result (clean run, 3 trials) | value |
|---|---|
| Validation fix rate | 8.7 of 11 fix cases, mean of 3 trials (lowest 8, highest 10) |
| Validation diagnosis accuracy | 13.3 of 17 cases, mean of 3 trials (lowest 12, highest 15) |
| Wrong fixes, all sets | 1 in 120 runs, caught by hidden verification |
| Held-out cases fixed (never used in development) | 7 of 7, 7 of 7, 6 of 7 in trials 1, 2, 3 |
<!-- /generated:headline -->

Every number above is generated from the results files by `scripts/report_tables.py`. All sets,
both final runs and the development history are in [the full report](docs/REPORT.md).

## Limits

- **This is a demo on my own pipeline.** The failures are designed by me and injected on purpose,
  so the scores measure the agent on this harness, not on real incidents in general.
- **An evaluation leak was found and fixed.** In the first final run the agent could read the
  evaluation protocol from inside its sandbox. The same agent was re-run clean and both runs are
  published, but the agent was developed on runs with that leak.
  [Full account](PROTOCOL.md#contamination-and-the-clean-re-run-added-2026-11-28-before-any-clean-run).
- **One wrong fix in 120 runs.** The patch passed every check the agent could see and failed only
  the hidden checks. In live use there are no hidden checks, so every pull request needs human
  review. [Postmortem](docs/postmortem-html-04-wrong-fix.md).
- **Small sets.** 17 validation cases, run 3 times each; one case moves a rate by several points.
  The 7 held-out cases are one failure type that needed fewer turns than average, so they support
  no rate.
- **One model, through a third-party gateway** (`deepseek-v4.1-flash-free`). Other models were not
  measured. In trial 3, 213 attempts were discarded on provider 503s and re-run, so completed
  attempts may lean toward shorter runs.
- **The live trial is 30 days of one pipeline.** It runs from 30 November to 29 December 2026,
  with the agent connected to the daily run, and real failures may be rare: a month with none is a
  valid result. The retrieval monitor does not run daily, so a search-quality drop alone does not trigger
  the agent. Before the trial, live mode was demonstrated once on an injected failure, started by
  hand. Neither is part of the evaluation numbers, and the agent never merges anything.

The complete list is in [the full report](docs/REPORT.md#known-limits).

## How it works

- **Pipeline.** Each day, on GitHub Actions, it fetches 60 documentation pages from three projects (trafilatura, txtai
  and DuckDB), extracts and chunks the text, embeds it and loads a vector index. Health checks
  then measure the run, including 30 retrieval queries, and any failure fails the run.
- **Failure harness.** 40 reproducible failures, each a small change to the code, config or the
  source pages, labelled with the right category and action (fix or escalate). There are six
  failure types. One of them is held out from all development.
- **Agent.** A LangGraph loop over one model. It can only see an incident through an MCP server's
  tools: logs, checks, files, commits, an aggregate retrieval-monitor score, and a sandbox that
  re-runs the whole pipeline with a patch. It must commit to a diagnosis before acting, and it ends
  with a structured report: fix, escalate or hand off.
- **Scoring.** A fix counts only if the patch passes the visible checks, the case's own check, and
  a hidden set of 30 queries the agent never sees. The protocol, splits and caps were fixed in
  advance in [PROTOCOL.md](PROTOCOL.md).

## Run it yourself

```sh
uv sync && uv run pytest                                # tests, no network or model needed
uv run python -m oncall.pipeline.runner --mode fixture  # the pipeline on the committed snapshot
uv run python -m oncall.harness.validate                # every case breaks; every reference fix restores
cp .env.example .env                                    # add an OpenAI-compatible endpoint and key
uv run --env-file .env python -m oncall.evaluation.agent_eval --split tuning   # the agent on 16 cases
uv run python scripts/report_tables.py --write          # regenerate the results tables
```

## Freeze log, policy and prompts

PROTOCOL.md and the agent's code refer to "the README" for these. They now live in the full report:

- **Freeze log:** every dated change to a frozen file, and why:
  [docs/REPORT.md, "Freeze rule"](docs/REPORT.md#freeze-rule).
- **Operating policy:** which failure types are fixed and which are escalated, the three report
  actions, and the six category definitions:
  [docs/REPORT.md, "Agent (eval mode)"](docs/REPORT.md#agent-eval-mode).
- **Prompt summary:** what the prompts contain and how they changed from v1 to v6: the same
  section, under "What the prompts contain" and the tuning history.

## Further reading

- [Full report](docs/REPORT.md): every results table, the development history, the freeze log and
  the complete limits.
- [PROTOCOL.md](PROTOCOL.md): the pre-registered evaluation protocol and its contamination
  amendment.
- [Postmortem: html-04, the wrong fix](docs/postmortem-html-04-wrong-fix.md).
- [Postmortem: html-01, never fixed](docs/postmortem-html-01.md).

## License

MIT, see [LICENSE](LICENSE). The fixture corpus in `harness/fixtures/corpus/` is snapshots of
third-party documentation under its own licences; see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
