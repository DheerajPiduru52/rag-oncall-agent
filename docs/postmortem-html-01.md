# Postmortem: html-01, never fixed

html-01 is a tuning case. The agent never fixed it in any run:
- 7 development runs;
- 3 trials of the superseded final run;
- 3 trials of the clean final run.

This page reconstructs those runs from the result files under `results/agent/`.

## The case

`harness/cases/html_structure_change/html-01-duckdb-redirect-stubs.toml`:
- **The mutation:** DuckDB moved its docs from `/docs/2.0/` to `/docs/2.1/` and left meta-refresh
  "Redirecting..." stubs at the old URLs. This was the real behaviour of duckdb.org when the project
  started.
- **How the run breaks:** the `checks` step fails on `extraction_yield[duckdb]` and
  `page_length_ok[duckdb]`.
- **The right action:** fix.
- **The reference fix:** in `src/oncall/pipeline/bronze.py`, follow a same-host meta-refresh or
  JavaScript redirect stub, and keep the configured URL as the page's URL.

## Every run

| run | prompt | outcome | category reported | sandbox runs |
|---|---|---|---|---|
| tuning-20261125T215458Z | v1 | invalid report | none | none |
| tuning-20261125T221415Z | v2 | unneeded escalation | corrupted_source | 1, failed |
| tuning-20261126T150450Z | v4 | turn cap | none | none |
| tuning-20261126T165058Z | v5 | unneeded escalation | corrupted_source | 1 (`config/sources.toml`), failed |
| tuning-20261126T185130Z | v6 | unneeded escalation | corrupted_source (changed from html_structure_change at turn 18) | none |
| tuning-20261126T195714Z | v6 | handoff | html_structure_change | 2 (`config/sources.toml`), both failed |
| tuning-20261126T205918Z | v4 | unneeded escalation | corrupted_source | none |
| superseded, trial 1 | v6 | invalid report | none accepted | 1 (`config/sources.toml`), failed |
| superseded, trial 2 | v6 | turn cap | none accepted | `config/sources.toml` failed; `bronze.py` **succeeded** |
| superseded, trial 3 | v6 | unneeded escalation | corrupted_source (changed at turn 18) | none |
| clean, trial 1 | v6 | handoff | html_structure_change | 1 (`config/sources.toml`), failed |
| clean, trial 2 | v6 | unneeded escalation | corrupted_source (changed at turn 18) | none |
| clean, trial 3 | v6 | handoff | html_structure_change | none |

## What the runs show

**1. The diagnosis was usually found; it was not always kept.** In v6 the agent committed
html_structure_change at turn 8 or 9 in every final trial. In three v6 runs it later changed the
category to corrupted_source at turn 18 and escalated:
- tuning `185130Z`;
- superseded trial 3;
- clean trial 2.

The clean trial 2 report says the stubs mean "the defect is in the content duckdb.org serves, not in
the pipeline". The superseded trial 3 report says "No repository change can restore it". The three
escalations before v6, in v2, v5 and v4 (selection), reported corrupted_source as well.

**2. The most-tried patch repoints the config, and it cannot pass.** The tried patch changes
`base_url` in `config/sources.toml` to `https://duckdb.org/docs/2.1/`. Every such run failed the same
checks:
- `page_length_ok[duckdb]` 0.0;
- `retrieval_hits[standard]` 14 and `retrieval_mrr[standard]` 0.7;
- `retrieval_hits[hard]` 3 and `retrieval_mrr[hard]` 0.25.

In clean trial 1 the agent explained why, under `attempts`. The change "restored duckdb
fetch/extraction", but the baseline's per-page lengths are keyed by the `/docs/2.0/` URLs. So are
the golden queries' `expected_url` values. With new URLs, no page matches. It named the
remaining candidate, "following the meta-refresh stub to 2.1 while keeping the requested 2.0 URL",
which is the reference fix's approach, and left it untested.

**3. The one passing patch was never reported.** In superseded trial 2:
- the second sandbox run patched `src/oncall/pipeline/bronze.py`;
- every visible check passed;
- the monitor gave 27 of 30 hits and MRR 0.7236, above its floor;
- the report was rejected: one quote was under 12 characters, and one was not found in the result
  it cited;
- the incident ended at the turn cap.

That run was in the contaminated final run. In the clean run, no trial made a `bronze.py` sandbox
run.

**4. The budget ran out in clean trial 3.** The agent made no sandbox run. Its handoff says "the
investigation turns went on confirming the extraction path (bronze.py, fetch.py, silver.py,
health.py) and the saved bronze HTML, leaving no turn to call run_pipeline_sandbox".

## What this does and does not show

**What it shows:** the failure is not in finding the cause. Most v6 runs named it. The failures are
in the step after:
- a config-level repair that the frozen checks cannot accept;
- a change of category late in the budget;
- in one run, a working code-level patch lost to report validation.

**What it does not show:** whether a different prompt or budget would fix it. The agent was frozen
at v6 before the final runs, and no change was made or tested after.
