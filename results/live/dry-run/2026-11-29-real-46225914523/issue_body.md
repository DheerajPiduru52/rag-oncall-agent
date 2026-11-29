> **Dry run before the trial, not counted.** **Opened by the on-call agent during the live trial, awaiting human review.** The [daily pipeline run](https://github.com/DheerajPiduru52/rag-oncall-agent/actions/runs/46225914523) on 2026-11-29 failed. The agent is connected to the daily run for a 30-day trial started 7 December 2026 (agent triggers so far, including this one: 1). It cannot merge, approve or close this issue: a human decides.

The agent escalated: it judged that this is not something a change to the repository can fix.

## What the run showed

- The run failed at step `bronze` with `source_unavailable`.

## Diagnosis

The agent's report, verbatim.

**Category:** `upstream_outage` · **Action:** `escalate`

The run failed in bronze: all 20 trafilatura pages were fetched with status null, attempts 1 and the same error "robots.txt unreachable (URLError)", while txtai and duckdb each fetched 20/20. Bronze then raised source_unavailable and all downstream steps were skipped, so no index or check results exist. The repository config still records that trafilatura's robots.txt allowed all URLs as of 2026-11-24, and the only recent commits are cosmetic comment changes, so nothing in the code or configuration explains a sudden robots.txt outage for one host. The fixture fetcher simply replays whatever status/error the recorded snapshot carries, which is consistent with an upstream reachability failure being reflected in the data. This is outside the repository: a human should verify whether trafilatura.readthedocs.io or its robots.txt endpoint is reachable from the crawler network, whether a proxy/DNS/TLS change broke access, and whether the recorded fixture should be refreshed once access is restored. Do not bypass robots checks; if the upstream site legitimately changed policy, a human must decide the crawl policy and re-baseline the protected checks.

## Evidence

Quotes from tool results the agent read, verbatim (line breaks inside a quote are shown as spaces).

- `"error": "robots.txt unreachable (URLError)"` (t8)
- `"message": "no pages fetched for source(s): trafilatura"` (t2)
- `#   trafilatura  robots.txt allows all; Apache-2.0` (t10)
- `# A fixed page list (not a crawl; reviewed monthly) keeps the corpus, and so the golden queries, stable.` (t7)
- `status = page.get("simulate_status", 200)` (t19)
- `Re-baselining is human-only. When a live run fails because upstream docs changed, that is an` (t20)

---
Opened automatically by the live-trial runner after the report passed validation (prompt v6, 9 model turns, 129,988 tokens). Awaiting human review.

[README](https://github.com/DheerajPiduru52/rag-oncall-agent#readme) · [Scoreboard](https://dheerajpiduru52.github.io/rag-oncall-agent/)
