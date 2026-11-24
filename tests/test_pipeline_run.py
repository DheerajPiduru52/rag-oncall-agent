"""End-to-end bronze + silver in fixture mode against a tiny synthetic repo root."""

import json
from pathlib import Path

import duckdb

from oncall.pipeline.embed import HashEmbedder
from oncall.pipeline.runner import run_pipeline as _run_pipeline


def run_pipeline(**kw):
    """Bronze and silver only, with the test embedder, unless a test asks otherwise."""
    kw.setdefault("steps", ("bronze", "silver"))
    kw.setdefault("embedder", HashEmbedder())
    return _run_pipeline(**kw)

def step(meta, name):
    return next(s for s in meta["steps"] if s["name"] == name)


PARA = ("DuckDB can read Parquet files directly with read_parquet. Hive partitioning lets "
        "queries skip files whose partition values do not match the filter. ")


def page(title: str, n_paras: int = 6) -> bytes:
    body = "".join(f"<p>{PARA * 2} Section {i} of {title}.</p>" for i in range(n_paras))
    return (f"<html><head><title>{title}</title></head><body><nav>menu</nav>"
            f"<main><article><h1>{title}</h1>{body}</article></main></body></html>").encode()


def make_root(tmp: Path, *, chunk_size=400, pages_per_source=2, broken_source=None, dim=384) -> Path:
    root = tmp / "repo"
    (root / "config").mkdir(parents=True)
    sources = []
    corpus = root / "harness" / "fixtures" / "corpus"
    entries = []
    for name in ("alpha", "beta"):
        base = f"https://{name}.example/docs/"
        names = [f"p{i}" for i in range(pages_per_source)]
        sources.append(f'[[sources]]\nname = "{name}"\nbase_url = "{base}"\nlicense = "MIT"\n'
                       f'pages = {json.dumps(names)}\n')
        for p in names:
            rel = f"{name}/{p}.html"
            (corpus / name).mkdir(parents=True, exist_ok=True)
            (corpus / rel).write_bytes(page(f"{name} {p}"))
            entry = {"source": name, "url": base + p, "path": rel}
            if name == broken_source:
                entry["simulate_status"] = 503
            entries.append(entry)
    (corpus / "manifest.json").write_text(json.dumps({"pages": entries}))
    (root / "config" / "sources.toml").write_text(
        '[crawl]\nuser_agent = "t"\nmin_delay_s = 0\ntimeout_s = 5\nmax_attempts = 1\n\n' + "\n".join(sources))
    (root / "config" / "pipeline.toml").write_text(
        f"[extract]\ninclude_tables = true\nmin_doc_chars = 50\n\n"
        f"[chunking]\nchunk_size = {chunk_size}\nchunk_overlap = 40\nmin_chunk_chars = 20\n\n"
        f"[embedding]\nmodel = \"hash\"\ndim = {dim}\nbatch_size = 8\nnormalize = true\n\n"
        "[retrieval]\ntop_k = 5\n")
    return root


def test_fixture_run_succeeds_and_records_everything(tmp_path):
    root = make_root(tmp_path)
    data = tmp_path / "data"
    meta = run_pipeline(root=root, data_dir=data, mode="fixture", run_id="r1", console=None)
    assert meta["status"] == "success"
    assert [(s["name"], s["status"]) for s in meta["steps"]] == [
        ("setup", "success"), ("bronze", "success"), ("silver", "success"),
        ("gold", "skipped"), ("checks", "skipped")]
    assert step(meta, "bronze")["metrics"]["pages_ok"] == 4
    silver = step(meta, "silver")["metrics"]
    assert silver["docs"] == 4 and silver["empty_extractions"] == 0
    assert 0 < silver["chunk_chars_max"] <= 400

    on_disk = json.loads((data / "runs" / "r1" / "run.json").read_text())
    assert on_disk["status"] == "success" and on_disk["config_sha256"] == meta["config_sha256"]
    logs = [json.loads(line) for line in (data / "runs" / "r1" / "logs.jsonl").read_text().splitlines()]
    assert {"ts", "level", "run_id", "step", "event"} <= set(logs[0])
    assert any(r["event"] == "step_finished" and r["step"] == "silver" for r in logs)

    con = duckdb.connect(str(data / "pipeline.duckdb"))
    assert con.execute("select count(*) from bronze_pages where run_id='r1' and ok").fetchone()[0] == 4
    assert con.execute("select count(*) from silver_docs where run_id='r1'").fetchone()[0] == 4
    n_chunks = con.execute("select count(*) from silver_chunks where run_id='r1'").fetchone()[0]
    assert n_chunks == silver["chunks"] > 4
    assert con.execute("select status from runs where run_id='r1'").fetchone()[0] == "success"
    con.close()


def test_rerun_same_run_id_replaces_rows(tmp_path):
    root = make_root(tmp_path)
    data = tmp_path / "data"
    run_pipeline(root=root, data_dir=data, mode="fixture", run_id="r1", console=None)
    run_pipeline(root=root, data_dir=data, mode="fixture", run_id="r1", console=None)
    con = duckdb.connect(str(data / "pipeline.duckdb"))
    assert con.execute("select count(*) from bronze_pages").fetchone()[0] == 4
    assert con.execute("select count(*) from runs").fetchone()[0] == 1
    con.close()


def test_source_outage_fails_bronze_and_skips_silver(tmp_path):
    root = make_root(tmp_path, broken_source="beta")
    meta = run_pipeline(root=root, data_dir=tmp_path / "data", mode="fixture", run_id="r2", console=None)
    assert meta["status"] == "failed"
    bronze, silver = step(meta, "bronze"), step(meta, "silver")
    assert bronze["status"] == "failed" and bronze["error"]["code"] == "source_unavailable"
    assert silver["status"] == "skipped"


def test_invalid_chunking_config_fails_silver(tmp_path):
    root = make_root(tmp_path, chunk_size=0)
    meta = run_pipeline(root=root, data_dir=tmp_path / "data", mode="fixture", run_id="r3", console=None)
    silver = step(meta, "silver")
    assert silver["status"] == "failed" and silver["error"]["code"] == "invalid_chunking_config"


def test_emptied_html_is_logged_as_empty_extraction(tmp_path):
    root = make_root(tmp_path)
    corpus = root / "harness" / "fixtures" / "corpus"
    for f in (corpus / "alpha").glob("*.html"):
        f.write_bytes(b"<html><body><div class='shell'></div></body></html>")
    data = tmp_path / "data"
    meta = run_pipeline(root=root, data_dir=data, mode="fixture", run_id="r4", console=None)
    assert step(meta, "silver")["metrics"]["empty_extractions"] == 2
    logs = (data / "runs" / "r4" / "logs.jsonl").read_text()
    assert logs.count('"empty_extraction"') == 2


def test_committed_config_loads():
    from oncall.config import load_config

    cfg = load_config()
    assert {s.name for s in cfg.sources} == {"trafilatura", "txtai", "duckdb"}
    assert all(len(s.pages) == 20 for s in cfg.sources)
