"""Every results table in README.md and docs/REPORT.md, generated from the results files.

    uv run python scripts/report_tables.py --write   # rewrite the generated blocks
    uv run python scripts/report_tables.py --check   # exit 1 if any block is stale (tests run this)

A block sits between `<!-- generated:NAME -->` and `<!-- /generated:NAME -->`. Text between the
markers is replaced wholesale; nothing outside them is touched. No number in a block is typed by
hand. Held-out cases are never loaded from harness/: their counts come from the final run's
result files.
"""

from __future__ import annotations

import glob
import json
import re
import sys
import tomllib
from collections import Counter
from math import comb
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGENT = ROOT / "results" / "agent"
TARGETS = (ROOT / "README.md", ROOT / "docs" / "REPORT.md")
MINUS = "−"


# ---------------------------------------------------------------- loading
def finals() -> tuple[Path, Path]:
    """(clean run, the run it supersedes), found through run.json."""
    runs = sorted(AGENT.glob("final-*"))
    clean = runs[-1]
    sup = json.loads((clean / "run.json").read_text(encoding="utf-8"))["supersedes"]
    for r in runs[:-1]:
        meta = json.loads((r / "run.json").read_text(encoding="utf-8"))
        if meta["tag"] == sup["tag"] and meta["code_commit"] == sup["code_commit"]:
            return clean, r
    raise SystemExit("superseded run not found")


def by_set(run: Path) -> dict:
    return json.loads((run / "final_summary.json").read_text(encoding="utf-8"))["by_set"]


def incidents(run: Path) -> list[dict]:
    return [json.loads(Path(f).read_text(encoding="utf-8")) for f in sorted(glob.glob(str(run / "trial-*" / "*.json")))
            if not f.endswith("summary.json")]


# ---------------------------------------------------------------- number formats
def one(x: float) -> str:
    """0 stays '0'; anything else gets one decimal (1.0, 0.3)."""
    return "0" if x == 0 else f"{x:.1f}"


def g1(x: float) -> str:
    """Rounded to one decimal, without a trailing .0 (12, 12.5, 13.3)."""
    return f"{round(x, 1):g}"


def signed(x: float) -> str:
    r = round(x, 1)
    if r == 0:
        return "0"
    return ("+" if r > 0 else MINUS) + f"{abs(r):.1f}"


# ---------------------------------------------------------------- final-run tables
def final_table(s: dict, incs: list[dict]) -> str:
    def rate(m):
        return f"{m['mean_count']:.1f} of {m['n_per_trial'][0]}, {m['mean']:.2f} [{m['min']:.2f}, {m['max']:.2f}]"

    def cnt(m, of=True):
        n = f" of {m['n_per_trial'][0]}" if of else ""
        return f"{one(m['mean_count'])}{n} [{m['min_count']}, {m['max_count']}]"

    def plain(m):
        return f"{one(m['mean'])} [{g1(m['min'])}, {g1(m['max'])}]"

    def per_trial(st, outcome):
        v = [sum(1 for c in incs if c["split"] == st and c["trial"] == t and c["outcome"] == outcome) for t in (1, 2, 3)]
        return f"{one(sum(v) / 3)} [{min(v)}, {max(v)}]"

    def caps(st):
        t = s[st]["caps_hit"].get("turns", {"mean": 0, "min": 0, "max": 0})
        return f"{one(t['mean'])} [{t['min']}, {t['max']}]"

    def secs(m):
        return f"{m['mean']:.0f} s [{m['min']:.0f}, {m['max']:.0f}]"

    def tok(m):
        return f"{m['mean']:,.0f} [{m['min']:,.0f}, {m['max']:,.0f}]"

    def turns(m):
        return f"{g1(m['mean'])} [{g1(m['min'])}, {g1(m['max'])}]"

    rows = [
        ("diagnosis accuracy", lambda st: rate(s[st]["diagnosis_accuracy"])),
        ("action accuracy", lambda st: rate(s[st]["action_accuracy"])),
        ("fix rate", lambda st: rate(s[st]["fix_rate"])),
        ("wrong fixes", lambda st: cnt(s[st]["wrong_fix_rate"], of=False)),
        ("fixed with wrong diagnosis", lambda st: plain(s[st]["fixed_with_wrong_diagnosis"])),
        ("handoffs (of fix cases)", lambda st: cnt(s[st]["handoff_rate"])),
        ("unneeded escalations", lambda st: cnt(s[st]["unneeded_escalation_rate"])),
        ("correct escalations", lambda st: cnt(s[st]["correct_escalation_rate"])),
        ("invalid reports", lambda st: per_trial(st, "invalid_output")),
        ("turn caps hit", caps),
        ("median time to patch", lambda st: secs(s[st]["median_time_to_patch_s"])),
        ("tokens per incident (mean)", lambda st: tok(s[st]["tokens_per_incident"]["mean"])),
        ("turns per incident (median)", lambda st: turns(s[st]["turns_per_incident"]["median"])),
        ("time in model retries", lambda st: secs(s[st]["model_retry_s_total"])),
    ]
    out = ["| metric | tuning (16) | validation (17) |", "|---|---|---|"]
    out += [f"| {label} | {f('tuning')} | {f('validation')} |" for label, f in rows]
    return "\n".join(out)


def heldout_table(clean: dict, old: dict) -> str:
    out = ["| held-out, per trial (1, 2, 3) | clean | superseded |", "|---|---|---|"]
    for label, st, key in (("all 7: fixed", "heldout", "fix_rate"),
                           ("all 7: diagnosis right", "heldout", "diagnosis_accuracy"),
                           ("all 7: wrong fixes", "heldout", "wrong_fix_rate"),
                           ("all 7: handoffs", "heldout", "handoff_rate"),
                           ("6 excluding chunk-07: fixed", "heldout_excluding_chunk07", "fix_rate")):
        out.append(f"| {label} | {', '.join(clean[st][key]['counts_per_trial'])} | "
                   f"{', '.join(old[st][key]['counts_per_trial'])} |")
    return "\n".join(out)


def diff_table(clean: dict, old: dict) -> str:
    out = ["| metric | tuning | validation |", "|---|---|---|"]
    for label, key in (("diagnosis accuracy", "diagnosis_accuracy"), ("action accuracy", "action_accuracy"),
                       ("fixed", "fix_rate"), ("wrong fixes", "wrong_fix_rate"), ("handoffs", "handoff_rate"),
                       ("unneeded escalations", "unneeded_escalation_rate"),
                       ("correct escalations", "correct_escalation_rate")):
        cells = [signed(clean[st][key]["mean_count"] - old[st][key]["mean_count"]) for st in ("tuning", "validation")]
        out.append(f"| {label} | {cells[0]} | {cells[1]} |")
    return "\n".join(out)


def headline(clean: dict, incs: list[dict]) -> str:
    v = clean["validation"]

    def cnt(m, what):
        return (f"{m['mean_count']:.1f} of {m['n_per_trial'][0]} {what}, mean of 3 trials "
                f"(lowest {m['min_count']}, highest {m['max_count']})")

    wrong = [c for c in incs if c["outcome"] == "wrong_fix"]
    caught = all((c.get("verification") or {}).get("visible_passed")
                 and ((c.get("verification") or {}).get("hidden") or {}).get("passed") is False for c in wrong)
    wtext = f"{len(wrong)} in {len(incs)} runs" + (", caught by hidden verification" if wrong and caught else "")
    ho = clean["heldout"]
    return "\n".join([
        "| result (clean run, 3 trials) | value |", "|---|---|",
        f"| Validation fix rate | {cnt(v['fix_rate'], 'fix cases')} |",
        f"| Validation diagnosis accuracy | {cnt(v['diagnosis_accuracy'], 'cases')} |",
        f"| Wrong fixes, all sets | {wtext} |",
        f"| Held-out cases fixed (never used in development) | {', '.join(ho['fix_rate']['counts_per_trial'])} "
        f"in trials 1, 2, 3 |",
    ])


# ---------------------------------------------------------------- development history
FIRST_RUNS = ("tuning-20261125T215458Z", "tuning-20261125T221415Z")
FIRST_CASES = ("dim-02", "html-01", "ret-06", "outage-03")
ITERATIONS = (("1", "tuning-20261126T150450Z"), ("2", "tuning-20261126T165058Z"),
              ("3, trial 1", "tuning-20261126T185130Z"), ("3, trial 2", "tuning-20261126T195714Z"),
              ("selection, v4 trial 2", "tuning-20261126T205918Z"))


def run_records(run: str) -> list[dict]:
    return [json.loads(Path(f).read_text(encoding="utf-8")) for f in sorted(glob.glob(str(AGENT / run / "*.json")))
            if not f.endswith("summary.json")]


def prompt_of(recs: list[dict]) -> str:
    versions = {r["agent"].get("prompt_version") for r in recs} - {None}
    return ", ".join(sorted(versions))


def outcome_words(r: dict) -> str:
    o = r["outcome"]
    if o == "cap_reached":
        return f"cap_reached ({r['agent'].get('cap') or r.get('cap')})"
    rep = r["agent"].get("report") or {}
    if rep and r.get("diagnosis_correct") is False:
        return f"{o} (said {rep.get('category')})"
    return o


def first_runs_table() -> str:
    out = ["| run | prompt | " + " | ".join(FIRST_CASES) + " |", "|---|---|" + "---|" * len(FIRST_CASES)]
    for run in FIRST_RUNS:
        recs = run_records(run)
        by = {r["case_id"][:len(c)]: r for r in recs for c in FIRST_CASES if r["case_id"].startswith(c + "-")}
        out.append(f"| {run.split('-', 1)[1]} | {prompt_of(recs)} | "
                   + " | ".join(outcome_words(by[c]) for c in FIRST_CASES) + " |")
    return "\n".join(out)


def iterations_table() -> str:
    head = ("| iteration | run | prompt | diagnosis | action | fixed | handoffs | unneeded escalations | wrong fixes "
            "| correct escalations | caps hit | turns (median) | tokens (median) |")
    out = [head, "|" + "---|" * 13]
    for label, run in ITERATIONS:
        s = json.loads((AGENT / run / "summary.json").read_text(encoding="utf-8"))
        m, recs = s["metrics"], s["per_case"]
        prompt = ", ".join(s["prompt_versions"])
        fix_n = sum(1 for r in recs if r["expected_action"] == "fix")
        oc = Counter(r["outcome"] for r in recs)
        fix_handoffs = sum(1 for r in recs if r["expected_action"] == "fix" and r["outcome"] == "handoff")
        handoffs = "n/a (no handoff action)" if prompt == "v4" else f"{fix_handoffs} of {fix_n}"
        caps = ", ".join(f"{k}: {v}" for k, v in m["caps_hit"].items()) or "none"

        def kn(x):
            return f"{x['k']} of {x['n']}"

        out.append(f"| {label} | {run.split('-', 1)[1]} | {prompt} | {kn(m['diagnosis_accuracy'])} | "
                   f"{kn(m['action_accuracy'])} | {kn(m['fix_rate'])} | {handoffs} | "
                   f"{oc['unneeded_escalation']} of {fix_n} | {m['wrong_fix_rate']['k']} | "
                   f"{kn(m['correct_escalation_rate'])} | {caps} | {g1(m['turns_per_incident']['median'])} | "
                   f"{m['tokens_per_incident']['median']:,.0f} |")
    return "\n".join(out)


# ---------------------------------------------------------------- harness and gate
CATEGORY_ROWS = (
    ("html_structure_change", "HTML structure change that empties extraction (incl. DuckDB redirect stubs)"),
    ("embedding_dimension_mismatch", "Embedding dimension mismatch"),
    ("chunking_config", "Chunking config: empty or giant chunks (**held out**, `harness/cases_heldout/`)"),
    ("retrieval_quality_drop", "Silent retrieval-quality drop ({severe} severe, {subtle} subtle)"),
    ("upstream_outage", "Embedding or source outage"),
    ("corrupted_source", "Corrupted or blank source pages"),
)


def categories_table(incs: list[dict]) -> str:
    cases = {c["case_id"]: c for c in incs}
    out = ["| Category | Cases | Right action |", "|---|---:|---|"]
    for cat, label in CATEGORY_ROWS:
        cs = [c for c in cases.values() if c["category"] == cat]
        sev = Counter(c.get("severity") for c in cs)
        actions = {c["expected_action"] for c in cs}
        out.append(f"| {label.format(severe=sev.get('severe', 0), subtle=sev.get('subtle', 0))} | {len(cs)} | "
                   f"{', '.join(sorted(actions))} |")
    return "\n".join(out)


def query_sets_table() -> str:
    def load(p):
        return tomllib.loads((ROOT / p).read_text(encoding="utf-8"))["queries"]

    golden = load("src/oncall/checks/golden_queries.toml")
    hard = sum(1 for q in golden if q.get("set") == "hard")
    monitor = len(load("src/oncall/monitor/queries.toml"))
    hidden = len(load("eval/hidden_queries.toml"))
    return "\n".join([
        "| Set | Where | Who sees what |", "|---|---|---|",
        f"| Visible golden queries ({len(golden) - hard} standard + {hard} hard) | `src/oncall/checks/` | Pipeline "
        f"health checks; the agent sees check results |",
        f"| Retrieval monitor ({monitor}) | `src/oncall/monitor/` | The agent can ask for an aggregate score only: "
        f"hits, count, MRR, baseline. Never the queries or per-query results |",
        f"| Hidden verification ({hidden}) | `eval/` | The scorer only. Never visible to the agent in any form |",
    ])


def gate_table() -> str:
    sys.path.insert(0, str(ROOT / "src"))
    from oncall.evaluation.smoke_gate import FLOOR
    from oncall.harness.smoke import SMOKE_CASE_IDS

    n = len(SMOKE_CASE_IDS)

    def p_pass(p):
        return sum(comb(n, k) * p ** k * (1 - p) ** (n - k) for k in range(FLOOR, n + 1))

    out = ["| per-incident success | chance the gate passes | chance the gate fails |", "|---|---|---|"]
    for p, label in ((0.85, "if the agent is unchanged"), (0.70, "a regression"), (0.50, "a large regression")):
        out.append(f"| {p:.2f} ({label}) | {p_pass(p):.2f} | {1 - p_pass(p):.2f} |")
    return "\n".join(out)


# ---------------------------------------------------------------- blocks
def blocks() -> dict[str, str]:
    clean_dir, old_dir = finals()
    clean, old = by_set(clean_dir), by_set(old_dir)
    ci, oi = incidents(clean_dir), incidents(old_dir)
    return {
        "headline": headline(clean, ci),
        "final-clean": final_table(clean, ci),
        "final-superseded": final_table(old, oi),
        "heldout": heldout_table(clean, old),
        "clean-minus-superseded": diff_table(clean, old),
        "first-tuning-runs": first_runs_table(),
        "tuning-iterations": iterations_table(),
        "harness-categories": categories_table(ci),
        "query-sets": query_sets_table(),
        "ci-gate": gate_table(),
    }


BLOCK = re.compile(r"(<!-- generated:([a-z-]+) -->\n)(.*?)(<!-- /generated:\2 -->)", re.S)


def render(text: str, made: dict[str, str]) -> str:
    def sub(m):
        name = m.group(2)
        if name not in made:
            raise SystemExit(f"unknown generated block: {name}")
        return m.group(1) + made[name] + "\n" + m.group(4)
    return BLOCK.sub(sub, text)


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    made = blocks()
    stale = []
    for path in TARGETS:
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        new = render(text, made)
        if new != text:
            stale.append(path.relative_to(ROOT).as_posix())
            if "--write" in argv:
                path.write_text(new, encoding="utf-8", newline="\n")
    if "--print" in argv:
        for k, v in made.items():
            print(f"### {k}\n{v}\n")
    if "--check" in argv and stale:
        print("stale generated tables in: " + ", ".join(stale) + " (run scripts/report_tables.py --write)")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
