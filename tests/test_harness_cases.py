"""Every case breaks or degrades the pipeline as labelled, and its reference fix restores it.

Slow (each case runs the pipeline twice in a sandbox), so these are marked and not part of
the default run:
    uv run pytest -m harness            # 33 development cases
    uv run pytest -m heldout            # the 7 held-out cases, run explicitly
The held-out parametrisation is only built when `-m heldout` is requested. Every test that
loads the held-out directory is marked `heldout`, so the default run never opens it.
"""

from pathlib import Path

import pytest

from oncall.config import REPO_ROOT
from oncall.harness.cases import load_cases
from oncall.harness.sandbox import DEFAULT_WORKROOT
from oncall.harness.validate import validate_case

CACHE = REPO_ROOT / "data" / "cache"
WORK = DEFAULT_WORKROOT / "tests"


def _heldout_requested(config) -> bool:
    expr = config.getoption("-m") or ""
    return "heldout" in expr and "not heldout" not in expr


def pytest_generate_tests(metafunc):  # noqa: D401 - pytest hook used as a module-level hook
    if "dev_case" in metafunc.fixturenames:
        cases = load_cases("dev")
        metafunc.parametrize("dev_case", cases, ids=[c.id for c in cases])
    if "heldout_case" in metafunc.fixturenames:
        cases = load_cases("heldout") if _heldout_requested(metafunc.config) else []
        metafunc.parametrize("heldout_case", cases, ids=[c.id for c in cases])


def _check(case, monkeypatch):
    monkeypatch.setenv("ONCALL_CACHE_DIR", str(CACHE / "scorer"))
    result = validate_case(case, WORK, CACHE / "pipeline")
    assert result["ok"], result["problems"]
    if case.action == "fix":
        assert result["reference_fix"]["correct"]
    if case.severity == "subtle":
        assert result["broken"]["status"] == "success" and result["broken"]["hidden_passed"] is False


@pytest.mark.harness
def test_dev_case_breaks_and_reference_fix_restores(dev_case, monkeypatch):
    _check(dev_case, monkeypatch)


@pytest.mark.heldout
def test_heldout_case_breaks_and_reference_fix_restores(heldout_case, monkeypatch):
    _check(heldout_case, monkeypatch)
