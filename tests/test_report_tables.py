"""README.md and docs/REPORT.md: generated tables are fresh, and the sandbox's README did not change."""

from __future__ import annotations

import hashlib
import importlib.util
import re

from oncall.config import REPO_ROOT
from oncall.harness import sandbox

# The generated incident README used by the clean final run (2387623). Moving the "## Pipeline" section
# from README.md to docs/REPORT.md must not change a byte of it.
SANDBOX_README_SHA256 = "aa3c0e4b4c2dc10f6166e4221185cc87bd9135b51f2b96da1c06a25c1e170bde"


def tables():
    spec = importlib.util.spec_from_file_location("report_tables", REPO_ROOT / "scripts" / "report_tables.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_generated_tables_are_fresh():
    assert tables().main(["--check"]) == 0, "run: uv run python scripts/report_tables.py --write"


def test_every_report_block_is_placed():
    mod = tables()
    report = (REPO_ROOT / "docs" / "REPORT.md").read_text(encoding="utf-8")
    placed = set(re.findall(r"<!-- generated:([a-z-]+) -->", report))
    assert placed == set(mod.blocks()) - {"headline"}


def test_readme_holds_the_headline_and_not_the_pipeline_section():
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "<!-- generated:headline -->" in readme
    assert "## Pipeline" not in readme  # it lives in docs/REPORT.md, the sandbox README's source


def test_readme_prose_numbers_match_their_sources():
    """The README's hand-typed numbers, each pinned to the file it comes from."""
    import json
    import tomllib

    readme = re.sub(r"\s+", " ", (REPO_ROOT / "README.md").read_text(encoding="utf-8"))

    def toml(path):
        return tomllib.loads((REPO_ROOT / path).read_text(encoding="utf-8"))

    pages = sum(len(s["pages"]) for s in toml("config/sources.toml")["sources"])
    golden = len(toml("src/oncall/checks/golden_queries.toml")["queries"])
    hidden = len(toml("eval/hidden_queries.toml")["queries"])
    clean = sorted((REPO_ROOT / "results" / "agent").glob("final-*"))[-1]
    run = json.loads((clean / "run.json").read_text(encoding="utf-8"))
    cases = {k: len(v) for k, v in run["cases"].items()}
    excluded = sum(1 for ln in (clean / "trial-3" / "excluded_attempts.jsonl").read_text(encoding="utf-8").splitlines()
                   if ln.strip())
    expected = {
        f"fetches {pages} documentation pages": True,
        f"including {golden} retrieval queries": True,
        f"a hidden set of {hidden} queries": True,
        f"evaluated on {sum(cases.values())} failures": True,
        f"{sum(cases.values())} reproducible failures": True,
        f"{run['trials']} trials of each of {sum(cases.values())} failure cases": True,
        f"tuned on {cases['tuning']} cases and never on the {cases['validation']} validation cases": True,
        f"The {cases['heldout']} held-out cases are a failure type": True,
        f"{cases['validation']} validation cases, run {run['trials']} times each": True,
        f"In trial 3, {excluded} attempts were discarded": True,
        f"agent_eval --split tuning # the agent on {cases['tuning']} cases": True,
        f"**What is evaluated:** {sum(cases.values())} injected failures, {run['trials']} trials each": True,
        f"The {cases['heldout']} held-out cases are one failure type": True,
    }
    missing = [phrase for phrase in expected if phrase not in readme]
    assert not missing, missing


def test_sandbox_readme_is_unchanged():
    text = sandbox._pipeline_readme(REPO_ROOT)
    assert hashlib.sha256(text.encode()).hexdigest() == SANDBOX_README_SHA256
