"""The daily run history and the rule that reporting never decides, or masks, the pipeline's result."""

from __future__ import annotations

import json

import yaml

from oncall.config import REPO_ROOT
from oncall.pipeline.history import HISTORY, append, entry, read

OK = {"status": "success", "started_utc": "2026-11-28T06:20:00Z",
      "steps": [{"name": "checks", "status": "success", "metrics": {"passed": 21, "failed": 0}}]}
BAD = {"status": "failed", "started_utc": "2026-11-28T06:20:00Z",
       "steps": [{"name": "checks", "status": "failed", "error": {"code": "health_check_failed"},
                  "metrics": {"passed": 19, "failed": 2}}]}


def row(meta, **kw):
    args = dict(actions_run_id="1", event="schedule", commit="abcdef0123", pipeline_step="success",
                summary_step="success", job="success") | kw
    return entry(meta, **args)


def test_pipeline_and_job_results_are_recorded_separately():
    r = row(OK)
    assert (r["pipeline"], r["job"], r["checks_passed"], r["checks_total"], r["cause"]) == \
        ("success", "success", 21, 21, None)
    r = row(OK, summary_step="failure")  # a reporting failure: the run keeps the pipeline's result
    assert r["pipeline"] == "success" and r["job"] == "success" and "summary failed" in r["cause"]
    r = row(BAD, pipeline_step="failure", job="failure")
    assert r["pipeline"] == "failed" and r["checks_passed"] == 19 and "health_check_failed" in r["cause"]
    r = row(None, pipeline_step="skipped", summary_step=None, job="failure")
    assert r["pipeline"] == "not run" and r["checks_passed"] is None


def test_append_is_idempotent_per_actions_run(tmp_path):
    f = tmp_path / "h.jsonl"
    assert append(row(OK), f) and not append(row(OK), f)
    assert append(row(OK, actions_run_id="2"), f) and len(read(f)) == 2


def test_committed_history_keeps_nov_25_to_27_as_they_were():
    rows = {r["date"]: r for r in read(HISTORY) if r["event"] == "schedule"}
    for day in ("2026-11-25", "2026-11-26", "2026-11-27"):
        r = rows[day]
        assert (r["pipeline"], r["job"], r["summary_step"]) == ("success", "failure", "failure")
        assert r["checks_passed"] == r["checks_total"] == 21 and "KeyError" in r["cause"]
    for r in read(HISTORY):  # runs backfilled before the history job existed have their records committed
        if r["pipeline"] != "not run" and r["started_utc"] < "2026-11-28":
            assert (REPO_ROOT / "results" / "pipeline" / "runs" / f"run-gh-{r['actions_run_id']}-1.json").is_file()


def test_workflow_reporting_cannot_fail_or_mask_the_pipeline():
    wf = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "pipeline.yml").read_text(encoding="utf-8"))
    run = wf["jobs"]["run"]
    steps = {s.get("id"): s for s in run["steps"] if s.get("id")}
    assert "continue-on-error" not in steps["pipeline"] and "continue-on-error" not in run  # decides the job
    assert steps["summary"]["continue-on-error"] is True  # reporting only
    assert all(s.get("continue-on-error") is not True for s in run["steps"] if s.get("id") != "summary")
    hist = wf["jobs"]["history"]
    assert hist["continue-on-error"] is True and hist["needs"] == "run"
    assert wf["permissions"] == {"contents": "read"} and "permissions" not in run  # the pipeline cannot write
    assert hist["permissions"]["contents"] == "write"
    assert "[skip ci]" in json.dumps(hist["steps"])
