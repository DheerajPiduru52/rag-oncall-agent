"""Monitor is aggregate-only and separate from the hidden set; frozen files are unchanged."""

import inspect
import json
import re

from oncall import monitor
from oncall.config import REPO_ROOT, load_config
from oncall.evaluation.hidden import hidden_queries
from oncall.harness import freeze
from oncall.harness.compare import compare
from oncall.harness.sandbox import EXCLUDE_FROM_SANDBOX, _source_files


def words(text):
    return set(re.findall(r"[a-z0-9_]+", text.lower()))


def test_monitor_queries_are_distinct_from_hidden_queries_on_the_same_pages():
    mon = monitor._queries()
    hid = hidden_queries(REPO_ROOT)
    assert len(mon) == 30
    assert {q["expected_url"] for q in mon} == {q["expected_url"] for q in hid}
    hid_by_url = {q["expected_url"]: q["query"] for q in hid}
    for q in mon:
        assert q["query"] != hid_by_url[q["expected_url"]]
        a, b = words(q["query"]), words(hid_by_url[q["expected_url"]])
        assert len(a & b) / len(a | b) < 0.35, q["id"]  # independently worded


def test_monitor_api_returns_aggregates_only(monkeypatch):
    fake = {"hits": 3, "queries": 30, "mrr": 0.1, "per_query": [{"id": "secret", "rank": 1}], "k": 5}
    monkeypatch.setattr(monitor, "_score", lambda *a, **k: fake)
    s = monitor.score_run(REPO_ROOT, None, REPO_ROOT, "x")
    assert s == {"status": "ok", "hits": 3, "queries": 30, "mrr": 0.1}
    alert = monitor.alert_for_run(REPO_ROOT, None, REPO_ROOT, "x")
    assert alert["alert"] == "retrieval_monitor_drop"
    assert "secret" not in json.dumps(alert) and "per_query" not in json.dumps(alert)


def test_monitor_public_api_cannot_reveal_queries():
    public = [n for n, f in inspect.getmembers(monitor, inspect.isfunction)
              if not n.startswith("_") and f.__module__ == monitor.__name__]
    assert sorted(public) == ["alert_for_run", "baseline", "record_baseline", "score_run"]
    assert set(monitor.baseline()) >= {"hits", "queries", "mrr", "hits_min", "mrr_min", "baseline_run_id"}
    assert "query" not in json.dumps(monitor.baseline())


def test_monitor_and_hidden_sets_are_not_copied_into_sandboxes():
    files = _source_files(REPO_ROOT)
    assert "src/oncall/monitor/" in EXCLUDE_FROM_SANDBOX
    assert not [f for f in files if f.startswith(("src/oncall/monitor/", "eval/"))]


def test_hidden_verification_has_an_mrr_floor_from_the_recorded_baseline():
    b = json.loads((REPO_ROOT / "eval" / "hidden_baseline.json").read_text())
    assert b["mrr_min"] == round(b["baseline"]["mrr"] - 1 / b["baseline"]["queries"], 4)


def test_page_length_thresholds_are_recorded_per_mode():
    t = json.loads((REPO_ROOT / "src/oncall/checks/thresholds.json").read_text())
    pl = t["thresholds"]["page_length"]
    assert pl["fixture"]["band"] == [0.8, 1.25] and pl["live"]["band"] == [0.5, 2.0]
    assert set(t["baseline"]["per_page"]) == {u for s in load_config().sources for u in s.urls()}
    assert "page_length" in t["reasons"]


def test_frozen_files_are_unchanged():
    assert freeze.check() == [], "frozen files changed: re-run everything, re-write FROZEN.json, note it in README"


def test_compare_reports_flips_and_drift():
    a = {"results": [{"id": "x", "ok": True, "broken": {"status": "failed", "hidden_hits": 20}}]}
    b = {"results": [{"id": "x", "ok": False, "broken": {"status": "failed", "hidden_hits": 21}}]}
    d = compare(a, b)
    assert d["flips"] == {"x": {"ok": (True, False)}}
    assert d["drift"] == {"x": {"broken.hidden_hits": (20, 21)}}


def test_monitor_is_unavailable_not_zero_without_an_index(tmp_path):
    s = monitor.score_run(REPO_ROOT, None, tmp_path, "no-such-run")
    assert s == {"status": "unavailable", "reason": "no usable vector index for this run"}
    assert monitor.alert_for_run(REPO_ROOT, None, tmp_path, "no-such-run")["alert"] is None
