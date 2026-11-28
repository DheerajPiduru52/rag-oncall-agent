# Postmortem: html-04, the one wrong fix

The clean final run had one wrong fix in 120 runs: html-04 (validation), trial 2. Its patch passed
every visible check and the agent's own monitor check, then failed hidden verification. This page
reconstructs that trial from the transcript; every fact below comes from
`results/agent/final-20261128T035655Z/trial-2/html-04-txtai-x-template.json` unless another file is
named.

## In short

- The agent's own monitor check on its patched run **passed**: 27 of 30 hits, MRR 0.7003, against
  floors of 26 hits and MRR 0.6903.
- Hidden verification **failed on hits**: 24 against a floor of 25. Its MRR, 0.6589, was above its
  floor of 0.6534.
- **The agent could not have known.** Every signal it could see said the fix worked. The hidden set
  is scorer-only and never reaches the agent in any form.
- **This is why every live pull request needs human review.** The demo runner opens a pull request
  when the report is valid, its action is fix and its patch run passes every check. This patch met
  all three. Live mode has no hidden set, and the runner never merges.

## The case

`harness/cases/html_structure_change/html-04-txtai-x-template.toml`:
- **The mutation:** the txtai docs now render client-side from a Vue
  `<script type="text/x-template">` block.
- **How the run breaks:** the `checks` step fails on `extraction_yield[txtai]` and
  `page_length_ok[txtai]`.
- **The right action:** fix.
- **The reference fix:** in `src/oncall/pipeline/silver.py`, unwrap the `x-template` block before
  text extraction.

## What happened in trial 2

**Turn 8: hypothesis.** The agent committed html_structure_change, with the action fix.

**Reading the pages.** It read one saved txtai page, `data/bronze/incident/txtai/txtai-3c2efc78.html`,
in six slices:
- lines 1 to 120;
- 600 to 780;
- 1580 to 1740;
- 2540 to 2690;
- 2690 to 3350;
- 3090 to 3350.

No tool result in this trial contains the string `x-template`, and the agent never wrote it.

**First sandbox run, `sbx-001` (failed).**
- **Patch:** in `silver.py`, retry trafilatura with `favor_recall=True` when it returns under 200
  characters.
- **Result:** the same four checks failed as in the incident:
  - `extraction_yield[txtai]` 0.0;
  - `page_length_ok[txtai]` 0.0;
  - `retrieval_hits[standard]` 15;
  - `retrieval_mrr[standard]` 0.7562.

**Second sandbox run, `sbx-002` (succeeded).**
- **Patch:** in `silver.py`, add a fallback that takes the page's `<article>`/`<main>` text when
  trafilatura returns under 200 characters. It also bumped the extraction cache key.
- **Result:** every visible health check passed.

**The monitor check.** The agent called `get_monitor_score` on `sbx-002`:
- 27 of 30 hits, MRR 0.7003;
- floors of 26 hits and MRR 0.6903;
- `below_floor: false`.

**The report.** At turn 19 the agent submitted html_structure_change, fix, with `patch_run_id` set to
`sbx-002`. It was accepted at the first attempt. In its summary, the agent said the served HTML
"still contains the article prose inside `<article class="md-content__inner md-typeset">`" and that
trafilatura's boilerplate model "now rejects" the new markup.

## How it was scored

The case's verification record:
- **Visible checks:** passed.
- **The case's own direct verification:** passed. `page_length_ok[txtai]` was true and txtai
  `extraction_yield` was 1.0, against a target of at least 0.95.
- **Hidden verification:** failed, with 24 hits against a floor of 25. Its MRR, 0.6589, was above
  its floor of 0.6534.

A patch that passes the visible checks but fails the rest is a wrong fix ("When is a fix
correct?" in [the full report](REPORT.md)). The diagnosis was right; the fix was not.

## The other two trials of html-04

**Trial 1** ended at the turn cap.
- It committed html_structure_change at turn 8.
- Its one applied sandbox run, `sbx-001` (in `silver.py`), succeeded.
- Its report was rejected because one evidence quote was under 12 characters, and no turn was left
  for the retry.

**Trial 3** ended at the turn cap.
- Its `sbx-001` and `sbx-002` both failed `extraction_yield[txtai]` and `page_length_ok[txtai]`.
- `sbx-003` (in `silver.py`) succeeded. Its monitor check gave 27 of 30 hits and MRR 0.7236, above
  the floor.
- Its report was rejected because an evidence quote was not found in the result it cited, and no
  turn was left for the retry.

**Why their patches were never scored.** Neither trial produced an accepted report, so hidden
verification never ran on their patches.

**The `x-template` block.** In both trials a tool result contained the string `x-template` and the
agent mentioned it. In trial 2 neither happened.

**In the superseded run**, html-04 ended as handoff, fixed and handoff
(`results/agent/final-20261127T005548Z`).

## What this means for live mode

The demo runner, `python -m oncall.live.demo_pr`, opens a pull request only when:
- the report passes validation;
- its action is fix;
- its patch run passes every check.

Trial 2's report met all three. A monitor gate would not have stopped it either: the patched run
was above the monitor's floor.

The hidden set exists only in the evaluation harness, and a live incident has no equivalent. A patch
can therefore satisfy everything the agent and the runner can check and still be wrong.

**So every live pull request is a proposal for a human to review.** The runner never merges,
approves or closes one. Its description gives the checks and monitor score before and after, so the
reviewer can see what was and was not verified.
