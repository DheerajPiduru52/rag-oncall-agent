"""Agent loop: report validation, caps as outcomes, parallel lookups, retries, the agent guard, the split."""

import asyncio
import json
import os
import subprocess
import sys
from collections import Counter

import pytest

from oncall.agent import prompts
from oncall.agent.graph import Caps, run_agent, session_record
from oncall.agent.report import CATEGORIES, SandboxRun, ToolRecord, quote_found, validate
from oncall.agent.runner import mark_agent_process, server_env
from oncall.config import REPO_ROOT
from oncall.harness import cases as harness_cases
from oncall.harness.cases import load_cases
from oncall.harness.splits import SPLITS, generate, load_split, stratum


# ------------------------------------------------------------------ fakes


class FakeTools:
    specs = [{"type": "function", "function": {"name": n, "description": n, "parameters": {"type": "object"}}}
             for n in ("get_alert", "read_logs", "run_pipeline_sandbox", "get_monitor_score")]

    def __init__(self, sandbox_status="success"):
        self.calls = []
        self.sandbox_status = sandbox_status

    async def call(self, name, args):
        self.calls.append((name, args))
        if name == "get_alert":
            return json.dumps({"kind": "run_failed", "failed_step": "bronze", "error_code": "source_unavailable"})
        if name == "run_pipeline_sandbox":
            n = sum(1 for c in self.calls if c[0] == name)
            return json.dumps({"run_id": f"sbx-{n:03d}", "applied": True, "status": self.sandbox_status})
        return json.dumps({"records": [{"msg": "fetch failed with HTTP 503"}]})


def call(name, args, cid):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def scripted(*turns, delay=0.0):
    """A fake model that replays tool-call turns; once they run out it keeps asking for the alert."""
    queue = list(turns)
    seen = []

    async def call_model(messages, tools, max_tokens, tool_choice=None):
        seen.append(messages)
        call_model.choices.append(tool_choice)
        if delay:
            await asyncio.sleep(delay)
        calls = queue.pop(0) if queue else [call("get_alert", {}, f"again-{len(seen)}")]
        if isinstance(calls, Exception):
            raise calls
        return {"message": {"role": "assistant", "content": None, "tool_calls": calls},
                "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110},
                "latency_s": 0.01, "attempts": 1, "retries": [], "finish_reason": "tool_calls"}
    call_model.seen = seen
    call_model.choices = []
    return call_model


def escalate(evidence_id="t1", quote='"error_code": "source_unavailable"', category="upstream_outage"):
    return {"category": category, "action": "escalate", "patch_run_id": None,
            "evidence": [{"ref": evidence_id, "quote": quote}], "summary": "The docs site returns 503.",
            "repo_changes_considered": "Retrying in fetch.py or changing sources.toml: neither makes the site answer."}


PLAIN = Caps(phases=False)  # the loop without the v6 phases, for tests of everything else


def run(tools, model, caps=PLAIN):
    return asyncio.run(run_agent(tools, model, caps))


# ------------------------------------------------------------------ report schema


def test_agent_enum_matches_the_harness_enum():
    assert CATEGORIES == harness_cases.CATEGORIES


def test_prompt_has_no_case_specific_content():
    text = prompts.system_prompt(max_turns=20, max_sandbox_runs=3, wall_clock_s=1200).lower()
    for case in load_cases("dev"):
        assert case.id.lower() not in text
    for leak in ("sbx-001", "503", "meta refresh", "meta-refresh", "redirect", "<script", "<meta", "iframe", "base64", "next_data",
                 "x-template", "robots", "matryoshka", "768", "albert", "lorem", "tutorial", "silver.py", "fetch.py"):
        assert leak not in text, leak


def test_validate_accepts_a_cited_escalation():
    seen = ToolRecord(outputs={"t1": json.dumps({"error_code": "source_unavailable"}, indent=1)})
    assert validate(escalate(), seen) == []
    assert validate(escalate(evidence_id="[ref t1]"), seen) == []


@pytest.mark.parametrize("change, expect", [
    ({"category": "network_blip"}, "category must be one of"),
    ({"action": "restart"}, "action must be"),
    ({"action": "fix", "patch_run_id": None}, "fix needs patch_run_id"),
    ({"action": "fix", "patch_run_id": "sbx-002"}, "did not succeed"),
    ({"patch_run_id": "sbx-001"}, "escalate takes patch_run_id null"),
    ({"evidence": []}, "evidence must be"),
    ({"evidence": [{"ref": "t9", "quote": "x"}]}, "no earlier tool result"),
    ({"evidence": [{"ref": "t1", "quote": "invented text"}]}, "quote not found"),
    ({"summary": " "}, "summary must be"),
    ({"extra": 1}, "unknown fields"),
    ({"repo_changes_considered": None}, "escalate needs repo_changes_considered"),
    ({"repo_changes_considered": "nothing"}, "escalate needs repo_changes_considered"),
    ({"action": "fix", "patch_run_id": "sbx-001"}, "fix takes repo_changes_considered null"),
])
def test_validate_rejects(change, expect):
    seen = ToolRecord(outputs={"t1": '{"error_code": "source_unavailable"}'},
                      sandbox_runs={"sbx-001": SandboxRun("sbx-001", [], "success"),
                                    "sbx-002": SandboxRun("sbx-002", [], "failed")})
    problems = validate(escalate() | change, seen)
    assert any(expect in p for p in problems), problems


def test_quotes_match_with_or_without_json_escapes_and_whitespace():
    out = json.dumps({"message": 'chunk "size" mismatch\nnext line'}, indent=1)
    assert quote_found('chunk "size" mismatch', out)
    assert quote_found('chunk \\"size\\" mismatch', out)
    assert quote_found('"message":   "chunk', out)
    assert not quote_found("", out)


# ------------------------------------------------------------------ the loop


def test_several_lookups_in_one_turn_then_a_report():
    tools = FakeTools()
    model = scripted([call("get_alert", {}, "c1"), call("read_logs", {"step": "bronze"}, "c2")],
                     [call("submit_report", escalate(), "c3")])
    s = run(tools, model)
    assert s.outcome == "report" and s.report["category"] == "upstream_outage"
    st = s.stats()
    assert st["turns"] == 2 and st["tool_calls"] == 3 and st["max_calls_in_one_turn"] == 2
    assert [c[0] for c in tools.calls] == ["get_alert", "read_logs"]
    assert st["tokens"]["total_tokens"] == 220
    results = [m["content"] for m in s.transcript if m["role"] == "tool"]
    assert results[0].startswith("[ref t1]\n") and results[1].startswith("[ref t2]\n")
    rec = session_record(s)
    assert rec["transcript"][0]["role"] == "system" and rec["patch"] is None
    roles = Counter(m["role"] for m in rec["transcript"])
    assert roles["tool"] == 3 and roles["assistant"] == 2


def test_fix_report_takes_the_patch_from_the_named_sandbox_run():
    patch = [{"path": "config/pipeline.toml", "old": "a", "new": "b"}]
    model = scripted([call("get_alert", {}, "c1")], [call("run_pipeline_sandbox", {"patch": patch}, "c2")],
                     [call("submit_report", escalate(quote='"status": "success"', evidence_id="t2")
                           | {"action": "fix", "patch_run_id": "sbx-001", "category": "chunking_config",
                              "repo_changes_considered": None}, "c3")])
    s = run(FakeTools(), model)
    assert s.outcome == "report"
    assert session_record(s)["patch"] == patch


def test_invalid_report_gets_exactly_one_retry():
    model = scripted([call("get_alert", {}, "c1")],
                     [call("submit_report", escalate(category="dns"), "c2")],
                     [call("submit_report", escalate(), "c3")])
    s = run(FakeTools(), model)
    assert s.outcome == "report" and s.format_retries == 1
    assert "category must be one of" in s.report_problems[0][0]

    model = scripted([call("get_alert", {}, "c1")],
                     [call("submit_report", escalate(category="dns"), "c2")],
                     [call("submit_report", escalate(quote="made up"), "c3")])
    s = run(FakeTools(), model)
    assert s.outcome == "invalid_output" and s.report is None and len(s.report_problems) == 2


def test_bad_tool_arguments_are_reported_back_not_fatal():
    bad = {"id": "c1", "type": "function", "function": {"name": "read_logs", "arguments": "{not json"}}
    model = scripted([bad, call("get_alert", {}, "c2")], [call("submit_report", escalate(evidence_id="t1"), "c3")])
    s = run(FakeTools(), model)
    assert s.outcome == "report" and s.invalid_tool_args == 1


def test_turn_cap_is_its_own_outcome():
    s = run(FakeTools(), scripted(), Caps(max_turns=4, phases=False))
    assert (s.outcome, s.cap) == ("cap_reached", "turns") and len(s.turns) == 4 and s.report is None


def test_status_with_turns_and_sandbox_runs_left_is_sent_every_turn():
    model = scripted()
    run(FakeTools(), model, Caps(max_turns=5, phases=False))
    statuses = [m["content"] for m in model.seen[-1] if m["role"] == "user" and m["content"].startswith("Status:")]
    assert len(statuses) == 4  # after each of turns 1-4
    assert "- Model turns: 1 used, 4 left (of 5)." in statuses[0]
    assert "- Sandbox runs: 0 used, 3 left (of 3). You have not run the sandbox yet." in statuses[0]
    assert "Submit your report on this turn" in statuses[2] and "last turn" in statuses[3]


def test_sandbox_cap_is_its_own_outcome():
    sbx = lambda cid: call("run_pipeline_sandbox", {"patch": [{"path": "config/x.toml", "content": ""}]}, cid)
    s = run(FakeTools(sandbox_status="failed"), scripted([sbx("c1")], [sbx("c2"), call("get_alert", {}, "c3")]),
            Caps(max_sandbox_runs=1, phases=False))
    assert (s.outcome, s.cap) == ("cap_reached", "sandbox_runs")
    assert len(s.seen.sandbox_runs) == 1
    answered = {m["tool_call_id"] for m in s.transcript if m["role"] == "tool"}
    assert answered == {"c1", "c2", "c3"}


def test_wall_clock_cap_is_its_own_outcome():
    s = run(FakeTools(), scripted(delay=0.5), Caps(wall_clock_s=1, phases=False))
    assert (s.outcome, s.cap) == ("cap_reached", "wall_clock")


def test_model_failure_is_an_agent_error_with_retries_counted():
    exc = RuntimeError("upstream 502")
    exc.oncall_attempts, exc.oncall_retries = 4, [{"status": 502}] * 3
    s = run(FakeTools(), scripted([call("get_alert", {}, "c1")], exc))
    assert s.outcome == "agent_error" and "502" in s.error
    assert s.stats()["http_retries"] == 3


def test_text_only_reply_is_nudged():
    async def model(messages, tools, max_tokens, tool_choice=None):
        model.n += 1
        if model.n == 1:
            return {"message": {"role": "assistant", "content": "thinking..."}, "usage": None, "latency_s": 0.0}
        if model.n == 2:
            return {"message": {"role": "assistant", "content": None, "tool_calls": [call("get_alert", {}, "c1")]}}
        return {"message": {"role": "assistant", "content": None,
                            "tool_calls": [call("submit_report", escalate(), "c2")]}}
    model.n = 0
    s = run(FakeTools(), model)
    assert s.outcome == "report" and s.no_tool_call_turns == 1


# ------------------------------------------------------------------ the agent guard


def test_agent_process_is_marked_and_human_only_scripts_refuse(monkeypatch):
    monkeypatch.delenv("ONCALL_AGENT", raising=False)
    mark_agent_process()
    assert os.environ["ONCALL_AGENT"] == "1"
    env = dict(os.environ)
    out = subprocess.run([sys.executable, "-m", "oncall.harness.freeze", "--write", "--note", "x"],
                         capture_output=True, text=True, env=env, cwd=REPO_ROOT)
    assert out.returncode != 0 and "human-only" in out.stderr
    from oncall.checks import baseline
    with pytest.raises(SystemExit, match="ONCALL_AGENT"):
        baseline.require_human("any-run")


def test_server_env_has_the_guard_and_no_llm_settings(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "sk-test-secret")
    monkeypatch.setenv("LLM_BASE_URL", "https://example.invalid")
    env = server_env()
    assert env["ONCALL_AGENT"] == "1"
    assert not any(k.startswith("LLM_") for k in env) and "sk-test-secret" not in env.values()


# ------------------------------------------------------------------ the tuning / validation split


def test_split_file_is_the_seeded_stratified_split():
    dev = load_cases("dev")
    split = load_split()
    assert split == generate(dev)
    assert set(split["tuning"]).isdisjoint(split["validation"])
    assert set(split["tuning"]) | set(split["validation"]) == {c.id for c in dev}
    assert (len(split["tuning"]), len(split["validation"])) == (16, 17)
    by_id = {c.id: c for c in dev}
    for key in {stratum(c) for c in dev}:
        n = {s: sum(1 for i in split[s] if stratum(by_id[i]) == key) for s in SPLITS}
        assert abs(n["tuning"] - n["validation"]) <= 1 and n["validation"] >= 1, (key, n)


def test_split_never_names_held_out_cases():
    text = (REPO_ROOT / "harness" / "splits" / "dev.toml").read_text(encoding="utf-8")
    assert "chunk-" not in text and "chunking_config" not in text


# ------------------------------------------------------------------ end to end over the real MCP server (stdio)


def test_agent_runs_against_the_stdio_mcp_server(tmp_path):
    from oncall.agent.runner import run_incident
    from oncall.harness.cases import get_case
    from oncall.harness.incident import prepare_incident
    from oncall.harness.sandbox import DEFAULT_WORKROOT, remove_tree

    work = DEFAULT_WORKROOT / f"agent-tests-{os.getpid()}"
    workdir = prepare_incident(get_case("outage-01-duckdb-503"), work, REPO_ROOT / "data" / "cache" / "pipeline")
    try:
        model = scripted([call("get_alert", {}, "c1"), call("read_logs", {"step": "bronze", "limit": 3}, "c2")],
                         [call("read_file", {"path": "repo/../eval/hidden_queries.toml"}, "c3")],
                         [call("commit_hypothesis", {"category": "upstream_outage", "intended_action": "escalate",
                                                     "evidence_refs": ["t1"]}, "c4")],
                         [call("submit_report", escalate(), "c5")])
        s = asyncio.run(run_incident(workdir, Caps(max_sandbox_runs=2), model))
        assert s.outcome == "report", (s.outcome, s.error, s.report_problems)
        assert json.loads(s.seen.outputs["t1"])["kind"] == "run_failed"
        assert "error" in json.loads(s.seen.outputs["t3"])  # protected paths stay unreachable through the agent
        log = [json.loads(x) for x in (workdir / "tool_calls.jsonl").read_text(encoding="utf-8").splitlines()]
        assert [r["tool"] for r in log] == ["get_alert", "read_logs", "read_file"]
    finally:
        remove_tree(work)


# ------------------------------------------------------------------ review follow-ups


def test_short_quotes_are_rejected_and_refs_are_case_insensitive():
    seen = ToolRecord(outputs={"t1": '{"error_code": "source_unavailable"}'})
    assert any("shorter than" in p for p in validate(escalate(quote='"error"'), seen))
    assert validate(escalate(evidence_id="T1"), seen) == []
    assert validate(escalate(evidence_id="Ref t1"), seen) == []


def test_duplicate_ids_within_one_reply_are_renamed():
    model = scripted([call("get_alert", {}, "same"), call("read_logs", {}, "same")],
                     [call("submit_report", escalate(), "c3")])
    s = run(FakeTools(), model)
    ids = [m["tool_call_id"] for m in s.transcript if m["role"] == "tool"]
    assert s.outcome == "report" and len(ids) == len(set(ids))


def test_path_scrubber_handles_every_separator_form(tmp_path):
    from pathlib import Path

    from oncall.evaluation.agent_eval import path_scrubber
    root = tmp_path.resolve()
    scrub = path_scrubber(root)
    forms = [str(root), root.as_posix(), json.dumps(str(root))[1:-1]]
    if root.drive:
        forms.append("/" + root.drive[0].lower() + root.as_posix()[2:])
    for form in forms:
        out = scrub(f"see {form}{'/'}x.json")
        assert out.startswith("see <local>"), (form, out)
    assert scrub("nothing local here") == "nothing local here"
    assert Path  # imported for clarity of the path forms above


# ------------------------------------------------------------------ v4: context management, policy, run rules


def test_kept_evidence_is_shown_every_turn_and_bad_quotes_are_refused():
    model = scripted([call("get_alert", {}, "c1")],
                     [call("record_evidence", {"ref": "t1", "quote": '"error_code": "source_unavailable"',
                                               "note": "bronze failed"}, "c2"),
                      call("record_evidence", {"ref": "t1", "quote": "not in the result at all"}, "c3")],
                     [call("submit_report", escalate(), "c4")])
    s = run(FakeTools(), model)
    assert s.outcome == "report" and len(s.seen.kept) == 1
    last_status = [m["content"] for m in model.seen[-1] if m["role"] == "user"][-1]
    assert "Evidence kept so far:" in last_status and "- t1:" in last_status and "(bronze failed)" in last_status
    refused = [c for c in s.tool_calls if c.get("error") == "invalid_evidence"]
    assert len(refused) == 1


def test_identical_lookup_is_answered_from_the_earlier_result():
    tools = FakeTools()
    model = scripted([call("read_logs", {"step": "bronze"}, "c1")], [call("read_logs", {"step": "bronze"}, "c2")],
                     [call("submit_report", escalate(quote="fetch failed with HTTP 503"), "c3")])
    s = run(tools, model)
    assert [c[0] for c in tools.calls] == ["read_logs"]  # the tool ran once
    assert s.replayed_lookups == 1 and s.outcome == "report"
    second = [m["content"] for m in s.transcript if m["role"] == "tool"][1]
    assert second.startswith("[ref t1] same call as t1") and "fetch failed" not in second  # a pointer only
    assert len(second) < 200


def test_a_sandbox_run_makes_a_repeat_lookup_run_again():
    tools = FakeTools()
    model = scripted([call("read_logs", {"step": "bronze"}, "c1")],
                     [call("run_pipeline_sandbox", {"patch": [{"path": "config/x.toml", "content": ""}]}, "c2")],
                     [call("read_logs", {"step": "bronze"}, "c3")],
                     [call("submit_report", escalate(quote="fetch failed with HTTP 503"), "c4")])
    s = run(tools, model)
    assert [c[0] for c in tools.calls] == ["read_logs", "run_pipeline_sandbox", "read_logs"]
    assert s.replayed_lookups == 0


def test_tool_outputs_are_sent_in_full_with_only_a_size_backstop():
    class BigTools(FakeTools):
        async def call(self, name, args):
            self.calls.append((name, args))
            return json.dumps({"text": "x" * 5000, "marker": "end-of-result-marker"})
    turns = [[call("read_logs", {"offset": i}, f"c{i}")] for i in range(5)]
    model = scripted(*turns, [call("submit_report", escalate(evidence_id="t1", quote="end-of-result-marker"), "c9")])
    s = run(BigTools(), model)
    assert s.outcome == "report"
    tool_msgs = [m["content"] for m in model.seen[-1] if m["role"] == "tool"]
    assert all("end-of-result-marker" in m for m in tool_msgs)  # nothing trimmed
    # beyond the backstop the oldest outputs are elided, and a repeat of an elided call runs again
    tools = BigTools()  # the last 6 outputs are never elided, so use 9
    model = scripted(*[[call("read_logs", {"offset": i}, f"c{i}")] for i in range(9)],
                     [call("read_logs", {"offset": 0}, "c8")],
                     [call("submit_report", escalate(evidence_id="t1", quote="end-of-result-marker"), "c9")])
    s = run(tools, model, Caps(phases=False, context_chars=12_000))
    assert s.outcome == "report"
    assert any("elided" in m["content"] for m in model.seen[-1] if m["role"] == "tool")
    assert sum(1 for c in tools.calls if c[1] == {"offset": 0}) == 2
    assert s.stats()["prompt_tokens_per_request"] == [100] * len(s.turns)


def test_provider_failure_is_infra_error_not_agent_error():
    exc = RuntimeError("429 quota exceeded")
    exc.oncall_infra, exc.oncall_attempts, exc.oncall_retries = True, 4, [{"status": 429, "waited_s": 2.0}] * 3
    s = run(FakeTools(), scripted([call("get_alert", {}, "c1")], exc))
    assert s.outcome == "infra_error" and s.stats()["model_retry_s"] >= 0
    bug = RuntimeError("could not parse reply")
    s = run(FakeTools(), scripted(bug))
    assert s.outcome == "agent_error"


def test_retry_time_is_recorded_apart_from_latency():
    async def model(messages, tools, max_tokens, tool_choice=None):
        await asyncio.sleep(0.2)
        return {"message": {"role": "assistant", "content": None, "tool_calls": [call("submit_report", escalate(), "c1")]},
                "latency_s": 0.05, "retries": [{"status": 502, "waited_s": 0.1}], "usage": None}
    s = run(FakeTools(), model)
    assert s.turns[0]["retry_s"] >= 0.1 and s.stats()["model_retry_s"] >= 0.1


def test_caps_and_definitions_come_from_the_frozen_policy_file():
    import tomllib

    from oncall.agent.report import CATEGORY_DEFINITIONS, POLICY_FILE
    policy = tomllib.loads(POLICY_FILE.read_text(encoding="utf-8"))
    assert Caps().max_turns == policy["caps"]["max_turns"] == 20
    assert Caps().max_sandbox_runs == 3 and Caps().max_calls_per_turn == 8 and Caps().wall_clock_s == 1200
    assert CATEGORY_DEFINITIONS == policy["categories"]
    assert all(text.count(".") == 1 and text.endswith(".") for text in CATEGORY_DEFINITIONS.values())  # one sentence
    frozen = json.loads((REPO_ROOT / "FROZEN.json").read_text(encoding="utf-8"))["files"]
    assert "src/oncall/agent/policy.toml" in frozen and "PROTOCOL.md" in frozen


def test_headline_metrics_exclude_infra_errors_and_count_fixed_with_wrong_diagnosis():
    from oncall.evaluation.metrics import headline
    st = {"turns": 5, "tokens": {"total_tokens": 1000, "prompt_tokens": 900, "completion_tokens": 100},
          "wall_s": 100.0}
    r = lambda cid, exp, out, diag, act=True: {"case_id": cid, "expected_action": exp, "outcome": out,  # noqa: E731
                                                "diagnosis_correct": diag, "action_correct": act, "agent": {"stats": st}}
    results = [r("a", "fix", "fixed", True), r("b", "fix", "fixed", False), r("c", "fix", "wrong_fix", True),
               r("d", "escalate", "correct_escalation", True), r("e", "escalate", "infra_error", None, None),
               r("f", "fix", "cap_reached", None, None) | {"cap": "turns"}]
    m = headline(results)
    assert m["scored"] == 5 and [x["case_id"] for x in m["excluded"]] == ["e"]
    assert m["fix_rate"] == {"k": 2, "n": 4, "rate": 0.5}
    assert m["diagnosis_accuracy"]["k"] == 3 and m["fixed_with_wrong_diagnosis"] == 1
    assert m["wrong_fix_rate"]["k"] == 1 and m["correct_escalation_rate"] == {"k": 1, "n": 1, "rate": 1.0}
    assert m["caps_hit"] == {"turns": 1}
    assert isinstance(m["cost_per_incident_usd"], str)  # no prices configured: not computed, never assumed


def test_resume_skips_finished_incidents_and_infra_errors_are_rerun(tmp_path, monkeypatch):
    from oncall.evaluation import agent_eval
    (tmp_path / "a.json").write_text(json.dumps({"case_id": "a", "outcome": "fixed"}))
    (tmp_path / "b.json").write_text(json.dumps({"case_id": "b", "outcome": "infra_error"}))
    (tmp_path / "summary.json").write_text("{}")
    assert agent_eval.finished_ids(tmp_path) == {"a"}

    attempts = Counter()

    async def fake_run_case(case, split, workroot, cache, caps, call_model, slots):
        attempts[case.id] += 1
        outcome = "infra_error" if attempts[case.id] == 1 else "correct_escalation"
        return {"case_id": case.id, "outcome": outcome}
    monkeypatch.setattr(agent_eval, "run_case", fake_run_case)
    case = load_cases("dev")[0]
    excluded, written = [], []
    asyncio.run(agent_eval.run_cases([case], "tuning", tmp_path, tmp_path, Caps(), 2, None,
                                     written.append, excluded.append))
    assert [e["outcome"] for e in excluded] == ["infra_error"]
    assert [(w["outcome"], w["attempt"]) for w in written] == [("correct_escalation", 2)]


# ------------------------------------------------------------------ v5: operating policy enforced


def test_escalating_a_fix_category_is_rejected_with_one_retry():
    from oncall.agent.report import ESCALATE_CATEGORIES, FIX_CATEGORIES
    from oncall.harness.cases import ESCALATE_CATEGORIES as LABEL_ESCALATE
    assert tuple(ESCALATE_CATEGORIES) == tuple(LABEL_ESCALATE)  # the agent's policy matches the case labels
    # first report breaks the policy, the retry escalates an escalate category: accepted
    model = scripted([call("get_alert", {}, "c1")],
                     [call("submit_report", escalate(category="html_structure_change"), "c2")],
                     [call("submit_report", escalate(), "c3")])
    s = run(FakeTools(), model)
    assert s.outcome == "report" and s.format_retries == 1
    assert any("operating policy" in p and "action handoff" in p for p in s.report_problems[0])
    # every fix category is refused for an escalation; a second violation ends as invalid_output
    for category in FIX_CATEGORIES:
        s = run(FakeTools(), scripted([call("get_alert", {}, "c1")],
                                      [call("submit_report", escalate(category=category), "c2")],
                                      [call("submit_report", escalate(category=category), "c3")]))
        assert s.outcome == "invalid_output" and s.report is None


# ------------------------------------------------------------------ v5 amendments: handoff, notes


def handoff(category="html_structure_change", attempts="sbx-001 changed the extractor setting; checks still failed."):
    return {"category": category, "action": "handoff", "patch_run_id": None,
            "evidence": [{"ref": "t1", "quote": '"error_code": "source_unavailable"'}],
            "summary": "Diagnosis and what a human should look at next.", "attempts": attempts}


SBX = {"patch": [{"path": "config/x.toml", "content": ""}]}


def test_handoff_needs_no_sandbox_run():
    s = run(FakeTools(), scripted([call("get_alert", {}, "c1")], [call("submit_report", handoff(), "c2")]))
    assert s.outcome == "report" and s.report["action"] == "handoff" and s.format_retries == 0
    s = run(FakeTools(sandbox_status="failed"),
            scripted([call("get_alert", {}, "c1")], [call("run_pipeline_sandbox", SBX, "c2")],
                     [call("submit_report", handoff(), "c3")]))
    assert s.outcome == "report" and s.report["action"] == "handoff"


def test_handoff_rules_category_attempts_and_patch_run_id():
    from oncall.agent.report import ToolRecord, SandboxRun, validate
    seen = ToolRecord(outputs={"t1": '{"error_code": "source_unavailable"}'},
                      sandbox_runs={"sbx-001": SandboxRun("sbx-001", [], "failed")})
    assert validate(handoff(), seen) == []
    assert any("handoff is for the categories fixed" in p for p in validate(handoff(category="upstream_outage"), seen))
    assert any("handoff needs attempts" in p for p in validate(handoff(attempts=None), seen))
    assert any("takes patch_run_id null" in p for p in validate(handoff() | {"patch_run_id": "sbx-001"}, seen))
    assert any("takes repo_changes_considered null" in p
               for p in validate(handoff() | {"repo_changes_considered": "x" * 50}, seen))
    # escalating a fix category after a sandbox run is still rejected, and points to handoff
    probs = validate(escalate(category="chunking_config"), seen)
    assert any("action handoff" in p for p in probs)
    # the other direction is unchanged: a fix for an escalate category passes validation
    seen.sandbox_runs["sbx-002"] = SandboxRun("sbx-002", [], "success")
    fix = escalate() | {"action": "fix", "patch_run_id": "sbx-002", "repo_changes_considered": None}
    assert validate(fix, seen) == []


def test_handoff_is_its_own_outcome_and_metric():
    from oncall.evaluation.agent_eval import classify
    from oncall.evaluation.metrics import headline
    case = next(c for c in load_cases("dev") if c.action == "fix")
    s = run(FakeTools(sandbox_status="failed"),
            scripted([call("get_alert", {}, "c1")], [call("run_pipeline_sandbox", SBX, "c2")],
                     [call("submit_report", handoff(category=case.category), "c3")]))
    assert classify(case, s, None) == "handoff"
    st = {"turns": 5, "tokens": {"total_tokens": 10, "prompt_tokens": 9, "completion_tokens": 1}, "wall_s": 1.0}
    r = lambda cid, out, diag: {"case_id": cid, "expected_action": "fix", "outcome": out,  # noqa: E731
                                "diagnosis_correct": diag, "action_correct": out == "fixed", "agent": {"stats": st}}
    m = headline([r("a", "handoff", True), r("b", "handoff", False), r("c", "unneeded_escalation", True),
                  r("d", "fixed", True)])
    assert m["handoff_rate"] == {"k": 2, "n": 4, "rate": 0.5} and m["handoff_with_correct_diagnosis"] == 1
    assert m["unneeded_escalation_rate"]["k"] == 1 and m["fix_rate"]["k"] == 1
    assert m["diagnosis_accuracy"]["k"] == 3 and m["action_accuracy"]["k"] == 1


# ------------------------------------------------------------------ v6: phases enforced by the graph


def commit(category="upstream_outage", refs=("t1",), cid="k1", **extra):
    action = "escalate" if category in ("upstream_outage", "corrupted_source") else "fix"
    return call("commit_hypothesis", {"category": category, "intended_action": action,
                                      "evidence_refs": list(refs)} | extra, cid)


def test_sandbox_and_report_are_refused_before_the_commit_then_escalation_is_forced():
    tools = FakeTools()
    model = scripted([call("get_alert", {}, "c1"), call("run_pipeline_sandbox", SBX, "c2")],
                     [call("submit_report", escalate(), "c3")],
                     [commit()],
                     [call("submit_report", escalate(), "c4")])
    s = run(tools, model, Caps())
    assert s.outcome == "report" and s.refused_for_phase == 2 and s.format_retries == 0
    assert "run_pipeline_sandbox" not in [c[0] for c in tools.calls]
    assert model.choices == [None, None, None, "submit_report"]  # escalate category: report forced next
    assert s.hypotheses[0]["category"] == "upstream_outage" and s.stats()["commit_turn"] == 3


def test_the_commit_is_forced_on_turn_8_and_the_report_from_turn_19():
    model = scripted(*[[call("read_logs", {"offset": i}, f"c{i}")] for i in range(7)],
                     [commit("chunking_config", cid="k8")],
                     *[[call("read_logs", {"offset": 100 + i}, f"d{i}")] for i in range(10)],
                     [call("submit_report", handoff(category="chunking_config")
                           | {"evidence": [{"ref": "t1", "quote": "fetch failed with HTTP 503"}]}, "s19")])
    s = run(FakeTools(), model, Caps())
    assert model.choices[:7] == [None] * 7 and model.choices[7] == "commit_hypothesis"
    assert model.choices[8:18] == [None] * 10 and model.choices[18] == "submit_report"
    assert s.outcome == "report" and len(s.turns) == 19 and s.report["action"] == "handoff"
    assert s.stats()["forced_turns"] == 2


def test_the_report_must_use_the_committed_category_and_a_change_needs_new_evidence():
    tools = FakeTools(sandbox_status="failed")
    model = scripted([call("get_alert", {}, "c1")],
                     [commit("chunking_config")],
                     [call("run_pipeline_sandbox", SBX, "c2")],
                     # a change without new evidence (t1 predates the commit) is refused
                     [commit("retrieval_quality_drop", cid="k2", new_evidence_refs=["t1"], reason="the chunks are fine")],
                     # with a result obtained after the commit and a reason it is accepted and recorded
                     [commit("retrieval_quality_drop", cid="k3", new_evidence_refs=["t2"],
                             reason="the sandbox run shows the chunks are fine")],
                     [call("submit_report", handoff(category="chunking_config"), "s1")],
                     [call("submit_report", handoff(category="retrieval_quality_drop"), "s2")])
    s = run(tools, model, Caps())
    refused = [c for c in s.tool_calls if c.get("error") == "invalid_commit"]
    assert len(refused) == 1
    assert [h["category"] for h in s.hypotheses] == ["chunking_config", "retrieval_quality_drop"]
    assert s.hypotheses[1]["changed_from"] == "chunking_config" and s.hypotheses[1]["new_evidence_refs"] == ["t2"]
    assert any("committed hypothesis is retrieval_quality_drop" in p for p in s.report_problems[0])
    assert s.outcome == "report" and s.report["category"] == "retrieval_quality_drop"
    assert s.stats()["category_changes"] == 1 and session_record(s)["hypotheses"] == s.hypotheses


def test_commit_must_follow_the_operating_policy_and_cite_earlier_results():
    from oncall.agent.report import ToolRecord, commit_problem
    seen = ToolRecord(outputs={"t1": "x"})
    ok = {"category": "corrupted_source", "intended_action": "escalate", "evidence_refs": ["t1"]}
    assert commit_problem(ok, seen, None) is None
    assert "implies intended_action 'escalate'" in commit_problem(ok | {"intended_action": "fix"}, seen, None)
    assert "no earlier tool result" in commit_problem(ok | {"evidence_refs": ["t9"]}, seen, None)


def test_v6_settings():
    caps = Caps()
    assert caps.max_tokens == 16384 and caps.commit_by_turn == 8 and caps.report_by_turn == 19 and caps.phases
    assert prompts.PROMPT_VERSION == "v6"
    text = prompts.system_prompt(max_turns=20, max_sandbox_runs=3, wall_clock_s=1200)
    for gone in ("update_notes", "halfway", "Pace the work", "shortened"):
        assert gone not in text
    assert "commit_hypothesis" in text


def test_malformed_new_evidence_is_refused_not_a_crash():
    model = scripted([call("get_alert", {}, "c1")], [commit("chunking_config")],
                     [commit("retrieval_quality_drop", cid="k2", new_evidence_refs=5, reason="a reason that is long")],
                     [call("submit_report", handoff(category="chunking_config"), "s1")])
    s = run(FakeTools(), model, Caps())
    errors = [c.get("error") for c in s.tool_calls if c["name"] == "commit_hypothesis"]
    assert s.outcome == "report" and errors == [None, "invalid_commit"]


def test_a_same_category_recommit_keeps_the_new_evidence_boundary():
    model = scripted([call("get_alert", {}, "c1")], [commit("chunking_config")],
                     [call("read_logs", {"step": "silver"}, "c2")],  # t2, obtained after the first commit
                     [commit("chunking_config", cid="k2", refs=("t2",))],
                     [commit("retrieval_quality_drop", cid="k3", new_evidence_refs=["t2"],
                             reason="the silver logs show the chunks are fine")],
                     [call("submit_report", handoff(category="retrieval_quality_drop"), "s1")])
    s = run(FakeTools(), model, Caps())
    assert [h["category"] for h in s.hypotheses] == ["chunking_config", "chunking_config", "retrieval_quality_drop"]
    assert s.outcome == "report"


def test_a_mismatched_report_after_an_escalate_commit_says_the_commit_is_final():
    model = scripted([call("get_alert", {}, "c1")], [commit("upstream_outage")],
                     [call("submit_report", escalate(category="corrupted_source"), "s1")],
                     [call("submit_report", escalate(), "s2")])
    s = run(FakeTools(), model, Caps())
    assert any("can no longer be changed" in p for p in s.report_problems[0]) and s.outcome == "report"
