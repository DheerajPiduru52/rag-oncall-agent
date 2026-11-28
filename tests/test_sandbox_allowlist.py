"""Incident repos are built from an allowlist: exactly the pipeline, nothing else, and no leaking text.

Replaces the blocklist after PROTOCOL.md was found readable in incident sandboxes (2026-11-27).
"""

from __future__ import annotations

import dataclasses
import shutil

import pytest

from oncall.config import REPO_ROOT
from oncall.harness import sandbox
from oncall.harness.cases import load_cases
from oncall.harness.sandbox import SANDBOX_GENERATED, SandboxLeak, materialise, sandbox_manifest

# The only shapes a manifest entry may have. A new entry outside these fails the test, so adding
# anything to an incident repo is a deliberate change here.
ALLOWED_SHAPES = ("src/oncall/pipeline/", "src/oncall/checks/", "config/")
ALLOWED_FILES = {"src/oncall/__init__.py", "src/oncall/config.py", "pyproject.toml", "uv.lock", ".python-version",
                 *SANDBOX_GENERATED}


def repo_files(repo):
    return {p.relative_to(repo).as_posix() for p in repo.rglob("*")
            if p.is_file() and ".git" not in p.relative_to(repo).parts}


def a_case():
    return next(c for c in load_cases("dev") if c.id == "dim-03-dim-typo-256")


def test_incident_repo_is_exactly_the_allowlist(tmp_path):
    inc = materialise(a_case(), tmp_path / "inc")
    present = repo_files(inc.repo)
    assert present == set(sandbox_manifest())
    for f in present:
        assert f in ALLOWED_FILES or f.startswith(ALLOWED_SHAPES), f
    for gone in ("PROTOCOL.md", "FROZEN.json", "scripts/probe_llm.py", "site/index.html", "src/oncall/llm.py",
                 "src/oncall/live/demo_pr.py", "src/oncall/pipeline/snapshot.py", "src/oncall/pipeline/history.py"):
        assert gone not in present, gone
    assert not [f for f in present if f.startswith(("tests/", "results/", "docs/", "harness/", "eval/", ".github/",
                                                    ".claude/", ".impeccable/", "src/oncall/monitor/"))]


def test_manifest_is_the_pipelines_import_closure():
    mods = sandbox.pipeline_modules()
    assert "src/oncall/pipeline/runner.py" in mods and "src/oncall/checks/health.py" in mods
    assert all(m.startswith(("src/oncall/pipeline/", "src/oncall/checks/")) or m in
               ("src/oncall/__init__.py", "src/oncall/config.py") for m in mods), mods
    edited = {m["path"] for s in ("dev",) for c in load_cases(s) for m in c.mutations if m["op"] == "edit"}
    assert edited <= set(sandbox_manifest())  # every case's mutation lands on a file that is there


def test_generated_files_describe_only_the_pipeline(tmp_path):
    inc = materialise(a_case(), tmp_path / "inc")
    protected = [ln for ln in (inc.repo / "protected_paths.txt").read_text().splitlines() if not ln.startswith("#")]
    present = repo_files(inc.repo)
    assert protected and all(any(f == p.rstrip("/") or f.startswith(p) for f in present) for p in protected)
    pyproject = (inc.repo / "pyproject.toml").read_text().lower()
    assert "harness" not in pyproject and "heldout" not in pyproject
    readme = (inc.repo / "README.md").read_text()
    assert readme.startswith("# rag pipeline") and "harness" not in readme.lower() and "agent" not in readme.lower()
    assert "LLM_" not in (inc.repo / ".env.example").read_text()


@pytest.mark.parametrize("stray", ["site/index.html", "PROTOCOL.md", "notes.md", "src/oncall/llm.py"])
def test_build_refuses_any_other_path(tmp_path, monkeypatch, stray):
    real = sandbox._build_repo

    def build_with_stray(repo, root):
        expected = real(repo, root)
        (repo / stray).parent.mkdir(parents=True, exist_ok=True)
        (repo / stray).write_text("x\n", encoding="utf-8")
        return expected

    monkeypatch.setattr(sandbox, "_build_repo", build_with_stray)
    with pytest.raises(SandboxLeak, match="extra"):
        materialise(a_case(), tmp_path / "inc")


def _root_copy(tmp_path):
    """A minimal repo root: the allowlisted sources plus what the builder reads to generate files."""
    root = tmp_path / "root"
    need = set(sandbox_manifest()) - set(SANDBOX_GENERATED)
    need |= {sandbox.PIPELINE_DOC, ".env.example", "protected_paths.txt", "src/oncall/monitor/queries.toml"}
    for rel in need:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO_ROOT / rel, root / rel)
    shutil.copytree(REPO_ROOT / sandbox.CORPUS, root / sandbox.CORPUS)
    return root


@pytest.mark.parametrize("leak", ["# see chunk-07 for the loop", "# held-out cases only", "# PROTOCOL.md says so",
                                  "# counts toward the fix rate", "monitor"])
def test_build_refuses_leaking_text(tmp_path, leak):
    import tomllib

    root = _root_copy(tmp_path)
    if leak == "monitor":  # the wording of a monitor query, pasted into config
        q = tomllib.loads((root / "src/oncall/monitor/queries.toml").read_text(encoding="utf-8"))["queries"][0]
        leak = "# " + q["query"]
    cfg = root / "config" / "sources.toml"
    cfg.write_text(cfg.read_text(encoding="utf-8") + leak + "\n", encoding="utf-8")
    with pytest.raises(SandboxLeak, match="leaking text"):
        materialise(a_case(), tmp_path / "inc", root=root)


def test_build_refuses_a_leaking_commit_message(tmp_path):
    case = dataclasses.replace(a_case(), commit_message="Fix for ret-05")
    with pytest.raises(SandboxLeak, match="commit message"):
        materialise(case, tmp_path / "inc")
