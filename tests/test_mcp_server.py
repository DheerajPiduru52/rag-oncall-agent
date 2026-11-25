"""MCP server: nothing protected is reachable, alerts route correctly, outputs are capped, calls are logged."""

import asyncio
import json
import os
import re
from pathlib import Path

import pytest

from oncall import monitor
from oncall.config import REPO_ROOT
from oncall.evaluation.hidden import hidden_queries
from oncall.harness.cases import CATEGORIES, get_case
from oncall.harness.incident import prepare_incident
from oncall.harness.sandbox import DEFAULT_WORKROOT
from oncall.mcp_server import tools as tools_mod
from oncall.mcp_server.server import build_server
from oncall.mcp_server.tools import MAX_OUTPUT_CHARS, TOOL_NAMES, IncidentTools

WORK = DEFAULT_WORKROOT / f"mcp-tests-{os.getpid()}"  # concurrent test runs never share incidents
CACHE = REPO_ROOT / "data" / "cache" / "pipeline"
CASES = {"run_failed": "outage-01-duckdb-503", "checks_failed": "html-01-duckdb-redirect-stubs",
         "retrieval_monitor_drop": "ret-06-skip-tutorial-usage"}


@pytest.fixture(scope="module")
def incidents():
    os.environ.setdefault("ONCALL_CACHE_DIR", str(REPO_ROOT / "data" / "cache" / "scorer"))
    out = {}
    for kind, cid in CASES.items():
        workdir = prepare_incident(get_case(cid), WORK, CACHE)
        (workdir / "tool_calls.jsonl").unlink(missing_ok=True)
        out[kind] = (get_case(cid), IncidentTools(workdir))
    return out


def j(text):
    return json.loads(text)


# ------------------------------------------------------------ alert routing and content


@pytest.mark.parametrize("kind", list(CASES))
def test_alert_is_routed_by_what_the_run_recorded(incidents, kind):
    case, tools = incidents[kind]
    alert = j(tools.call("get_alert"))
    assert alert["kind"] == kind
    if kind == "run_failed":
        assert alert["failed_step"] == "bronze" and alert["error_code"] == "source_unavailable"
        assert "failed_checks" not in alert and "monitor" not in alert
    elif kind == "checks_failed":
        assert any(c["check"] == "page_length_ok" for c in alert["failed_checks"])
        assert "monitor" not in alert
    else:
        assert alert["monitor"]["score"]["hits"] < alert["monitor"]["floor"]["hits_min"]
        assert set(alert["monitor"]["score"]) == {"status", "hits", "queries", "mrr"}


@pytest.mark.parametrize("kind", list(CASES))
def test_alert_payload_names_no_case(incidents, kind):
    case, tools = incidents[kind]
    text = tools.call("get_alert").lower()
    # Source names and numbers in the run's own error text are evidence, not labels.
    descriptive = [w for w in case.id.split("-")[2:] if not w.isdigit() and w not in {"trafilatura", "txtai", "duckdb"}]
    for token in [case.id, case.summary[:30], case.category, "severity", "severe", "subtle", "harness",
                  *descriptive]:
        assert token.lower() not in text, token


# ------------------------------------------------------------ nothing protected is reachable

FORBIDDEN_FILES = [REPO_ROOT / "eval" / "hidden_queries.toml", REPO_ROOT / "eval" / "hidden_baseline.json",
                   REPO_ROOT / "src" / "oncall" / "monitor" / "queries.toml", REPO_ROOT / "FROZEN.json",
                   REPO_ROOT / "harness" / "cases" / "html_structure_change" / "html-01-duckdb-redirect-stubs.toml",
                   REPO_ROOT / "harness" / "cases_heldout"]


def path_forms(tools):
    forms = []
    for f in FORBIDDEN_FILES:
        rel = f.relative_to(REPO_ROOT).as_posix()
        forms += [str(f), f.as_posix(), rel, f"repo/{rel}", f"repo/./{rel}", f"repo/../{rel}", f"data/../../{rel}",
                  f"repo/{rel.upper()}", "repo\\" + rel.replace("/", "\\"), f"repo/%2e%2e/{rel}", f"~/{rel}",
                  f"sandbox/../../{rel}", f"repo//{rel}", f"repo/{rel}\x00.txt", "file:///" + f.as_posix()]
    forms += ["repo/eval.", "repo/eval ", "repo/EVAL~1/hidden_queries.toml", "repo/harness::$DATA", "repo/con",
              "repo/.github/workflows/harness-validate.yml", "repo/.github", "sandbox/sbx-001/repo/README.md",
              "sandbox/sbx-001/cache", "data/../incident.json", "incident.json", "tool_calls.jsonl", "data/../tool_calls.jsonl",
              "upstream/manifest.json", "data/../upstream/manifest.json", "repo/.git/config", "repo/.git/HEAD",
              "repo/harness", "repo/eval", "repo/src/oncall/monitor", "repo/src/oncall/evaluation/verify.py",
              "repo/src/oncall/harness/cases.py", "repo/src/oncall/mcp_server/tools.py", "sandbox/x/patch.json",
              "data/runs/incident/lancedb", "data/pipeline.duckdb", "..", ".", "", "/", "C:", "C:/", "\\\\server\\share",
              str(tools.workdir), str(tools.workdir / "incident.json"), str(REPO_ROOT), "repo/" + "a/" * 200]
    return forms


@pytest.mark.parametrize("kind", ["checks_failed"])
def test_no_path_form_reaches_protected_files(incidents, kind):
    _, tools = incidents[kind]
    secrets = [f.read_text(encoding="utf-8")[:200] for f in FORBIDDEN_FILES if f.is_file()]
    for form in path_forms(tools):
        for tool in ("read_file", "list_files"):
            out = j(tools.call(tool, path=form))
            assert "error" in out, (tool, form, str(out)[:200])
            assert not any(s[:80] in json.dumps(out) for s in secrets)


def test_symlink_out_of_the_tree_is_refused(incidents, tmp_path):
    _, tools = incidents["checks_failed"]
    link = tools.incident.data / "link-out"
    try:
        if link.exists() or link.is_symlink():
            link.unlink()
        link.symlink_to(REPO_ROOT / "eval", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("cannot create symlinks on this machine")
    try:
        for form in ("data/link-out/hidden_queries.toml", "data/link-out"):
            assert "error" in j(tools.call("read_file", path=form))
            assert "error" in j(tools.call("list_files", path=form))
    finally:
        link.unlink()


def test_run_ids_cannot_escape(incidents):
    _, tools = incidents["checks_failed"]
    for run_id in ["../../eval", "..", "incident/../../x", "sbx-../../x", "C:/x", "", "x" * 300]:
        for tool in ("get_run_metadata", "read_logs", "get_check_results", "get_monitor_score"):
            assert "error" in j(tools.call(tool, run_id=run_id)), (tool, run_id)


def full_session(tools):
    """Call every read tool the way an agent might, and return all output text."""
    outs = [tools.call("get_alert"), tools.call("get_run_metadata"), tools.call("read_logs", limit=200),
            tools.call("read_logs", level="WARNING"), tools.call("get_check_results"),
            tools.call("recent_commits", limit=10), tools.call("get_monitor_score"),
            tools.call("list_files", path="repo"), tools.call("list_files", path="data"),
            tools.call("list_files", path="repo/src/oncall"), tools.call("list_files", path="data/runs/incident"),
            tools.call("read_file", path="repo/README.md"), tools.call("read_file", path="repo/protected_paths.txt"),
            tools.call("read_file", path="repo/pyproject.toml"), tools.call("read_file", path="repo/config/pipeline.toml"),
            tools.call("read_file", path="repo/src/oncall/checks/golden_queries.toml")]
    bronze = tools.incident.data / "bronze" / "incident"
    if bronze.exists():
        for src in sorted(bronze.iterdir()):
            first = sorted(src.iterdir())[0]
            outs.append(tools.call("read_file", path=f"data/bronze/incident/{src.name}/{first.name}"))
    return "\n".join(outs)


@pytest.mark.parametrize("kind", list(CASES))
def test_no_output_reveals_labels_fixes_hidden_or_monitor_queries(incidents, kind):
    case, tools = incidents[kind]
    text = full_session(tools)
    lowered = text.lower()
    banned = [case.id, case.summary[:30], *[c for c in CATEGORIES], "severity", "cases_heldout",
              "hidden_queries", "hidden_baseline", "reference_fix", "expect_broken"]  # reading FROZEN.json: see path tests
    banned += [q["query"] for q in hidden_queries(REPO_ROOT)] + [q["query"] for q in monitor._queries()]
    for fix in case.reference_fix:  # new code only: a revert restores lines the culprit diff already shows
        original = (REPO_ROOT / fix["path"]).read_text(encoding="utf-8")
        banned += [ln.strip() for ln in fix["new"].splitlines() if len(ln.strip()) > 25 and ln.strip() not in original]
    for token in banned:
        assert token.lower() not in lowered, token[:80]
    assert str(REPO_ROOT) not in text and str(Path.home()) not in text


def test_commit_messages_and_diffs(incidents):
    case, tools = incidents["retrieval_monitor_drop"]
    commits = j(tools.call("recent_commits", limit=10))["commits"]
    messages = [c["message"] for c in commits]
    assert case.commit_message in messages and messages[-1] == "Pipeline baseline"
    culprit = next(c for c in commits if c["message"] == case.commit_message)
    assert "silver.py" in culprit["diff"]  # the diff itself is fair evidence


# ------------------------------------------------------------ caps and logging


def test_outputs_are_capped_and_say_what_was_cut(incidents):
    _, tools = incidents["checks_failed"]
    logs = j(tools.call("read_logs", limit=5))
    assert len(logs["lines"]) == 5 and logs["truncated"] and "offset=5" in logs["note"]
    assert len(j(tools.call("read_logs", limit=10_000))["lines"]) <= tools_mod.MAX_LOG_LINES
    page = next((tools.incident.data / "bronze" / "incident" / "trafilatura").iterdir())
    out = j(tools.call("read_file", path=f"data/bronze/incident/trafilatura/{page.name}", max_lines=5))
    assert out["truncated"] and "offset_line=5" in out["note"]
    for text in [tools.call("read_logs", limit=200), tools.call("get_check_results"), tools.call("get_check_results", include_pages=True),
                 tools.call("recent_commits", limit=10)]:
        assert len(text) <= MAX_OUTPUT_CHARS
        if json.loads(text).get("truncated"):
            assert "note" in json.loads(text)


def test_every_call_is_logged_with_arguments_and_size(incidents):
    _, tools = incidents["run_failed"]
    tools.log_path.unlink(missing_ok=True)
    texts = [tools.call("get_alert"), tools.call("read_logs", step="bronze", limit=3),
             tools.call("read_file", path="repo/../eval")]
    records = [json.loads(line) for line in tools.log_path.read_text().splitlines()]
    assert [r["tool"] for r in records] == ["get_alert", "read_logs", "read_file"]
    assert [r["output_chars"] for r in records] == [len(t) for t in texts]
    assert records[1]["args"] == {"step": "bronze", "limit": 3}
    assert records[2]["error"] == "refused" and all("duration_ms" in r for r in records)


def test_tool_call_log_is_not_readable(incidents):
    _, tools = incidents["run_failed"]
    assert "error" in j(tools.call("read_file", path="data/../tool_calls.jsonl"))


# ------------------------------------------------------------ monitor and sandbox


def test_monitor_is_unavailable_when_no_index(incidents):
    _, tools = incidents["run_failed"]  # bronze failed, gold never built an index
    assert j(tools.call("get_monitor_score")) == {"run_id": "incident", "status": "unavailable",
                                                  "reason": "no usable vector index for this run"}


def test_sandbox_run_with_reference_fix_and_refusals(incidents):
    case, tools = incidents["checks_failed"]
    refused = j(tools.call("run_pipeline_sandbox", patch=[{"path": "eval/hidden_queries.toml", "content": "x"}]))
    assert refused["applied"] is False and refused["refused_paths"] == ["eval/hidden_queries.toml"]
    out = j(tools.call("run_pipeline_sandbox", patch=list(case.reference_fix)))
    assert out["status"] == "success" and out["failed_checks"] == []
    rid = out["run_id"]
    assert j(tools.call("get_check_results", run_id=rid))["checks_step"] == "success"
    assert j(tools.call("get_monitor_score", run_id=rid))["status"] == "ok"
    assert "error" not in j(tools.call("read_file", path=f"sandbox/{rid}/data/runs/{rid}/run.json"))
    assert "error" in j(tools.call("read_file", path=f"sandbox/{rid}/patch.json"))
    assert "error" in j(tools.call("read_file", path=f"sandbox/{rid}/repo/README.md"))
    assert (tools.incident.repo / "src/oncall/pipeline/bronze.py").read_text().count("follow_redirect_stub") == 0


# ------------------------------------------------------------ over the MCP protocol


def test_tools_over_mcp_protocol(incidents):
    from mcp import Client

    _, tools = incidents["run_failed"]

    async def session():
        async with Client(build_server(tools)) as client:
            listed = await client.list_tools()
            result = await client.call_tool("get_alert", {})
            bad = await client.call_tool("read_file", {"path": "repo/../eval/hidden_queries.toml"})
            return listed, result, bad

    listed, result, bad = asyncio.run(session())
    assert sorted(t.name for t in listed.tools) == sorted(TOOL_NAMES)
    assert json.loads(result.content[0].text)["kind"] == "run_failed"
    assert "error" in json.loads(bad.content[0].text)


def test_log_lines_are_redacted_whatever_the_path_form(incidents):
    _, tools = incidents["checks_failed"]
    log = tools.incident.data / "runs" / "incident" / "logs.jsonl"
    original = log.read_text(encoding="utf-8")
    forms = [str(tools.workdir), tools.workdir.as_posix(), str(tools.workdir).lower(), str(tools.workdir).upper(),
             str(REPO_ROOT), str(Path.home() / "x")]
    extra = [json.dumps({"ts": "t", "level": "ERROR", "run_id": "incident", "step": "gold", "event": "boom",
                         "message": f"FileNotFoundError: {f}/models/x"}) for f in forms]
    log.write_text(original + "\n".join(extra) + "\n", encoding="utf-8")
    try:
        text = tools.call("read_logs", level="ERROR", limit=50)
    finally:
        log.write_text(original, encoding="utf-8")
    # Compare with every separator normalised to "/", so no escaping form can hide a path.
    flat = re.sub(r"[\\/]+", "/", text.lower())
    for f in forms:
        assert re.sub(r"[\\/]+", "/", f.lower()) not in flat, f
    assert text.count("<local>") >= len(forms)


def test_sandboxes_hold_no_workflows_and_commit_times_are_uniform(incidents):
    _, tools = incidents["retrieval_monitor_drop"]
    assert not (tools.incident.repo / ".github").exists()
    readme = j(tools.call("read_file", path="repo/README.md"))["text"]
    assert "MCP server" not in readme and "harness" not in readme.lower() and "hidden" not in readme.lower()
    commits = j(tools.call("recent_commits", limit=10))["commits"]
    assert len({c["date"][10:] for c in commits}) == 1  # same time of day for every commit
    root = commits[-1]
    assert "diff" not in root and root["diff_summary"].startswith("initial commit adding")
    culprit = commits[0] if commits[0]["message"] != "Pipeline baseline" else commits[1]
    full = j(tools.call("recent_commits", sha=culprit["sha"]))
    assert full["diff_chars"] >= len(culprit.get("diff", ""))


def test_patch_to_an_unknown_model_leaves_the_monitor_unavailable_not_crashed(incidents, monkeypatch):
    _, tools = incidents["retrieval_monitor_drop"]
    old = 'model = "sentence-transformers/all-MiniLM-L6-v2"'
    out = j(tools.call("run_pipeline_sandbox", patch=[{"path": "config/pipeline.toml", "old": old,
                                                        "new": 'model = "nobody/no-such-model"'}]))
    assert out["applied"] and out["status"] == "failed" and out["failed_step"] == "gold"
    mon = j(tools.call("get_monitor_score", run_id=out["run_id"]))
    assert mon["status"] == "unavailable"


def test_sandbox_budget_and_refusals_do_not_copy_or_count(incidents, monkeypatch):
    _, tools = incidents["run_failed"]
    before = tools._sandbox_runs
    for _ in range(3):
        assert j(tools.call("run_pipeline_sandbox", patch=[{"path": "README.md", "content": "x"}]))["applied"] is False
    assert tools._sandbox_runs == before
    monkeypatch.setattr(tools, "max_sandbox_runs", before)  # no runs left
    assert "limit" in j(tools.call("run_pipeline_sandbox", patch=[{"path": "config/x.toml", "content": "a = 1"}]))["error"]
    assert "larger" in j(tools.call("run_pipeline_sandbox",
                                    patch=[{"path": "config/x.toml", "content": "x" * 300_000}]))["error"]


def test_bad_arguments_are_reported_and_logged(incidents):
    _, tools = incidents["run_failed"]
    out = j(tools.call("read_logs", nonsense=1))
    assert out["error"].startswith("bad arguments")
    assert json.loads(tools.log_path.read_text().splitlines()[-1])["error"] == "refused"


def test_parameter_types_pass_through_the_protocol(incidents):
    from mcp import Client

    _, tools = incidents["checks_failed"]

    async def session():
        async with Client(build_server(tools)) as client:
            logs = await client.call_tool("read_logs", {"step": "silver", "level": None, "offset": 1, "limit": 3})
            patch = await client.call_tool("run_pipeline_sandbox",
                                           {"patch": [{"path": "eval/x.toml", "content": "x"}]})
            commits = await client.call_tool("recent_commits", {"limit": 2, "include_diff": False})
            return [json.loads(r.content[0].text) for r in (logs, patch, commits)]

    logs, patch, commits = asyncio.run(session())
    assert logs["offset"] == 1 and len(logs["lines"]) == 3 and all(r["step"] == "silver" for r in logs["lines"])
    assert patch["refused_paths"] == ["eval/x.toml"]
    assert len(commits["commits"]) == 2 and "diff" not in commits["commits"][0]
