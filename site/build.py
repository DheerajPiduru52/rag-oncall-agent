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
from datetime import UTC, datetime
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
TURN_CAP_LINK = '<a href="#term-turn-cap">turn cap</a>'
OUTCOME_WORDS = {"fixed": "fixed", "correct_escalation": "escalated correctly", "handoff": "handed off",
                 "unneeded_escalation": "escalated (not needed)", "invalid_output": "invalid report",
                 "cap_reached": "turn cap", "wrong_fix": "WRONG FIX"}

e = html.escape


def num(x: float | None, d: int = 1) -> str:
    if x is None:
        return "–"
    s = f"{x:,.{d}f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def HIDDEN_N() -> int:  # noqa: N802
    """How many hidden verification queries exist (counted, never read into the page)."""
    import tomllib
    return len(tomllib.loads((ROOT / "eval" / "hidden_queries.toml").read_text(encoding="utf-8"))["queries"])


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
    today = datetime.now(UTC).date()
    hist_file = ROOT / "results" / "pipeline" / "history.jsonl"
    history = [json.loads(x) for x in hist_file.read_text(encoding="utf-8").splitlines() if x.strip()]
    demo = []
    for f in sorted((ROOT / "results" / "demo").glob("live-*/outcome.json")):
        o = json.loads(f.read_text(encoding="utf-8"))
        if o.get("pull_request"):
            demo.append(o)
    return {"final": final, "run": run, "summary": summary, "cases": cases, "history": history, "demo": demo,
            "superseded": old, "trial": trial_summary(today)}


def trial_summary(today) -> dict:
    """The live trial's counts from results/live/ and the run history (src/oncall/live/records.py).
    "registered" is true only when docs/LIVE_TRIAL.md is committed and its start date has been reached,
    so a calendar date alone (say, after a failed dry run) never puts a trial on the page."""
    if str(ROOT / "src") not in sys.path:
        sys.path.insert(0, str(ROOT / "src"))
    from oncall.live.records import summary
    start = registered_start(ROOT)
    return summary(today, ROOT) | {"registered": start is not None and today >= start}


def registered_start(root: Path):
    """Day 1 as written in docs/LIVE_TRIAL.md at the committed HEAD ("day 1 is ... (YYYY-MM-DD)"), or None
    if the file is not committed or states no start date. An uncommitted draft does not count."""
    import re
    import subprocess
    from datetime import date
    try:
        r = subprocess.run(["git", "show", "HEAD:docs/LIVE_TRIAL.md"], cwd=root, capture_output=True,
                           text=True, encoding="utf-8", check=False)
    except OSError:
        return None
    m = re.search(r"day 1 is [^()\n]*\((\d{4}-\d{2}-\d{2})\)", r.stdout) if r.returncode == 0 else None
    return date.fromisoformat(m.group(1)) if m else None


def trial_section(t: dict) -> str:
    """Shown from day 1 of the trial on. Drills are listed apart from real failures."""
    def row(label: str, value: str, note: str = "") -> str:
        n = f' <span class=note>{e(note)}</span>' if note else ""
        return f"<tr><th scope=row>{e(label)}{n}</th><td>{value}</td></tr>"
    v = t["verdicts"]
    day = "finished" if t["finished"] else f"day {t['day']} of {t['scheduled_runs_planned']}"
    late = (f"{t['late_runs']} started more than {t['late_after_minutes']} minutes after the scheduled time"
            + (f" (median {t['late_minutes_median']} minutes late)" if t["late_minutes_median"] is not None else ""))
    rows = "".join([
        row("Scheduled daily runs", f"<b>{t['scheduled_runs']}</b> of {t['scheduled_runs_planned']}",
            f"missed so far: {t['missed_runs']}; {late}"),
        row("Real failures", f"<b>{t['real_failures']}</b>", "the pipeline itself failed (a step or a health check)"),
        row("Agent triggers", f"<b>{t['triggers']}</b>",
            f"agent finished a session {t['agent_runs']}; skipped {t['skipped']}; did not reproduce in the sandbox "
            f"{t['not_reproduced']}"),
        row("Gateway failures", f"<b>{t['gateway_failures']}</b>",
            "the model provider failed on all 3 attempts; not counted as agent outcomes"),
        row("Pull requests opened", f"<b>{t['prs_opened']}</b>",
            f"into main, from agent/* branches; blocked before posting (privacy scan or a failed push): {t['posts_blocked']}"),
        row("Issues opened (escalations)", f"<b>{t['issues_opened']}</b>"),
        row("Review verdicts", f"<b>{v['correct']}</b> correct, <b>{v['wrong']}</b> wrong, "
            f"<b>{v['partly_correct']}</b> partly correct, <b>{v['not_a_fix']}</b> not a fix",
            f"awaiting review: {t['awaiting_review']}"),
        row("Wrong fixes", f"<b>{t['wrong_fixes']}</b>", "pull requests the owner's review judged wrong"),
        row("Turn caps", f"<b>{t['turn_caps']}</b>", f"other caps: {t['other_caps']}"),
    ])
    drows = []
    for d in t["drills"]:
        r = d["record"]
        if r is None:
            drows.append(f"<tr><th scope=row>Drill {d['n']}</th><td>{e(d['date'])}</td><td>not run yet</td><td></td></tr>")
            continue
        score = (r.get("score") or {}).get("outcome") or r.get("outcome") or ""
        pub = r.get("published") or {}
        link = f'<a href="{e(pub["url"])}">{"pull request" if pub.get("type") == "pr" else "issue"}</a>' if pub.get("url") else ""
        verdict = (t["reviews"].get(pub.get("url")) or {}).get("verdict", "awaiting review" if link else "")
        drows.append(f"<tr><th scope=row>Drill {d['n']}</th><td>{e(r['date'])}</td><td>{e(str(score).replace('_', ' '))}</td>"
                     f"<td>{link}{(' · ' + e(verdict.replace('_', ' '))) if verdict else ''}</td></tr>")
    records_link = f'<a href="{REPO}/tree/main/results/live"><code>results/live/</code></a>'
    plan_link = f'<a href="{REPO}/blob/main/docs/LIVE_TRIAL.md">docs/LIVE_TRIAL.md</a>'
    return (f'<h2 id="trial">Live trial</h2>'
            f'<p class="muted">The agent is connected to the daily run for a 30-day trial, {e(t["start"])} to {e(t["end"])}: '
            f'{e(day)}. What is counted was fixed in advance in {plan_link}. Counts are read from {records_link} and the run '
            f'history. The retrieval monitor does not run daily, so a search-quality drop alone does not trigger the agent.</p>'
            f'<div class="card scroll" tabindex="0" role="region" aria-label="Live trial counts"><table>'
            f'<thead><tr><th>count</th><th>so far</th></tr></thead><tbody>{rows}</tbody></table></div>'
            f'<h3 class="sethead">Weekly drills</h3>'
            f'<p class="muted">A failure from the tuning set, injected into a copy of the pipeline and scored by the evaluation '
            f'scorer, including hidden verification. Reported apart from real failures and from the evaluation numbers.</p>'
            f'<div class="card scroll" tabindex="0" role="region" aria-label="Weekly drills"><table>'
            f'<thead><tr><th>drill</th><th>date</th><th>scored outcome</th><th>review</th></tr></thead>'
            f'<tbody>{"".join(drows)}</tbody></table></div>'
            f'<p class="top"><a href="#main">Back to top</a></p>')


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

    def tile(label_html: str, value: str, unit: str, sub_html: str) -> str:
        return (f'<div class="tile"><div class="tlabel">{label_html}</div>'
                f'<div class="tvalue">{e(value)}<span class="tunit"> {e(unit)}</span></div>'
                f'<div class="tsub">{sub_html}</div></div>')

    vf = count_metric(vfix)
    vd = count_metric(vdiag)
    wrong_cases = [c for c in cases if c["outcome"] == "wrong_fix"]
    caught = [c for c in wrong_cases if (c.get("verification") or {}).get("visible_passed")
              and ((c.get("verification") or {}).get("hidden") or {}).get("passed") is False]
    where = "; ".join(f"{c['case_id']}, trial {c['trial']}" for c in wrong_cases)
    hv = '<a href="#terms">hidden verification</a>'
    hb = '<a href="#terms">held-back query set</a>'
    if not wrong_cases:
        wsub = f"No patch passed the visible checks and then failed {hv}."
    elif len(caught) == len(wrong_cases):
        short = "; ".join(f"{'-'.join(c['case_id'].split('-')[:2])}, trial {c['trial']}" for c in caught)
        wsub = f"caught by {hv}; {e(short)}. Counted over all {sum(n_cases.values())} cases × {trials} trials."
    else:
        wsub = f"{e(where)}. Counted over all {sum(n_cases.values())} cases × {trials} trials."
    swatch = '<span class="sw s-wrong" aria-hidden="true"></span> ' if wrong else ""
    tiles = "".join([
        tile("Validation fix rate", vf[0], vf[1],
             e(f"{num(vfix['mean'] * 100, 0)}% mean of {trials} trials; per trial {vf[2]} of "
               f"{vfix['n_per_trial'][0]}. Fix cases the agent repaired and verified.")),
        tile("Diagnosis accuracy (validation)", vd[0], vd[1],
             e(f"{num(vdiag['mean'] * 100, 0)}% mean; per trial {vd[2]} of {vdiag['n_per_trial'][0]}. "
               f"Right failure category named.")),
        tile(f"{swatch}Wrong fixes", str(wrong), f"in {n_inc:,} runs", wsub),
    ])

    trial = d.get("trial") or {}
    trial_on = bool(trial.get("started")) and bool(trial.get("registered"))
    limits = [
        "This is a demo on the owner's own pipeline. The failures are injected on purpose by a harness in the repo, "
        "so the agent is scored on problems its author designed, not on real production incidents.",
        f"The sets are small: {n_cases['validation']} validation cases, {n_cases['tuning']} tuning cases and "
        f"{n_cases['heldout']} held-out cases, each run {trials} times. One case changes a rate by several points.",
        "Tuning is the set the prompt was developed on, so its numbers are optimistic. The agent was not run on the "
        "validation or held-out cases until the final runs. The held-out cases are a single failure type and are "
        "shown as counts only.",
        ("The agent was developed and selected on runs where the evaluation protocol was readable inside its "
         "sandbox. The leak is fixed and the final evaluation was re-run clean, but tuning and selection were not "
         "repeated. See ", '<a href="#leak">\u201cEvaluation leak found and fixed\u201d</a>', " below."),
        f"One model ({run['model']}) through a third-party gateway. Other models were not measured.",
        ("The agent is connected to the daily run for a 30-day trial started 7 December 2026. See ",
         '<a href="#trial">“Live trial”</a>', " below. Before that, live mode was demonstrated once, started by hand.")
        if trial_on else
        "The agent is not connected to the daily run yet. Live mode has been demonstrated once, started by hand.",
        "The agent never merges anything. A fix is a proposal for a human to review.",
        "Patched code runs in a separate process on a copy of the repo, not in a container or VM.",
    ]

    # ---- sets table
    set_labels = (f"tuning ({n_cases['tuning']} cases)", f"validation ({n_cases['validation']} cases)")

    def trials_line(counts: list[int], mean: float, n: int | None = None) -> str:
        of = f" of {n}" if n else ""
        return (f"<b>{', '.join(str(c) for c in counts)}</b>{of} across trials<br>"
                f"<span class=rng>mean {num(mean)}</span>")

    def per_trial(st: dict, key: str) -> list[int] | None:
        m = st[key]
        if "counts_per_trial" in m:
            return [int(c.split(" of ")[0]) for c in m["counts_per_trial"]]
        return m.get("per_trial")

    def row(label: str, key: str, note: str = "", rare: bool = False) -> str:
        cells = []
        for st, lab in zip((tun, val), set_labels):
            m = st[key]
            if rare:
                counts = per_trial(st, key)
                mean = m["mean_count"] if "mean_count" in m else m["mean"]
                v = trials_line(counts, mean, m["n_per_trial"][0] if "n_per_trial" in m else None)
            elif "mean_count" in m:
                mc, of, rg = count_metric(m)
                v = f"<b>{mc}</b> {of}<br><span class=rng>{'range ' if '–' in rg else ''}{rg}</span>"
            else:
                rng = f"{num(m['min'])}–{num(m['max'])}" if m["min"] != m["max"] else f"{num(m['min'])} in every trial"
                v = f"<b>{num(m['mean'])}</b><br><span class=rng>{'range ' if '–' in rng else ''}{rng}</span>"
            cells.append(f'<td data-label="{e(lab)}"><span class=v>{v}</span></td>')
        return f"<tr><th scope=row>{e(label)}{(' <span class=note>' + e(note) + '</span>') if note else ''}</th>{''.join(cells)}</tr>"

    sets_rows = "".join([
        row("Wrong fixes", "wrong_fix_rate", rare=True),
        row("Diagnosis accuracy", "diagnosis_accuracy"),
        row("Fixed", "fix_rate", "of fix cases"),
        row("Correct escalations", "correct_escalation_rate", "of escalate cases"),
        row("Handed to a human", "handoff_rate", "of fix cases"),
        row("Unneeded escalations", "unneeded_escalation_rate", "of fix cases"),
        row("Fixed with a wrong diagnosis", "fixed_with_wrong_diagnosis", rare=True),
    ])
    invalid = {st: [sum(1 for c in cases if c["split"] == st and c["trial"] == t and c["outcome"] == "invalid_output")
                    for t in range(1, trials + 1)] for st in ("tuning", "validation")}
    inv_cells = "".join(f'<td data-label="{e(lab)}"><span class=v>{trials_line(v, statistics.mean(v))}</span></td>'
                        for v, lab in zip((invalid["tuning"], invalid["validation"]), set_labels))
    sets_rows += f"<tr><th scope=row>Invalid reports <span class=note>counted from the incident files</span></th>{inv_cells}</tr>"

    ho, ho6 = s["heldout"], s["heldout_excluding_chunk07"]
    hrows_ho = "".join(
        f"<tr><th scope=row>Trial {t + 1}</th><td>{e(ho['fix_rate']['counts_per_trial'][t])}</td>"
        f"<td>{e(ho['diagnosis_accuracy']['counts_per_trial'][t])}</td>"
        f"<td>{e(ho['wrong_fix_rate']['counts_per_trial'][t])}</td>"
        f"<td>{e(ho6['fix_rate']['counts_per_trial'][t])}</td></tr>" for t in range(trials))
    held = (f'<div class="scroll" tabindex="0" role="region" aria-label="Held-out counts"><table class="counts"><thead><tr><th>trial</th><th>fixed (all {n_cases["heldout"]})</th>'
            f"<th>diagnosis right</th><th>wrong fixes</th>"
            f'<th>fixed, excl. <a href="#term-chunk-07">chunk-07</a>*</th></tr></thead>'
            f"<tbody>{hrows_ho}</tbody></table></div>"
            f"<p class=muted>* The {ho6['fix_rate']['n_per_trial'][0]} cases other than "
            f'<a href="#term-chunk-07">chunk-07</a>, a split '
            f"pre-registered in PROTOCOL.md.</p>"
            f"<p class=muted>Too few cases, all of one failure type, to support a rate. It shows only that the agent "
            f"handled a type it was not tuned on.</p>")

    # ---- per-type bars
    type_html = []
    set_head = {"tuning": "Tuning set", "validation": "Validation set", "heldout": "Held-out set"}
    for st in ("tuning", "validation", "heldout"):
        type_html.append(f'<h3 class="sethead">{set_head[st]}</h3>')
        for t in TYPE_ORDER:
            cnt = by_type.get(t, {}).get(st)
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
    legend = "".join(f'<span class="lg"><span class="sw s-{k}"></span>{e(v).replace("turn cap", TURN_CAP_LINK)}</span>'
                     for k, v in SEG_LABEL.items())

    weak_rows = "".join(
        f"<tr><td><code>{e(cid)}</code></td><td>{e(meta_case[cid]['split'])}</td>"
        f"<td>{e(' · '.join(OUTCOME_WORDS.get(o, o) for o in outs)).replace('turn cap', TURN_CAP_LINK)}</td></tr>"
        for cid, outs in weak)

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

        heads = (f"clean ({run['tag']})", f"superseded ({old['run']['tag']})", "change in mean")

        def lrow(label: str, a: str, b: str, c: str) -> str:
            cells = "".join(f'<td data-label="{e(h)}"><span class=v>{v}</span></td>' if v else '<td class="empty"></td>'
                            for h, v in zip(heads, (a, b, c)))
            return f"<tr><th scope=row>{e(label)}</th>{cells}</tr>"

        lrows = []
        for label, st, key in (("Validation fix rate", "validation", "fix_rate"),
                               ("Validation diagnosis accuracy", "validation", "diagnosis_accuracy"),
                               ("Tuning fix rate", "tuning", "fix_rate"),
                               ("Tuning diagnosis accuracy", "tuning", "diagnosis_accuracy")):
            diff = s[st][key]["mean_count"] - so[st][key]["mean_count"]
            lrows.append(lrow(label, cm(s[st][key]), cm(so[st][key]), signed(diff)))
        lrows.append(lrow("Wrong fixes, all runs", f"<b>{wrong}</b> in {n_inc:,}",
                          f"<b>{wrong_old}</b> in {len(old['cases']):,}", signed(wrong - wrong_old)))
        lrows.append(lrow("Held-out fixed, trials 1, 2, 3", e(", ".join(s["heldout"]["fix_rate"]["counts_per_trial"])),
                          e(", ".join(so["heldout"]["fix_rate"]["counts_per_trial"])), ""))
        lrows.append(lrow("Incidents where the agent read PROTOCOL.md", f"<b>{read_new}</b> of {n_inc:,}",
                          f"<b>{read_old}</b> of {len(old['cases']):,}", ""))
        url = f"{REPO}/blob/main/PROTOCOL.md#{PROTOCOL_ANCHOR}"
        leak = (f'<h2 id="leak">Evaluation leak found and fixed</h2><div class="card">'
                f"<p>In the first final run, the agent could read <code>PROTOCOL.md</code>, the evaluation protocol, "
                f"from inside its incident sandbox, and it did so in {read_old} of {len(old['cases']):,} incidents. "
                f"The sandbox is now built from an allowlist of the pipeline's own files, and the same agent, "
                f"unchanged, was run again. The clean run is the headline whatever its numbers. The first run stays "
                f'published, labelled superseded. <a href="{e(url)}">What leaked, how it was found, and the rules '
                f"for the re-run</a>.</p>"
                f'<div class="scroll" tabindex="0" role="region" aria-label="Clean and superseded runs">'
                f'<table class="stack"><thead><tr><th>metric</th><th>{e(heads[0])}</th>'
                f"<th>{e(heads[1])}</th><th>{e(heads[2])}</th></tr></thead>"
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
        f'<a href="{REPO}/blob/main/docs/REPORT.md">Full report</a> – every results table, the development '
        f"history and the complete limits.",
    ]

    def tree(path: Path) -> str:
        rel = path.relative_to(ROOT).as_posix()
        return f'<a href="{REPO}/tree/main/{e(rel)}"><code>{e(rel)}</code></a>'

    built_from = tree(d["final"])
    if old:
        built_from += f" and the superseded {tree(old['final'])}"
    history_link = f'<a href="{REPO}/blob/main/results/pipeline/history.jsonl"><code>results/pipeline/history.jsonl</code></a>'
    as_of = run["started_utc"][:10]
    as_of_time = run["started_utc"][11:16]
    max_turns = run["caps"]["max_turns"]
    hidden_n = HIDDEN_N()
    terms = (
        f'<dt>Hidden verification</dt><dd>After the agent proposes a fix, the scorer runs a separate set of '
        f"{hidden_n} search queries. A fix counts only if search quality on them stays within one query of the "
        f"healthy baseline.</dd>"
        f'<dt>Held-back query set</dt><dd>Those {hidden_n} queries. They are kept out of the agent\'s tools and '
        f"sandbox in every form, so it cannot tune a patch to pass them.</dd>"
        f'<dt id="term-turn-cap">Turn cap</dt><dd>The agent gets at most {max_turns} model turns per incident. An incident that '
        f"reaches the limit without an accepted report ends as a turn cap: not fixed and not escalated.</dd>"
        f'<dt id="term-chunk-07">chunk-07</dt><dd>One of the held-out cases. It changes the same piece of code as '
        f"two validation cases, so held-out results are also reported without it, as the protocol set in "
        f"advance.</dd>")
    nav = " · ".join([
        '<a href="#limits">Limits</a>', '<a href="#leak">Leak</a>',
        *(['<a href="#trial">Live trial</a>'] if trial_on else []), '<a href="#sets">Validation</a>',
        '<a href="#heldout">Held-out</a>', '<a href="#types">Failure types</a>', '<a href="#pipeline">Pipeline</a>',
        f'<a href="{REPO}/blob/main/PROTOCOL.md">PROTOCOL.md</a>',
        f'<a href="{REPO}/blob/main/docs/REPORT.md">Full report</a>'])
    return TEMPLATE.format(
        tiles=tiles, limits="".join(f"<li>{e(x)}</li>" if isinstance(x, str) else f"<li>{e(x[0])}{x[1]}{e(x[2])}</li>"
                                    for x in limits),
        n_tun=n_cases["tuning"], n_val=n_cases["validation"], trials=trials, sets_rows=sets_rows, held=held,
        legend=legend, types="".join(type_html), weak_rows=weak_rows, cost_rows=cost_rows,
        hist_rows="".join(hrows), leak=leak + (trial_section(trial) if trial_on else ""), first=e(first), links="".join(f"<li>{x}</li>" for x in links),
        built_from=built_from, commit=e(run["code_commit"][:7]), tag=e(run["tag"]), model=e(run["model"]),
        n_inc=f"{n_inc:,}", terms=terms, nav=nav, as_of=e(as_of), as_of_time=e(as_of_time),
        history_link=history_link, n_weak=len(weak), css=CSS)


CSS = r"""@font-face { font-family: 'Newsreader'; font-style: normal; font-weight: 400 700; font-display: swap; src: url(fonts/newsreader-latin-var.woff2) format('woff2'); }
@font-face { font-family: 'IBM Plex Sans'; font-style: normal; font-weight: 400 600; font-display: swap; src: url(fonts/ibm-plex-sans-latin-var.woff2) format('woff2'); }
@font-face { font-family: 'IBM Plex Mono'; font-style: normal; font-weight: 400; font-display: swap; src: url(fonts/ibm-plex-mono-latin-400.woff2) format('woff2'); }
/* The palette, type and rules of the pii-airlock report: light only, like the reference. */
:root {
  color-scheme: light;
  --paper: #f6f3ec; --paper-2: #ece7da; --ink: #16140f; --ink-2: #57524a; --rule: #cdc5b3;
  --bar: #121110; --leak: #b92d1a; --mark: #f3dc86;
  --serif: 'Newsreader', 'Iowan Old Style', 'Palatino Linotype', Georgia, serif;
  --sans: 'IBM Plex Sans', 'Segoe UI', system-ui, -apple-system, sans-serif;
  --mono: 'IBM Plex Mono', ui-monospace, Consolas, Menlo, monospace;
  --gut: clamp(20px, 5vw, 56px);
}
* { box-sizing: border-box; }
html { scroll-behavior: smooth; }
body { margin: 0; background: var(--paper); color: var(--ink); font: 400 1.0625rem/1.6 var(--serif);
  font-optical-sizing: auto; -webkit-font-smoothing: antialiased; text-rendering: optimizeLegibility; }
::selection { background: var(--bar); color: var(--paper); }
a { color: inherit; text-decoration-thickness: 1px; text-underline-offset: .2em; }
a:hover { text-decoration-thickness: 2px; }
:focus-visible { outline: 2px solid var(--ink); outline-offset: 3px; border-radius: 1px; }
.skip { position: absolute; left: -9999px; top: 0; background: var(--bar); color: var(--paper); padding: 8px 14px; font: 600 .875rem var(--sans); }
.skip:focus { left: 12px; top: 12px; z-index: 5; }
.mast { display: flex; justify-content: space-between; align-items: baseline; gap: 16px; flex-wrap: wrap;
  padding: 18px max(var(--gut), calc((100% - 1060px) / 2 + var(--gut))); border-bottom: 1px solid var(--ink); font: 400 .8125rem/1.3 var(--sans); }
.brand { display: flex; align-items: center; gap: 10px; font: 600 1.0625rem/1 var(--serif); letter-spacing: -.01em; text-decoration: none; }
.brand i { display: block; width: 34px; height: 13px; background: var(--bar); }
main { max-width: 1060px; margin: 0 auto; padding: 0 var(--gut) 96px; }
h1 { font: 500 clamp(2.1rem, 4.4vw, 3.5rem)/1.06 var(--serif); letter-spacing: -.022em; margin: 48px 0 0; text-wrap: balance; }
h2 { font: 600 clamp(1.35rem, 3vw, 1.6rem)/1.2 var(--serif); letter-spacing: -.012em; margin: clamp(48px, 8vw, 76px) 0 0; text-wrap: balance; }
h2[id], h3[id] { scroll-margin-top: 24px; }
p { margin: 14px 0 0; max-width: 68ch; text-wrap: pretty; }
b { font-weight: 600; }
.lede { font-size: 1.25rem; line-height: 1.5; max-width: 60ch; margin: 18px 0 0; }
.asof { font: 400 .875rem/1.5 var(--sans); color: var(--ink-2); margin: 14px 0 0; max-width: 74ch; }
.muted, .rng, .note { font: 400 .875rem/1.5 var(--sans); color: var(--ink-2); }
main > p.muted { margin-top: 12px; max-width: 74ch; }
.note { display: block; }
li, dd, .tsub { text-wrap: pretty; }
/* headline numbers */
.tiles { display: grid; grid-template-columns: 1fr; gap: 0 28px; margin-top: 32px; }
@media (min-width: 640px) { .tiles { grid-template-columns: repeat(3, 1fr); } }
.tile { border-top: 2px solid var(--ink); padding: 12px 0 18px; }
@media (max-width: 639px) { .tile + .tile { margin-top: 6px; } }
.tlabel { font: 600 .75rem/1.3 var(--sans); letter-spacing: .06em; text-transform: uppercase; color: var(--ink-2); }
.tvalue { font: 500 clamp(2.4rem, 5vw, 3.1rem)/1.05 var(--serif); letter-spacing: -.02em; margin-top: 8px; font-variant-numeric: tabular-nums lining-nums; }
.tunit { font: 400 .9375rem var(--sans); letter-spacing: 0; color: var(--ink-2); }
.tsub { font: 400 .875rem/1.5 var(--sans); color: var(--ink-2); margin-top: 8px; }
/* contents row */
nav.jump { font: 400 .875rem/2 var(--sans); margin: 28px 0 0; padding: 6px 0; border-top: 1px solid var(--rule); border-bottom: 1px solid var(--rule); color: var(--ink-2); }
nav.jump a { text-decoration: none; color: var(--ink-2); }
nav.jump a:hover { color: var(--ink); text-decoration: underline; }
@media (max-width: 639px) { nav.jump { padding: 0; } nav.jump a { display: inline-block; min-height: 44px; line-height: 44px; padding: 0 2px; } }
/* limits and terms: boxed, the most prominent element after the numbers */
.pair { display: grid; grid-template-columns: 1fr; gap: 16px 28px; align-items: start; margin-top: 28px; }
@media (min-width: 860px) { .pair { grid-template-columns: 3fr 2fr; } }
.limits { border: 1px solid var(--ink); padding: 16px 20px 18px; }
.limits h2 { margin: 0 0 4px; font-size: 1.35rem; }
.limits ul { margin: 0; padding-left: 1.1em; }
.limits li { margin: 8px 0 0; font: 400 .9375rem/1.55 var(--sans); max-width: 66ch; }
dl.terms { margin: 0; font: 400 .9375rem/1.55 var(--sans); }
dl.terms dt { font-weight: 600; margin-top: 10px; }
dl.terms dd { margin: 2px 0 0; color: var(--ink-2); }
/* tables and ruled blocks */
.card { margin-top: 22px; border-top: 2px solid var(--ink); border-bottom: 1px solid var(--ink); }
.card > p:last-child { padding-bottom: 14px; }
#leak + .card > p:last-child { padding-bottom: 0; }
#leak + .card { border: 1px solid var(--ink); border-top-width: 2px; padding: 4px 20px 18px; }
#leak + .card > p { font: 400 .9375rem/1.55 var(--sans); max-width: 74ch; }
.scroll { overflow-x: auto; -webkit-overflow-scrolling: touch; scrollbar-width: thin; scrollbar-color: var(--ink-2) var(--paper-2); }
.scroll:focus-visible { outline: 2px solid var(--ink); outline-offset: 2px; }
table { border-collapse: collapse; width: 100%; font: 400 .875rem/1.45 var(--sans); font-variant-numeric: tabular-nums lining-nums; }
th, td { text-align: left; vertical-align: top; padding: 9px 14px 9px 0; border-bottom: 1px solid var(--rule); }
th:last-child, td:last-child { padding-right: 0; }
thead th { font-size: .75rem; font-weight: 600; letter-spacing: .04em; text-transform: uppercase; color: var(--ink-2); vertical-align: bottom; }
tbody tr:last-child td, tbody tr:last-child th { border-bottom: 0; }
th[scope=row] { font-weight: 600; }
.rng, table.counts td, table.counts th[scope=row] { white-space: nowrap; }
[aria-label="Daily pipeline runs"] td:first-child:not(.hnote), [aria-label="Daily pipeline runs"] td:nth-child(2) .st { white-space: nowrap; }
@media (max-width: 639px) { [aria-label="Daily pipeline runs"] th, [aria-label="Daily pipeline runs"] td { padding-right: 10px; } }
.hnote { font-size: .8125rem; color: var(--ink-2); padding-top: 0; }
tr.hasnote td { border-bottom: 0; }
.st { font-weight: 600; }
.st.ok { color: var(--ink); } .st.bad { color: var(--leak); } .st.na { color: var(--ink-2); }
details.card > summary { cursor: pointer; padding: 11px 0; font: 600 .9375rem var(--sans); text-decoration: underline; text-decoration-thickness: 1px; text-underline-offset: .2em; }
details.card[open] > summary { border-bottom: 1px solid var(--rule); }
.swipe { display: none; font: 400 .8125rem var(--sans); color: var(--ink-2); margin: 8px 0 0; }
@media (max-width: 639px) {
  .swipe { display: block; }
  .swipe.narrow { display: none; }
  table.stack thead { display: none; }
  table.stack tr { display: block; padding: 10px 0; border-bottom: 1px solid var(--rule); }
  table.stack tbody tr:last-child { border-bottom: 0; }
  table.stack th[scope=row] { display: block; padding: 0 0 4px; border: 0; }
  table.stack td { display: flex; justify-content: space-between; gap: 12px; padding: 2px 0; border: 0; }
  table.stack td::before { content: attr(data-label); color: var(--ink-2); font-size: .8125rem; }
  table.stack td .v { text-align: right; }
  table.stack td.empty { display: none; }
  #leak + .card { padding: 4px 16px 16px; }
  .limits { padding: 14px 16px 16px; }
}
@media (max-width: 379px) { .swipe.narrow { display: block; } }
/* failure types: one bar per type, squared like the reference's stacks */
h3.sethead { font: 600 1.125rem/1.3 var(--serif); margin: 22px 0 0; }
h3.sethead:first-child { margin-top: 14px; }
.trow { padding: 12px 0; border-bottom: 1px solid var(--rule); }
.card > .trow:last-child { border-bottom: 0; }
.tname { font: 400 .9375rem/1.4 var(--sans); }
.tname .muted { font-size: .8125rem; }
.bar { display: flex; gap: 2px; height: 18px; margin: 8px 0 6px; background: var(--paper-2); }
.seg { min-width: 4px; }
.s-ok { background: var(--bar); }
.s-wrong { background: var(--leak); }
.s-handoff { background: var(--mark); box-shadow: inset 0 0 0 1px var(--ink-2); }
.s-miss { background: repeating-linear-gradient(135deg, var(--ink-2) 0 1.5px, var(--paper-2) 1.5px 5px); box-shadow: inset 0 0 0 1px var(--ink-2); }
.twords { font: 400 .8125rem/1.45 var(--sans); color: var(--ink-2); }
.legend { display: flex; flex-wrap: wrap; gap: 8px 26px; margin: 14px 0 0; font: 400 .8125rem/1.4 var(--sans); color: var(--ink-2); }
.lg { display: inline-block; }
.sw { display: inline-block; width: 22px; height: 12px; vertical-align: -1px; }
.lg .sw { margin-right: 8px; }
.tlabel .sw { width: 12px; height: 12px; vertical-align: -1px; }
code { font: 400 .8125rem var(--mono); }
p.top { margin: 18px 0 0; font: 400 .8125rem var(--sans); }
p.top a { color: var(--ink-2); }
@media (max-width: 639px) { p.top a { display: inline-block; min-height: 44px; line-height: 44px; } }
ul.links { padding-left: 1.1em; margin: 14px 0 0; max-width: 74ch; }
ul.links li { margin: 8px 0; font: 400 .9375rem/1.55 var(--sans); }
footer { margin: 72px 0 0; padding-top: 16px; border-top: 1px solid var(--ink); font: 400 .8125rem/1.5 var(--sans); color: var(--ink-2); }
footer p { max-width: none; margin-top: 8px; }
@media (prefers-reduced-motion: reduce) { html { scroll-behavior: auto; } }
@media print { .skip, nav.jump, p.top { display: none; } body { background: #fff; } }
"""


TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>On-call Agent Scoreboard</title>
<meta name="description" content="Results of an LLM on-call agent on injected failures in a small RAG ingestion pipeline. A demo, with its limits.">
<style>
{css}</style>
</head>
<body>
<a class="skip" href="#results">Skip to the results</a>
<header class="mast"><a class="brand" href="#main"><i aria-hidden="true"></i>rag-oncall-agent</a></header>
<main id="main">
<h1>On-call agent scoreboard</h1>
<p class="lede">An LLM agent that diagnoses failures injected into a small RAG pipeline, then proposes a tested fix for human review or escalates.</p>
<p class="asof">Final results, {trials} trials per case, read from the committed results files. As of the run started {as_of} at {as_of_time} UTC.</p>

<div class="tiles" id="results">{tiles}</div>

<nav class="jump" aria-label="On this page">{nav}</nav>

<div class="pair">
<section class="limits" aria-labelledby="limits"><h2 id="limits">Limits, in plain words</h2><ul>{limits}</ul></section>
<section class="limits" aria-labelledby="terms"><h2 id="terms">Terms</h2><dl class="terms">{terms}</dl></section>
</div>

{leak}
<p class="top"><a href="#main">Back to top</a></p>
<h2 id="sets">Validation and tuning</h2>
<p class="muted">Mean over {trials} trials, with the lowest and highest trial. The sets are reported separately and never pooled.</p>
<div class="card scroll" tabindex="0" role="region" aria-label="Validation and tuning results"><table class="stack">
<thead><tr><th>metric</th><th>tuning ({n_tun} cases)</th><th>validation ({n_val} cases)</th></tr></thead>
<tbody>{sets_rows}</tbody></table></div>

<p class="top"><a href="#main">Back to top</a></p>
<h2 id="heldout">Held-out (counts only)</h2>
<div class="card">{held}</div>

<p class="top"><a href="#main">Back to top</a></p>
<h2 id="types">By failure type</h2>
<div class="legend">{legend}</div>
<div class="card">{types}</div>
<p class="top"><a href="#main">Back to top</a></p>
<h2 id="weak">Cases not handled correctly in every trial</h2>
<details class="card"><summary>Show the {n_weak} cases</summary><div class="scroll" tabindex="0" role="region" aria-label="Cases not handled correctly"><table><thead><tr><th>case</th><th>set</th><th>trials 1 · 2 · 3</th></tr></thead><tbody>{weak_rows}</tbody></table></div></details>

<p class="top"><a href="#main">Back to top</a></p>
<h2 id="cost">Tokens and time per incident</h2>
<p class="muted">Tokens: mean of the per-trial means, and the median. Wall clock: median over every incident. Time to patch: the median per trial, averaged, with its range.</p>
<details class="card"><summary>Show the table</summary><p class="swipe">Swipe sideways to see every column.</p><div class="scroll" tabindex="0" role="region" aria-label="Tokens and time per incident"><table>
<thead><tr><th>set</th><th>tokens per incident</th><th>time per incident</th><th>time to patch</th></tr></thead>
<tbody>{cost_rows}</tbody></table></div></details>

<p class="top"><a href="#main">Back to top</a></p>
<h2 id="pipeline">Daily pipeline</h2>
<p class="muted">Every run of the daily live workflow since the first scheduled run on {first}, newest first. The pipeline's result and the job's result are shown separately.</p>
<p class="swipe narrow">Swipe sideways to see every column.</p>
<div class="card scroll" tabindex="0" role="region" aria-label="Daily pipeline runs"><table>
<thead><tr><th>date</th><th>pipeline</th><th>checks passed</th><th>job</th></tr></thead>
<tbody>{hist_rows}</tbody></table></div>

<p class="top"><a href="#main">Back to top</a></p>
<h2>More</h2>
<ul class="links">{links}</ul>

<footer><p>Built from {built_from} (tag {tag}, commit {commit}, model {model}; {n_inc} incidents) and {history_link} by <code>site/build.py</code>.</p>
<p>By Dheeraj Piduru · <a href="https://dheerajpiduru.online">Portfolio</a> · <a href="https://www.linkedin.com/in/dheerajrahulreddypiduru/">LinkedIn</a> · <a href="https://github.com/DheerajPiduru52">GitHub</a></p>
<p>Set in Newsreader and IBM Plex, both under the SIL Open Font License.</p></footer>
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
