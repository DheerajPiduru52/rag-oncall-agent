"""Gold step and protected health checks, including the "mostly broken run" case.

Most tests copy the committed config, checks and fixture corpus into a temporary repo root,
break something, and run the full pipeline. HashEmbedder keeps them fast and offline; the
tests marked `real_model` use all-MiniLM-L6-v2 and are skipped when it is not cached.
"""

import json
import shutil
import tomllib
from pathlib import Path

import duckdb
import pytest

from oncall.checks import baseline, health
from oncall.config import REPO_ROOT, load_config
from oncall.pipeline.embed import HashEmbedder, SentenceTransformerEmbedder
from oncall.pipeline.runner import run_pipeline
from tests.test_pipeline_run import step

RETRIEVAL = {"retrieval_hits", "retrieval_mrr"}
EMPTY_PAGE = b"<html><head><title>x</title></head><body><div class='app'></div></body></html>"


def copy_repo(tmp: Path) -> Path:
    root = tmp / "repo"
    shutil.copytree(REPO_ROOT / "config", root / "config")
    shutil.copytree(REPO_ROOT / "src" / "oncall" / "checks", root / "src" / "oncall" / "checks",
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(REPO_ROOT / "harness" / "fixtures" / "corpus", root / "harness" / "fixtures" / "corpus")
    return root


def run(root: Path, tmp: Path, run_id: str, embedder=None):
    return run_pipeline(root=root, data_dir=tmp / "data", mode="fixture", run_id=run_id,
                        embedder=embedder or HashEmbedder(), console=None)


def failed_checks(meta):
    return {(r["check"], r["scope"]) for r in step(meta, "checks")["metrics"].get("results", []) if not r["passed"]}


def model_cached() -> bool:
    try:
        from huggingface_hub import try_to_load_from_cache
        return isinstance(try_to_load_from_cache(load_config().embedding.model, "config.json"), str)
    except Exception:
        return False


real_model = pytest.mark.skipif(not model_cached(), reason="embedding model not in the local HF cache")


# ------------------------------------------------------------ the committed baseline


def test_thresholds_come_from_a_recorded_baseline_run():
    t = json.loads(health.thresholds_path(REPO_ROOT).read_text())
    assert t["baseline_run_id"] and t["rules"] == baseline.RULES
    assert t["thresholds"] == baseline.derive(t["baseline"])  # every threshold = baseline + documented margin


def test_golden_queries_each_target_one_configured_page():
    queries = health.golden_queries(REPO_ROOT)
    urls = {u for s in load_config().sources for u in s.urls()}
    assert len(queries) == 30
    assert sum(q["set"] == "standard" for q in queries) == 20 and sum(q["set"] == "hard" for q in queries) == 10
    assert len({q["id"] for q in queries}) == 30
    assert len({q["expected_url"] for q in queries}) == 30
    assert all(q["expected_url"] in urls for q in queries)


# ------------------------------------------------------------ the mostly-broken run must fail


def test_clean_corpus_passes_all_non_retrieval_checks(tmp_path):
    meta = run(copy_repo(tmp_path), tmp_path, "clean")
    assert step(meta, "gold")["status"] == "success"
    assert {name for name, _ in failed_checks(meta)} <= RETRIEVAL  # HashEmbedder is not the baseline model


def test_mostly_broken_source_fails_the_run_although_every_step_succeeds_before_checks(tmp_path):
    root = copy_repo(tmp_path)
    corpus = root / "harness" / "fixtures" / "corpus"
    pages = sorted((corpus / "trafilatura").glob("*.html"))
    for page in pages[:19]:  # 19 of 20 pages now extract to nothing
        page.write_bytes(EMPTY_PAGE)
    meta = run(root, tmp_path, "broken")
    assert all(step(meta, s)["status"] == "success" for s in ("setup", "bronze", "silver", "gold"))
    assert meta["status"] == "failed"
    checks = step(meta, "checks")
    assert checks["status"] == "failed" and checks["error"]["code"] == "health_check_failed"
    assert ("extraction_yield", "trafilatura") in failed_checks(meta)
    yields = checks["metrics"]["measurements"]["per_source"]
    assert yields["trafilatura"]["extraction_yield"] == 0.05


def test_giant_chunks_fail_chunk_checks(tmp_path):
    root = copy_repo(tmp_path)
    cfg = root / "config" / "pipeline.toml"
    cfg.write_text(cfg.read_text().replace("chunk_size = 1200", "chunk_size = 200000"))
    meta = run(root, tmp_path, "giant")
    failed = failed_checks(meta)
    assert ("chunk_chars_max", "all") in failed and ("chunks", "all") in failed


def test_check_results_are_stored_in_duckdb(tmp_path):
    root = copy_repo(tmp_path)
    run(root, tmp_path, "stored")
    con = duckdb.connect(str(tmp_path / "data" / "pipeline.duckdb"))
    rows = con.execute('select "check", scope, passed from check_results where run_id = ?', ["stored"]).fetchall()
    con.close()
    assert ("extraction_yield", "trafilatura", True) in rows and len(rows) == 21  # 6 per-source + 8 global + 3 page-length + 2 sets x (hits, MRR)


# ------------------------------------------------------------ gold failures


def test_dimension_mismatch_fails_gold_and_skips_checks(tmp_path):
    meta = run(copy_repo(tmp_path), tmp_path, "dims", embedder=HashEmbedder(dim=768))
    gold = step(meta, "gold")
    assert gold["error"]["code"] == "embedding_dimension_mismatch"
    assert gold["metrics"]["produced_dim"] == 768 and gold["metrics"]["configured_dim"] == 384
    assert "768" in gold["error"]["message"] and "384" in gold["error"]["message"]
    assert step(meta, "checks")["status"] == "skipped"


class DownEmbedder:
    name = "down"

    def encode(self, texts):
        raise OSError("model server unreachable")


def test_embedding_outage_is_categorised(tmp_path):
    meta = run(copy_repo(tmp_path), tmp_path, "down", embedder=DownEmbedder())
    assert step(meta, "gold")["error"]["code"] == "embedding_unavailable"


def test_missing_thresholds_records_measurements(tmp_path):
    root = copy_repo(tmp_path)
    health.thresholds_path(root).unlink()
    meta = run(root, tmp_path, "nobase")
    checks = step(meta, "checks")
    assert checks["error"]["code"] == "no_baseline" and "measurements" in checks["metrics"]


# ------------------------------------------------------------ evaluate / derive units


def test_evaluate_boundaries():
    base_pages = {"u1": {"source": "a", "chars": 1000}}
    t = {"baseline": {"per_page": base_pages}, "thresholds": baseline.derive({
        "per_source": {"a": {"fetch_ratio": 1.0, "extraction_yield": 1.0}},
        "chars_total": 1000, "chunks": 100, "chunk_chars_min": 10, "chunk_chars_median": 500,
        "chunk_chars_max": 1000,
        "retrieval": {"standard": {"hits": 20, "queries": 20, "mrr": 1.0},
                      "hard": {"hits": 5, "queries": 10, "mrr": 0.4}}, "per_page": base_pages})}
    m = {"per_source": {"a": {"fetch_ratio": 0.9, "extraction_yield": 0.89}},
         "chars_total": 750, "chunks": 125, "chunk_chars_min": 1, "chunk_chars_median": 250,
         "chunk_chars_max": 1250,
         "retrieval": {"standard": {"hits": 19, "mrr": 0.95}, "hard": {"hits": 3, "mrr": 0.4}},
         "per_page": {"u1": {"source": "a", "chars": 790}}}  # 0.79 x baseline: below the 0.8 fixture band
    results = {(r["check"], r["scope"], r["op"]): r["passed"] for r in health.evaluate(m, t)}
    assert results[("fetch_ratio", "a", ">=")] is True          # exactly at the floor passes
    assert results[("extraction_yield", "a", ">=")] is False    # just below fails
    assert results[("chars_total", "all", ">=")] is True
    assert results[("chunks", "all", "<=")] is True
    assert results[("chunk_chars_max", "all", "<=")] is True
    assert results[("retrieval_hits", "standard", ">=")] is True   # 19 = 20 - 1, the fixture margin
    assert results[("retrieval_mrr", "standard", ">=")] is True    # 0.95 = 1.0 - 1/20
    assert results[("retrieval_hits", "hard", ">=")] is False      # 3 < 5 - 1
    assert results[("page_length_ok", "a", ">=")] is False         # 790 < 0.8 x 1000 in fixture mode
    live = {(r["check"], r["scope"], r["op"]): r["passed"] for r in health.evaluate(m, t, "live")}
    assert live[("page_length_ok", "a", ">=")] is True             # within the looser live band [0.5, 2.0]


def test_baseline_refuses_a_run_with_a_failed_step(tmp_path):
    meta = run(copy_repo(tmp_path), tmp_path, "dims2", embedder=HashEmbedder(dim=768))
    with pytest.raises(SystemExit):
        baseline.record(tmp_path / "data" / "runs" / meta["run_id"] / "run.json", tmp_path / "t.json")


# ------------------------------------------------------------ with the real model


@real_model
def test_real_model_clean_corpus_passes_every_check(tmp_path):
    meta = run(copy_repo(tmp_path), tmp_path, "real-clean",
               embedder=SentenceTransformerEmbedder(load_config().embedding.model))
    assert meta["status"] == "success", failed_checks(meta)


@real_model
def test_real_model_mostly_broken_source_fails(tmp_path):
    root = copy_repo(tmp_path)
    for page in sorted((root / "harness" / "fixtures" / "corpus" / "duckdb").glob("*.html"))[:19]:
        page.write_bytes(EMPTY_PAGE)
    meta = run(root, tmp_path, "real-broken", embedder=SentenceTransformerEmbedder(load_config().embedding.model))
    assert meta["status"] == "failed"
    assert ("extraction_yield", "duckdb") in failed_checks(meta)


def test_pipeline_toml_embedding_matches_model_card_dim():
    cfg = tomllib.loads((REPO_ROOT / "config" / "pipeline.toml").read_text())["embedding"]
    assert cfg["model"].endswith("all-MiniLM-L6-v2") and cfg["dim"] == 384


def test_summary_renders_a_run(tmp_path):
    from oncall.pipeline.summary import render

    meta = run(copy_repo(tmp_path), tmp_path, "summary")
    text = render(meta)
    assert "| checks |" in text and "| gold | success |" in text


def test_summary_renders_a_real_live_run_record():
    """The daily workflow's own record (Actions run 46035981108, 2026-11-27): every check passed, so
    render() takes the retrieval branch the fixture test above never reaches (its checks fail)."""
    import json

    from oncall.pipeline.summary import render

    meta = json.loads((REPO_ROOT / "tests" / "data" / "run_record_live_gh-46035981108-1.json").read_text("utf-8"))
    text = render(meta)
    assert "**success**" in text and "| checks | success |" in text
    assert "21 checks passed; standard hit@5 20/20, MRR 0.975; hard hit@5 5/10, MRR 0.3694" in text


def test_summary_renders_a_flat_day3_retrieval_score():
    from oncall.pipeline.summary import render

    meta = {"run_id": "r", "status": "success", "mode": "live", "steps": [
        {"name": "checks", "status": "success",
         "metrics": {"passed": 9, "measurements": {"retrieval": {"k": 5, "hits": 19, "queries": 20, "mrr": 0.9}}}}]}
    assert "9 checks passed; golden hit@5 19/20, MRR 0.9" in render(meta)


def test_workflow_and_protected_paths_exist():
    wf = (REPO_ROOT / ".github" / "workflows" / "pipeline.yml").read_text()
    assert "schedule:" in wf and "--mode live" in wf and "actions/cache" in wf and "enable-cache: true" in wf
    protected = [line for line in (REPO_ROOT / "protected_paths.txt").read_text().splitlines()
                 if line and not line.startswith("#")]
    assert "src/oncall/checks/" in protected and "harness/" in protected and "eval/" in protected


def test_source_without_baseline_fails_until_rebaselined():
    t = json.loads(health.thresholds_path(REPO_ROOT).read_text())
    m = dict(t["baseline"])
    m["per_source"] = dict(m["per_source"]) | {"newsource": {"fetch_ratio": 1.0, "extraction_yield": 1.0}}
    failed = {(r["check"], r["scope"]) for r in health.evaluate(m, t) if not r["passed"]}
    assert failed == {("fetch_ratio", "newsource"), ("extraction_yield", "newsource")}
