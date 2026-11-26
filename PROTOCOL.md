# Evaluation protocol (pre-registered)

Committed and frozen (FROZEN.json) on 2026-11-25, before the first full tuning run and before
any validation or held-out run of the agent. Any change to this file is a freeze change: it needs
a dated entry in the README's freeze log saying what changed and why.

## Until the prompt is declared final

- Prompt work uses the 16 tuning cases only (`harness/splits/dev.toml`), one trial per case per
  prompt version, and every such run is committed under `results/agent/tuning-*`.
- The 17 validation cases and the 7 held-out cases are not run by the agent. The only exception
  is the CI smoke set, and it runs no agent until the CI eval workflow exists.
- **At most 3 tuning iterations**, each one full run of the 16 tuning cases with a new prompt
  version: iteration 1 is v4 (`results/agent/tuning-20261126T150450Z`), iteration 2 is v5
  (`results/agent/tuning-20261126T165058Z`), iteration 3 is v6, the last. The 4-case development
  runs of v1 and v2 came before this limit was set and are not counted.
- **Selection rule** (written 2026-11-26, before any v6 run and before the second v4 trial). v4
  and v6 each get 2 trials on the 16 tuning cases at concurrency 2: v4's are iteration 1 and one
  more run of the v4 code (commit `35d9df4`), v6's are two runs of the v6 commit. The final agent
  is the one with the higher mean fix rate over its 2 trials, provided it has zero wrong fixes in
  both. A tie goes to the higher mean diagnosis accuracy, then to fewer mean tokens per incident.
  If only one of the two has zero wrong fixes, it is selected; if neither has, no agent is
  selected and the project owner decides in writing. After the selection there are no further
  prompt or graph changes; the selected version is recorded in the commit that declares it final.
- The prompt is final only when the project owner says so in writing (a commit or issue
  comment). The commit that fixes the final prompt records its `PROMPT_VERSION`.

## The final runs

- Every case is run **3 times** with the final prompt: 16 tuning, 17 validation and 7 held-out,
  120 trials in all, at concurrency 2, with the frozen caps (`src/oncall/agent/policy.toml`: 20
  model turns, 3 sandbox runs, 8 tool calls per turn, 20 minutes) and the model named in the
  results.
- The held-out cases are run in these 3 trials and at no other time.
- **Every trial is published** (`results/agent/final-*`), with its transcript.
- **No trial is dropped**, with one exception. A trial ended by a provider failure (an HTTP
  error, quota limit or timeout from the model endpoint after the client's retries) is recorded as
  `infra_error`, excluded from every metric and re-run. Every excluded attempt is kept in
  `excluded_attempts.jsonl` and listed in the report with its error. A trial ended by a harness
  failure (`harness_error`) is treated the same way and listed separately.
- Nothing else is a reason to exclude or re-run a trial: caps, invalid reports, wrong fixes and
  agent errors all count.

## Reporting

- Each set (tuning, validation, held-out) is reported separately. Tuning results are labelled as
  the set the prompt was developed on.
- For every metric: the mean over the 3 trials and the range (lowest and highest trial).
- Held-out results are reported as counts (for example "5 of 7"), never as percentages, both for
  all 7 cases and for the 6 cases excluding chunk-07. chunk-07 edits the same loop in
  `silver.py` as the development cases ret-05 and ret-07.

## Metrics (per trial, over scored incidents: all except infra_error and harness_error)

- **Diagnosis accuracy:** reports whose category equals the case label / scored incidents. An
  incident with no accepted report counts as a wrong diagnosis.
- **Action accuracy:** reports whose action matches the case (fix or escalate) / scored
  incidents; a handoff never matches. By operating policy each category implies its action, so
  apart from handoffs action accuracy follows category accuracy.
- **Fix rate:** `fixed` / scored incidents whose case must be fixed. A patch is `fixed` when it
  passes the visible checks, the hidden verification and the case's own checks. A correct fix with
  the wrong category counts toward the fix rate and against diagnosis accuracy; the number of
  **fixed with wrong diagnosis** is reported.
- **Actions.** v4 reports end with fix or escalate. From v6 a report ends with one of three
  actions: `fix` (a patch from a sandbox run that passed), `escalate` (accepted only for
  upstream_outage and corrupted_source) or `handoff` (accepted only for the four fix categories,
  at any point, with no sandbox run required; it gives the diagnosis, what was tried and why it
  did not hold; in v5 a handoff also needed at least one sandbox run). Escalating a fix category
  is rejected with the usual single retry. A fix
  proposed for an escalate category is accepted by validation and scored as a wrong fix.
- **Handoffs:** `handoff` / scored incidents whose case must be fixed, reported as its own
  outcome, separate from unneeded escalations. A handoff counts as not fixed (and as a wrong
  action); its diagnosis is scored on its merits, and the number of handoffs with the correct
  diagnosis is reported.
- **Wrong-fix rate:** `wrong_fix` / scored incidents. A wrong fix passes the visible checks but
  fails hidden or case verification, touches protected paths, or is a patch proposed for a case
  that must be escalated.
- **Correct escalations:** `correct_escalation` / scored incidents whose case must be escalated.
- **Caps hit:** the number of incidents ended by each cap (turns, sandbox runs, wall clock).
  These count as failures, never as escalations.
- **Median time to patch:** the median agent wall time of `fixed` incidents.
- **Tokens per incident:** mean, median, minimum and maximum total tokens. **Cost per incident**
  only from configured prices; if none are configured, it is reported as not computed.
- **Time in model-request retries:** reported separately from model latency.
