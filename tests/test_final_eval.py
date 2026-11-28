"""Final-run orchestration: whole trials in order, resume, infra re-runs, per-set reporting.

Fake cases and a fake incident runner only: nothing here opens the held-out directory.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

from oncall.agent.graph import Caps
from oncall.evaluation import final_eval as fe


def case(cid, action="fix", category="retrieval_quality_drop"):
    return SimpleNamespace(id=cid, action=action, category=category, severity=None)


ENTRIES = [("tuning", case("ret-a")), ("validation", case("out-b", "escalate", "upstream_outage")),
           ("heldout", case("chunk-01-x", category="chunking_config")),
           ("heldout", case("chunk-07-y", category="chunking_config"))]


def fake_runner(log, outcome_for=lambda case, trial, n: None):
    calls: dict[tuple[str, str], int] = {}

    async def run_one(case, set_name, workroot, cache, caps, call_model, slots):
        async with slots:
            trial = int(workroot.parent.name[1])
            key = (case.id, workroot.parent.name[:2])
            calls[key] = calls.get(key, 0) + 1
            log.append((trial, case.id))
            outcome = outcome_for(case, trial, calls[key]) or (
                "fixed" if case.action == "fix" else "correct_escalation")
            return {"case_id": case.id, "split": set_name, "category": case.category,
                    "expected_action": case.action, "outcome": outcome, "cap": None,
                    "diagnosis_correct": True, "action_correct": True,
                    "agent": {"prompt_version": "v6",
                              "stats": {"wall_s": 10.0, "turns": 5, "tokens": {"total_tokens": 100}}}}
    return run_one


def io():
    def write(tdir, r):
        (tdir / f"{r['case_id']}.json").write_text(json.dumps(r), encoding="utf-8")

    def excluded(tdir, r):
        with (tdir / "excluded_attempts.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(r) + "\n")
    return write, excluded


def go(tmp_path, run_one):
    write, excluded = io()
    return fe.run_all(tmp_path, ENTRIES, workroot=tmp_path / "work", cache=tmp_path, caps=Caps(), workers=2,
                      call_model=None, write=write, excluded=excluded,
                      identity={"code_commit": "abc", "agent_commit": fe.AGENT_COMMIT, "tag": fe.FINAL_TAG},
                      run_one=run_one, log=lambda *a: None)


def test_trials_run_whole_and_in_order(tmp_path):
    log = []
    assert go(tmp_path, fake_runner(log))
    trials = [t for t, _ in log]
    assert trials == sorted(trials) and len(log) == 3 * len(ENTRIES)
    r = json.loads((tmp_path / "trial-2" / "chunk-07-y.json").read_text())
    assert (r["code_commit"], r["trial"], r["attempt"]) == ("abc", 2, 1)


def test_infra_error_is_logged_and_rerun_not_dropped(tmp_path):
    log = []
    flaky = lambda c, t, n: "infra_error" if (c.id, t, n) == ("ret-a", 1, 1) else None  # noqa: E731
    assert go(tmp_path, fake_runner(log, flaky))
    ex = [json.loads(x) for x in (tmp_path / "trial-1" / "excluded_attempts.jsonl").read_text().splitlines()]
    assert [(e["case_id"], e["outcome"]) for e in ex] == [("ret-a", "infra_error")]
    assert json.loads((tmp_path / "trial-1" / "ret-a.json").read_text())["outcome"] == "fixed"


def test_unfinished_trial_stops_before_the_next_and_resume_skips_finished(tmp_path):
    log = []
    always = lambda c, t, n: "infra_error" if c.id == "out-b" else None  # noqa: E731
    assert not go(tmp_path, fake_runner(log, always))
    assert {t for t, _ in log} == {1} and not (tmp_path / "trial-2").exists()
    log.clear()
    assert go(tmp_path, fake_runner(log))  # the provider recovers: resume
    assert [c for t, c in log if t == 1] == ["out-b"]  # only the unfinished incident of trial 1


def test_other_failures_count_and_are_not_rerun(tmp_path):
    log = []
    capped = lambda c, t, n: "cap_reached" if c.id == "ret-a" else None  # noqa: E731
    assert go(tmp_path, fake_runner(log, capped))
    assert sum(1 for t, c in log if c == "ret-a") == 3  # once per trial


def test_report_keeps_sets_separate_and_heldout_subset(tmp_path):
    fail = lambda c, t, n: "failed_fix" if (c.id, t) == ("chunk-07-y", 2) else None  # noqa: E731
    assert go(tmp_path, fake_runner([], fail))
    out = fe.report(tmp_path)
    assert set(out["by_set"]) == {"tuning", "validation", "heldout", "heldout_excluding_chunk07"}
    held = out["by_set"]["heldout"]["fix_rate"]
    assert held["counts_per_trial"] == ["2 of 2", "1 of 2", "2 of 2"]
    assert (held["min_count"], held["max_count"]) == (1, 2) and "mean" not in held  # counts, never rates
    assert out["by_set"]["tuning"]["fix_rate"]["mean"] == 1.0
    trial = json.loads((tmp_path / "trial-2" / "summary.json").read_text())["metrics_by_set"]
    assert "rate" not in trial["heldout"]["fix_rate"] and "rate" in trial["validation"]["action_accuracy"]
    assert out["by_set"]["heldout_excluding_chunk07"]["fix_rate"]["counts_per_trial"] == ["1 of 1"] * 3
    assert out["by_set"]["validation"]["correct_escalation_rate"]["mean"] == 1.0
    assert (tmp_path / "trial-3" / "summary.json").exists()


def test_moving_to_the_log_survives_a_cut_off_file_and_a_repeat(tmp_path):
    _, excluded = io()
    cut = tmp_path / "ret-a.json"
    cut.write_text('{"case_id": "ret-a", "outco', encoding="utf-8")
    fe.move_to_log(tmp_path, cut, excluded)
    rec = {"case_id": "out-b", "trial": 1, "attempt": 3, "outcome": "infra_error", "error": "HTTP 502"}
    for aid in ("p1", "p1", "p2"):  # p1 twice: a crash after the log append, before the unlink
        (tmp_path / "out-b.json").write_text(json.dumps(rec | {"attempt_id": aid}), encoding="utf-8")
        fe.move_to_log(tmp_path, tmp_path / "out-b.json", excluded)
    rows = [json.loads(x) for x in (tmp_path / "excluded_attempts.jsonl").read_text().splitlines()]
    # the same attempt is logged once; a later attempt with identical fields is still logged
    assert [(r["outcome"], r.get("attempt_id")) for r in rows] == [
        ("unreadable_result_file", None), ("infra_error", "p1"), ("infra_error", "p2")]
    assert not list(tmp_path.glob("*.json"))


def test_clean_run_identity_never_allows_an_agent_change():
    assert fe.FINAL_TAG == "final-v6-clean" and fe.SUPERSEDED_COMMIT.startswith("6083d1b")
    assert {"src/oncall/agent", "src/oncall/mcp_server", "src/oncall/llm.py"} <= set(fe.AGENT_PATHS)
    for allowed in fe.ALLOWED_SINCE_SUPERSEDED:
        assert not allowed.startswith(fe.AGENT_PATHS), allowed
    assert "src/oncall/harness/sandbox.py" in fe.ALLOWED_SINCE_SUPERSEDED
    assert not any(a.startswith(("src/oncall/evaluation/agent_eval", "src/oncall/evaluation/metrics",
                                 "src/oncall/evaluation/hidden", "harness/", "eval/", "src/oncall/checks"))
                   for a in fe.ALLOWED_SINCE_SUPERSEDED)  # scoring is the superseded run's
