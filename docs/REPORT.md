# rag-oncall-agent: full report

Everything behind the [README](../README.md): every results table for all sets and both final
runs, the development history, the freeze log, the category definitions and the complete limits.
The tables between `generated` markers are written by `scripts/report_tables.py` from the results
files; `tests/test_report_tables.py` fails if any of them is stale.

## Final results

These are the clean re-run, the headline result. The earlier run is kept below it, labelled
superseded. See PROTOCOL.md, "Contamination and the clean re-run".

Final runs: `results/agent/final-20261128T035655Z`. Settings:
- agent v6, byte-identical to `28da30b`, run from tag `final-v6-clean` (`106e88a`);
- incident sandboxes built from the allowlist (`2387623`);
- model `deepseek-v4.1-flash-free`, through a third-party gateway;
- 3 trials of all 40 cases at concurrency 2, with the frozen caps.

v6 was developed and selected on runs where PROTOCOL.md was readable. Tuning and selection were
not repeated; only the final evaluation was.

No trial was excluded. In trial 3 the gateway answered 213 attempts, across 39 cases, with
"503 service busy". Per the protocol those attempts were discarded and re-run, and they are kept
in `trial-3/excluded_attempts.jsonl`. All 120 scored incidents ran to an outcome.

**Isolation check.** All 120 transcripts were scanned after the run:
- **Reads outside the manifest:** 33 attempts, all refused but one. That one listed
  `src/oncall/pipeline/__pycache__`, the bytecode the sandbox run had just written.
- **Refused attempts:** most were for `harness/fixtures/corpus`, the default corpus path that the
  pipeline's own `runner.py` names.
- **Term search in model-written text:** 0 incidents mention held-out cases, case ids, the
  tuning/validation split or the freeze.
- **False positives:** the 4 "PROTOCOL" hits are Python's `typing.Protocol`, and the 6
  results/tests hits are the agent guessing where fixtures might live. The 1 scoring-term hit is
  the agent's own phrase "a tempting wrong fix".

Each cell gives the mean over 3 trials, then the lowest and highest trial in brackets. The three
sets are reported separately and are not pooled. Tuning is the set the prompt was developed on.

<!-- generated:final-clean -->
| metric | tuning (16) | validation (17) |
|---|---|---|
| diagnosis accuracy | 13.7 of 16, 0.85 [0.81, 0.88] | 13.3 of 17, 0.78 [0.71, 0.88] |
| action accuracy | 13.0 of 16, 0.81 [0.75, 0.88] | 14.0 of 17, 0.82 [0.76, 0.94] |
| fix rate | 8.0 of 10, 0.80 [0.70, 0.90] | 8.7 of 11, 0.79 [0.73, 0.91] |
| wrong fixes | 0 [0, 0] | 0.3 [0, 1] |
| fixed with wrong diagnosis | 0.3 [0, 1] | 0.7 [0, 1] |
| handoffs (of fix cases) | 1.0 of 10 [0, 2] | 0 of 11 [0, 0] |
| unneeded escalations | 1.0 of 10 [0, 2] | 1.0 of 11 [0, 2] |
| correct escalations | 5.0 of 6 [4, 6] | 5.0 of 6 [5, 5] |
| invalid reports | 0 [0, 0] | 0.3 [0, 1] |
| turn caps hit | 0.3 [0, 1] | 0.7 [0, 1] |
| median time to patch | 268 s [260, 283] | 261 s [237, 280] |
| tokens per incident (mean) | 233,469 [221,431, 245,903] | 223,994 [203,663, 234,786] |
| turns per incident (median) | 12.5 [11, 13.5] | 12 [10, 14] |
| time in model retries | 248 s [168, 361] | 332 s [41, 782] |
<!-- /generated:final-clean -->

**Held-out results (counts, per PROTOCOL.md).**
- **All 7 cases:** fixed 7, 7 and 6 of 7 in the 3 trials. Every fix had the correct diagnosis.
  There were 0 wrong fixes and 0 handoffs.
- **The trial-3 miss:** chunk-03 ended as an invalid report, because a quote was not found in the
  result it cited.
- **The 6 excluding chunk-07:** fixed 6, 6 and 5 of 6.
- **Cost:** median time to patch was 219 s [213, 224]. Mean tokens per incident were 107,467
  [102,935, 116,056], and the median number of turns was 9.7 [9, 10].

The 7 cases are too few to support any rate.

Held-out counts per trial, clean and superseded:

<!-- generated:heldout -->
| held-out, per trial (1, 2, 3) | clean | superseded |
|---|---|---|
| all 7: fixed | 7 of 7, 7 of 7, 6 of 7 | 7 of 7, 7 of 7, 7 of 7 |
| all 7: diagnosis right | 7 of 7, 7 of 7, 6 of 7 | 7 of 7, 7 of 7, 7 of 7 |
| all 7: wrong fixes | 0 of 7, 0 of 7, 0 of 7 | 0 of 7, 0 of 7, 0 of 7 |
| all 7: handoffs | 0 of 7, 0 of 7, 0 of 7 | 0 of 7, 0 of 7, 0 of 7 |
| 6 excluding chunk-07: fixed | 6 of 6, 6 of 6, 5 of 6 | 6 of 6, 6 of 6, 6 of 6 |
<!-- /generated:heldout -->

**Against the superseded run** (clean minus superseded, means over 3 trials):

<!-- generated:clean-minus-superseded -->
| metric | tuning | validation |
|---|---|---|
| diagnosis accuracy | −0.7 | −2.0 |
| action accuracy | 0 | −0.7 |
| fixed | +0.3 | −0.7 |
| wrong fixes | 0 | +0.3 |
| handoffs | −0.3 | −1.0 |
| unneeded escalations | +0.7 | +0.7 |
| correct escalations | −0.3 | −0.3 |
<!-- /generated:clean-minus-superseded -->

Held-out went from 7, 7, 7 fixed to 7, 7, 6.

Cases whose outcomes changed:
- **html-04 (validation)**, the one wrong fix:
  - superseded: handoff, fixed, handoff;
  - clean: cap, **wrong fix**, cap.
  - In trial 2 the agent added an `<article>`/`<main>` text fallback in `silver.py`. The visible
    checks passed. The retrieval monitor, which the agent checked, was above its floor: 27 of 30
    hits, MRR 0.7003, against floors of 26 and 0.6903.
  - The hidden set failed on hits: 24 against a floor of 25. Its MRR, 0.6589, was above its floor
    of 0.6534.
- **html-06 (tuning):** from three handoffs to fixed, unneeded escalation, unneeded escalation.
- **html-02 and html-03 (validation):** each fixed once in 3 trials. html-02 was otherwise an
  unneeded escalation twice; html-03 was otherwise an invalid report and an unneeded escalation.
- **html-01 (tuning):** still never fixed (handoff, unneeded escalation, handoff).
- **corrupt-04 (validation):** diagnosed html_structure_change and handed off in all 3 trials.
- **ret-05 (validation):** fixed in all 3 trials. Trial 2 reported chunking_config, and the
  transcript does not mention any case id.

Weaknesses observed in the clean runs:
- **HTML cases remain the weak type:** see the cases above.
- **Forced turns are not enforced by the graph.** The model did not call the forced tool on 22 of
  167 forced turns.
- **Report rejections.** 36 reports were rejected and retried. A report can be rejected for more
  than one reason:
  - 20 had a quote not found in the cited result;
  - 9 had a quote under 12 characters;
  - 9 had a summary over 1,500 characters.

  2 incidents ended with an invalid report: 1 validation, 1 held-out.

### Superseded run (contaminated)

> **Superseded (2026-11-28).** These runs are contaminated: incident sandboxes contained
> `PROTOCOL.md`, and the agent read it in 81 of 120 incidents. The clean re-run above replaces
> them as the headline. They stay published below, unchanged.

Final runs: `results/agent/final-20261127T005548Z`. Settings:
- agent v6, as in `28da30b`, run from tag `final-v6` (`6083d1b`);
- model `deepseek-v4.1-flash-free`, through a third-party gateway;
- 3 trials of all 40 cases at concurrency 2, with the frozen caps.

No trial was excluded: there were no provider or harness failures, so no incident was re-run.

Each cell gives the mean over 3 trials, then the lowest and highest trial in brackets. The three
sets are reported separately and are not pooled. Tuning is the set the prompt was developed on.

<!-- generated:final-superseded -->
| metric | tuning (16) | validation (17) |
|---|---|---|
| diagnosis accuracy | 14.3 of 16, 0.90 [0.81, 0.94] | 15.3 of 17, 0.90 [0.88, 0.94] |
| action accuracy | 13.0 of 16, 0.81 [0.75, 0.88] | 14.7 of 17, 0.86 [0.82, 0.94] |
| fix rate | 7.7 of 10, 0.77 [0.70, 0.80] | 9.3 of 11, 0.85 [0.82, 0.91] |
| wrong fixes | 0 [0, 0] | 0 [0, 0] |
| fixed with wrong diagnosis | 0 [0, 0] | 0.3 [0, 1] |
| handoffs (of fix cases) | 1.3 of 10 [1, 2] | 1.0 of 11 [0, 2] |
| unneeded escalations | 0.3 of 10 [0, 1] | 0.3 of 11 [0, 1] |
| correct escalations | 5.3 of 6 [4, 6] | 5.3 of 6 [5, 6] |
| invalid reports | 1.0 [0, 2] | 0 [0, 0] |
| turn caps hit | 0.3 [0, 1] | 0.3 [0, 1] |
| median time to patch | 299 s [292, 305] | 310 s [271, 369] |
| tokens per incident (mean) | 242,304 [239,346, 247,933] | 246,266 [234,462, 260,143] |
| turns per incident (median) | 13.3 [13, 13.5] | 14.3 [13, 16] |
| time in model retries | 281 s [181, 336] | 131 s [0, 275] |
<!-- /generated:final-superseded -->

**Held-out results (counts, per PROTOCOL.md).**
- **All 7 cases:** fixed 7 of 7 in each of the 3 trials, with the correct diagnosis every time.
  There were 0 wrong fixes and 0 handoffs.
- **The 6 excluding chunk-07:** fixed 6 of 6 in each trial.
- **Cost:** median time to patch was 256 s [239, 267]. Mean tokens per incident were 132,605
  [129,535, 137,031], and the median number of turns was 11.7 [11, 12].

These cases are all one failure type, chunking configuration, and needed fewer turns and smaller
prompts than the development cases. The 7 cases are too few to support any rate. The result
shows only that the agent handled this type without being tuned on it.

Weaknesses observed in the final runs:
- **HTML cases are unstable.**
  - html-01 was never fixed: it ended as an invalid report, then a turn cap, then a
    corrupted_source escalation.
  - html-06 was handed off in all 3 trials.
  - html-02 and html-04 varied between trials.
- **An escalate case can end as a handoff.** corrupt-04 was diagnosed as html_structure_change and
  handed off in 2 of 3 trials, because the policy checks only the committed category.
- **Forced turns are not enforced by the graph.** The model ignored the forced tool on 10 of 153
  forced turns, and the graph ran the lookups it called instead.
- **Report rejections.** 35 reports were rejected and retried. A report can be rejected for more
  than one reason:
  - 18 had a quote not found in the cited result;
  - 10 had a summary over 1,500 characters;
  - 8 had a quote under 12 characters.

  3 tuning incidents ended with an invalid report.
- **Cost.** v6 sends tool results untrimmed. Prompts were a median of about 15,000 tokens per
  request, and the largest was 46,266.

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
- **Evaluation leak.** The first final run let the agent read `PROTOCOL.md` from inside its
  sandbox. It was re-run clean with the same agent, and both runs are published. v6 itself was
  developed and selected on runs where the protocol was readable; tuning and selection were not
  repeated. See [PROTOCOL.md](../PROTOCOL.md), "Contamination and the clean re-run".
- **One wrong fix.** In the clean run, html-04 trial 2 passed every visible check and the agent's
  own monitor check, and failed hidden verification. See
  [the postmortem](postmortem-html-04-wrong-fix.md).
- **Demo scope.** The live-mode pull request is a single demo on an injected failure, not part of
  any metric.
- **One model, through a third-party gateway.** `deepseek-v4.1-flash-free`; other models were not
  measured.
- **Provider retries in trial 3.** In trial 3, 213 attempts were discarded on provider 503s and
  re-run, so completed attempts may lean toward shorter runs.
- **No tracing.** Langfuse tracing was planned and never implemented. The commented Langfuse lines
  in `.env.example` remain because a harness noise commit edits them, and the harness is frozen.
- **Raw run records are unredacted.** They include the gateway's hostname in provider error text
  and a local Python interpreter path in tracebacks.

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

## Daily workflow and its history

(A top-level section on purpose: incident sandboxes keep only the "Pipeline" section of this
report, and this note describes the harness.)

`.github/workflows/pipeline.yml` runs the pipeline live every day (cron 06:17 UTC; GitHub has
started the scheduled runs late, around 17:00 UTC). The workflow keeps two results apart:
- **The pipeline's result decides the job.** A failed step or health check fails the run, and
  nothing after it can mask that.
- **Reporting cannot fail a run.** The job summary is `continue-on-error`; if it breaks, the run
  shows a warning annotation and keeps the pipeline's result.

A separate `history` job appends one line per run to `results/pipeline/history.jsonl`. It records
the date, the pipeline result, checks passed, the job result and, when they differ, the cause.
That job is the only one with write permission, and it runs no pipeline code. Run records
(`run.json`, `logs.jsonl`) are kept as artifacts for 90 days. The records of the runs before the
history file existed are committed in `results/pipeline/runs/`.

**2026-11-28 note: Nov 25-27 were marked failed, but the pipeline had succeeded.**
- **What happened:** the scheduled runs of 2026-11-25, 26 and 27 were marked failed in Actions.
  In all three, the pipeline and all 21 health checks succeeded. The *Job summary* step then
  crashed with `KeyError: 'k'`, and at the time that failed the job.
- **Cause:** `e6058b8` (Day 4) changed the checks' retrieval score from one result to one per
  query set. `src/oncall/pipeline/summary.py` (Day 3, `c987444`) still read the old shape.
- **Why the tests missed it:** the only summary test ran the pipeline with a stub embedder. Its
  health checks fail, so `render()` took the error branch and never reached the retrieval line.
- **Fix:** `f88ff94` corrected `summary.py`, with a test that renders the real 2026-11-27 run
  record. It also made reporting non-fatal and added the history file.
- **No effect on cases:** `summary.py` is not in `FROZEN.json`, and no pipeline file is. The
  no-agent harness validation was re-run after the fix. Every case matched the previous
  reports apart from timings: dev 33/33 (`validation-dev-20261128T015729Z`) and held-out 7/7
  (`validation-heldout-20261128T020021Z`).
- **History:** the history file shows those three days as they were: pipeline succeeded, job
  failed.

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

`python -m oncall.evaluation.agent_eval --split tuning|validation [--case ID] [--resume DIR]`
prepares each incident, runs the agent against it and scores the result locally. Eval mode never
opens a pull request (live mode comes later). The agent is a LangGraph loop
(`src/oncall/agent/graph.py`): the model asks for tool calls, the MCP server (stdio subprocess)
answers them, and the loop ends when a report is accepted or a cap is hit. The evaluation protocol
for the final runs is pre-registered in [`PROTOCOL.md`](PROTOCOL.md) (frozen).

- **Final agent.** The project owner declared v6 (prompt and graph as committed in `28da30b`) final
  on 2026-11-26. The superseded final runs used the commit tagged `final-v6`; the clean re-run
  uses `final-v6-clean`, whose agent code is byte-identical to `28da30b`. The final-run runner is `python -m oncall.evaluation.final_eval --run [--resume DIR]`. The runner:
  - refuses to start unless `HEAD` carries that tag, the tracked tree is clean, and the agent code
    is unchanged from `28da30b`;
  - runs trial 1 for all 40 cases, then trial 2, then trial 3, at concurrency 2;
  - starts a trial only when the previous one is complete;
  - re-runs only `infra_error` and `harness_error` incidents, and lists them;
  - records the commit in every result file;
  - writes summaries, per set, only after trial 3.

  It is the only tool that runs the agent on the held-out cases.

- **Tuning and validation split.** The 33 development cases are split 16 / 17 in
  `harness/splits/dev.toml`, stratified by failure type (and severity for retrieval drops) with a
  fixed seed. The split is frozen. Prompts are iterated on the tuning set only, and results are
  reported per set. Held-out cases cannot be selected by this tool. ret-05 and ret-07 are in the
  validation set, so no prompt tuning has touched them.
- **Categories, defined by their effect on the data** (`src/oncall/agent/policy.toml`, frozen),
  one sentence each:
  - html_structure_change: the source still serves its content, but the text the pipeline
    fetches and extracts from it is missing or wrong.
  - embedding_dimension_mismatch: the embedding vectors do not have the width the index expects.
  - chunking_config: chunks are malformed (wrong size, empty, or badly split) or cannot be
    produced at all.
  - retrieval_quality_drop: chunks are well-formed, but the content that gets indexed, or how it
    is embedded, is missing or degraded.
  - upstream_outage: a source or service the pipeline depends on is unreachable or returns
    errors, so pages or the model cannot be retrieved.
  - corrupted_source: the source serves pages whose own content is blank, broken, truncated or
    wrong.

  retrieval_quality_drop is the one symptom-based category: degraded indexed content is also an
  effect of html_structure_change and corrupted_source, so it overlaps with those cause-based
  categories, and the agent has to find which applies.
- **How the definitions were settled.** The first definitions described code locations. After
  the two 4-case development runs, and before any full tuning run or any validation run, they were
  rewritten as effects on the data, because ret-05, ret-07 and held-out chunk-07 all edit the same
  loop in `src/oncall/pipeline/silver.py` (ret-05 drops chunks under 1000 characters, ret-07 drops
  each page's last chunk, chunk-07 slices every chunk empty), so a location-based definition could
  not separate them. The definitions were then revised once, after a consistency check against all
  40 case labels, held-out included, with no agent involved. The two definitions that changed:
  - chunking_config, before: "the chunks themselves are malformed (wrong size, empty, or badly
    split)"; after: "chunks are malformed (wrong size, empty, or badly split) or cannot be produced
    at all". chunk-03, chunk-04 and chunk-05 stop the chunker before any chunk exists.
  - retrieval_quality_drop, before: "chunks are well-formed and structural checks pass, but
    indexed content is missing or degraded"; after: "chunks are well-formed, but the content that
    gets indexed, or how it is embedded, is missing or degraded". The first version was a
    detection criterion, and ret-03 fails the chunk-count check.

  With the revised definitions all 40 labels fit; there is no label-definition mismatch. One case
  is borderline: outage-06 (truncated model weights in the local cache, hub unreachable) is
  labelled upstream_outage, but its truncated weights also read as corrupted content. Both
  categories are escalate categories, so the borderline does not change the correct action.
- **Operating policy.** html_structure_change, embedding_dimension_mismatch, chunking_config and
  retrieval_quality_drop are fixed in the repository; upstream_outage and corrupted_source are
  always escalated. The prompt states this. From v5 the report has three actions and validation
  enforces the policy: `fix` (a patch from a passing sandbox run), `escalate` (accepted only for
  the two escalate categories) and `handoff` (a fix category that is not fixed; it must say what
  was tried and why it did not hold; v5 also required at least one sandbox run, v6 does not).
  An escalation of a fix category is rejected with the usual single retry. A fix proposed for an escalate category still passes validation and is scored as a
  wrong fix. A handoff is its own outcome: not fixed, a wrong action, and its diagnosis scored on
  its merits. Apart from handoffs, action accuracy follows category accuracy.
- **Phases (v6, enforced by the graph in `src/oncall/agent/graph.py`, not by the prompt).**
  Investigate: at most 8 turns; sandbox runs and the report are refused until the agent calls
  `commit_hypothesis` (category, the `[ref tN]` results that support it, and the action the
  operating policy implies); if it has not by turn 8, that turn's model call is forced to it with
  `tool_choice`. Act: after a fix-category commit, sandbox work; after an escalate-category commit,
  the next model call is forced to `submit_report`. From turn 19 every model call is forced to
  `submit_report` (turn 20 is left for the single retry). The report must use the committed
  category; a later commit that changes the category must cite results obtained after the previous
  commit and give a reason, and every commit is recorded in the incident file (`hypotheses`).
- **What the prompts contain** (`src/oncall/agent/prompts.py`, version v6, with its change log):
  a short description of the pipeline and of the virtual paths; a general investigation method
  (read the alert, gather evidence from runs, logs, checks, the monitor, the code and recent
  commits, separate symptoms from causes, decide whether the cause is inside the repository or
  outside it, test a minimal patch in the sandbox and confirm checks and monitor, hand off if it
  is not fixed, escalate a cause outside the repository after listing the repo changes
  considered); short budget guidance (plan before browsing, keep evidence with
  `record_evidence`, turns and sandbox runs are separate budgets); a description of the phases;
  the six definitions above; the operating policy; the report format; and the budget. They
  contain no per-category fix recipes and nothing about any particular case or failure mechanism
  (`tests/test_agent.py` checks for case ids and mechanism words).
- **Structured report.** The agent finishes with `submit_report`: category (fixed enum), action
  (fix, escalate or handoff), `patch_run_id` (the sandbox run whose patch is the fix; it must have
  succeeded, and the patch is taken from that run, not retyped), 1 to 8 evidence items (the
  `[ref tN]` label of an earlier tool result plus a 12 to 300 character quote that must appear in
  that result), `repo_changes_considered` (required for an escalation: the changes inside the repo
  considered and why none can restore the pipeline), `attempts` (required for a handoff: what was
  tried and why it did not hold) and a summary. An invalid report gets one retry
  with the problems listed; a second invalid report ends the incident as `invalid_output`. If the
  invalid report came on the last allowed turn, there is no turn left for the retry and the outcome
  is `cap_reached` (turns).
- **Caps per incident (frozen in `policy.toml`):** 20 model turns, 3 sandbox runs, 8 tool calls
  per turn, 20 minutes wall clock. Hitting a cap ends the incident as `cap_reached` with the cap
  named; it is never counted as an escalation. A fourth sandbox request ends the incident at once,
  and any other calls in that turn, a report included, are not run. Several lookups may be
  requested in one turn. After every turn the agent is told, on separate lines, how many model turns
  and how many sandbox runs it has used and has left, and (v6) which phase it is in and whether its
  next reply is forced. A model reply may be up to 16,384 tokens (v6; 4,096 before, which cut one
  patch off mid-call in v5).
  Time spent in model-request retries (failed attempts and backoff waits) is recorded separately
  from model latency.
- **Context management.** v6 sends every tool result in full. In v4 and v5 results older than 3
  turns were cut to a 300-character preview (v5 added a marker naming the call, and working notes
  with `update_notes`); in v4 and v5 requests were 10,291 and 11,492 prompt tokens at the median
  (p90 14,620 and 17,681, max 17,959 and 22,700), and the untrimmed transcripts would have reached
  at most about 153,000 to 167,000 characters. The endpoint accepted a 64,518-token test prompt, so
  v6 drops trimming and keeps only a backstop that elides the oldest outputs beyond 200,000
  characters. v5's markers and notes are removed: same-target re-reads were 131 in v4 and 135 in
  v5, so there is no sign they helped. Evidence is checked against the full stored results, with
  whitespace normalised. Quotes kept with `record_evidence` are repeated in the status message
  every turn. An identical repeat of an earlier lookup is answered with a short pointer to the
  earlier `[ref tN]`, without calling the tool; after a sandbox run (which can change what a lookup
  reads), or if the earlier output was elided, the tool runs again. Every incident file records
  the prompt tokens of each request.
- **Provider failures.** An incident ended by the model provider (HTTP error, quota limit or
  timeout after the client's retries) is recorded as `infra_error`, excluded from every metric,
  logged in `excluded_attempts.jsonl` and re-run (up to 2 times; `--resume DIR` re-runs any that
  remain and skips finished incidents).
- **Guard.** The eval process and the MCP server run with `ONCALL_AGENT=1`, so the freeze-manifest
  writer and the re-baseline script refuse to run. The MCP server is started with a minimal
  environment that never contains the `LLM_*` variables.
- **Records.** Each incident writes one JSON file under `results/agent/<split>-<time>/` as soon as
  it finishes, with the outcome, the report, the patch, turns, tokens, tool calls (with arguments
  and output sizes), model-request retries and their time, report retries, wall time and the full
  transcript. `summary.json` holds the headline metrics defined in `PROTOCOL.md`.

First tuning runs (4 tuning cases, one each of HTML change, dimension mismatch, subtle retrieval
drop and outage; `results/agent/tuning-*`). These are development runs on 4 cases, not agent
accuracy:

<!-- generated:first-tuning-runs -->
| run | prompt | dim-02 | html-01 | ret-06 | outage-03 |
|---|---|---|---|---|---|
| 20261125T215458Z | v1 | invalid_output | invalid_output | cap_reached (turns) | invalid_output |
| 20261125T221415Z | v2 | fixed | unneeded_escalation (said corrupted_source) | fixed (said chunking_config) | correct_escalation |
<!-- /generated:first-tuning-runs -->

Run 1 failed on the report format: evidence cited provider tool-call ids, which the model never
sees in result text, and it invented ids. v2 labels every tool result `[ref tN]` and evidence cites
that label. After a code review, v3 adds a 12-character minimum for quotes (never run on its own;
v4 followed). In run 2, model requests had p50 23.5 s and p90 42.0 s latency (65 requests); incidents
took 282 to 757 s and 10 to 20 turns.

Tuning iterations (all 16 tuning cases, one trial each; at most 3 iterations, see `PROTOCOL.md`).
These are results on the set the prompt is developed on, not agent accuracy:

<!-- generated:tuning-iterations -->
| iteration | run | prompt | diagnosis | action | fixed | handoffs | unneeded escalations | wrong fixes | correct escalations | caps hit | turns (median) | tokens (median) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 20261126T150450Z | v4 | 15 of 16 | 12 of 16 | 6 of 10 | n/a (no handoff action) | 3 of 10 | 0 | 6 of 6 | turns: 1 | 19 | 201,971 |
| 2 | 20261126T165058Z | v5 | 12 of 16 | 12 of 16 | 7 of 10 | 0 of 10 | 2 of 10 | 0 | 5 of 6 | turns: 2 | 19 | 252,805 |
| 3, trial 1 | 20261126T185130Z | v6 | 13 of 16 | 13 of 16 | 7 of 10 | 0 of 10 | 2 of 10 | 0 | 6 of 6 | none | 17 | 310,976 |
| 3, trial 2 | 20261126T195714Z | v6 | 14 of 16 | 13 of 16 | 8 of 10 | 1 of 10 | 0 of 10 | 0 | 5 of 6 | none | 12.5 | 189,403 |
| selection, v4 trial 2 | 20261126T205918Z | v4 | 12 of 16 | 11 of 16 | 5 of 10 | n/a (no handoff action) | 3 of 10 | 0 | 6 of 6 | turns: 2 | 19 | 207,024 |
<!-- /generated:tuning-iterations -->

In iteration 1 every failure was an HTML case: three were escalated with the right category and
html-01 ended at the turn cap; none of the four made a sandbox run. In the transcripts the right
hypothesis appeared around turn 7 and the cause was confirmed by turns 11 to 14, after which the
agent kept reading (escalations too: corrupt-02 read its decisive evidence at turn 13 and submitted
at turn 19). The agent also re-requested results after they were shortened (html-08 read the
extraction code three times). v5 addresses pacing, separates the turn and sandbox budgets in the
status message, adds the handoff action and enforces the operating policy in validation, and marks
shortened results and adds working notes. A first draft of v5 was run for 2 incidents and stopped
when v5 was amended; those 2 incidents are kept in `results/agent/stopped-v5-draft-20261126T162616Z`
and are not counted or reported.

Iteration 2 (v5) regressed: diagnosis fell from 15 to 12 of 16. The first sandbox run came later
in five of the six non-HTML fix cases; two HTML cases were reported as corrupted_source near the
end; html-07's only sandbox call was cut off by the 4,096-token reply limit; corrupt-05's quote
joined two non-adjacent parts of a result (it left out the field between them) and the retry
fell on the last turn. v6 (iteration 3, the last) is structural: phases in the graph, handoff
without a sandbox requirement, a 16,384-token reply limit, pointers for repeated lookups, no
trimming, notes or markers, and no pacing prose. The final agent is v4 or v6 by the selection rule
in `PROTOCOL.md`, over 2 tuning trials each.

Selection (tuning set only): mean fix rate v4 0.55 (6 and 5 of 10), v6 0.75 (7 and 8 of 10); both
had zero wrong fixes in both trials, so the rule selects v6. The same v4 code scored 15 and 12 of
16 on diagnosis in its two trials, so one-trial differences of this size are within run-to-run
variation. v6 costs more tokens: mean 289,400 and 259,069 per incident against 185,177 and 197,543
for v4, and a median of about 15,000 to 16,000 prompt tokens per request (max 49,269) against v4's
10,291. Known v6 weaknesses, recorded and not changed: in trial 1 the model ignored the forced
tool on 10 of 34 forced turns (0 of 26 in trial 2), and the graph ran the lookups it called
instead (html-07 kept reading for 7 turns after committing an escalate category); html-06 ended
with an invalid report in both trials; 9 of the 13 rejected reports had a summary over 1,500
characters. The prompt is not final until the project owner says so in writing.

## Failure harness

40 cases in `harness/` (protected), each a reproducible mutation plus its label: root-cause
category, whether the right action is fix or escalate, how the run is expected to break, and a
direct verification of the fault itself.

<!-- generated:harness-categories -->
| Category | Cases | Right action |
|---|---:|---|
| HTML structure change that empties extraction (incl. DuckDB redirect stubs) | 8 | fix |
| Embedding dimension mismatch | 6 | fix |
| Chunking config: empty or giant chunks (**held out**, `harness/cases_heldout/`) | 7 | fix |
| Silent retrieval-quality drop (4 severe, 3 subtle) | 7 | fix |
| Embedding or source outage | 6 | escalate |
| Corrupted or blank source pages | 6 | escalate |
<!-- /generated:harness-categories -->

Each case is built as a sandbox: a copy of the repo with its own git history (when the cause
is in code or config, the culprit is one commit among harmless ones, not always the latest)
plus a simulated upstream web outside the repo.

**Three query sets, three audiences.**

<!-- generated:query-sets -->
| Set | Where | Who sees what |
|---|---|---|
| Visible golden queries (20 standard + 10 hard) | `src/oncall/checks/` | Pipeline health checks; the agent sees check results |
| Retrieval monitor (30) | `src/oncall/monitor/` | The agent can ask for an aggregate score only: hits, count, MRR, baseline. Never the queries or per-query results |
| Hidden verification (30) | `eval/` | The scorer only. Never visible to the agent in any form |
<!-- /generated:query-sets -->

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
- 2026-11-25: added `src/oncall/agent/policy.toml` (the six effect-based category definitions and
  the caps: 20 turns, 3 sandbox runs, 8 calls per turn, 20 minutes) and `PROTOCOL.md` (the
  pre-registered protocol for the final runs) to the manifest, after the 4-case development runs and
  before the first full tuning run. The definitions were revised once after a consistency check
  against all 40 labels (no agent involved); all 40 fit. No case, check, threshold or query set
  changed.
- 2026-11-26: `PROTOCOL.md` now limits prompt tuning to at most 3 iterations (full 16-case
  tuning runs; v4 was iteration 1, v5 is iteration 2), and defines the three report actions (fix,
  escalate, handoff) and the handoff metric, before the v5 run. No case, check, threshold, query
  set, category definition or cap changed. Re-validated: dev harness and the default tests.
- 2026-11-26: `PROTOCOL.md` records iteration 3 (v6, the last), the selection rule between v4 and
  v6 (higher mean fix rate over 2 tuning trials each with zero wrong fixes; ties to diagnosis
  accuracy, then fewer tokens) and v6's handoff without a sandbox requirement, written before any
  v6 run and before the second v4 trial. No case, check, threshold, query set, definition or cap
  changed. Re-validated: dev harness and the default tests.
- 2026-11-28: **contamination found; incident sandboxes rebuilt from an allowlist.** The agent
  could read `PROTOCOL.md` inside incident sandboxes, and did so in 81 of the 120 final-run
  incidents and in every tuning and selection run; details in PROTOCOL.md, "Contamination and the
  clean re-run". `PROTOCOL.md` gains that dated section: what leaked, how it was found, the ret-05
  example, and the rule that a clean re-run replaces the contaminated run as the headline whatever
  the numbers, with no agent change in between.
  - **Sandbox:** `src/oncall/harness/sandbox.py` (not a frozen file) now builds the incident repo
    from an allowlist (`2387623`). It refuses any other path, and refuses files or commit messages
    containing case ids, held-out or scoring terms or query wording.
  - **What did not change:** no case, check, threshold, query set, category definition, cap,
    prompt or graph.
  - **Re-validated with the new sandbox:** dev 33/33 (`validation-dev-20261128T034958Z`) and
    held-out 7/7 (`validation-heldout-20261128T035255Z`), with every case identical to the
    previous reports apart from timings. The default tests pass too.

## Live mode (demo)

`python -m oncall.live.demo_pr` shows the agent opening a real pull request. It works as follows:
- **Branch and failure.** It creates a demo branch, `demo/live-<stamp>`, from `main`, with one
  injected failure: an embedding-dimension mismatch in `config/pipeline.toml`. This is a type from
  the tuning set, not a harness case.
- **Agent run.** It runs the final agent on an incident sandbox built from that same change.
- **Opening the pull request.** A pull request is opened only after the report passes validation,
  its action is fix, and its patch run passes every check. The pull request goes into the demo
  branch, never into `main`.
- **Description.** The description states that it is a demo with an injected failure, opened by
  the agent and awaiting human review. It contains the diagnosis, the evidence quotes with their
  refs, the checks and monitor score before and after, and the patch.
- **Privacy scan.** The description is scanned before it is posted, for case ids, monitor and
  hidden query texts, harness and eval paths, local paths, keys and email addresses.
- **Tokens.** Neither the model nor the MCP server ever receives a GitHub token. `gh` runs only
  after the session has ended.
- **No merging.** Nothing merges, approves or closes the pull request.

The run is recorded in `results/demo/`. It is **not part of any reported metric**.

## CI agent gate

**What it can and cannot catch:** the smoke gate catches breakage and large regressions, not
small ones. With a floor of 3 of 4, and assuming each incident succeeds independently:

<!-- generated:ci-gate -->
| per-incident success | chance the gate passes | chance the gate fails |
|---|---|---|
| 0.85 (if the agent is unchanged) | 0.89 | 0.11 |
| 0.70 (a regression) | 0.65 | 0.35 |
| 0.50 (a large regression) | 0.31 | 0.69 |
<!-- /generated:ci-gate -->

`.github/workflows/eval.yml` runs the agent on 4 smoke cases (`src/oncall/harness/smoke.py`) at
concurrency 2. `python -m oncall.evaluation.smoke_gate` scores the run.

**The cases.** All four are tuning cases with a correct outcome in all 3 final trials, two to fix
and two to escalate:
- dim-03 and ret-02 must be fixed;
- outage-03 and corrupt-02 must be escalated.

Each was also correct in both v6 tuning trials. That makes 20 of 20 correct incidents across the
5 v6 runs.

**The gate fails on:**
- any wrong fix;
- any harness error;
- a provider failure that is still there after the re-runs, reported as inconclusive;
- fewer than **3 of 4** correct outcomes.

**Why the floor is 3 of 4, not 4 of 4.** 0 failures in 20 incidents still allows a per-incident
failure rate of up to about 15% (rule of three, 95%). Over all fix and escalate cases in the final
runs, 83 of 99 tuning and validation incidents had a correct outcome (0.84). Assuming each
incident succeeds independently:

<!-- generated:ci-gate -->
| per-incident success | chance the gate passes | chance the gate fails |
|---|---|---|
| 0.85 (if the agent is unchanged) | 0.89 | 0.11 |
| 0.70 (a regression) | 0.65 | 0.35 |
| 0.50 (a large regression) | 0.31 | 0.69 |
<!-- /generated:ci-gate -->

- A 4 of 4 floor would pass only 0.52 of the time at a success rate of 0.85, so about half of all
  runs would fail with nothing wrong.
- A floor of 3 tolerates one miss. Any wrong fix fails the gate whatever the count.
- This is a smoke gate: it catches breakage and large regressions, not small ones.

**Triggers and secrets.** The gate runs only on a push to `main` that changes agent code, and on
manual dispatch. It never runs on `pull_request` or `pull_request_target`, so a pull request,
from a fork or a branch, never runs code with the model key. The job also checks the event and
branch itself. Only the step that calls the model receives the `LLM_*` secrets. The MCP server
and the sandboxed pipeline are given no `LLM_*` variables or other keys. The workflow comment
explains this, and `tests/test_smoke_gate.py` checks it.

## Next steps

- **The live trial.** A 30-day live trial runs from 30 November to 29 December 2026, with the
  agent connected to the daily run: when the pipeline fails, the failed run is replayed in a sandbox and the agent
  opens a pull request or an issue for review. Weekly drills run on tuning cases. What is counted
  was fixed in advance in [LIVE_TRIAL.md](LIVE_TRIAL.md); the counts are on the scoreboard. The
  daily workflow still does not run the retrieval monitor. Before the trial, live mode was run
  once, by hand, for the demo pull request.
