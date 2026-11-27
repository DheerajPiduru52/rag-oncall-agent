"""PROTECTED: the CI smoke set, 4 tuning cases the agent gate runs (eval.yml).

Chosen after the final runs (results/agent/final-20261127T005548Z): tuning cases with a correct
outcome (fixed, or correctly escalated) in all 3 final trials, two that must be fixed and two
that must be escalated, from four categories. Each was also correct in both v6 tuning trials,
so 5 of 5 v6 runs each. They are drawn from load_cases("dev"), so the held-out directory is never
opened by CI, and they are tuning cases, so CI never runs the agent on validation cases.
"""

from __future__ import annotations

from pathlib import Path

from oncall.config import REPO_ROOT
from oncall.harness.cases import Case, load_cases

SMOKE_CASE_IDS = (
    "dim-03-dim-typo-256",                 # fix: embedding_dimension_mismatch
    "ret-02-embed-tail",                   # fix: retrieval_quality_drop
    "outage-03-trafilatura-robots-503",    # escalate: upstream_outage
    "corrupt-02-trafilatura-maintenance",  # escalate: corrupted_source
)


def smoke_cases(root: Path = REPO_ROOT) -> list[Case]:
    by_id = {c.id: c for c in load_cases("dev", root)}
    missing = [i for i in SMOKE_CASE_IDS if i not in by_id]
    if missing:
        raise ValueError(f"smoke case ids not in the dev split: {missing}")
    return [by_id[i] for i in SMOKE_CASE_IDS]
