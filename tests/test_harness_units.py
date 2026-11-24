"""Unit tests for mutations, patch application, mode-specific thresholds and the human-only baseline."""

import io
import json
import random

import pytest

from oncall.checks import baseline, health
from oncall.config import REPO_ROOT
from oncall.harness import mutations
from oncall.harness.sandbox import apply_patch

PAGE = (b"<!DOCTYPE html><html><head><title>T</title></head><body><nav>menu</nav><main><h1>Title</h1>"
        b"<p>Alpha beta gamma delta.</p><p>Second paragraph text.</p></main></body></html>")


@pytest.mark.parametrize("name", sorted(mutations.HTML_TRANSFORMS))
def test_transforms_are_deterministic(name):
    fn = mutations.HTML_TRANSFORMS[name]
    assert fn(PAGE, random.Random("x")) == fn(PAGE, random.Random("x"))


@pytest.mark.parametrize("name", ["json_island", "x_template", "iframe_srcdoc", "base64_attr"])
def test_structure_changes_keep_the_text_in_the_html(name):
    out = mutations.HTML_TRANSFORMS[name](PAGE, random.Random("x"))
    import base64 as b64
    import html

    decoded = out.decode()
    if name == "base64_attr":
        encoded = decoded.split('data-content="')[1].split('"')[0]
        decoded = b64.b64decode(encoded).decode()
    assert "Alpha beta gamma delta." in html.unescape(decoded)


@pytest.mark.parametrize("name", ["blank_template", "maintenance_page", "garble", "lorem"])
def test_corruptions_remove_the_text(name):
    out = mutations.HTML_TRANSFORMS[name](PAGE, random.Random("x"))
    assert b"Alpha beta gamma delta." not in out


def test_apply_patch_refuses_protected_paths_and_applies_nothing(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "pipeline.toml").write_text("a = 1\n")
    bad = apply_patch(tmp_path, [{"path": "config/pipeline.toml", "old": "a = 1", "new": "a = 2"},
                                 {"path": "src/oncall/checks/thresholds.json", "content": "{}"}])
    assert bad == ["src/oncall/checks/thresholds.json"]
    assert (tmp_path / "config" / "pipeline.toml").read_text() == "a = 1\n"


def test_apply_patch_requires_unique_old_text(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "f.toml").write_text("x = 1\nx = 1\n")
    with pytest.raises(ValueError, match="2 times"):
        apply_patch(tmp_path, [{"path": "config/f.toml", "old": "x = 1", "new": "x = 2"}])


def test_apply_patch_refuses_paths_outside_the_allowlist_and_the_repo(tmp_path):
    for path in ["README.md", "src/sitecustomize.py", "C:/Temp/x.py", "G:/x/eval/hidden_queries.toml", "../x.toml"]:
        assert apply_patch(tmp_path, [{"path": path, "content": "x"}]) == [path]
    assert not any(tmp_path.rglob("*"))


def test_live_mode_uses_the_wider_retrieval_margin():
    t = json.loads(health.thresholds_path(REPO_ROOT).read_text())
    m = json.loads(json.dumps(t["baseline"]))
    m["retrieval"]["standard"]["hits"] = 18  # lost 2 queries
    fixture = {(r["check"], r["scope"]): r["passed"] for r in health.evaluate(m, t, "fixture")}
    live = {(r["check"], r["scope"]): r["passed"] for r in health.evaluate(m, t, "live")}
    assert fixture[("retrieval_hits", "standard")] is False
    assert live[("retrieval_hits", "standard")] is True


class FakeStdin(io.StringIO):
    def __init__(self, tty):
        super().__init__()
        self._tty = tty

    def isatty(self):
        return self._tty


def test_rebaseline_is_human_only():
    with pytest.raises(SystemExit, match="ONCALL_AGENT"):
        baseline.require_human("r1", env={"ONCALL_AGENT": "1"}, stdin=FakeStdin(True), ask=lambda p: "r1")
    with pytest.raises(SystemExit, match="interactive"):
        baseline.require_human("r1", env={}, stdin=FakeStdin(False), ask=lambda p: "r1")
    with pytest.raises(SystemExit, match="did not match"):
        baseline.require_human("r1", env={}, stdin=FakeStdin(True), ask=lambda p: "nope")
    baseline.require_human("r1", env={}, stdin=FakeStdin(True), ask=lambda p: "r1")  # a person at a terminal


def test_baseline_main_refuses_without_a_terminal(monkeypatch):
    monkeypatch.setattr("sys.stdin", FakeStdin(False))
    with pytest.raises(SystemExit):
        baseline.main(["--run-id", "anything"])


def test_incident_dirs_are_opaque():
    from oncall.harness.cases import load_cases
    from oncall.harness.sandbox import incident_dirname

    for case in load_cases("dev"):
        name = incident_dirname(case.id)
        assert name.startswith("inc-") and not any(w in name for w in case.id.split("-") if len(w) > 3)


def test_pipeline_env_carries_no_secrets(monkeypatch, tmp_path):
    from oncall.harness.cases import load_cases
    from oncall.harness.sandbox import Incident, pipeline_env

    monkeypatch.setenv("LLM_API_KEY", "sk-secret")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secret")
    case = load_cases("dev")[0]
    inc = Incident(case, tmp_path, tmp_path / "repo", tmp_path / "up", tmp_path / "data", {})
    env = pipeline_env(inc, tmp_path / "repo", None)
    assert "LLM_API_KEY" not in env and "GITHUB_TOKEN" not in env
    assert env["PYTHONPATH"].endswith("src")


def test_empty_patch_is_not_a_wrong_fix(tmp_path):
    from oncall.evaluation.verify import verify_patch
    from oncall.harness.cases import load_cases
    from oncall.harness.sandbox import Incident

    for action in ("fix", "escalate"):
        case = next(c for c in load_cases("dev") if c.action == action)
        inc = Incident(case, tmp_path, tmp_path / "repo", tmp_path / "up", tmp_path / "data", {})
        assert verify_patch(inc, [], label="x") == {"correct": False, "wrong_fix": False, "applied": False,
                                                    "reason": "empty patch"}
