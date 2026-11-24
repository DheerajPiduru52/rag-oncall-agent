"""Throughput measurement against a fake OpenAI-compatible endpoint."""

import json
import threading
import time

import httpx2 as httpx
import openai
import pytest

from oncall import throughput

KEY = "sk-live-abcdef1234567890"
OK_BODY = {
    "id": "x", "object": "chat.completion", "created": 0, "model": "fake",
    "choices": [{"index": 0, "message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
}


def make_endpoint(delay=0.03, fail=None):
    """fail: optional function(call_number) -> status to return instead of 200."""
    lock = threading.Lock()
    state = {"calls": 0, "live": 0, "peak": 0}

    def handler(request):
        with lock:
            state["calls"] += 1
            n = state["calls"]
            state["live"] += 1
            state["peak"] = max(state["peak"], state["live"])
        time.sleep(delay)
        with lock:
            state["live"] -= 1
        status = fail(n) if fail else 200
        if status == 200:
            return httpx.Response(200, json=OK_BODY)
        return httpx.Response(status, json={"error": {"message": f"bad key {KEY}"}})

    return handler, state


def client_for(handler):
    return openai.OpenAI(base_url="http://fake/v1", api_key=KEY, max_retries=0,
                         http_client=httpx.Client(transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize("level", [1, 2, 4])
def test_peak_parallelism_equals_level(level):
    handler, state = make_endpoint()
    records = throughput.run_level(client_for(handler), "fake", level, 12, max_tokens=50)
    assert len(records) == 12 and state["peak"] == level <= 4


def test_peak_parallelism_limited_by_requests():
    handler, state = make_endpoint()
    throughput.run_level(client_for(handler), "fake", 4, 2, max_tokens=50)
    assert state["peak"] == 2


def test_summary_counts():
    # call 3 is a 400 (not retried, one failure); everything else succeeds at level 1
    handler, _ = make_endpoint(delay=0.01, fail=lambda n: 400 if n == 3 else 200)
    records = throughput.run_level(client_for(handler), "fake", 1, 5, max_tokens=50, secrets=(KEY,))
    s = throughput.summarise_level(records)
    assert s["requests"] == 5 and s["ok"] == 4
    assert s["errors_by_type"] == {"BadRequestError": 1}
    assert s["retries_total"] == 0
    assert s["tokens"] == {"prompt_total": 40, "completion_total": 20,
                           "max_tokens": None, "replies_at_max_tokens": None}
    assert throughput.summarise_level(records, max_tokens=5)["tokens"]["replies_at_max_tokens"] == 4
    assert s["total_s"]["n"] == 5 and s["total_s"]["max"] >= s["latency_s"]["max"]
    assert s["latency_s"]["n"] == 4
    assert s["completed_per_minute"] == round(4 / s["wall_clock_s"] * 60, 2)
    failed = [r for r in records if not r["ok"]][0]
    assert failed["http_status"] == 400 and KEY not in failed["error"] and failed["attempts"] == 1


def test_retries_are_counted():
    handler, _ = make_endpoint(delay=0, fail=lambda n: 503 if n == 1 else 200)
    records = throughput.run_level(client_for(handler), "fake", 1, 2, max_tokens=50,
                                    sleep=lambda s: None)
    s = throughput.summarise_level(records)
    assert s["ok"] == 2 and s["retries_total"] == 1 and s["retries_by_status"] == {"503": 1}
    assert records[0]["attempts"] == 2


def test_speedup_ratio():
    def rec(i, start, end):
        return {"level": 0, "index": i, "start_s": start, "end_s": end, "ok": True, "retries": [],
                "latency_s": end - start, "prompt_tokens": 1, "completion_tokens": 1}

    summary = throughput.summarise({
        1: [rec(0, 0, 1), rec(1, 1, 2)],  # 2 ok / 2 s
        2: [rec(0, 0, 1), rec(1, 0, 1)],  # 2 ok / 1 s
    })
    assert summary["observed_speedup_vs_c1"] == {"1": 1.0, "2": 2.0}


def test_levels_validation():
    assert throughput.parse_levels("1,2,4") == [1, 2, 4]
    with pytest.raises(SystemExit):
        throughput.main(["--levels", "1,5"])
    with pytest.raises(SystemExit):
        throughput.main(["--levels", "0"])


def test_main_writes_files_without_api_key(tmp_path, monkeypatch):
    handler, state = make_endpoint(delay=0.01)
    monkeypatch.setenv("LLM_BASE_URL", "http://user:pw@fake/v1")
    monkeypatch.setenv("LLM_API_KEY", KEY)
    monkeypatch.setenv("LLM_MODEL", "fake")
    monkeypatch.setattr(throughput, "make_client", lambda cfg, **kw: client_for(handler))
    waits = []
    argv = ["--levels", "1,2", "--requests", "4", "--cooldown", "7", "--out", str(tmp_path)]
    assert throughput.main(argv, sleep=waits.append) == 0
    assert waits == [7.0] and state["calls"] == 8 and state["peak"] <= 4
    summaries = list(tmp_path.glob("throughput-*.json"))
    assert len(summaries) == 1
    text = summaries[0].read_text()
    data = json.loads(text)
    assert data["meta"]["endpoint_label"] == "third-party-gateway"
    assert "endpoint_host" not in data["meta"]
    assert all(v != "fake" for k, v in data["meta"].items() if k != "model")
    assert KEY not in text and "pw" not in text
    assert set(data["summary"]["observed_speedup_vs_c1"]) == {"1", "2"}
    assert data["summary"]["levels"]["2"]["ok"] == 4
    raw = list((tmp_path / "raw").glob("throughput-*.jsonl"))
    assert len(raw) == 1 and len(raw[0].read_text().splitlines()) == 8
    assert KEY not in raw[0].read_text()
