> **Dry run before the trial, not counted.** **Opened by the on-call agent, awaiting human review.** This is a test of the live-trial wiring on drill 4 of 4, a weekly drill: the failure was **injected on purpose** into a copy of the pipeline. It is not a real incident. The 30-day live trial is planned to start 7 December 2026 and has not started. The agent cannot merge, approve or close this issue: a human decides.

The agent escalated: it judged that this is not something a change to the repository can fix.

## What the run showed

- The run failed at step `bronze` with `source_unavailable`.

## Diagnosis

The agent's report, verbatim.

**Category:** `upstream_outage` · **Action:** `escalate`

The incident is an upstream outage, not a repository defect. The bronze step failed because all 20 pages for the trafilatura documentation source returned simulated HTTP 503 with "robots.txt unavailable", so no pages could be fetched for that source and the run stopped before silver, gold and checks; txtai and duckdb fetched 20/20 each. The fetch code is behaving correctly: RFC 9309 requires treating a 5xx robots.txt response as complete disallow, with retries (max_attempts=3) only in live mode; in fixture/sandbox mode the committed manifest supplies a simulated status, which is exactly what the logs show (status 503, attempts 1). Config records that robots.txt allowed all pages when checked on 2026-11-24, and the only recent commits changed a log comment and a docstring, so nothing in the repo could have caused the 503. No repository edit can restore reachability of an upstream site that is returning errors; changing the robots handling would only hide the outage and violate the policy against working around the failure. A human should verify the current state of https://trafilatura.readthedocs.io/robots.txt and the site's availability, wait for the provider to recover, and then re-run the live pipeline. If the site is reachable but its robots.txt policy has legitimately changed to disallow crawling, a human must decide whether to re-baseline the checks or drop/replace the source; re-baselining is human-only and cannot be done in this incident.

## Evidence

Quotes from tool results the agent read, verbatim (line breaks inside a quote are shown as spaces).

- `"failed_step": "bronze", "error_code": "source_unavailable"` (t1)
- `"error": "robots.txt unavailable (HTTP 503)"` (t4)
- `"trafilatura": {` (t2)
- `5xx or unreachable means assume complete disallow. The reason is kept so an outage reads as an outage.` (t21)
- `status = page.get("simulate_status", 200)` (t25)
- `trafilatura  robots.txt allows all; Apache-2.0` (t9)
- `"message": "Comment page_fetched logging"` (t7)

---
Opened automatically by the live-trial runner after the report passed validation (prompt v6, 10 model turns, 124,772 tokens). Awaiting human review.

[README](https://github.com/DheerajPiduru52/rag-oncall-agent#readme) · [Scoreboard](https://dheerajpiduru52.github.io/rag-oncall-agent/)
