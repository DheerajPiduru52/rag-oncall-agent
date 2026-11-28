"""The scoreboard is built from the results files. (No staleness test: the daily history job
appends to the history file, so site/index.html is rebuilt at launch, not on every run.)"""

from __future__ import annotations

import importlib.util
import json
import re

from oncall.config import REPO_ROOT


def build_module():
    spec = importlib.util.spec_from_file_location("site_build", REPO_ROOT / "site" / "build.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_page_numbers_come_from_the_results():
    mod = build_module()
    d = mod.load()
    page = mod.build(d)
    v = d["summary"]["by_set"]["validation"]
    assert f"{mod.num(v['fix_rate']['mean_count'])}<span class=\"tunit\"> of {v['fix_rate']['n_per_trial'][0]}" in page
    assert f"in {len(d['cases']):,} runs" in page and len(d["cases"]) == 120
    wrong = sum(c["outcome"] == "wrong_fix" for c in d["cases"])
    assert f'<div class="tvalue">{wrong}<' in page


def test_first_screen_order_and_wrong_fix_wording():
    mod = build_module()
    d = mod.load()
    page = mod.build(d)
    tiles = page.split('class="tiles"', 1)[1].split('<nav class="jump"', 1)[0]
    order = [tiles.find(x) for x in ("Validation fix rate", "Diagnosis accuracy", "Wrong fixes")]
    assert -1 not in order and order == sorted(order)
    text = re.sub(r"<[^>]+>", "", tiles)
    wrong = [c for c in d["cases"] if c["outcome"] == "wrong_fix"]
    assert f"{len(wrong)} in {len(d['cases']):,} runs" in text
    if wrong and all(c["verification"]["visible_passed"] and not c["verification"]["hidden"]["passed"] for c in wrong):
        assert "caught by hidden verification" in text
    assert page.index('id="limits"') < page.index('id="leak"') < page.index("Validation and tuning")


def test_design_pass_details():
    mod = build_module()
    d = mod.load()
    page = mod.build(d)
    assert f"started {d['run']['started_utc'][:10]}" in page  # as-of date from the run's metadata
    assert '<a class="skip" href="#results">' in page and 'id="results"' in page
    assert "border-left: 4px" not in page  # no side-stripe on the tiles
    for term in ("Hidden verification", "Held-back query set", "Turn cap", "chunk-07"):
        assert re.search(rf"<dt[^>]*>{term}</dt>", page), term
    assert 'href="#term-chunk-07"' in page and 'href="#term-turn-cap"' in page
    assert page.count('href="#main">Back to top') >= 6
    # every sideways-scrolling table can take keyboard focus
    assert page.count('class="scroll"') + page.count('class="card scroll"') == page.count('tabindex="0" role="region"')
    assert page.count('<table class="stack">') == 2  # the leak and the validation/tuning tables stack on phones
    assert page.count('href="#terms"') >= 1
    assert "PROTOCOL.md</a>" in page.split('<nav class="jump"', 1)[1].split("</nav>", 1)[0]
    assert "docs/REPORT.md" in page.split('<nav class="jump"', 1)[1].split("</nav>", 1)[0]
    assert f'/tree/main/{d["final"].relative_to(mod.ROOT).as_posix()}"' in page  # footer paths are links
    held = page.split('id="heldout"', 1)[1].split("<h2", 1)[0]
    for t, count in enumerate(d["summary"]["by_set"]["heldout"]["fix_rate"]["counts_per_trial"], 1):
        assert f"<th scope=row>Trial {t}</th><td>{count}</td>" in held
    # tuning, validation and held-out bars stay separate
    types = page.split('id="types"', 1)[1].split('id="weak"', 1)[0]
    assert types.index("Tuning set") < types.index("Validation set") < types.index("Held-out set")


def test_leak_section_sets_clean_beside_superseded():
    mod = build_module()
    d = mod.load()
    page = mod.build(d)
    old = d["superseded"]
    assert old is not None and old["run"]["tag"] == d["run"]["supersedes"]["tag"]
    leak = page.split('id="leak"', 1)[1].split("<h2", 1)[0]
    for st in ("validation", "tuning"):
        for summ in (d["summary"], old["summary"]):
            assert f"<b>{mod.num(summ['by_set'][st]['fix_rate']['mean_count'])}</b>" in leak
    assert f"<b>{sum(map(mod.read_protocol, old['cases']))}</b> of 120" in leak
    assert f"<b>{sum(map(mod.read_protocol, d['cases']))}</b> of 120" in leak
    assert mod.PROTOCOL_ANCHOR in leak
    protocol = (mod.ROOT / "PROTOCOL.md").read_text(encoding="utf-8")
    assert "## Contamination and the clean re-run (added 2026-11-28, before any clean run)" in protocol


def test_history_shows_nov_25_to_27_as_succeeded_pipeline_and_failed_job():
    mod = build_module()
    page = mod.build(mod.load())
    for day in ("2026-11-25", "2026-11-26", "2026-11-27"):
        row = page.split(f"<td>{day}<br>", 1)[1].split("</tr>", 1)[0]
        assert "✓ succeeded" in row and "21 of 21" in row and "✗ reported failed" in row
    rows = [json.loads(x) for x in (REPO_ROOT / "results/pipeline/history.jsonl").read_text("utf-8").splitlines()]
    assert sum(r["job"] != "success" and r["pipeline"] == "success" for r in rows) == 3
