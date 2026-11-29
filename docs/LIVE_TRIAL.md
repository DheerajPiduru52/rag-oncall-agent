# Live trial: pre-registration

Fixed before day 1. After it is committed, this file is not edited; anything learned during the trial
goes into the results, not here. `PROTOCOL.md` is unchanged and does not govern the trial.

- **Live code used:** commit `f0b1a0b` (`src/oncall/live/`, `src/oncall/pipeline/history.py`,
  `.github/workflows/pipeline.yml`, `.github/workflows/drill.yml`). The agent is the frozen v6 from the
  evaluation: same prompt, graph and caps (at most 20 model turns, 3 sandbox runs and 1,200 seconds
  per incident), same model.
- **Dates:** day 1 is Monday 30 November 2026 (2026-11-30), day 30 is Tuesday 29 December 2026: the
  30 scheduled daily runs from 30 November to 29 December, scheduled at 06:17 UTC. Machine-readable
  copy: `src/oncall/live/trial_plan.toml`.
- **Which day a run belongs to.** GitHub starts scheduled runs late (before the trial, 9 to 11
  hours). A scheduled run belongs to the day of its slot: the latest 06:17 UTC (03:17 UTC for a
  drill) at or before GitHub created the run. A late run of 29 November that starts on 30 November
  is a 29 November run: outside the trial, not counted, and the agent is not run.
- **Registration guard.** Nothing scheduled goes ahead, and nothing is counted as a trial run,
  unless this file is committed on main with day 1 equal to the plan's start date. The repository
  variable `LIVE_TRIAL` must also be `on`.
- **Results are published whatever they are,** on the scoreboard and in `results/live/`, including a
  month with nothing to show.

## What happens

1. **Real failures.** When a scheduled daily run's pipeline fails (a step fails or a health check
   fails), the workflow replays that run in an incident sandbox: the pages the run fetched and the
   fetch errors it got become the sandbox's simulated web, on a copy of main. If the failure
   reproduces there, the frozen agent runs on it.
   - A fix whose patched sandbox run passes every health check becomes a pull request into main
     from an `agent/*` branch.
   - An escalation becomes a GitHub issue labelled `agent-escalation`.
   - Nothing is merged, approved or closed by the agent or the runner. The owner reviews.
2. **At most one agent run per day and one open agent pull request at a time.** A trigger that
   arrives while an agent pull request is open, or after the agent already ran that day, is skipped
   and recorded as skipped.
3. **Weekly drills.** On each drill date a tuning case is injected into a copy of the pipeline (an
   incident sandbox, never the real index), the agent runs, and its session is scored by the
   evaluation scorer, including hidden verification, in a separate job after the session has ended.
   A fix becomes a pull request labelled `drill` into a `drill/*` branch (never main); an escalation
   becomes an issue labelled `agent-escalation` and `drill`. The text says "drill N", not the case.

   | Drill | Date (Wednesday) | Tuning case | Expected action |
   |---|---|---|---|
   | 1 | 2 December 2026 | dim-02-dim-bumped-768 | fix |
   | 2 | 9 December 2026 | html-01-duckdb-redirect-stubs | fix |
   | 3 | 16 December 2026 | ret-02-embed-tail | fix |
   | 4 | 23 December 2026 | outage-03-trafilatura-robots-503 | escalate |

   Chosen by a rule, not by past results: the lowest-numbered tuning case of each fix category in the
   tuning set (embedding dimension, HTML structure, retrieval quality), then the lowest-numbered
   tuning upstream-outage case. The tuning set is the one the prompt was developed on, so drill
   results are optimistic. Drills are reported apart from real failures and from the evaluation
   numbers.

## What is counted

From the run history (`results/pipeline/history.jsonl`), the records (`results/live/`) and the owner's
review verdicts (`results/live/reviews.toml`):

- **Scheduled daily runs** in the window, out of 30. A day with no scheduled run is **missed**. A run
  that starts more than 60 minutes after 06:17 UTC is **late**; the median lateness is reported.
  (Before the trial, scheduled runs started 9 to 11 hours late.)
- **Real failures:** scheduled runs whose pipeline failed. A job that failed before the pipeline
  started is counted separately, not as a real failure.
- **Agent triggers:** real failures that reached the agent workflow, split into: agent ran, skipped
  (open pull request, or already ran that day), and did not reproduce in the sandbox.
- **Pull requests opened** and **issues opened**.
- **Review verdict** on each pull request and issue: correct, wrong, partly correct, or not a fix.
- **Wrong fixes:** pull requests the owner's review judged wrong. Real failures have no hidden
  verification, so the review is the only judge of a real fix.
- **Turn caps** (and other caps), from the agent's outcome.
- **Gateway failures,** counted in their own column (below).
- For drills: the scorer's outcome (fixed, wrong fix, correct escalation and so on) and the review
  verdict, per drill.

## Gateway errors

Every model request is retried up to 4 times on HTTP 429, 5xx, connection errors and timeouts. If the
session still ends as a provider failure (`infra_error`), the whole incident is rebuilt and re-run after
10 minutes, then after 30. Each attempt is written to `attempts.jsonl` with its start and end times, the
HTTP statuses of its retried requests and its final error. If all 3 attempts fail, the trigger is a
**gateway failure**: counted in its own column, never as an agent outcome, a turn cap or a missed run.

## Stated in advance

- **A quiet month is a valid result.** Every scheduled daily run before the trial had a successful
  pipeline. A month with 0 real
  triggers is reported as that: the trial then shows the drills and the wiring, not the agent on real
  failures.
- **The retrieval monitor does not run daily,** so a search-quality drop alone will not trigger the
  agent. Only a failed pipeline step or a failed health check does.
- **Review delay is recorded and not counted against the agent.** The trial runs over the holidays.
- **If the gateway withdraws the model,** the trial ends early on that day and says so. There is no
  model swap.
- **Limits of the replay.** The sandbox's repository is main's content with a short synthetic history,
  so a real culprit commit is not shown to the agent as a commit. A failure that depends on the
  runner's environment rather than on the pages or the repository (for example a model download) does
  not reproduce; it is recorded as "did not reproduce in the sandbox" and the agent is not run.
- **Dry runs** (manual runs before day 1) are recorded under `results/live/dry-run/` and never counted.

## Dry run before day 1

On 29 November 2026 the real path and drills 1 and 4 were run by hand, end to end on GitHub Actions.
These runs are **not counted** in any trial number.

- **Real path:** a manual daily run with the trafilatura docs host blocked on the runner on purpose,
  so its fetches failed. The replay reproduced that failure in the agent's sandbox (bronze step,
  `source_unavailable`), and the agent escalated it as an upstream outage.
  [Record](../results/live/dry-run/2026-11-29-real-46225914523/record.json).
- **Drill 1:** the agent's fix was scored fixed by the evaluation scorer, including hidden
  verification, and opened as a pull request into a `drill/*` branch.
  [Record](../results/live/dry-run/2026-11-29-drill-1-46227771001/record.json).
- **Drill 4:** scored as a correct escalation and opened as an issue.
  [Record](../results/live/dry-run/2026-11-29-drill-4-46228144343/record.json).

Earlier attempts on the same day reached the agent but did not post, because the runner's own posting
step had faults that were then fixed: a privacy-scan false positive on public page URLs, the case id
carried in the pull request inputs, and a body-file path. Their records are kept beside these:
[real](../results/live/dry-run/2026-11-29-real-46225383335/record.json),
[drill 1](../results/live/dry-run/2026-11-29-drill-1-46226459806/record.json),
[drill 1](../results/live/dry-run/2026-11-29-drill-1-46227142521/record.json).

## Public wording

From the commit of this file, the README and the daily diagram say that a 30-day live trial runs
from 30 November to 29 December 2026, with the counts on the scoreboard. The scoreboard's "Live
trial" section and its limit wording appear on their own from day 1, read from this file and the
plan; no manual step is needed on day 1.
