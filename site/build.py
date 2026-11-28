"""Build site/index.html, the scoreboard, from the committed results files. Every number on the page
is read or counted here from those files; the page has no other source of numbers.

    uv run python site/build.py

Inputs:
- results/agent/final-*/ (latest): run.json, final_summary.json, trial-*/<case>.json
- the run it supersedes (named by run.json "supersedes"): final_summary.json and transcripts, for the
  leak section only
- results/pipeline/history.jsonl (the daily workflow's run history)
- results/demo/live-*/outcome.json (the live-mode demo pull request; not part of any metric)
"""

from __future__ import annotations

import html
import json
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = "https://github.com/DheerajPiduru52/rag-oncall-agent"
PROTOCOL_ANCHOR = "contamination-and-the-clean-re-run-added-2026-11-28-before-any-clean-run"
OUT = ROOT / "site" / "index.html"

TYPE_ORDER = ["html_structure_change", "embedding_dimension_mismatch", "retrieval_quality_drop",
              "upstream_outage", "corrupted_source", "chunking_config"]
TYPE_NAME = {"html_structure_change": "HTML structure change", "embedding_dimension_mismatch": "Embedding size mismatch",
             "retrieval_quality_drop": "Retrieval quality drop", "upstream_outage": "Upstream outage",
             "corrupted_source": "Corrupted source", "chunking_config": "Chunking config (held-out)"}
CORRECT = {"fix": "fixed", "escalate": "correct_escalation"}
# outcome -> bar segment
SEGMENT = {"fixed": "ok", "correct_escalation": "ok", "handoff": "handoff", "unneeded_escalation": "miss",
           "invalid_output": "miss", "cap_reached": "miss", "wrong_fix": "wrong"}
SEG_LABEL = {"ok": "Correct (fixed or rightly escalated)", "handoff": "Handed to a human",
             "miss": "Other miss (unneeded escalation, invalid report, turn cap)", "wrong": "Wrong fix"}
OUTCOME_WORDS = {"fixed": "fixed", "correct_escalation": "escalated correctly", "handoff": "handed off",
                 "unneeded_escalation": "escalated (not needed)", "invalid_output": "invalid report",
                 "cap_reached": "turn cap", "wrong_fix": "WRONG FIX"}

e = html.escape


def num(x: float | None, d: int = 1) -> str:
    if x is None:
        return "–"
    s = f"{x:,.{d}f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def load() -> dict:
    finals = sorted((ROOT / "results" / "agent").glob("final-*"))
    final = finals[-1]
    run = json.loads((final / "run.json").read_text(encoding="utf-8"))
    summary = json.loads((final / "final_summary.json").read_text(encoding="utf-8"))
    cases = load_cases(final)
    old = None
    if run.get("supersedes"):
        for f in finals[:-1]:
            r = json.loads((f / "run.json").read_text(encoding="utf-8"))
            if r["tag"] == run["supersedes"]["tag"] and r["code_commit"] == run["supersedes"]["code_commit"]:
                old = {"final": f, "run": r, "summary": json.loads((f / "final_summary.json").read_text(encoding="utf-8")),
                       "cases": load_cases(f)}
    hist_file = ROOT / "results" / "pipeline" / "history.jsonl"
    history = [json.loads(x) for x in hist_file.read_text(encoding="utf-8").splitlines() if x.strip()]
    demo = []
    for f in sorted((ROOT / "results" / "demo").glob("live-*/outcome.json")):
        o = json.loads(f.read_text(encoding="utf-8"))
        if o.get("pull_request"):
            demo.append(o)
    return {"final": final, "run": run, "summary": summary, "cases": cases, "history": history, "demo": demo,
            "superseded": old}


def load_cases(final: Path) -> list[dict]:
    return [json.loads(f.read_text(encoding="utf-8")) for f in sorted(final.glob("trial-*/*.json"))
            if f.name != "summary.json"]


def read_protocol(c: dict) -> bool:
    """Did this incident's agent get PROTOCOL.md's content back from a read_file call?"""
    a = c["agent"]
    res = {m.get("tool_call_id"): m.get("content") or "" for m in a.get("transcript", []) if m.get("role") == "tool"}
    for t in a.get("tool_calls", []):
        if t["name"] == "read_file" and "PROTOCOL.md" in str((t.get("args") or {}).get("path", "")):
            body = res.get(t["id"], "")
            body = body.split("\n", 1)[-1] if body.startswith("[ref") else body
            try:
                j = json.loads(body)
            except ValueError:
                j = None
            if not (isinstance(j, dict) and "error" in j):
                return True
    return False


def count_metric(m: dict) -> tuple[str, str, str]:
    """(mean count, 'of n', range) for a count-style metric of final_summary.json."""
    n = m["n_per_trial"][0]
    return num(m["mean_count"]), f"of {n}", f"{m['min_count']}–{m['max_count']}" if m["min_count"] != m["max_count"] \
        else f"{m['min_count']} in every trial"


def build(d: dict) -> str:
    s, run, cases = d["summary"]["by_set"], d["run"], d["cases"]
    trials = run["trials"]
    n_inc = len(cases)
    wrong = sum(c["outcome"] == "wrong_fix" for c in cases)
    n_cases = {k: len(v) for k, v in run["cases"].items()}
    val, tun = s["validation"], s["tuning"]
    vfix, vdiag = val["fix_rate"], val["diagnosis_accuracy"]

    # ---- per failure type, per set
    by_type: dict[str, dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))
    case_ids: dict[str, dict[str, set]] = defaultdict(lambda: defaultdict(set))
    for c in cases:
        by_type[c["category"]][c["split"]][SEGMENT.get(c["outcome"], "miss")] += 1
        case_ids[c["category"]][c["split"]].add(c["case_id"])

    # ---- per case, across trials (for the "weakest cases" list)
    per_case: dict[str, list] = defaultdict(list)
    meta_case = {}
    for c in sorted(cases, key=lambda c: c["trial"]):
        per_case[c["case_id"]].append(c["outcome"])
        meta_case[c["case_id"]] = c
    weak = [(cid, outs) for cid, outs in per_case.items()
            if any(o != CORRECT[meta_case[cid]["expected_action"]] for o in outs)]
    weak.sort(key=lambda x: (-sum(o != CORRECT[meta_case[x[0]]["expected_action"]] for o in x[1]), x[0]))

    # ---- time per incident (wall clock), from the per-incident files
    secs = defaultdict(list)
    for c in cases:
        if c.get("incident_seconds") is not None:
            secs[c["split"]].append(c["incident_seconds"])

    def tile(label: str, value: str, unit: str, sub: str, cls: str = "") -> str:
        return (f'<div class="tile {cls}"><div class="tlabel">{e(label)}</div>'
                f'<div class="tvalue">{e(value)}<span class="tunit"> {e(unit)}</span></div>'
                f'<div class="tsub">{e(sub)}</div></div>')

    vf = count_metric(vfix)
    vd = count_metric(vdiag)
    wrong_cases = [c for c in cases if c["outcome"] == "wrong_fix"]
    caught = [c for c in wrong_cases if (c.get("verification") or {}).get("visible_passed")
              and ((c.get("verification") or {}).get("hidden") or {}).get("passed") is False]
    where = "; ".join(f"{c['case_id']}, trial {c['trial']}" for c in wrong_cases)
    if not wrong_cases:
        wsub = "No patch passed the visible checks and then failed hidden verification."
    elif len(caught) == len(wrong_cases):
        wsub = (f"caught by hidden verification: the patch passed every visible check, then failed the held-back "
                f"query set the agent never sees ({where}). Counted over all {sum(n_cases.values())} cases × "
                f"{trials} trials.")
    else:
        wsub = f"{where}. Counted over all {sum(n_cases.values())} cases × {trials} trials."
    tiles = "".join([
        tile("Validation fix rate", vf[0], vf[1],
             f"{num(vfix['mean'] * 100, 0)}% mean of {trials} trials; per trial {vf[2]} of {vfix['n_per_trial'][0]}. "
             f"Fix cases the agent repaired and verified."),
        tile("Diagnosis accuracy (validation)", vd[0], vd[1],
             f"{num(vdiag['mean'] * 100, 0)}% mean; per trial {vd[2]} of {vdiag['n_per_trial'][0]}. "
             f"Right failure category named."),
        tile("Wrong fixes", str(wrong), f"in {n_inc:,} runs", wsub, "hero bad" if wrong else "hero"),
    ])

    limits = [
        "This is a demo on the owner's own pipeline. The failures are injected on purpose by a harness in the repo, "
        "so the agent is scored on problems its author designed, not on real production incidents.",
        f"The sets are small: {n_cases['validation']} validation cases, {n_cases['tuning']} tuning cases and "
        f"{n_cases['heldout']} held-out cases, each run {trials} times. One case changes a rate by several points.",
        "Tuning is the set the prompt was developed on, so its numbers are optimistic. The agent was not run on the "
        "validation or held-out cases until the final runs. The held-out cases are a single failure type and are "
        "shown as counts only.",
        "The agent was developed and selected on runs where the evaluation protocol was readable inside its "
        "sandbox. The leak is fixed and the final evaluation was re-run clean, but tuning and selection were not "
        "repeated. See \u201cEvaluation leak found and fixed\u201d below.",
        f"One model ({run['model']}) through a third-party gateway. Other models were not measured.",
        "The agent never merges anything. A fix is a proposal for a human to review.",
        "Patched code runs in a separate process on a copy of the repo, not in a container or VM.",
    ]

    # ---- sets table
    def row(label: str, key: str, note: str = "") -> str:
        cells = []
        for st in (tun, val):
            m = st[key]
            if "mean_count" in m:
                mc, of, rg = count_metric(m)
                cells.append(f"<td><b>{mc}</b> {of}<br><span class=rng>{'range ' if '–' in rg else ''}{rg}</span></td>")
            else:
                rng = f"{num(m['min'])}–{num(m['max'])}" if m["min"] != m["max"] else f"{num(m['min'])} in every trial"
                cells.append(f"<td><b>{num(m['mean'])}</b><br><span class=rng>{'range ' if '–' in rng else ''}{rng}</span></td>")
        return f"<tr><th scope=row>{e(label)}{(' <span class=note>' + e(note) + '</span>') if note else ''}</th>{''.join(cells)}</tr>"

    sets_rows = "".join([
        row("Wrong fixes", "wrong_fix_rate"),
        row("Diagnosis accuracy", "diagnosis_accuracy"),
        row("Fixed", "fix_rate", "of fix cases"),
        row("Correct escalations", "correct_escalation_rate", "of escalate cases"),
        row("Handed to a human", "handoff_rate", "of fix cases"),
        row("Unneeded escalations", "unneeded_escalation_rate", "of fix cases"),
        row("Fixed with a wrong diagnosis", "fixed_with_wrong_diagnosis"),
    ])
    invalid = {st: [sum(1 for c in cases if c["split"] == st and c["trial"] == t and c["outcome"] == "invalid_output")
                    for t in range(1, trials + 1)] for st in ("tuning", "validation")}
    inv_cells = "".join(f"<td><b>{num(statistics.mean(v))}</b><br><span class=rng>range {min(v)}–{max(v)}</span></td>"
                        for v in (invalid["tuning"], invalid["validation"]))
    sets_rows += f"<tr><th scope=row>Invalid reports <span class=note>counted from the incident files</span></th>{inv_cells}</tr>"

    ho, ho6 = s["heldout"], s["heldout_excluding_chunk07"]
    held = (f"<p><b>All {n_cases['heldout']} cases:</b> fixed {', '.join(ho['fix_rate']['counts_per_trial'])} "
            f"(trials 1, 2, 3). Diagnosis right {', '.join(ho['diagnosis_accuracy']['counts_per_trial'])}. "
            f"Wrong fixes {', '.join(ho['wrong_fix_rate']['counts_per_trial'])}.</p>"
            f"<p><b>The {ho6['fix_rate']['n_per_trial'][0]} excluding chunk-07</b> (pre-registered): fixed "
            f"{', '.join(ho6['fix_rate']['counts_per_trial'])}.</p>"
            f"<p class=muted>Too few cases, all of one failure type, to support a rate. It shows only that the agent "
            f"handled a type it was not tuned on.</p>")

    # ---- per-type bars
    type_html = []
    for t in TYPE_ORDER:
        if t not in by_type:
            continue
        for st in ("tuning", "validation", "heldout"):
            cnt = by_type[t].get(st)
            if not cnt:
                continue
            total = sum(cnt.values())
            segs = "".join(
                f'<span class="seg s-{k}" style="flex:{cnt[k]}" title="{e(SEG_LABEL[k])}: {cnt[k]} of {total}"></span>'
                for k in ("ok", "handoff", "miss", "wrong") if cnt[k])
            words = ", ".join(f"{cnt[k]} {lbl}" for k, lbl in
                              (("ok", "correct"), ("handoff", "handed off"), ("miss", "other miss"), ("wrong", "wrong fix"))
                              if cnt[k])
            ncase = len(case_ids[t][st])
            type_html.append(
                f'<div class="trow"><div class="tname"><b>{e(TYPE_NAME[t])}</b> <span class=muted>{st} · '
                f'{ncase} case{"s" if ncase != 1 else ""} × {trials}</span></div>'
                f'<div class="bar" role="img" aria-label="{e(words)}">{segs}</div>'
                f'<div class="twords">{e(words)} of {total}</div></div>')
    legend = "".join(f'<span class="lg"><span class="sw s-{k}"></span>{e(v)}</span>' for k, v in SEG_LABEL.items())

    weak_rows = "".join(
        f"<tr><td><code>{e(cid)}</code></td><td>{e(meta_case[cid]['split'])}</td>"
        f"<td>{e(' · '.join(OUTCOME_WORDS.get(o, o) for o in outs))}</td></tr>" for cid, outs in weak)

    # ---- cost
    def cost_row(st: str, label: str) -> str:
        b = s[st]
        tok = b["tokens_per_incident"]
        sec = secs[st]
        return (f"<tr><th scope=row>{e(label)}</th><td><b>{num(tok['mean']['mean'], 0)}</b><br><span class=rng>median "
                f"{num(tok['median']['mean'], 0)}</span></td><td><b>{num(statistics.median(sec), 0)} s</b><br>"
                f"<span class=rng>median wall clock</span></td><td><b>{num(b['median_time_to_patch_s']['mean'], 0)} s</b>"
                f"<br><span class=rng>range {num(b['median_time_to_patch_s']['min'], 0)}–"
                f"{num(b['median_time_to_patch_s']['max'], 0)}</span></td></tr>")
    cost_rows = cost_row("tuning", "Tuning") + cost_row("validation", "Validation") + cost_row("heldout", "Held-out")

    # ---- pipeline history
    hrows = []
    for h in reversed(d["history"]):
        trig = "daily" if h["event"] == "schedule" else "manual"
        if h["pipeline"] == "success":
            pipe = f'<span class="st ok">✓ succeeded</span>'
        elif h["pipeline"] == "not run":
            pipe = '<span class="st na">– did not run</span>'
        else:
            pipe = '<span class="st bad">✗ failed</span>'
        checks = f"{h['checks_passed']} of {h['checks_total']}" if h["checks_total"] else "–"
        job = '<span class="st ok">✓ passed</span>' if h["job"] == "success" else '<span class="st bad">✗ reported failed</span>'
        note = e(h["cause"] or "")
        cls = " class=hasnote" if note else ""
        hrows.append(f"<tr{cls}><td>{e(h['date'])}<br><span class=rng>{trig}</span></td><td>{pipe}</td><td>{checks}</td>"
                     f"<td>{job}</td></tr>" + (f"<tr class=noterow><td colspan=4 class=hnote>{note}</td></tr>" if note else ""))
    first = min((h["date"] for h in d["history"] if h["event"] == "schedule"), default="")

    # ---- evaluation leak: clean beside superseded
    leak = ""
    old = d.get("superseded")
    if old:
        so = old["summary"]["by_set"]
        read_old = sum(read_protocol(c) for c in old["cases"])
        read_new = sum(read_protocol(c) for c in cases)
        wrong_old = sum(c["outcome"] == "wrong_fix" for c in old["cases"])

        def cm(m: dict) -> str:
            mc, of, rg = count_metric(m)
            return f"<b>{mc}</b> {of}<br><span class=rng>{'range ' if '–' in rg else ''}{rg}</span>"

        def signed(x: float) -> str:
            return ("+" if x > 0 else "") + num(x)

        lrows = []
        for label, st, key in (("Validation fix rate", "validation", "fix_rate"),
                               ("Validation diagnosis accuracy", "validation", "diagnosis_accuracy"),
                               ("Tuning fix rate", "tuning", "fix_rate"),
                               ("Tuning diagnosis accuracy", "tuning", "diagnosis_accuracy")):
            diff = s[st][key]["mean_count"] - so[st][key]["mean_count"]
            lrows.append(f"<tr><th scope=row>{e(label)}</th><td>{cm(s[st][key])}</td><td>{cm(so[st][key])}</td>"
                         f"<td>{signed(diff)}</td></tr>")
        lrows.append(f"<tr><th scope=row>Wrong fixes, all runs</th><td><b>{wrong}</b> in {n_inc:,}</td>"
                     f"<td><b>{wrong_old}</b> in {len(old['cases']):,}</td><td>{signed(wrong - wrong_old)}</td></tr>")
        lrows.append(f"<tr><th scope=row>Held-out fixed, trials 1, 2, 3</th>"
                     f"<td>{e(', '.join(s['heldout']['fix_rate']['counts_per_trial']))}</td>"
                     f"<td>{e(', '.join(so['heldout']['fix_rate']['counts_per_trial']))}</td><td></td></tr>")
        lrows.append(f"<tr><th scope=row>Incidents where the agent read PROTOCOL.md</th><td><b>{read_new}</b> of "
                     f"{n_inc:,}</td><td><b>{read_old}</b> of {len(old['cases']):,}</td><td></td></tr>")
        url = f"{REPO}/blob/main/PROTOCOL.md#{PROTOCOL_ANCHOR}"
        leak = (f'<h2 id="leak">Evaluation leak found and fixed</h2><div class="card">'
                f"<p>In the first final run, the agent could read <code>PROTOCOL.md</code>, the evaluation protocol, "
                f"from inside its incident sandbox, and it did so in {read_old} of {len(old['cases']):,} incidents. "
                f"The sandbox is now built from an allowlist of the pipeline's own files, and the same agent, "
                f"unchanged, was run again. The clean run is the headline whatever its numbers. The first run stays "
                f'published, labelled superseded. <a href="{e(url)}">What leaked, how it was found, and the rules '
                f"for the re-run</a>.</p>"
                f'<div class="scroll"><table><thead><tr><th>metric</th><th>clean ({e(run["tag"])})</th>'
                f'<th>superseded ({e(old["run"]["tag"])})</th><th>change in mean</th></tr></thead>'
                f"<tbody>{''.join(lrows)}</tbody></table></div>"
                f"<p class=muted>Means over {trials} trials, with the lowest and highest trial. The agent, prompt "
                f"and graph are identical in both runs; only the sandbox changed.</p></div>")

    # ---- links
    pr = d["demo"][-1]["pull_request"] if d["demo"] else None
    def postmortem(name: str, text: str, what: str) -> str:
        if (ROOT / "docs" / name).exists():
            return f'<a href="{REPO}/blob/main/docs/{name}">{e(text)}</a> – {e(what)}'
        return f"{e(text)} (being written) – {e(what)}"

    links = [
        (f'<a href="{e(pr)}">The demo pull request</a>' if pr else "The demo pull request (none yet)") +
        " – the agent fixing an injected failure on a demo branch, awaiting human review. Not part of any metric.",
        postmortem("postmortem-html-04-wrong-fix.md", "Postmortem: html-04, the wrong fix",
                   "how a patch passed the visible checks and failed hidden verification."),
        postmortem("postmortem-html-01.md", "Postmortem: html-01", "the case the agent never fixed, trial by trial."),
        f'<a href="{REPO}/blob/main/PROTOCOL.md">PROTOCOL.md</a> – how the cases were split, tuned, frozen and scored.',
        f'<a href="{REPO}#readme">README</a> – how it works and how to reproduce every number here.',
    ]

    built_from = f"<code>{e(d['final'].relative_to(ROOT).as_posix())}</code>"
    if old:
        built_from += f" and the superseded <code>{e(old['final'].relative_to(ROOT).as_posix())}</code>"
    return TEMPLATE.format(
        tiles=tiles, limits="".join(f"<li>{e(x)}</li>" for x in limits),
        n_tun=n_cases["tuning"], n_val=n_cases["validation"], trials=trials, sets_rows=sets_rows, held=held,
        legend=legend, types="".join(type_html), weak_rows=weak_rows, cost_rows=cost_rows,
        hist_rows="".join(hrows), leak=leak, first=e(first), links="".join(f"<li>{x}</li>" for x in links),
        built_from=built_from, commit=e(run["code_commit"][:7]), tag=e(run["tag"]), model=e(run["model"]),
        n_inc=f"{n_inc:,}")


TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>On-call Agent Scoreboard</title>
<meta name="description" content="Results of an LLM on-call agent on injected failures in a small RAG ingestion pipeline. A demo, with its limits.">
<style>
:root {{
  --bg: #f7f7f5; --surface: #ffffff; --ink: #0b0b0b; --ink-2: #4a4a4a; --ink-3: #6b6b6b;
  --line: #e7e7e7; --axis: #c2c2c2; --accent: #1f5fbf;
  --good: #0aac23; --warn: #fbb315; --serious: #f18a59; --crit: #dc3c3d; --good-text: #006c10; --crit-text: #b3261e;
}}
@media (prefers-color-scheme: dark) {{
  :root:not([data-theme="light"]) {{
    --bg: #111111; --surface: #191919; --ink: #f2f2f2; --ink-2: #c8c8c8; --ink-3: #9a9a9a;
    --line: #303030; --axis: #474747; --accent: #7fb0ff; --good-text: #53c556; --crit-text: #ff8a80;
  }}
}}
:root[data-theme="dark"] {{
  --bg: #111111; --surface: #191919; --ink: #f2f2f2; --ink-2: #c8c8c8; --ink-3: #9a9a9a;
  --line: #303030; --axis: #474747; --accent: #7fb0ff; --good-text: #53c556; --crit-text: #ff8a80;
}}
* {{ box-sizing: border-box; }}
body {{ margin: 0; background: var(--bg); color: var(--ink); font: 16px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }}
main {{ max-width: 920px; margin: 0 auto; padding: 20px 16px 48px; }}
h1 {{ font-size: 1.5rem; line-height: 1.25; margin: 0 0 6px; }}
h2 {{ font-size: 1.15rem; margin: 36px 0 10px; }}
p {{ margin: 0 0 10px; }}
a {{ color: var(--accent); }}
.lede {{ color: var(--ink-2); margin-bottom: 16px; }}
.tiles {{ display: grid; grid-template-columns: 1fr; gap: 10px; }}
@media (min-width: 640px) {{ .tiles {{ grid-template-columns: repeat(3, 1fr); }} }}
.tile {{ background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: 12px 14px; }}
.tile.hero {{ border-left: 4px solid var(--good); }}
.tile.hero.bad {{ border-left-color: var(--crit); }}
.tlabel {{ font-size: .8rem; text-transform: uppercase; letter-spacing: .04em; color: var(--ink-3); }}
.tvalue {{ font-size: 2rem; font-weight: 700; line-height: 1.15; font-variant-numeric: tabular-nums; }}
.tunit {{ font-size: .95rem; font-weight: 500; color: var(--ink-2); }}
.tsub {{ font-size: .85rem; color: var(--ink-2); margin-top: 4px; }}
.limits {{ background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: 12px 14px; margin-top: 12px; }}
.limits h2 {{ margin: 0 0 6px; font-size: 1rem; }}
.limits ul {{ margin: 0; padding-left: 18px; }} .limits li {{ margin: 3px 0; font-size: .92rem; }}
.card {{ background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: 12px 14px; }}
.scroll {{ overflow-x: auto; -webkit-overflow-scrolling: touch; }}
table {{ border-collapse: collapse; width: 100%; font-size: .9rem; font-variant-numeric: tabular-nums; }}
th, td {{ text-align: left; vertical-align: top; padding: 8px 8px; border-bottom: 1px solid var(--line); }}
thead th {{ font-size: .78rem; text-transform: uppercase; letter-spacing: .04em; color: var(--ink-3); font-weight: 600; }}
th[scope=row] {{ font-weight: 500; }}
.rng, .note, .muted {{ color: var(--ink-3); font-size: .8rem; }}
.note {{ display: block; }}
.trow {{ padding: 8px 0; border-bottom: 1px solid var(--line); }}
.tname {{ font-size: .9rem; }}
.bar {{ display: flex; gap: 2px; height: 14px; margin: 6px 0 4px; }}
.seg {{ border-radius: 3px; min-width: 4px; }}
.s-ok {{ background: var(--good); }} .s-handoff {{ background: var(--warn); }} .s-miss {{ background: var(--serious); }} .s-wrong {{ background: var(--crit); }}
.twords {{ font-size: .8rem; color: var(--ink-2); }}
.legend {{ display: flex; flex-wrap: wrap; gap: 6px 14px; font-size: .8rem; color: var(--ink-2); margin-bottom: 4px; }}
.lg {{ display: inline-flex; align-items: center; gap: 6px; }} .sw {{ width: 12px; height: 12px; border-radius: 3px; display: inline-block; }}
.st {{ font-weight: 600; }} .st.ok {{ color: var(--good-text); }} .st.bad {{ color: var(--crit-text); }} .st.na {{ color: var(--ink-3); }}
.hnote {{ font-size: .8rem; color: var(--ink-2); padding-top: 0; }}
tr.hasnote td {{ border-bottom: 0; }}
code {{ font-size: .82rem; }}
ul.links {{ padding-left: 18px; }} ul.links li {{ margin: 6px 0; }}
footer {{ margin-top: 36px; font-size: .8rem; color: var(--ink-3); }}
</style>
</head>
<body>
<main>
<h1>On-call agent scoreboard</h1>
<p class="lede">An LLM agent that diagnoses failures injected into a small RAG ingestion pipeline, then proposes a tested fix for a human to review or escalates. These are its final results, {trials} trials per case, read from the committed results files.</p>

<div class="tiles">{tiles}</div>

<section class="limits" aria-labelledby="limits"><h2 id="limits">Limits, in plain words</h2><ul>{limits}</ul></section>

{leak}

<h2>Validation and tuning</h2>
<p class="muted">Mean over {trials} trials, with the lowest and highest trial. The sets are reported separately and never pooled.</p>
<div class="card scroll"><table>
<thead><tr><th>metric</th><th>tuning ({n_tun} cases)</th><th>validation ({n_val} cases)</th></tr></thead>
<tbody>{sets_rows}</tbody></table></div>

<h2>Held-out (counts only)</h2>
<div class="card">{held}</div>

<h2>By failure type</h2>
<div class="legend">{legend}</div>
<div class="card">{types}</div>
<h2>Cases not handled correctly in every trial</h2>
<div class="card scroll"><table><thead><tr><th>case</th><th>set</th><th>trials 1 · 2 · 3</th></tr></thead><tbody>{weak_rows}</tbody></table></div>

<h2>Tokens and time per incident</h2>
<p class="muted">Tokens: mean of the per-trial means, and the median. Wall clock: median over every incident. Time to patch: the median per trial, averaged, with its range.</p>
<div class="card scroll"><table>
<thead><tr><th>set</th><th>tokens per incident</th><th>time per incident</th><th>time to patch</th></tr></thead>
<tbody>{cost_rows}</tbody></table></div>

<h2>Daily pipeline</h2>
<p class="muted">Every run of the daily live workflow since the first scheduled run on {first}, newest first. The pipeline's result and the job's result are shown separately.</p>
<div class="card scroll"><table>
<thead><tr><th>date</th><th>pipeline</th><th>checks passed</th><th>job</th></tr></thead>
<tbody>{hist_rows}</tbody></table></div>

<h2>More</h2>
<ul class="links">{links}</ul>

<footer>Built from {built_from} (tag {tag}, commit {commit}, model {model}; {n_inc} incidents) and <code>results/pipeline/history.jsonl</code> by <code>site/build.py</code>.</footer>
</main>
</body>
</html>
"""


def main() -> int:
    OUT.write_text(build(load()), encoding="utf-8", newline="\n")
    print(OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
