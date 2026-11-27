"""Live-mode demo: the description's privacy scan, its content, and that nothing can merge."""

from __future__ import annotations

import re

from oncall.config import REPO_ROOT
from oncall.live import demo_pr

REPORT = {"category": "embedding_dimension_mismatch", "action": "fix", "patch_run_id": "sbx-001",
          "summary": "The gold step failed: 384-dim vectors, table width 512.",
          "evidence": [{"ref": "t1", "quote": "produced 384-dim vectors but the table schema (embedding.dim) is 512"}]}
RUN_FAIL = {"meta": {"status": "failed", "steps": [{"name": "gold", "status": "failed",
                                                     "error": {"code": "embedding_dimension_mismatch"}}]},
            "checks": {"status": "no check results", "note": "the run stopped before health checks"},
            "monitor": {"status": "unavailable", "reason": "no vectors"}}
RUN_OK = {"meta": {"status": "success", "steps": [{"name": "checks", "status": "success"}]},
          "checks": {"checks_passed": 9, "checks_total": 9, "results": []},
          "monitor": {"status": "ok", "score": {"hits": 27, "queries": 30, "mrr": 0.72},
                      "baseline": {"hits": 27, "mrr": 0.72}, "floor": {"hits_min": 26, "mrr_min": 0.69}}}
DIFF = "diff --git a/config/pipeline.toml b/config/pipeline.toml\n--- a/x\n+++ b/x\n-dim = 512\n+dim = 384\n"


def text():
    return demo_pr.body(REPORT, RUN_FAIL, RUN_OK, DIFF, {"turns": 9, "sandbox_runs": 1, "prompt_version": "v6",
                                                         "tokens": {"total_tokens": 1000}}, "demo/live-x")


def test_description_states_demo_injected_agent_and_review():
    t = text().lower()
    for words in ("demo", "injected on purpose", "opened by the on-call agent", "awaiting human review",
                  "not part of any reported metric"):
        assert words in t
    assert "`t1`" in t and "9 of 9 health checks passed" in t and "27 of 30 hits" in t
    assert "1 file(s) changed" in t


def test_description_passes_the_scan_and_the_scan_catches_leaks():
    forbidden = demo_pr.forbidden_texts()
    assert demo_pr.privacy_problems(text(), forbidden) == []
    case_id = forbidden["case id"][0]
    query = forbidden["query text"][0]
    for leak in (case_id, query, "see harness/cases", "eval/hidden_queries.toml", "mail me@example.org",
                 "ghp_" + "a" * 30):
        assert demo_pr.privacy_problems(text() + "\n" + leak, forbidden), leak
    assert demo_pr.privacy_problems("retrieval/ results", forbidden) == []  # not a match inside a word


def test_runner_never_merges_approves_or_closes_and_targets_the_demo_branch():
    src = (REPO_ROOT / "src" / "oncall" / "live" / "demo_pr.py").read_text(encoding="utf-8")
    code = "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith("#"))
    calls = re.findall(r'"gh",\s*"pr",\s*"(\w+)"', code)
    assert calls == ["create"]
    assert '"--base", demo_branch' in code and "--approve" not in code and '"merge"' not in code
