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


def test_sandbox_readme_is_unchanged():
    text = sandbox._pipeline_readme(REPO_ROOT)
    assert hashlib.sha256(text.encode()).hexdigest() == SANDBOX_README_SHA256
