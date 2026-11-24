"""Hard golden queries share no content words with their page; hidden queries are separate."""

import json
import re
import tomllib

from oncall.config import REPO_ROOT, load_config
from oncall.checks.health import golden_queries
from oncall.evaluation.hidden import hidden_queries
from oncall.pipeline.silver import extract

STOP = set("""a an the and or of to in on for with by from at as is are be can do does how what which
who whom whose when where why it its this that these those i my me we our you your they them their
there here so if then than into onto out up down over under about after before between both each
few more most other some such no nor not only own same too very s t just don will should now any all
one two also get set use using used make way want need via without within per like""".split())
SUFFIXES = ("ization", "isation", "ations", "ation", "ments", "ment", "ings", "ing", "ies", "ied",
            "ers", "er", "es", "ed", "ly", "s")


def stem(w):
    for suf in SUFFIXES:
        if len(w) > len(suf) + 3 and w.endswith(suf):
            return w[: -len(suf)]
    return w


def content_words(text):
    return {stem(w) for w in re.findall(r"[a-z][a-z0-9]+", text.lower()) if w not in STOP and len(w) >= 3}


def page_text(url):
    corpus = REPO_ROOT / "harness" / "fixtures" / "corpus"
    page = next(p for p in json.loads((corpus / "manifest.json").read_text())["pages"] if p["url"] == url)
    return extract((corpus / page["path"]).read_bytes(), url, load_config().extract.include_tables)[0]


def test_hard_queries_have_no_content_word_overlap_with_their_page():
    hard = [q for q in golden_queries(REPO_ROOT) if q["set"] == "hard"]
    assert len(hard) == 10
    overlaps = {q["id"]: sorted(content_words(q["query"]) & content_words(page_text(q["expected_url"])))
                for q in hard}
    assert overlaps == {q["id"]: [] for q in hard}


def test_visible_and_hidden_sets_are_disjoint_and_cover_every_page_once():
    visible = golden_queries(REPO_ROOT)
    hidden = hidden_queries(REPO_ROOT)
    assert len(visible) == 30 and len(hidden) == 30
    assert not {q["id"] for q in visible} & {q["id"] for q in hidden}
    assert not {q["query"] for q in visible} & {q["query"] for q in hidden}
    pages = {u for s in load_config().sources for u in s.urls()}
    targets = [q["expected_url"] for q in visible + hidden]
    assert sorted(targets) == sorted(pages)


def test_thresholds_record_both_retrieval_modes_with_reasons():
    t = json.loads((REPO_ROOT / "src" / "oncall" / "checks" / "thresholds.json").read_text())
    assert set(t["reasons"]) >= {"retrieval.fixture", "retrieval.live"}
    std, hard = t["thresholds"]["retrieval"]["standard"], t["thresholds"]["retrieval"]["hard"]
    base_std, base_hard = t["baseline"]["retrieval"]["standard"], t["baseline"]["retrieval"]["hard"]
    assert std["fixture"]["hits_min"] == base_std["hits"] - 1 == 19   # one query in fixture mode
    assert std["live"]["hits_min"] == 17                              # 17/20 kept for live mode
    assert hard["fixture"]["hits_min"] == base_hard["hits"] - 1


def test_hidden_baseline_comes_from_a_recorded_run():
    b = json.loads((REPO_ROOT / "eval" / "hidden_baseline.json").read_text())
    assert b["baseline_run_id"] and b["hits_min"] == b["baseline"]["hits"] - 1
    assert b["baseline"]["queries"] == 30


def test_golden_k_is_not_taken_from_agent_editable_config():
    settings = tomllib.loads((REPO_ROOT / "src/oncall/checks/golden_queries.toml").read_text())["settings"]
    assert settings == {"k": 5, "depth": 10}
