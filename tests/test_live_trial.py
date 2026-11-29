"""Live trial: the plan, the replay of a failed run, gateway reruns, the branch guards, records,
counts, the scoreboard section and the workflows' separation of secrets."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import shutil
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from oncall.config import REPO_ROOT, load_config
from oncall.harness.cases import load_cases
from oncall.harness.splits import cases_for
from oncall.live import records, trial
from oncall.pipeline.history import entry

PLAN = records.load_plan()


# ------------------------------------------------------------------ the plan

def test_plan_is_30_days_and_drills_follow_the_rule():
    start, end = date.fromisoformat(PLAN["start"]), date.fromisoformat(PLAN["end"])
    assert (start.isoformat(), end.isoformat()) == ("2026-11-30", "2026-12-29")
    assert (end - start).days + 1 == PLAN["scheduled_runs"] == 30
    tuning = cases_for("tuning")
    expected = []
    for prefix in ("dim-", "html-", "ret-"):  # the fix categories the tuning set has, lowest number first
        expected.append(min(c.id for c in tuning if c.id.startswith(prefix) and c.action == "fix"))
    expected.append(min(c.id for c in tuning if c.category == "upstream_outage"))
    assert [d["case"] for d in PLAN["drills"]] == expected
    assert [d["n"] for d in PLAN["drills"]] == [1, 2, 3, 4]
    for d in PLAN["drills"]:
        day = date.fromisoformat(d["date"])
        assert day.weekday() == 2 and start <= day <= end  # Wednesdays inside the window
    validation = {c.id for c in cases_for("validation")}
    heldout = {c.id for c in load_cases("dev")} - {c.id for c in tuning} - validation
    assert not {d["case"] for d in PLAN["drills"]} & (validation | heldout)


GIT = ["git", "-c", "user.name=t", "-c", "user.email=", "-c", "commit.gpgsign=false"]


def _register(root: Path, start: str | None) -> None:
    """Commit docs/LIVE_TRIAL.md stating day 1 (or, with None, commit a repository without it)."""
    import subprocess
    if not (root / ".git").exists():
        subprocess.run(["git", "init", "-q", str(root)], check=True)
    if start is not None:
        (root / "docs").mkdir(exist_ok=True)
        (root / records.REGISTRATION).write_text(f"- **Dates:** day 1 is a Monday ({start}), day 30 ...\n",
                                                 encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run([*GIT, "commit", "-q", "--allow-empty", "-m", "x"], cwd=root, check=True)


def _root(tmp_path: Path, registered: str | None = PLAN["start"]) -> Path:
    (tmp_path / "src/oncall/live").mkdir(parents=True)
    shutil.copyfile(REPO_ROOT / records.PLAN, tmp_path / records.PLAN)
    _register(tmp_path, registered)
    return tmp_path


def test_plan_real_skips_outside_the_window_with_an_open_pr_and_after_a_run_today(tmp_path):
    root = _root(tmp_path)
    assert records.plan_real(date(2026, 11, 29), "schedule", 0, root)["record"] is False
    p = records.plan_real(date(2026, 11, 30), "schedule", 0, root)
    assert p["go"] and p["trial_day"] == 1 and not p["dry_run"]
    p = records.plan_real(date(2026, 11, 30), "schedule", 1, root)
    assert not p["go"] and p["record"] and "open" in p["reason"]
    d = root / records.LIVE / "2026-11-30-real-1"
    d.mkdir(parents=True)
    (d / "record.json").write_text(json.dumps({"kind": "real", "date": "2026-11-30", "ran_agent": True}))
    assert "already ran today" in records.plan_real(date(2026, 11, 30), "schedule", 0, root)["reason"]
    dry = records.plan_real(date(2026, 12, 1), "workflow_dispatch", 0, root)  # a manual run is a dry run
    assert dry["go"] and dry["dry_run"] and dry["trial_day"] is None


def test_nothing_scheduled_goes_ahead_without_a_committed_registration(tmp_path):
    for registered in (None, "2026-12-07"):  # no LIVE_TRIAL.md, or one whose day 1 is not the plan's
        root = _root(tmp_path / str(registered), registered)
        p = records.plan_real(date(2026, 11, 30), "schedule", 0, root)
        assert not p["go"] and not p["record"] and p["reason"].startswith("not registered"), p
        d = records.plan_drill(date(2026, 12, 2), "schedule", 0, root=root)
        assert not d["go"] and not d["record"] and d["reason"].startswith("not registered"), d
        assert records.plan_real(date(2026, 11, 30), "workflow_dispatch", 0, root)["dry_run"]  # dry runs still work
    # an uncommitted draft does not register the trial
    root = _root(tmp_path / "draft", None)
    (root / "docs").mkdir()
    (root / records.REGISTRATION).write_text(f"day 1 is a Monday ({PLAN['start']})\n", encoding="utf-8")
    assert records.plan_real(date(2026, 11, 30), "schedule", 0, root)["reason"].startswith("not registered")


def test_a_late_run_of_the_day_before_day_1_is_dated_by_its_slot_and_does_not_go_ahead(tmp_path):
    root = _root(tmp_path)
    cron = PLAN["daily_cron_utc"]
    # GitHub creates scheduled runs late. The run of 29 November created after midnight is still 29 November.
    assert records.slot_date("2026-11-30T05:59:00Z", cron) == date(2026, 11, 29)
    assert records.slot_date("2026-11-30T06:17:00Z", cron) == date(2026, 11, 30)
    assert records.slot_date("2026-11-30T16:40:00Z", cron) == date(2026, 11, 30)
    p = records.plan_real(records.slot_date("2026-11-30T05:59:00Z", cron), "schedule", 0, root)
    assert not p["go"] and not p["record"] and p["reason"] == "outside the trial window"
    assert records.slot_date("2026-12-02T03:16:00Z", PLAN["drill_cron_utc"]) == date(2026, 12, 1)
    assert records.plan_drill(date(2026, 12, 1), "schedule", 0, root=root)["go"] is False
    # the plan step never falls back to the clock for a scheduled run
    with pytest.raises(SystemExit, match="created-utc"):
        records.main(["plan-real", "--event", "schedule", "--open-agent-prs", "0", "--out", str(tmp_path / "p.json")])
    # and the counts use the slot: a late 29 November run that started on 30 November is not day 1
    hist = root / records.HISTORY
    hist.parent.mkdir(parents=True)
    hist.write_text(json.dumps({"date": "2026-11-30", "started_utc": "2026-11-30T02:10:00Z", "event": "schedule",
                                "pipeline": "failed"}) + "\n")
    s = records.summary(date(2026, 12, 1), root)
    assert s["scheduled_runs"] == 0 and s["real_failures"] == 0 and s["missed_runs"] == 1


def test_the_workflows_date_a_run_by_its_creation_and_the_plan_checks_the_registration():
    for name, cmd in (("pipeline.yml", "plan-real"), ("drill.yml", "plan-drill")):
        _, jobs = _jobs(name)
        plan = jobs["live-plan" if name == "pipeline.yml" else "plan"]
        run = next(st["run"] for st in plan["steps"] if st.get("id") == "plan")
        assert f'{cmd} --created-utc "$created"' in run and "/actions/runs/${{ github.run_id }}" in run
        assert plan["permissions"]["actions"] == "read"
    src = (REPO_ROOT / "src/oncall/live/records.py").read_text(encoding="utf-8")
    assert src.count("_unregistered(plan, root)") == 2   # plan_real and plan_drill


def test_plan_drill_by_date_on_schedule_and_by_number_by_hand(tmp_path):
    root = _root(tmp_path)
    assert records.plan_drill(date(2026, 12, 3), "schedule", 0, root=root)["go"] is False
    p = records.plan_drill(date(2026, 12, 2), "schedule", 0, root=root)
    assert p["go"] and p["drill"] == {"n": 1, "case": "dim-02-dim-bumped-768"}
    p = records.plan_drill(date(2026, 11, 30), "workflow_dispatch", 0, drill_n=4, root=root)
    assert p["go"] and p["dry_run"] and p["drill"]["n"] == 4


# ------------------------------------------------------------------ replay of a failed daily run

def test_capture_serves_fetched_pages_failed_fetches_and_fixture_copies(tmp_path):
    from oncall.pipeline.fetch import FixtureFetcher
    from oncall.pipeline.store import Store

    urls = load_config(REPO_ROOT).sources[0].urls()
    ok_url, bad_url, untouched = urls[0], urls[1], urls[2]
    raw = tmp_path / "raw.html"
    raw.write_bytes(b"<html><body><p>fetched today</p></body></html>")
    with Store(tmp_path / "data" / "pipeline.duckdb") as store:
        store.insert("bronze_pages", [
            {"run_id": "r1", "source": "s", "url": ok_url, "final_url": ok_url, "http_status": 200, "ok": True,
             "bytes": 10, "sha256": "x", "raw_path": str(raw), "fetched_utc": "t", "attempts": 1, "error": None},
            {"run_id": "r1", "source": "s", "url": bad_url, "final_url": None, "http_status": None, "ok": False,
             "bytes": 0, "sha256": None, "raw_path": None, "fetched_utc": "t", "attempts": 3,
             "error": "URLError: [Errno 111] Connection refused"}])
    from oncall.live.replay import capture
    summary = capture(data_dir=tmp_path / "data", run_id="r1", out=tmp_path / "cap")
    assert summary["fetched_ok"] == 1 and len(summary["failed"]) == 1
    assert summary["failed"][0]["error"].endswith("Connection refused")
    f = FixtureFetcher(tmp_path / "cap" / "corpus")
    assert f.fetch(ok_url).body == raw.read_bytes()
    bad = f.fetch(bad_url)
    assert not bad.ok and bad.status is None and bad.error.endswith("Connection refused")
    assert f.fetch(untouched).ok  # not reached by the run: the committed fixture copy
    assert any(n["url"] == untouched and n["fixture_copy"] for n in summary["not_fetched"])


# ------------------------------------------------------------------ gateway reruns

def _session(outcome, statuses=()):
    return SimpleNamespace(outcome=outcome, cap=None, error="APIStatusError: 503" if outcome == "infra_error" else None,
                           turns=[{"retries": [{"status": s, "waited_s": 2.0} for s in statuses]}])


def test_reruns_after_10_and_30_minutes_then_succeed():
    outcomes = iter([_session("infra_error", (503, 503, 503)), _session("infra_error", (429,)), _session("report")])
    slept, built = [], []

    async def run(_):
        return next(outcomes)

    async def sleep(s):
        slept.append(s)

    session, _, attempts = asyncio.run(trial.run_with_reruns(lambda n: built.append(n) or n, run, sleep=sleep,
                                                             now=lambda: "t"))
    assert session.outcome == "report" and slept == [600, 1800] and built == [1, 2, 3]
    assert [a["outcome"] for a in attempts] == ["infra_error", "infra_error", "report"]
    assert attempts[0]["retried_statuses"] == [503, 503, 503] and attempts[0]["next_attempt_after_s"] == 600
    assert attempts[0]["started_utc"] == "t" and attempts[0]["finished_utc"] == "t"


def test_three_gateway_failures_end_as_gateway_failure_not_an_agent_outcome():
    async def run(_):
        return _session("infra_error", (503,))

    async def sleep(_):
        return None

    session, _, attempts = asyncio.run(trial.run_with_reruns(lambda n: n, run, sleep=sleep))
    assert len(attempts) == 3 and session.outcome == "infra_error" and "next_attempt_after_s" not in attempts[-1]


def test_an_agent_failure_is_not_rerun():
    calls = []

    async def run(_):
        calls.append(1)
        return _session("cap_reached")

    session, _, attempts = asyncio.run(trial.run_with_reruns(lambda n: n, run, sleep=None))
    assert len(calls) == 1 and session.outcome == "cap_reached"


# ------------------------------------------------------------------ where the agent may push and open pull requests

def test_real_failures_open_into_main_from_agent_branches_and_drills_into_drill_branches():
    assert trial.pr_refs("real", "20261130T171500Z") == ("main", "agent/20261130T171500Z")
    assert trial.pr_refs("drill", "20261202T031700Z") == ("drill/20261202T031700Z", "agent/drill-20261202T031700Z")
    for base, head in (("main", "fix"), ("main", "main"), ("release", "agent/x"), ("agent/x", "agent/y")):
        with pytest.raises(trial.UnsafeRef):
            trial.check_pr_refs(base, head)
    with pytest.raises(trial.UnsafeRef):
        trial.pr_refs("real", "main")


def test_the_runner_never_pushes_main():
    for ref in ("main", "refs/heads/main", "HEAD", "feature", "demo/x"):
        with pytest.raises(trial.UnsafeRef):
            trial.check_push(ref)
    trial.check_push("agent/20261130T171500Z")
    trial.check_push("drill/20261202T031700Z")
    src = (REPO_ROOT / "src/oncall/live/trial.py").read_text(encoding="utf-8")
    for word in ("merge", "approve", "--admin", "issue close", "pr close", "pr review"):
        assert f'"{word}"' not in src and f"'{word}'" not in src
    assert src.count('"push"') == src.count("check_push(") - 1  # every push is preceded by the guard


# ------------------------------------------------------------------ what is written

REPORT = {"category": "embedding_dimension_mismatch", "action": "fix", "patch_run_id": "sbx-001",
          "summary": "The gold step failed: 384-dim vectors, table width 512.",
          "evidence": [{"ref": "t1", "quote": "produced 384-dim vectors but the table schema (embedding.dim) is 512"}]}
RUN_FAIL = {"meta": {"status": "failed", "steps": [{"name": "gold", "status": "failed",
                                                     "error": {"code": "embedding_dimension_mismatch"}}]},
            "checks": {"status": "no check results", "note": "the run stopped before health checks"},
            "monitor": {"status": "unavailable", "reason": "no vectors"}}
RUN_OK = {"meta": {"status": "success", "steps": [{"name": "checks", "status": "success"}]},
          "checks": {"checks_passed": 21, "checks_total": 21, "results": []},
          "monitor": {"status": "ok", "score": {"hits": 27, "queries": 30, "mrr": 0.72},
                      "baseline": {"hits": 27, "mrr": 0.72}, "floor": {"hits_min": 26, "mrr_min": 0.69}}}
DIFF = "diff --git a/config/pipeline.toml b/config/pipeline.toml\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-dim = 512\n+dim = 384\n"
STATS = {"turns": 8, "sandbox_runs": 1, "prompt_version": "v6", "tokens": {"total_tokens": 64805}}


def test_drill_text_names_the_drill_not_the_case_and_passes_the_privacy_scan():
    from oncall.live import demo_pr
    p = {"kind": "drill", "dry_run": False, "date": "2026-12-02", "drill": {"n": 1, "case": "dim-02-dim-bumped-768"}}
    text = trial.pr_body(p, REPORT, RUN_FAIL, RUN_OK, DIFF, STATS)
    assert "Drill 1 of 4" in text and "dim-02" not in text and "injected on purpose" in text
    assert "reported apart from real failures and from the evaluation numbers" in text
    assert demo_pr.privacy_problems(trial._title(p, "Agent fix") + "\n" + text, demo_pr.forbidden_texts()) == []


def test_pull_request_inputs_carry_the_drill_number_not_the_case():
    from oncall.live import demo_pr
    p = {"kind": "drill", "dry_run": True, "date": "2026-11-29", "drill": {"n": 1, "case": "dim-02-dim-bumped-768"}}
    shown = trial.public_plan(p)
    assert shown["drill"] == {"n": 1} and p["drill"]["case"] == "dim-02-dim-bumped-768"
    assert demo_pr.privacy_problems(json.dumps(shown), demo_pr.forbidden_texts()) == []
    assert '"plan": public_plan(p)' in (REPO_ROOT / "src/oncall/live/trial.py").read_text(encoding="utf-8")


def test_real_failure_text_states_the_trial_and_the_trigger_count():
    p = {"kind": "real", "dry_run": False, "date": "2026-12-01", "triggers_so_far": 2,
         "pipeline_run_url": "https://github.com/DheerajPiduru52/rag-oncall-agent/actions/runs/1"}
    text = trial.pr_body(p, REPORT, RUN_FAIL, RUN_OK, DIFF, STATS)
    assert "connected to the daily run for a 30-day trial started 30 November 2026" in text
    assert "agent triggers so far, including this one: 2" in text and "cannot merge, approve or close" in text
    dry = trial.issue_body(p | {"dry_run": True}, REPORT | {"action": "escalate"},
                           {"kind": "run_failed", "failed_step": "bronze", "error_code": "x"}, STATS)
    assert dry.startswith("> **Dry run, not counted.**")
    # a dry run never says the trial has started or that the agent is connected
    head = dry.split("\n", 1)[0]
    assert "not counted in the 30-day live trial (30 November to 29 December 2026)" in head
    assert "trial started" not in head and "is connected" not in head
    assert "during the live trial" not in head


def test_record_merges_the_jobs_and_dry_runs_are_kept_apart(tmp_path):
    root = _root(tmp_path)
    art = tmp_path / "in"
    (art / "agent").mkdir(parents=True)
    (art / "agent" / "result.json").write_text(json.dumps(
        {"ran_agent": True, "attempts": 3, "gateway_failure": True, "outcome": "gateway_failure"}))
    (art / "agent" / "attempts.jsonl").write_text('{"attempt": 1}\n')
    p = records.plan_real(date(2026, 12, 1), "schedule", 0, root)
    out = records.write_record(p, art, actions_run_id="9", live_commit="abcdef1234567", jobs={"agent": "success"},
                               root=root)
    rec = json.loads((out / "record.json").read_text())
    assert out.name == "2026-12-01-real-9" and rec["gateway_failure"] and rec["trial_day"] == 2
    assert (out / "attempts.jsonl").is_file()
    dry = records.write_record(records.plan_real(date(2026, 12, 1), "workflow_dispatch", 0, root), art,
                               actions_run_id="8", live_commit="a", jobs={}, root=root)
    assert dry.parent.name == "dry-run"
    assert [r["id"] for r in records.records(root)] == ["2026-12-01-real-9"]


def _write(root: Path, rid: str, rec: dict) -> None:
    d = root / records.LIVE / rid
    d.mkdir(parents=True, exist_ok=True)
    (d / "record.json").write_text(json.dumps(rec))


def test_summary_counts(tmp_path):
    root = _root(tmp_path)
    hist = root / records.HISTORY
    hist.parent.mkdir(parents=True)
    rows = [  # day 1 late by 9 h and failed, day 2 on time, day 3 missed, a manual run never counts
        {"date": "2026-11-30", "started_utc": "2026-11-30T15:17:00Z", "event": "schedule", "pipeline": "failed"},
        {"date": "2026-12-01", "started_utc": "2026-12-01T06:30:00Z", "event": "schedule", "pipeline": "success"},
        {"date": "2026-12-01", "started_utc": "2026-12-01T09:00:00Z", "event": "workflow_dispatch", "pipeline": "failed"},
    ]
    hist.write_text("".join(json.dumps(r) + "\n" for r in rows))
    pr = "https://github.com/DheerajPiduru52/rag-oncall-agent/pull/9"
    _write(root, "2026-11-30-real-1", {"kind": "real", "date": "2026-11-30", "ran_agent": True, "plan": {"go": True},
                                       "outcome": "report", "published": {"type": "pr", "url": pr}})
    _write(root, "2026-12-02-drill-1-2", {"kind": "drill", "date": "2026-12-02", "drill": {"n": 1}, "plan": {"go": True},
                                          "score": {"outcome": "fixed"}, "published": None})
    (root / records.LIVE / "reviews.toml").write_text(
        f'[[review]]\nurl = "{pr}"\nverdict = "wrong"\nreviewed_utc = "2026-12-01T10:00:00Z"\n')
    s = records.summary(date(2026, 12, 3), root)
    assert s["day"] == 4 and s["scheduled_runs"] == 2 and s["missed_runs"] == 1
    assert s["late_runs"] == 1 and s["late_minutes_median"] == 540
    assert s["real_failures"] == 1 and s["triggers"] == 1 and s["prs_opened"] == 1
    assert s["wrong_fixes"] == 1 and s["verdicts"]["wrong"] == 1 and s["awaiting_review"] == 0
    assert s["drills"][0]["record"]["score"]["outcome"] == "fixed" and s["drills"][1]["record"] is None
    before = records.summary(date(2026, 11, 29), root)
    assert not before["started"] and before["day"] is None


def test_a_run_that_never_started_the_pipeline_is_dated_by_its_creation_and_counted_once_per_slot(tmp_path):
    root = _root(tmp_path)
    hist = root / records.HISTORY
    hist.parent.mkdir(parents=True)
    # no run record: the history job dates the row by the run's creation time
    not_run = entry(None, actions_run_id="1", event="schedule", commit="abc", pipeline_step="skipped",
                    summary_step=None, job="failure", fallback_started_utc="2026-11-30T16:40:00Z")
    assert not_run["started_utc"] == "2026-11-30T16:40:00Z" and not_run["pipeline"] == "not run"
    with_record = entry({"status": "success", "started_utc": "2026-12-01T16:00:00Z"}, actions_run_id="2",
                        event="schedule", commit="abc", pipeline_step="success", summary_step="success",
                        job="success", fallback_started_utc="2026-12-01T15:59:00Z")
    assert with_record["started_utc"] == "2026-12-01T16:00:00Z"   # the run record wins
    rows = [not_run, with_record,
            # a second scheduled run in the 1 December slot: the first one counts, this one does not
            {"date": "2026-12-01", "started_utc": "2026-12-01T18:00:00Z", "event": "schedule", "pipeline": "failed"},
            # a row with no time at all (older history.py): skipped, never a crash
            {"date": "", "started_utc": "", "event": "schedule", "pipeline": "not run"}]
    hist.write_text("".join(json.dumps(r) + "\n" for r in rows))
    s = records.summary(date(2026, 12, 2), root)
    assert s["scheduled_runs"] == 2 and s["missed_runs"] == 0
    assert s["not_run"] == 1 and s["real_failures"] == 0


def test_the_history_job_passes_the_run_creation_time():
    _, jobs = _jobs("pipeline.yml")
    step = next(st for st in jobs["history"]["steps"] if "history append" in st.get("run", ""))
    assert '--fallback-started-utc "$created"' in step["run"] and "GH_TOKEN" in step["env"]
    assert jobs["history"]["permissions"]["actions"] == "read"


def test_blocked_posts_and_gateway_failures_are_not_counted_as_opened_or_as_agent_runs(tmp_path):
    root = _root(tmp_path)
    _write(root, "2026-11-30-real-1", {"kind": "real", "date": "2026-11-30", "ran_agent": True, "plan": {"go": True},
                                       "published": {"type": "pr", "problem": "privacy scan: [...]"}})
    _write(root, "2026-12-01-real-2", {"kind": "real", "date": "2026-12-01", "ran_agent": True, "plan": {"go": True},
                                       "gateway_failure": True, "outcome": "gateway_failure", "published": None})
    s = records.summary(date(2026, 12, 2), root)
    assert s["prs_opened"] == 0 and s["posts_blocked"] == 1 and s["awaiting_review"] == 0
    assert s["triggers"] == 2 and s["agent_runs"] == 1 and s["gateway_failures"] == 1


def test_agent_outputs_are_scrubbed_and_scanned_before_anything_is_committed_or_posted(tmp_path):
    from oncall.evaluation.agent_eval import path_scrubber
    host, key = "gateway.example.invalid", "test-key-not-a-real-key"
    forbidden = {"case id": ["dim-02-dim-bumped-768"], "secret": [key, host],
                 "local detail": ["/home/someone"], "local username": ["someone"]}
    pw = trial.PublicWriter(tmp_path, path_scrubber(tmp_path), forbidden)
    assert pw.write("attempts.jsonl", f'{{"error": "503 from https://{host}/v1 with {key}"}}\n')
    written = (tmp_path / "attempts.jsonl").read_text()
    assert host not in written and key not in written and "<redacted>" in written
    assert not pw.write("session.json", "read /home/someone/notes.txt")  # withheld, with the reason
    assert json.loads((tmp_path / "session.json").read_text())["withheld"] and pw.withheld[0]["file"] == "session.json"
    assert pw.problems("fixed dim-02-dim-bumped-768", full=True)  # posts get the full scan
    assert not pw.problems("fixed dim-02-dim-bumped-768") and not pw.problems("mail docs@example.org")


def test_publish_refuses_a_post_the_agent_job_did_not_scan(tmp_path):
    (tmp_path / "agent").mkdir()
    (tmp_path / "agent" / "result.json").write_text(json.dumps({"stamp": "20261130T171500Z",
                                                                "post": {"type": "issue", "title": "t"}}))
    (tmp_path / "plan.json").write_text(json.dumps({"kind": "real", "dry_run": True, "date": "2026-12-01"}))
    args = SimpleNamespace(plan=tmp_path / "plan.json", agent=tmp_path / "agent", out=tmp_path / "out", repo=tmp_path)
    with pytest.raises(SystemExit, match="privacy scan"):
        trial.cmd_publish(args)


@pytest.mark.parametrize("kind", ["real", "drill"])
def test_publish_opens_the_pull_request_with_a_body_file_gh_can_read(tmp_path, monkeypatch, kind):
    """End to end through _publish with a local origin: every git call is real, gh is stubbed. The body
    file must be readable from the worktree gh runs in, with --out given as a relative path."""
    import subprocess
    git = ["git", "-c", "user.name=t", "-c", "user.email=", "-c", "commit.gpgsign=false"]
    origin, repo = tmp_path / "origin.git", tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(repo)], check=True, capture_output=True)
    (repo / "config").mkdir()
    (repo / "config" / "pipeline.toml").write_text("dim = 768\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run([*git, "commit", "-q", "-m", "init"], cwd=repo, check=True)
    subprocess.run(["git", "push", "-q", "origin", "HEAD:main"], cwd=repo, check=True, capture_output=True)
    for k, v in (("user.name", "t"), ("user.email", ""), ("commit.gpgsign", "false")):
        subprocess.run(["git", "config", k, v], cwd=repo, check=True)
    agent = repo / "agent"
    agent.mkdir()
    p = {"kind": kind, "dry_run": True, "date": "2026-11-29"} | ({"drill": {"n": 1}} if kind == "drill" else {})
    (agent / "result.json").write_text(json.dumps({"stamp": "20261129T050000Z", "post": {
        "type": "pr", "title": "[Dry run] Agent fix", "agent_scan": "passed"}}), encoding="utf-8")
    (agent / "render_inputs.json").write_text(json.dumps({"plan": p, "report": REPORT, "before": RUN_FAIL,
                                                          "after": RUN_OK, "stats": STATS}), encoding="utf-8")
    (agent / "patch.json").write_text(json.dumps([{"path": "config/pipeline.toml", "old": "768", "new": "384"}]), encoding="utf-8")
    (repo / "plan.json").write_text(json.dumps(p | ({"drill": {"n": 1, "case": "x"}} if kind == "drill" else {})),
                                    encoding="utf-8")
    monkeypatch.setattr(trial, "_drill_case", lambda _id: SimpleNamespace(mutations=[], commit_message=None))
    real_sh, seen = trial._sh, {}

    def sh(*a, cwd):
        if a[0] != "gh":
            return real_sh(*a, cwd=cwd)
        if a[1:3] == ("label", "list"):
            return "drill dry-run agent-escalation"
        body = Path(a[a.index("--body-file") + 1])
        body = body if body.is_absolute() else Path(cwd) / body
        assert body.is_file(), f"gh would not find {body} from {cwd}"
        seen.update({"base": a[a.index("--base") + 1], "head": a[a.index("--head") + 1], "body": body.read_text("utf-8")})
        return "https://github.com/o/r/pull/9"

    monkeypatch.setattr(trial, "_sh", sh)
    monkeypatch.chdir(repo)
    args = SimpleNamespace(plan=Path("plan.json"), agent=Path("agent"), out=Path("out/publish"), repo=Path("."))
    assert trial.cmd_publish(args) == 0
    pub = json.loads((repo / "out/publish/publish.json").read_text(encoding="utf-8"))
    assert pub["url"].endswith("/pull/9") and "problem" not in pub
    assert seen["head"].startswith("agent/") and seen["base"] == ("main" if kind == "real" else "drill/20261129T050000Z")
    assert "not counted in the 30-day live trial" in seen["body"]
    heads = subprocess.run(["git", "ls-remote", "--heads", str(origin)], capture_output=True, text=True).stdout
    assert f"refs/heads/{seen['head']}" in heads
    main_after = subprocess.run(["git", "rev-parse", "main"], cwd=origin, capture_output=True, text=True).stdout
    main_before = subprocess.run(["git", "rev-parse", "origin/main"], cwd=repo, capture_output=True, text=True).stdout
    assert main_after == main_before   # main untouched


def test_history_marks_a_forced_dry_run_failure():
    row = entry({"status": "failed", "started_utc": "2026-12-01T10:00:00Z",
                 "steps": [{"name": "checks", "status": "failed", "error": {"code": "health_check_failed"}}]},
                actions_run_id="1", event="workflow_dispatch", commit="abc", pipeline_step="failure",
                summary_step="success", job="failure", cause_prefix="dry run of the live trial")
    assert row["cause"] == "dry run of the live trial; step checks failed: health_check_failed"


# ------------------------------------------------------------------ the scoreboard

def _site():
    spec = importlib.util.spec_from_file_location("site_build", REPO_ROOT / "site" / "build.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_scoreboard_shows_the_trial_only_from_day_1(tmp_path):
    mod = _site()
    d = mod.load()
    before = mod.build(d | {"trial": records.summary(date(2026, 11, 29)) | {"registered": True}})
    assert 'id="trial"' not in before and "is not connected to the daily run yet" in before
    # the date alone is not enough: without a committed docs/LIVE_TRIAL.md the page stays as it is
    unregistered = mod.build(d | {"trial": records.summary(date(2026, 11, 30)) | {"registered": False}})
    assert 'id="trial"' not in unregistered and "is not connected to the daily run yet" in unregistered
    on = mod.build(d | {"trial": records.summary(date(2026, 11, 30)) | {"registered": True}})
    assert 'id="trial"' in on and "day 1 of 30" in on and "is not connected" not in on
    assert "connected to the daily run for a 30-day live trial, 30 November 2026 to 29 December 2026" in on
    assert on.index('id="leak"') < on.index('id="trial"') < on.index('id="sets"')
    assert on.count('<table class="stack">') == 2


def test_trial_is_registered_only_by_a_committed_live_trial_md(tmp_path):
    import subprocess
    git = GIT
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    assert records.registered_start(tmp_path) is None                      # no commit at all
    (tmp_path / "docs").mkdir()
    doc = tmp_path / "docs" / "LIVE_TRIAL.md"
    doc.write_text("- **Dates:** day 1 is Monday 30 November 2026 (2026-11-30), day 30 ...\n", encoding="utf-8")
    (tmp_path / "x").write_text("x", encoding="utf-8")
    subprocess.run(["git", "add", "x"], cwd=tmp_path, check=True)
    subprocess.run([*git, "commit", "-q", "-m", "x"], cwd=tmp_path, check=True)
    assert records.registered_start(tmp_path) is None                      # drafted but not committed
    subprocess.run(["git", "add", "docs"], cwd=tmp_path, check=True)
    subprocess.run([*git, "commit", "-q", "-m", "doc"], cwd=tmp_path, check=True)
    assert records.registered_start(tmp_path) == date(2026, 11, 30)
    # this repository: the draft's start date matches the machine-readable plan
    assert records.registered_start(REPO_ROOT) in (None, date.fromisoformat(PLAN["start"]))


# ------------------------------------------------------------------ the workflows

def _jobs(name: str) -> tuple[dict, dict]:
    wf = yaml.safe_load((REPO_ROOT / ".github/workflows" / name).read_text(encoding="utf-8"))
    return wf.get("on") or wf.get(True), wf["jobs"]


@pytest.mark.parametrize("name,agent,publish,score", [
    ("pipeline.yml", "live-agent", "live-publish", None), ("drill.yml", "agent", "publish", "score")])
def test_workflow_secrets_are_split_and_gated(name, agent, publish, score):
    on, jobs = _jobs(name)
    assert set(on) == {"schedule", "workflow_dispatch"}  # never pull_request
    text = (REPO_ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
    assert "vars.LIVE_TRIAL == 'on'" in text
    for job_name, job in jobs.items():
        dumped = json.dumps(job)
        has_model_key = "secrets.LLM_" in dumped
        has_token = "secrets.LIVE_TRIAL_TOKEN" in dumped
        assert has_model_key == (job_name == agent), job_name
        assert has_token == (job_name == publish), job_name
        if has_model_key:
            assert job["permissions"] == {"contents": "read"}
            assert sum("secrets.LLM_" in json.dumps(s) for s in job["steps"]) == 1  # one step sees the key
        if has_token:
            assert job["permissions"] == {"contents": "read"}
    if score:
        assert agent in jobs[score]["needs"] and "secrets." not in json.dumps(jobs[score])
    plan = jobs["live-plan" if name == "pipeline.yml" else "plan"]
    assert "vars.LIVE_TRIAL == 'on'" in plan["if"] and "workflow_dispatch" in plan["if"]
    assert "github.run_attempt == 1" in plan["if"]  # a re-run never runs the agent a second time
    decide = next(s["run"] for s in plan["steps"] if s.get("id") == "plan")
    assert 'index("dry-run") | not' in decide  # open dry-run PRs do not block counted days


def test_pages_rebuild_is_gated_and_has_no_secrets():
    on, jobs = _jobs("pages.yml")
    assert "schedule" in on and "pull_request" not in on
    assert "vars.LIVE_TRIAL == 'on'" in jobs["deploy"]["if"]
    assert "secrets." not in json.dumps(jobs)
