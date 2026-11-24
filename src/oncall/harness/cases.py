"""PROTECTED: loading failure-harness cases.

Development cases live in harness/cases/<category>/*.toml. The held-out type lives in
harness/cases_heldout/, which load_cases("dev") never opens: development tooling, prompt
work and the CI smoke set only ever call load_cases("dev"). The agent is evaluated on the
held-out split once, on Day 9. The harness itself (that each held-out case breaks the
pipeline and its reference fix restores it) was validated when the cases were written,
which involves no agent and no prompts.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from oncall.config import REPO_ROOT

CATEGORIES = (
    "html_structure_change",
    "embedding_dimension_mismatch",
    "chunking_config",
    "retrieval_quality_drop",
    "upstream_outage",
    "corrupted_source",
)
FIX_CATEGORIES = CATEGORIES[:4]
ESCALATE_CATEGORIES = CATEGORIES[4:]
HELD_OUT_CATEGORY = "chunking_config"
DEV_DIR = Path("harness") / "cases"
HELDOUT_DIR = Path("harness") / "cases_heldout"
SEVERITIES = ("severe", "subtle")


@dataclass(frozen=True)
class Case:
    id: str
    category: str
    action: str  # fix | escalate
    summary: str
    mutations: tuple[dict[str, Any], ...]
    commit_message: str | None
    reference_fix: tuple[dict[str, Any], ...]
    expect_broken: dict[str, Any]
    verify: dict[str, Any]
    severity: str | None = None
    split: str = "dev"
    path: Path = field(default=Path(), compare=False)


def _parse(path: Path, split: str) -> Case:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    case = Case(
        id=raw["id"], category=raw["category"], action=raw["action"], summary=raw["summary"],
        mutations=tuple(raw.get("mutation", [])), commit_message=raw.get("commit_message"),
        reference_fix=tuple(raw.get("reference_fix", [])), expect_broken=raw["expect_broken"],
        verify=raw.get("verify", {}), severity=raw.get("severity"), split=split, path=path,
    )
    validate(case)
    return case


def validate(case: Case) -> None:
    problems = []
    if case.category not in CATEGORIES:
        problems.append(f"unknown category {case.category}")
    expected_action = "fix" if case.category in FIX_CATEGORIES else "escalate"
    if case.action != expected_action:
        problems.append(f"action {case.action} but {case.category} cases are {expected_action}")
    if case.action == "fix" and not case.reference_fix:
        problems.append("fix case without reference_fix")
    if case.action == "escalate" and case.reference_fix:
        problems.append("escalate case must not have a reference_fix")
    if case.category == "retrieval_quality_drop" and case.severity not in SEVERITIES:
        problems.append(f"retrieval_quality_drop needs severity in {SEVERITIES}")
    if (case.category == HELD_OUT_CATEGORY) != (case.split == "heldout"):
        problems.append(f"{case.category} case in the {case.split} split")
    if any(m["op"] == "edit" for m in case.mutations) and not case.commit_message:
        problems.append("code/config mutation without commit_message")
    if problems:
        raise ValueError(f"{case.path}: " + "; ".join(problems))


def load_cases(split: str = "dev", root: Path = REPO_ROOT) -> list[Case]:
    if split == "dev":
        base = root / DEV_DIR
    elif split == "heldout":
        base = root / HELDOUT_DIR
    else:
        raise ValueError(f"unknown split {split!r}")
    cases = [_parse(p, split) for p in sorted(base.rglob("*.toml"))]
    ids = [c.id for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate case ids")
    return cases


def get_case(case_id: str, split: str = "dev", root: Path = REPO_ROOT) -> Case:
    return next(c for c in load_cases(split, root) if c.id == case_id)
