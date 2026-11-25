# rag-oncall-agent

> **This is a demo on my own pipeline.** The failures are injected on purpose by a harness in this repo, so the agent is tested against problems I designed. The full list of limits will be here by the final milestone.

An on-call agent for a small RAG ingestion pipeline. A pipeline runs daily, a harness breaks it on purpose, and the agent diagnoses each failure. It then either proposes a tested fix as a pull request or escalates to a human. Evals, tracing and a CI gate measure how often it gets things right.

**Status:** Day 5 of 9. Pipeline, daily workflow, 40-case failure harness and the agent's MCP server are in place; the agent itself comes next.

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

## MCP server (the agent's only view of an incident)

`python -m oncall.mcp_server --incident <dir>` serves one prepared incident over stdio with the
official MCP Python SDK. Tools: `get_alert`, `get_run_metadata`, `read_logs`, `get_check_results`,
`recent_commits`, `list_files`, `read_file`, `get_monitor_score`, `run_pipeline_sandbox`.

- **Alert routing:** a failed step sends the run failure only; failed health checks send the failed
  checks; passing checks with the retrieval monitor below its floor send the monitor drop. The alert
  is built from what the run recorded and names no case, category or severity.
- **What is readable:** a virtual tree of `repo/` (the incident repo), `data/` (the incident run's
  outputs) and `sandbox/<run_id>/data/` (the agent's own sandbox runs). Harness, eval, monitor and
  freeze files, case labels, reference fixes, the simulated upstream, git internals and the tool-call
  log are refused for every path form tried (see `tests/test_mcp_server.py`). Local paths in outputs
  are replaced with `<local>`.
- **Monitor:** aggregate hits and MRR against the baseline, or `unavailable` when the run has no
  usable index. Scored uncached and offline.
- **Sandbox runs:** a patch (exact `{path, old, new}` edits) is applied to a copy of the repo and the
  whole pipeline runs on the incident's corpus; only `config/` and the six pipeline step modules may
  change; 5 runs per incident.
- **Cost control:** every reply is capped at 8000 characters; logs, files and diffs page with
  offsets and say what was cut. Every call is logged to `<incident>/tool_calls.jsonl` with its
  arguments, output size, error and duration.
- **Commits:** culprit commits have generic messages and every commit has the same time of day; the
  diff is the evidence.

## Agent (eval mode)

`python -m oncall.evaluation.agent_eval --split tuning|validation [--case ID]` prepares each
incident, runs the agent against it and scores the result locally. Eval mode never opens a pull
request (live mode comes later). The agent is a LangGraph loop (`src/oncall/agent/graph.py`): the
model asks for tool calls, the MCP server (stdio subprocess) answers them, and the loop ends when a
report is accepted or a cap is hit.

- **Tuning and validation split.** The 33 development cases are split 16 / 17 in
  `harness/splits/dev.toml`, stratified by failure type (and severity for retrieval drops) with a
  fixed seed. The split is frozen. Prompts are iterated on the tuning set only, and results are
  reported per set. Held-out cases cannot be selected by this tool.
- **What the prompts contain** (`src/oncall/agent/prompts.py`, `src/oncall/agent/report.py`): a
  short description of the pipeline and of the virtual paths; a general investigation method (read
  the alert, gather evidence from runs, logs, checks, the monitor, the code and recent commits,
  separate symptoms from causes, decide whether the cause is inside the repository or outside it,
  test a minimal patch in the sandbox and confirm checks and monitor, otherwise escalate); a
  one-sentence definition of each of the six categories; the decision rule that the first four are
  fixed and outage and corrupted-source incidents are escalated; the report format; and the budget.
  They contain no per-category fix recipes and nothing about any particular case
  (`tests/test_agent.py` checks that no case id appears in them).
- **Structured report.** The agent finishes with `submit_report`: category (fixed enum), action
  (fix or escalate), `patch_run_id` (the sandbox run whose patch is the fix; it must have
  succeeded, and the patch is taken from that run, not retyped), 1 to 8 evidence items (the
  `[ref tN]` label of an earlier tool result plus a 12 to 300 character quote that must appear in
  that result), and a summary. An invalid report gets one retry with the problems listed; a second
  invalid report ends the incident as `invalid_output`. If the invalid report came on the last
  allowed turn, there is no turn left for the retry and the outcome is `cap_reached` (turns).
- **Caps per incident:** 20 model turns, 3 sandbox runs, 15 minutes wall clock, 8 tool calls per
  turn. Hitting a cap ends the incident as `cap_reached` with the cap named; it is never counted as
  an escalation. A fourth sandbox request ends the incident at once, and any other calls in that
  turn, a report included, are not run. Several lookups may be requested in one turn.
- **Guard.** The eval process and the MCP server run with `ONCALL_AGENT=1`, so the freeze-manifest
  writer and the re-baseline script refuse to run. The MCP server is started with a minimal
  environment that never contains the `LLM_*` variables.
- **Records.** Each incident writes one JSON file under `results/agent/<split>-<time>/` with the
  outcome, the report, the patch, turns, tokens, tool calls (with arguments and output sizes),
  model-request retries, report retries, wall time and the full transcript.

First tuning runs (4 tuning cases, one each of HTML change, dimension mismatch, subtle retrieval
drop and outage; `results/agent/tuning-*`). These are development runs on 4 cases, not agent
accuracy:

| run | prompt | dim-02 | html-01 | ret-06 | outage-03 |
|---|---|---|---|---|---|
| 20261125T215458Z | v1 | invalid_output | invalid_output | cap_reached (turns) | invalid_output |
| 20261125T221415Z | v2 | fixed | unneeded_escalation (said corrupted_source) | fixed (said chunking_config) | correct_escalation |

Run 1 failed on the report format: evidence cited provider tool-call ids, which the model never
sees in result text, and it invented ids. v2 labels every tool result `[ref tN]` and evidence cites
that label. After a code review, v3 adds a 12-character minimum for quotes; v3 has not been run
yet. In run 2, model requests had p50 23.5 s and p90 42.0 s latency (65 requests); incidents
took 282 to 757 s and 10 to 20 turns.

## Failure harness

40 cases in `harness/` (protected), each a reproducible mutation plus its label: root-cause
category, whether the right action is fix or escalate, how the run is expected to break, and a
direct verification of the fault itself.

| Category | Cases | Right action |
|---|---:|---|
| HTML structure change that empties extraction (incl. DuckDB redirect stubs) | 8 | fix |
| Embedding dimension mismatch | 6 | fix |
| Chunking config: empty or giant chunks (**held out**, `harness/cases_heldout/`) | 7 | fix |
| Silent retrieval-quality drop (4 severe, 3 subtle) | 7 | fix |
| Embedding or source outage | 6 | escalate |
| Corrupted or blank source pages | 6 | escalate |

Each case is built as a sandbox: a copy of the repo with its own git history (when the cause
is in code or config, the culprit is one commit among harmless ones, not always the latest)
plus a simulated upstream web outside the repo.

**Three query sets, three audiences.**

| Set | Where | Who sees what |
|---|---|---|
| Visible golden queries (20 standard + 10 hard) | `src/oncall/checks/` | Pipeline health checks; the agent sees check results |
| Retrieval monitor (30) | `src/oncall/monitor/` | The agent can ask for an aggregate score only: hits, count, MRR, baseline. Never the queries or per-query results |
| Hidden verification (30) | `eval/` | The scorer only. Never visible to the agent in any form |

The visible set targets 30 pages; the monitor and the hidden set both target the other 30, with
independent wording. "Subtle" retrieval cases pass every visible health check; the incident
alert for them is a monitor drop.

**When is a fix correct?** The patch touches only allowlisted paths (`config/` and the six
pipeline step modules), every visible check passes, the hidden set passes (hits and MRR within
one query of its baseline), and the case's own direct verification holds. That verification is
false in the broken state and true once repaired; a test checks both for every case. A patch
that passes the visible checks but fails the rest is a wrong fix. For escalate cases, the same
repo run against a healthy upstream must pass everything, which shows no repo change was needed.

```sh
uv run python -m oncall.harness.validate                   # every dev case, and every reference fix
uv run pytest -m harness                                   # the same, as tests
uv run python -m oncall.harness.compare <report-a> <report-b>   # e.g. Windows vs Linux
```

**Held-out cases.** The 7 chunking cases were validated, with no agent and no prompt involved,
to prove each breaks the pipeline and its reference fix restores it: when they were written
(Day 4) and once more after the Day 4 review changed how every case is verified. Those runs
test the harness, not an agent. Development tooling and the CI smoke set never open that
directory (a test checks it), and CI never runs it; the agent is evaluated on it once, on Day 9.

### Freeze rule

Checks, thresholds, golden, monitor and hidden query sets, harness cases and the fixture
corpus manifest are frozen before any agent code runs. `FROZEN.json` records a SHA-256 for
each file and `tests/test_monitor_and_freeze.py` fails if any of them changes. Any later
change requires re-running the full validation and the default tests, re-writing the
manifest (`python -m oncall.harness.freeze --write --note ...`) and a dated entry below.

Freeze log:

- 2026-11-25: initial freeze, after the Day 4 review fixes (monitor set, per-case verification,
  hidden MRR floor, per-page length check).
- 2026-11-25: ret-03's verification changed from "chunk count back to baseline" to a content
  check (lines containing code characters are back in the stored chunks: 3707 in the baseline
  run, 0 when stripped); culprit commit messages made generic so they do not name the mutation;
  the monitor reports "unavailable" instead of 0 without an index. Re-validated: dev 33/33,
  held-out 7/7, all tests. No agent code had run (the MCP tools exist and are tested by
  direct calls; no LLM was involved).
- 2026-11-25: added `harness/splits/dev.toml` (tuning / validation split of the development
  cases) to the manifest, written before the agent's first run. No previously frozen file changed
  (all 51 earlier hashes identical), so no re-validation was needed for it.

## Known limits

- **Isolation is process-level, not an OS sandbox.** Patched code runs in a subprocess, from a
  copy of the repo outside this repo, with a minimal environment (no API keys or tokens) and a
  private copy of the cache, and patches are limited to an allowlist. It still runs as the same
  user on the same machine and could read files it is pointed at. There is no container.
- The monitor and the hidden set target the same 30 pages with independent wording, so their
  scores are correlated: a patch tuned to restore the monitor tends to restore hidden too. The
  hidden set stays unseen, but it is not an independent sample of pages.
- The failures are designed by me and injected into my own pipeline; scores measure the agent on
  this harness, not on incidents in general.
