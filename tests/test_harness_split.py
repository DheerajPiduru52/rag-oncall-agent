"""The held-out split stays held out, protected paths stay protected, hidden queries stay hidden."""

import builtins
import io
import os
import pathlib
from pathlib import Path

import pytest

from oncall.config import REPO_ROOT
from oncall.harness import cases as cases_mod
from oncall.harness.cases import CATEGORIES, HELD_OUT_CATEGORY, HELDOUT_DIR, load_cases
from oncall.harness.sandbox import EXCLUDE_FROM_SANDBOX, _source_files, protected_violations
from oncall.harness.smoke import SMOKE_CASE_IDS, smoke_cases


class FileAccessLog:
    """Record every path opened through builtins.open, Path.open/read_text/read_bytes and os.scandir."""

    def __init__(self, monkeypatch):
        self.paths: list[str] = []
        real_open, real_read_text, real_read_bytes = builtins.open, Path.read_text, Path.read_bytes
        real_scandir, real_iterdir = os.scandir, Path.iterdir
        log = self.paths

        def opened(file, *a, **k):
            log.append(str(file))
            return real_open(file, *a, **k)

        def read_text(self, *a, **k):
            log.append(str(self))
            return real_read_text(self, *a, **k)

        def read_bytes(self):
            log.append(str(self))
            return real_read_bytes(self)

        def scandir(path="."):
            log.append(str(path))
            return real_scandir(path)

        def iterdir(self):
            log.append(str(self))
            return real_iterdir(self)

        monkeypatch.setattr(builtins, "open", opened)
        monkeypatch.setattr(io, "open", opened)
        monkeypatch.setattr(pathlib.Path, "read_text", read_text)
        monkeypatch.setattr(pathlib.Path, "read_bytes", read_bytes)
        monkeypatch.setattr(os, "scandir", scandir)
        monkeypatch.setattr(pathlib.Path, "iterdir", iterdir)

    def touched_heldout(self) -> list[str]:
        marker = str(REPO_ROOT / HELDOUT_DIR)
        return [p for p in self.paths if p.startswith(marker) or "cases_heldout" in p.replace("\\", "/")]


def test_dev_loader_never_touches_the_heldout_directory(monkeypatch):
    log = FileAccessLog(monkeypatch)
    dev = load_cases("dev")
    assert dev and log.paths, "the access log must have seen the dev case files"
    assert log.touched_heldout() == []
    assert all(c.category != HELD_OUT_CATEGORY and c.split == "dev" for c in dev)


def test_smoke_set_never_touches_the_heldout_directory(monkeypatch):
    log = FileAccessLog(monkeypatch)
    smoke = smoke_cases()
    assert [c.id for c in smoke] == list(SMOKE_CASE_IDS)
    assert log.touched_heldout() == []


def test_smoke_set_is_four_tuning_cases_with_both_actions():
    from oncall.harness.splits import load_split
    smoke = smoke_cases()
    assert len(smoke) == 4 and len({c.category for c in smoke}) == 4
    assert {c.action for c in smoke} == {"fix", "escalate"}
    assert set(SMOKE_CASE_IDS) <= set(load_split()["tuning"])  # never a validation case
    assert {c.category for c in smoke} <= set(CATEGORIES) - {HELD_OUT_CATEGORY}


@pytest.mark.heldout  # opens the held-out directory
def test_heldout_split_holds_exactly_the_heldout_type():
    held = load_cases("heldout")
    assert len(held) == 7 and {c.category for c in held} == {HELD_OUT_CATEGORY}
    assert all(c.path.is_relative_to(REPO_ROOT / HELDOUT_DIR) for c in held)


@pytest.mark.heldout  # opens the held-out directory
def test_case_counts_match_the_plan():
    from collections import Counter

    every = load_cases("dev") + load_cases("heldout")
    assert len(every) == 40
    assert Counter(c.category for c in every) == {
        "html_structure_change": 8, "embedding_dimension_mismatch": 6, "chunking_config": 7,
        "retrieval_quality_drop": 7, "upstream_outage": 6, "corrupted_source": 6}
    assert sum(c.action == "fix" for c in every) == 28 and sum(c.action == "escalate" for c in every) == 12


def test_retrieval_cases_span_severity():
    severities = [c.severity for c in load_cases("dev") if c.category == "retrieval_quality_drop"]
    assert set(severities) == {"severe", "subtle"} and severities.count("subtle") >= 2


@pytest.mark.heldout  # opens the held-out directory
def test_misplaced_heldout_case_is_rejected(tmp_path):
    src = next((REPO_ROOT / HELDOUT_DIR).rglob("*.toml"))
    (tmp_path / "harness" / "cases" / "x").mkdir(parents=True)
    (tmp_path / "harness" / "cases" / "x" / src.name).write_bytes(src.read_bytes())
    with pytest.raises(ValueError, match="dev split"):
        cases_mod.load_cases("dev", tmp_path)


# ------------------------------------------------------------ protection and hiding


@pytest.mark.parametrize("path", [
    "C:/Temp/x.py", "G:/rag-oncall-agent/eval/hidden_queries.toml", "C:foo.py", "//server/share/x.py",
    "Eval/hidden_queries.toml", "SRC/oncall/Checks/health.py", "src/sitecustomize.py",
    "src/oncall/pipeline/runner.py", "src/oncall/pipeline/runlog.py", "README.md", "pyproject.toml", "src/oncall/../oncall/checks/x.py",
    "src/oncall/checks/thresholds.json", "src/oncall/checks/golden_queries.toml", "src/oncall/checks/baseline.py",
    "eval/hidden_queries.toml", "harness/cases/x.toml", "protected_paths.txt", ".github/workflows/pipeline.yml",
    "../outside.py", "/etc/passwd", "src\\oncall\\checks\\health.py",
])
def test_protected_paths_are_rejected(path):
    assert protected_violations([path]) == [path]


@pytest.mark.parametrize("path", ["config/pipeline.toml", "src/oncall/pipeline/silver.py", "config/new.toml"])
def test_ordinary_paths_are_allowed(path):
    assert protected_violations([path]) == []


def test_sandbox_copy_excludes_eval_harness_and_scoring_code():
    files = _source_files(REPO_ROOT)
    assert not [f for f in files if f.startswith(EXCLUDE_FROM_SANDBOX)]
    assert "src/oncall/checks/health.py" in files  # the pipeline still needs its checks
    assert not any("hidden" in f for f in files)


def test_sandbox_copy_excludes_design_tool_files(tmp_path):
    """PRODUCT.md, DESIGN.md, .claude/ and .impeccable/ never reach an incident repo, tracked or not."""
    import subprocess

    for name in ("PRODUCT.md", "DESIGN.md", ".claude/skills/x/SKILL.md", ".impeccable/state.json",
                 "config/pipeline.toml", "README.md"):
        f = tmp_path / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("x", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "PRODUCT.md", ".claude"], cwd=tmp_path, check=True)  # tracked and untracked
    assert _source_files(tmp_path) == ["README.md", "config/pipeline.toml"]
    assert {"PRODUCT.md", "DESIGN.md", ".claude/", ".impeccable/"} <= set(EXCLUDE_FROM_SANDBOX)


def _tokens(text):
    import re

    return set(re.findall(r"[a-z]+", text.lower()))


@pytest.mark.heldout  # reads every case file, held-out included
def test_commit_messages_do_not_name_the_mutation():
    from oncall.harness.sandbox import CODE_NOISE_COMMITS, NOISE_COMMITS

    every = load_cases("dev") + load_cases("heldout")
    for case in every:
        if not case.commit_message:
            continue
        banned = {w for w in _tokens(case.id) if len(w) > 3} | _tokens(case.category.replace("_", " "))
        assert not (_tokens(case.commit_message) & banned), (case.id, case.commit_message)
    for *_, message in NOISE_COMMITS + CODE_NOISE_COMMITS:
        assert not (_tokens(message) & {"bug", "break", "broken", "fix", "mutation", "incident"}), message
