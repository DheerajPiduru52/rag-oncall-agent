import hashlib
import json
from pathlib import Path

import duckdb
import pytest

from oncall.config import REPO_ROOT
from oncall.pipeline.runner import run_pipeline
from oncall.pipeline.snapshot import slim, snapshot
from tests.test_pipeline_run import make_root, step

CORPUS = REPO_ROOT / "harness" / "fixtures" / "corpus"


def test_slim_empties_svg_and_script_but_keeps_tags():
    html = b'<p>a</p><svg class=x><path d="1"/></svg><SCRIPT src=y>var a = "</p>";</SCRIPT><svgx>k</svgx>'
    assert slim(html) == b'<p>a</p><svg class=x></svg><SCRIPT src=y></SCRIPT><svgx>k</svgx>'


def test_snapshot_round_trip(tmp_path):
    root = make_root(tmp_path)
    data = tmp_path / "data"
    run_pipeline(root=root, data_dir=data, mode="fixture", run_id="src", console=None)
    out = tmp_path / "corpus"
    manifest = snapshot(root=root, data_dir=data, run_id="src", corpus_dir=out)
    assert len(manifest["pages"]) == 4 and manifest["captured_from_run"] == "src"
    for page in manifest["pages"]:
        assert hashlib.sha256((out / page["path"]).read_bytes()).hexdigest() == page["sha256"]
    meta = run_pipeline(root=root, data_dir=data, mode="fixture", run_id="again", corpus_dir=out, console=None)
    assert meta["status"] == "success" and step(meta, "bronze")["metrics"]["pages_ok"] == 4


@pytest.mark.skipif(not (CORPUS / "manifest.json").exists(), reason="committed corpus not present")
def test_committed_corpus_is_intact_and_complete():
    manifest = json.loads((CORPUS / "manifest.json").read_text(encoding="utf-8"))
    from oncall.config import load_config

    expected = {u for s in load_config().sources for u in s.urls()}
    assert {p["url"] for p in manifest["pages"]} == expected
    for page in manifest["pages"]:
        assert hashlib.sha256((CORPUS / page["path"]).read_bytes()).hexdigest() == page["sha256"], page["path"]


@pytest.mark.skipif(not (CORPUS / "manifest.json").exists(), reason="committed corpus not present")
def test_fixture_runs_on_committed_corpus_are_deterministic(tmp_path):
    def chunk_digest(run_id: str) -> tuple[str, dict]:
        meta = run_pipeline(root=REPO_ROOT, data_dir=tmp_path / run_id, mode="fixture", run_id=run_id, console=None)
        con = duckdb.connect(str(tmp_path / run_id / "pipeline.duckdb"))
        rows = con.execute("select chunk_id, text from silver_chunks order by chunk_id").fetchall()
        con.close()
        return hashlib.sha256(repr(rows).encode()).hexdigest(), meta

    d1, m1 = chunk_digest("a")
    d2, m2 = chunk_digest("b")
    assert m1["status"] == m2["status"] == "success"
    assert d1 == d2
    assert step(m1, "silver")["metrics"]["empty_extractions"] == 0
    assert Path(tmp_path / "a" / "runs" / "a" / "run.json").exists()


def test_recapture_keeps_notice_file(tmp_path):
    root = make_root(tmp_path)
    data = tmp_path / "data"
    run_pipeline(root=root, data_dir=data, mode="fixture", run_id="src", console=None)
    out = tmp_path / "corpus"
    out.mkdir()
    (out / "NOTICE.md").write_text("keep me")
    snapshot(root=root, data_dir=data, run_id="src", corpus_dir=out)
    snapshot(root=root, data_dir=data, run_id="src", corpus_dir=out)
    assert (out / "NOTICE.md").read_text() == "keep me"
