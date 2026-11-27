"""The CI agent gate: floor, wrong fixes, harness and provider failures, completeness."""

from __future__ import annotations

from oncall.evaluation.smoke_gate import FLOOR, gate
from oncall.harness.smoke import smoke_cases

GOOD = {"fix": "fixed", "escalate": "correct_escalation"}


def results(**override):
    out = []
    for c in smoke_cases():
        outcome = override.get(c.id.split("-")[0], GOOD[c.action])
        out.append({"case_id": c.id, "expected_action": c.action, "outcome": outcome})
    return out


def test_all_correct_passes():
    ok, problems, stats = gate(results())
    assert ok and not problems and stats["correct"] == 4


def test_one_miss_is_within_the_floor():
    assert FLOOR == 3
    ok, _, stats = gate(results(ret="handoff"))
    assert ok and stats["correct"] == 3


def test_two_misses_fail():
    ok, problems, _ = gate(results(ret="handoff", outage="unneeded_escalation"))
    assert not ok and "below the floor" in problems[-1]


def test_any_wrong_fix_fails_even_above_the_floor():
    ok, problems, _ = gate(results(corrupt="wrong_fix"))
    assert not ok and any("wrong fix" in p for p in problems)


def test_harness_error_and_provider_failure_fail():
    assert not gate(results(dim="harness_error"))[0]
    ok, problems, _ = gate(results(dim="infra_error"))
    assert not ok and any("inconclusive" in p for p in problems)


def test_missing_or_extra_cases_fail():
    assert not gate(results()[:3])[0]
    extra = results() + [{"case_id": "html-01-duckdb-redirect-stubs", "expected_action": "fix", "outcome": "fixed"}]
    assert not gate(extra)[0]


def test_eval_workflow_never_exposes_secrets_to_pull_requests():
    import yaml

    from oncall.config import REPO_ROOT
    wf_dir = REPO_ROOT / ".github" / "workflows"
    for f in wf_dir.glob("*.yml"):  # no workflow in the repo may use pull_request_target
        assert "pull_request_target" not in yaml.safe_load(f.read_text(encoding="utf-8")).get(True, {}), f
    wf = yaml.safe_load((wf_dir / "eval.yml").read_text(encoding="utf-8"))
    on = wf[True]  # YAML 1.1 reads the key `on` as True
    assert set(on) == {"push", "workflow_dispatch"}
    assert on["push"]["branches"] == ["main"]
    job = wf["jobs"]["smoke"]
    assert "refs/heads/main" in job["if"] and "pull_request" not in job["if"]
    assert "secrets." not in str(job.get("env", {}))
    holders = [s["name"] for s in job["steps"] if "secrets." in str(s.get("env", {}))]
    assert holders == ["Run the agent on the smoke cases"]
