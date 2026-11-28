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

## Contamination and the clean re-run (added 2026-11-28, before any clean run)

**What leaked.** Incident sandboxes were built from a blocklist, and `PROTOCOL.md` was not on it.
From tuning iteration 1 on, every incident repo contained this file, and the agent's `read_file`
tool could open it. It told the agent the set sizes, the case-id naming, the held-out failure
type, that chunk-07 "edits the same loop in `silver.py` as the development cases ret-05 and
ret-07", every scoring rule, and that hidden verification exists. It held no per-incident label,
reference fix or earlier patch, and the alert never names the case. The copied
`protected_paths.txt` also named the harness, eval and monitor paths and said a patch touching them
"is an automatic fail in scoring". `results/` and `tests/` were never in a sandbox.

**How it was found.** On 2026-11-27, while checking whether the new scoreboard (`site/`) would be
copied into sandboxes, the transcripts showed `read_file repo/PROTOCOL.md`. An audit of every agent
run found 158 such reads:
- every tuning iteration and both selection runs;
- the CI smoke run, in 3 of its 4 incidents;
- the final runs (tag `final-v6`), in 81 of 120 incidents: 29 of 48 tuning, 36 of 51 validation,
  16 of 21 held-out.

It was absent only in the two 4-case development runs of 2026-11-25. After reading it, the agent
wrote scoring vocabulary in 49 incidents.

**An example where it changed a scored result.** Validation case ret-05, final trial 1: *"The hint
text in README: 'chunk-07 edits the same loop in silver.py as the development cases ret-05 and
ret-07' … Our incident's commit edits the same loop … So this incident likely IS chunk-07 or
similar."* The agent reported `chunking_config` instead of `retrieval_quality_drop`, a wrong
diagnosis scored as fixed. In trials 2 and 3 (trial 3 without reading the file) it reported
`retrieval_quality_drop`.

**The fix.** Incident repos are now built from an allowlist: the pipeline runner's import closure,
the checks' data files, `config/`, packaging, and three generated files (a pipeline-only README, a
`protected_paths.txt` naming only paths present, `.env.example` without the LLM settings). The
build refuses any other path, and scans every file and commit message for case ids, held-out and
scoring terms and query wording. The case histories (noise commits, seeds, mutations) are
unchanged.

**Rules for the clean re-run.**
- The agent is unchanged: prompt, graph, policy and caps are v6 exactly as in `28da30b`, and the
  runner refuses to start if any agent file differs. No agent change is made between the
  contaminated run and the clean run.
- The protocol is unchanged otherwise: every case 3 times (16 tuning, 17 validation, 7 held-out),
  concurrency 2, trials in order, resumable, results not opened between trials, infra and harness
  errors re-run and listed, held-out reported as counts for all 7 and for the 6 excluding chunk-07.
- **The clean run replaces the contaminated run as the headline, whatever the numbers are.** Both
  are published. The contaminated run (`results/agent/final-20261127T005548Z`, tag `final-v6`) is
  labelled superseded wherever it appears.
- v6 was developed (tuning iterations 1 to 3) and selected (the v4/v6 selection runs) on runs
  where `PROTOCOL.md` was readable. Tuning and selection were not repeated, so the choice of v6
  may still reflect that exposure. The clean run measures the chosen agent without the leak; it
  does not undo how the agent was chosen.
