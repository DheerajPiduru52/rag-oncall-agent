"""Live-mode demo: the description's privacy scan, its content, and that nothing can merge."""

from __future__ import annotations

import re
from pathlib import Path

from oncall.config import REPO_ROOT
from oncall.live import demo_pr

REPORT = {"category": "embedding_dimension_mismatch", "action": "fix", "patch_run_id": "sbx-001",
          "summary": "The gold step failed: 384-dim vectors, table width 512.",
          "evidence": [{"ref": "t1", "quote": "produced 384-dim vectors but the table schema (embedding.dim) is 512"},
                       {"ref": "t5", "quote": "dim = 512   # vector width"},
                       {"ref": "t7", "quote": "produced 384-dim vectors but the table schema (embedding.dim) is 512"},
                       {"ref": "t10", "quote": '"failed_checks": []'}]}
RUN_FAIL = {"meta": {"status": "failed", "steps": [{"name": "gold", "status": "failed",
                                                     "error": {"code": "embedding_dimension_mismatch"}}]},
            "checks": {"status": "no check results", "note": "the run stopped before health checks"},
            "monitor": {"status": "unavailable", "reason": "no vectors"}}
RUN_OK = {"meta": {"status": "success", "steps": [{"name": "checks", "status": "success"}]},
          "checks": {"checks_passed": 9, "checks_total": 9, "results": []},
          "monitor": {"status": "ok", "score": {"hits": 27, "queries": 30, "mrr": 0.72},
                      "baseline": {"hits": 27, "mrr": 0.72}, "floor": {"hits_min": 26, "mrr_min": 0.69}}}
DIFF = "diff --git a/config/pipeline.toml b/config/pipeline.toml\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-dim = 512\n+dim = 384\n"


def text():
    return demo_pr.body(REPORT, RUN_FAIL, RUN_OK, DIFF, {"turns": 9, "sandbox_runs": 1, "prompt_version": "v6",
                                                         "tokens": {"total_tokens": 64805}}, "demo/live-x",
                        {"sandbox": "2ff1cce", "branch": "68f2e44"})


def test_description_states_demo_injected_agent_and_review():
    t = text().lower()
    for words in ("demo", "injected on purpose", "opened by the on-call agent", "awaiting human review",
                  "not part of any reported metric"):
        assert words in t
    assert "9 of 9 health checks passed" in t and "27 of 30 hits" in t


def test_plain_words_terms_plurals_and_separators():
    t = text()
    plain = t.split("## In plain words", 1)[1].split("<details>", 1)[0]
    assert [ln.split(":**")[0] for ln in plain.strip().splitlines()] == \
        ["- **What broke", "- **What the agent changed", "- **How it was checked"]
    assert "changed 1 line in 1 file (`config/pipeline.toml`)" in plain and "all 9 health checks passed" in plain
    assert "27 of 30 test searches, the same as the normal level" in plain
    for term in ("**Gold step:**", "**Sandbox run:**", "**Retrieval monitor:**", "**MRR (mean reciprocal rank):**"):
        assert term in t
    assert "1 file changed" in t and "1 line added, 1 line removed" in t
    assert "9 model turns, 1 sandbox run, 64,805 tokens" in t
    assert "(s)" not in t
    assert demo_pr.plural(2, "file") == "2 files" and demo_pr.plural(1234, "token") == "1,234 tokens"


def test_identical_quotes_merge_and_render_as_code():
    ev = text().split("## Evidence", 1)[1].split("##", 1)[0]
    assert "- `produced 384-dim vectors but the table schema (embedding.dim) is 512` (t1, t7)" in ev
    assert '- `"failed_checks": []` (t10)' in ev and '""' not in ev
    assert ev.count("produced 384-dim") == 1
    assert demo_pr._code("a `b` c") == "``a `b` c``"


def test_agent_text_is_verbatim_and_runner_prose_is_not_hard_wrapped():
    t = text()
    assert REPORT["summary"] in t
    for e in REPORT["evidence"]:
        assert e["quote"] in t
    outside_code = re.sub(r"```.*?```", "", t, flags=re.S)
    paragraphs = [p for p in outside_code.split("\n\n") if p.strip()]
    for p in paragraphs:  # a paragraph spans several lines only as a list or a table
        lines = p.strip().splitlines()
        assert len(lines) == 1 or all(ln.startswith(("- ", "|")) for ln in lines) or lines[0] == "---", p


def test_hash_mapping_section_and_footer_links():
    t = text()
    assert "## Commit hashes (added by the runner)" in t
    assert "The injected commit is `2ff1cce` in the sandbox and 68f2e44 on this branch: the same change." in t
    assert "link added at launch" not in t
    assert ("[README](https://github.com/DheerajPiduru52/rag-oncall-agent#readme) · "
            "[Scoreboard](https://dheerajpiduru52.github.io/rag-oncall-agent/)") in t


def test_description_passes_the_scan_and_the_scan_catches_leaks():
    forbidden = demo_pr.forbidden_texts()
    assert demo_pr.privacy_problems(text(), forbidden) == []
    case_id = forbidden["case id"][0]
    query = forbidden["query text"][0]
    for leak in (case_id, query, "see harness/cases", "eval/hidden_queries.toml", "mail me@example.org",
                 "ghp_" + "a" * 30):
        assert demo_pr.privacy_problems(text() + "\n" + leak, forbidden), leak
    assert demo_pr.privacy_problems("retrieval/ results", forbidden) == []  # not a match inside a word


def test_a_fetched_page_url_is_not_query_text_but_the_wording_still_is():
    forbidden = demo_pr.forbidden_texts()
    assert not any(q.startswith(("http://", "https://")) for q in forbidden["query text"])
    url = "https://trafilatura.readthedocs.io/en/latest/index.html"
    assert demo_pr.privacy_problems(text() + f"\nrobots.txt unreachable for {url}", forbidden) == []
    assert len(forbidden["query text"]) >= 50


def test_the_real_local_username_is_caught_inside_a_path():
    forbidden = demo_pr.forbidden_texts()
    name = Path.home().name
    assert name in forbidden["local username"]
    for path in (f"C:\\Users\\{name}\\repo\\x.py", f"/home/{name}/work", f"/Users/{name}/Desktop",
                 f"see c:/users/{name.upper()}/AppData"):
        assert demo_pr.privacy_problems(text() + "\n" + path, forbidden), path


def test_a_username_as_a_bare_word_is_not_a_leak():
    forbidden = {"local username": ["runner"]}  # the username on GitHub's servers
    assert "live-mode runner" in text()
    assert demo_pr.privacy_problems(text(), forbidden) == []
    assert demo_pr.privacy_problems("the runner opened it; runners and /home/runnerx/ too", forbidden) == []
    assert demo_pr.privacy_problems("log at /home/runner/work/x", forbidden)
    assert demo_pr.privacy_problems("C:\\Users\\runner\\x", forbidden)


def test_runner_never_merges_approves_or_closes_and_targets_the_demo_branch():
    src = (REPO_ROOT / "src" / "oncall" / "live" / "demo_pr.py").read_text(encoding="utf-8")
    code = "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith("#"))
    calls = re.findall(r'"gh",\s*"pr",\s*"(\w+)"', code)
    assert calls == ["create"]
    assert '"--label", LABEL' in code and demo_pr.LABEL == "demo"
    assert re.findall(r'"gh",\s*"label",\s*"(\w+)"', code) == ["create", "list"]  # no delete or edit
    assert '"--base", demo_branch' in code and "--approve" not in code and '"merge"' not in code


def test_diff_counts_lines_inside_hunks_only():
    d = "diff --git a/q.sql b/q.sql\n--- a/q.sql\n+++ b/q.sql\n@@ -1,2 +1,2 @@\n--- old comment\n+-- new comment\n"
    assert demo_pr._diff_stats(d) == (["q.sql"], 1, 1)
    assert demo_pr.plural(None, "hit") == "unknown hits"
