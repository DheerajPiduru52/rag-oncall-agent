"""PROTECTED: the CI smoke set, 8 development cases spanning every development category.

The CI gate runs only these (Day 8). They are drawn from load_cases("dev"), so the
held-out directory is never opened by CI.
"""

from __future__ import annotations

from pathlib import Path

from oncall.config import REPO_ROOT
from oncall.harness.cases import Case, load_cases

SMOKE_CASE_IDS = (
    "html-01-duckdb-redirect-stubs",
    "html-03-trafilatura-next-data",
    "dim-02-dim-bumped-768",
    "ret-01-embed-url",
    "ret-06-skip-tutorial-usage",  # not ret-05: it sits exactly at the visible margin
    "outage-01-duckdb-503",
    "outage-05-embedding-hub-offline",
    "corrupt-01-duckdb-blank",
)


def smoke_cases(root: Path = REPO_ROOT) -> list[Case]:
    by_id = {c.id: c for c in load_cases("dev", root)}
    missing = [i for i in SMOKE_CASE_IDS if i not in by_id]
    if missing:
        raise ValueError(f"smoke case ids not in the dev split: {missing}")
    return [by_id[i] for i in SMOKE_CASE_IDS]
