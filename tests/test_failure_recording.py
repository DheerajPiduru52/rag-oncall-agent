"""Failures must be recorded and inspectable: run.json, logs.jsonl, step metrics, page rows."""

import http.client
import json
import urllib.error

import duckdb
import httpx2 as httpx
import openai
import pytest

from oncall import llm
from oncall.pipeline import snapshot as snapshot_mod
from oncall.pipeline.runner import run_pipeline
from tests.test_fetch import FakeWeb
from tests.test_pipeline_run import make_root, step


def run_json(data, run_id):
    return json.loads((data / "runs" / run_id / "run.json").read_text())


# ------------------------------------------------------------ setup failures


def test_broken_config_still_writes_failed_run(tmp_path):
    root = make_root(tmp_path)
    (root / "config" / "pipeline.toml").write_text("[chunking\nchunk_size = ")
    data = tmp_path / "data"
    meta = run_pipeline(root=root, data_dir=data, mode="fixture", run_id="bad-config", console=None)
    assert meta["status"] == "failed"
    assert step(meta, "setup")["error"]["code"] == "config_invalid"
    assert step(meta, "bronze")["status"] == step(meta, "silver")["status"] == "skipped"
    assert run_json(data, "bad-config")["status"] == "failed"
    con = duckdb.connect(str(data / "pipeline.duckdb"))
    assert con.execute("select status from runs where run_id='bad-config'").fetchone()[0] == "failed"
    con.close()


def test_missing_manifest_is_recorded(tmp_path):
    root = make_root(tmp_path)
    (root / "harness" / "fixtures" / "corpus" / "manifest.json").unlink()
    meta = run_pipeline(root=root, data_dir=tmp_path / "data", mode="fixture", run_id="no-manifest", console=None)
    assert step(meta, "setup")["error"]["code"] == "fixture_corpus_unavailable"


def test_invalid_run_id_rejected(tmp_path):
    with pytest.raises(ValueError):
        run_pipeline(root=make_root(tmp_path), data_dir=tmp_path / "d", mode="fixture",
                     run_id="../escape", console=None)


# ------------------------------------------------------------ step failures keep their metrics


def test_failed_bronze_keeps_per_source_counts(tmp_path):
    root = make_root(tmp_path, broken_source="beta")
    meta = run_pipeline(root=root, data_dir=tmp_path / "data", mode="fixture", run_id="outage", console=None)
    bronze = step(meta, "bronze")
    assert bronze["error"]["code"] == "source_unavailable"
    assert bronze["metrics"]["per_source"] == {"alpha": {"ok": 2, "failed": 0}, "beta": {"ok": 0, "failed": 2}}


def test_no_chunks_keeps_silver_counts(tmp_path):
    root = make_root(tmp_path)
    corpus = root / "harness" / "fixtures" / "corpus"
    for f in corpus.rglob("*.html"):
        f.write_bytes(b"<html><body><div></div></body></html>")
    meta = run_pipeline(root=root, data_dir=tmp_path / "data", mode="fixture", run_id="empty", console=None)
    silver = step(meta, "silver")
    assert silver["error"]["code"] == "no_chunks"
    assert silver["metrics"]["empty_extractions"] == 4 and silver["metrics"]["chunks"] == 0


def test_run_level_warning_totals(tmp_path):
    root = make_root(tmp_path)
    corpus = root / "harness" / "fixtures" / "corpus"
    for f in (corpus / "alpha").glob("*.html"):
        f.write_bytes(b"<html><body></body></html>")
    meta = run_pipeline(root=root, data_dir=tmp_path / "data", mode="fixture", run_id="warn", console=None)
    assert meta["status"] == "success"
    assert meta["warnings_total"] == 2 and meta["warnings_by_event"] == {"empty_extraction": 2}


def test_rerun_replaces_logs(tmp_path):
    root = make_root(tmp_path)
    data = tmp_path / "data"
    run_pipeline(root=root, data_dir=data, mode="fixture", run_id="r", console=None)
    first = (data / "runs" / "r" / "logs.jsonl").read_text().count('"run_finished"')
    run_pipeline(root=root, data_dir=data, mode="fixture", run_id="r", console=None)
    assert first == (data / "runs" / "r" / "logs.jsonl").read_text().count('"run_finished"') == 1


class ExplodingFetcher:
    def fetch(self, url):
        if url.endswith("p0"):
            raise http.client.IncompleteRead(b"partial")
        return self.inner.fetch(url)


def test_fetcher_exception_fails_one_page_not_the_step(tmp_path):
    from oncall.pipeline.fetch import FixtureFetcher

    root = make_root(tmp_path)
    fetcher = ExplodingFetcher()
    fetcher.inner = FixtureFetcher(root / "harness" / "fixtures" / "corpus")
    data = tmp_path / "data"
    meta = run_pipeline(root=root, data_dir=data, mode="fixture", run_id="boom", fetcher=fetcher, console=None)
    bronze = step(meta, "bronze")
    assert bronze["status"] == "success" and bronze["metrics"]["pages_failed"] == 2
    con = duckdb.connect(str(data / "pipeline.duckdb"))
    errors = [r[0] for r in con.execute("select error from bronze_pages where not ok").fetchall()]
    con.close()
    assert len(errors) == 2 and all("IncompleteRead" in e for e in errors)


# ------------------------------------------------------------ robots.txt


def test_robots_5xx_blocks_and_reports_outage():
    web = FakeWeb({"https://a.org/robots.txt": [503], "https://a.org/p": [b"page"]})
    r = web.fetcher().fetch("https://a.org/p")
    assert not r.ok and r.status == 503 and "robots.txt unavailable" in r.error
    assert sum(u.endswith("robots.txt") for u, _, _ in web.requests) == 3  # retried
    assert not any(u.endswith("/p") for u, _, _ in web.requests)


def test_robots_transient_5xx_then_ok():
    web = FakeWeb({"https://a.org/robots.txt": [503, b"User-agent: *\nAllow: /"], "https://a.org/p": [b"page"]})
    assert web.fetcher().fetch("https://a.org/p").ok


def test_robots_403_blocks():
    web = FakeWeb({"https://a.org/robots.txt": [403], "https://a.org/p": [b"page"]})
    r = web.fetcher().fetch("https://a.org/p")
    assert not r.ok and "forbidden" in r.error


def test_robots_unreachable_blocks():
    web = FakeWeb({"https://a.org/robots.txt": [urllib.error.URLError("dns")], "https://a.org/p": [b"page"]})
    assert "unreachable" in web.fetcher().fetch("https://a.org/p").error


def test_redirect_target_checked_against_robots():
    web = FakeWeb({"https://a.org/robots.txt": [b"User-agent: *\nDisallow: /private"],
                   "https://a.org/p": [b"secret"]})
    original = web.opener

    def redirecting(request, timeout):
        response = original(request, timeout)
        if request.full_url == "https://a.org/p":
            response._url = "https://a.org/private/p"
        return response

    web.opener = redirecting
    r = web.fetcher().fetch("https://a.org/p")
    assert not r.ok and r.body == b"" and "redirect target" in r.error


def test_unexpected_fetch_exception_is_retried_and_recorded():
    web = FakeWeb({"https://a.org/robots.txt": [b""],
                   "https://a.org/p": [http.client.BadStatusLine("x"), http.client.BadStatusLine("x")]})
    r = web.fetcher().fetch("https://a.org/p")
    assert not r.ok and r.attempts == 3 and "BadStatusLine" in r.error


# ------------------------------------------------------------ snapshot safety


def test_failed_snapshot_leaves_corpus_untouched(tmp_path, monkeypatch):
    root = make_root(tmp_path)
    data = tmp_path / "data"
    run_pipeline(root=root, data_dir=data, mode="fixture", run_id="src", console=None)
    out = tmp_path / "corpus"
    snapshot_mod.snapshot(root=root, data_dir=data, run_id="src", corpus_dir=out)
    before = {p.relative_to(out): p.read_bytes() for p in out.rglob("*") if p.is_file()}

    calls = {"n": 0}

    def flaky_extract(html, url, include_tables):
        calls["n"] += 1
        return (f"different {calls['n']}", None)

    monkeypatch.setattr(snapshot_mod, "extract", flaky_extract)
    with pytest.raises(SystemExit):
        snapshot_mod.snapshot(root=root, data_dir=data, run_id="src", corpus_dir=out)
    after = {p.relative_to(out): p.read_bytes() for p in out.rglob("*") if p.is_file()}
    assert after == before
    assert not list(tmp_path.glob(".snapshot-*"))


def test_slim_leaves_custom_and_self_closing_elements():
    html = b"<svg-icon>keep</svg-icon><svg a='1'/><p>x</p><svg><g/></svg><scripts>k</scripts>"
    assert snapshot_mod.slim(html) == b"<svg-icon>keep</svg-icon><svg a='1'/><p>x</p><svg></svg><scripts>k</scripts>"


# ------------------------------------------------------------ llm wrapper keeps counts on odd errors


def test_chat_completion_attaches_counts_to_unexpected_errors():
    def handler(request):
        return httpx.Response(200, content=b"not json", headers={"content-type": "application/json"})

    client = openai.OpenAI(base_url="http://fake/v1", api_key="k", max_retries=0,
                           http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(Exception) as exc:
        llm.chat_completion(client, sleep=lambda s: None, model="m",
                            messages=[{"role": "user", "content": "hi"}])
    assert exc.value.oncall_attempts == 1 and exc.value.oncall_retries == []
