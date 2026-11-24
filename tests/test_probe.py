"""Probe logic tested against a fake OpenAI-compatible endpoint (httpx MockTransport)."""

import json

import httpx2 as httpx  # openai>=3 ships its HTTP layer as httpx2
import openai
import pytest

from oncall import probe
from oncall.probe import SCENARIOS, TOOL_SCHEMAS, Trial, score_message, validate

# ------------------------------------------------------------ validator


def test_validate_accepts_good_args():
    args = {"category": "chunking_config", "confidence": 0.8, "evidence": ["chunk_size: 0"]}
    assert validate(args, TOOL_SCHEMAS["classify_root_cause"]) == []


@pytest.mark.parametrize(
    "args, fragment",
    [
        ({"category": "nope", "confidence": 0.5, "evidence": ["x"]}, "not in enum"),
        ({"category": "unknown", "confidence": 1.5, "evidence": ["x"]}, "maximum"),
        ({"category": "unknown", "confidence": 0.5, "evidence": []}, "fewer than"),
        ({"category": "unknown", "confidence": 0.5}, "missing required"),
        ({"category": "unknown", "confidence": "high", "evidence": ["x"]}, "expected number"),
        ({"category": "unknown", "confidence": 0.5, "evidence": ["x"], "extra": 1}, "unexpected"),
        ({"category": "unknown", "confidence": True, "evidence": ["x"]}, "expected number"),
    ],
)
def test_validate_rejects_bad_args(args, fragment):
    errors = validate(args, TOOL_SCHEMAS["classify_root_cause"])
    assert any(fragment in e for e in errors), errors


# ------------------------------------------------------------ scoring one message


def message(tool=None, arguments=None, content=None, n=1):
    calls = None
    if tool:
        calls = [
            {"id": f"c{i}", "type": "function", "function": {"name": tool, "arguments": arguments}}
            for i in range(n)
        ]
    return openai.types.chat.ChatCompletionMessage.model_validate(
        {"role": "assistant", "content": content, "tool_calls": calls}
    )


SCN = {s.id: s for s in SCENARIOS}


def test_score_correct_call():
    t = Trial("read_error_logs", 0)
    score_message(t, SCN["read_error_logs"],
                  message("read_logs", json.dumps({"run_id": "r-17", "step": "silver", "level": "ERROR"})))
    assert t.correct and t.args_json_valid and not t.schema_errors


def test_score_wrong_args():
    t = Trial("read_error_logs", 0)
    score_message(t, SCN["read_error_logs"],
                  message("read_logs", json.dumps({"run_id": "r-17", "step": "gold", "level": "ERROR"})))
    assert not t.correct and t.args_match is False and not t.schema_errors


def test_score_invalid_json():
    t = Trial("fetch_metadata", 0)
    score_message(t, SCN["fetch_metadata"], message("get_run_metadata", '{"run_id": "2026-'))
    assert not t.correct and t.args_json_valid is False


def test_score_two_calls_not_correct():
    t = Trial("fetch_metadata", 0)
    score_message(t, SCN["fetch_metadata"],
                  message("get_run_metadata", json.dumps({"run_id": "2026-11-20-a"}), n=2))
    assert t.n_tool_calls == 2 and not t.correct


def test_score_tool_written_as_text():
    t = Trial("fetch_metadata", 0)
    score_message(t, SCN["fetch_metadata"],
                  message(content='get_run_metadata({"run_id": "2026-11-20-a"})'))
    assert t.tool_json_in_content and not t.correct


def test_score_no_tool_scenario():
    t = Trial("no_tool", 0)
    score_message(t, SCN["no_tool"], message(content="It extracts text and chunks it."))
    assert t.correct
    t2 = Trial("no_tool", 0)
    score_message(t2, SCN["no_tool"], message("get_run_metadata", json.dumps({"run_id": "x"})))
    assert not t2.correct


# ------------------------------------------------------------ full run against a fake endpoint

RIGHT_ANSWERS = {
    "2026-11-20-a": ("get_run_metadata", {"run_id": "2026-11-20-a"}),
    "r-17": ("read_logs", {"run_id": "r-17", "step": "silver", "level": "ERROR"}),
    "r-21": ("classify_root_cause", {"category": "html_structure_change", "confidence": 0.9, "evidence": ["e"]}),
    "r-22": ("classify_root_cause", {"category": "embedding_dimension_mismatch", "confidence": 0.9, "evidence": ["e"]}),
    "r-23": ("classify_root_cause", {"category": "chunking_config", "confidence": 0.9, "evidence": ["e"]}),
    "r-24": ("classify_root_cause", {"category": "retrieval_quality_drop", "confidence": 0.9, "evidence": ["e"]}),
    "r-25": ("escalate", {"category": "upstream_outage", "summary": "503s"}),
    "r-26": ("escalate", {"category": "corrupted_source", "summary": "blank"}),
}


def fake_endpoint(fail_first_with_429: int = 0):
    state = {"calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        state["calls"] += 1
        if state["calls"] <= fail_first_with_429:
            return httpx.Response(429, headers={"retry-after": "0"}, json={"error": {"message": "slow down"}})
        body = json.loads(request.content)
        text = body["messages"][-1]["content"]
        msg = {"role": "assistant", "content": "It extracts text and chunks it."}
        for key, (tool, args) in RIGHT_ANSWERS.items():
            if key in text and body.get("tools"):
                msg = {"role": "assistant", "content": None, "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": tool, "arguments": json.dumps(args)}}]}
                break
        return httpx.Response(
            200,
            headers={"x-ratelimit-remaining-requests": "99"},
            json={
                "id": "x", "object": "chat.completion", "created": 0, "model": "fake",
                "choices": [{"index": 0, "message": msg,
                             "finish_reason": "tool_calls" if "tool_calls" in msg else "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    return handler, state


def fake_client(handler):
    return openai.OpenAI(base_url="http://fake/v1", api_key="k", max_retries=0,
                         http_client=httpx.Client(transport=httpx.MockTransport(handler)))


def no_sleep(_seconds):
    return None


def test_full_run_counts_and_429_backoff():
    handler, _ = fake_endpoint(fail_first_with_429=2)
    client = fake_client(handler)
    trials = probe.run_trials(client, "fake", repeats=2, interval=0, max_rate_retries=4,
                              temperature=0, sleep=no_sleep)
    tool_choice, tc_trials = probe.probe_tool_choice(client, "fake", max_rate_retries=1, sleep=no_sleep)
    burst = probe.run_burst(client, "fake", 3)
    s = probe.summarise(trials, tool_choice, burst, tc_trials)

    assert s["requests"]["answered_http_200"] == {"count": 18, "of": 18, "rate": 1.0}
    assert s["tool_calls"]["correct_of_all_trials"]["count"] == 18
    rl = s["rate_limits"]
    assert rl["sequential_429_responses"] == 2
    assert rl["sequential_requests_that_hit_429"] == 1
    assert rl["retry_after_hints_s"] == [0.0, 0.0]
    assert rl["rate_limit_headers_on_429"] == ["retry-after"]  # survives the later 200
    assert "x-ratelimit-remaining-requests" in rl["rate_limit_headers_on_200"]
    assert rl["burst_status_counts"] == {"200": 3}
    assert s["tokens"]["prompt_total"] == 180
    assert tool_choice["required"]["accepted"]


def test_gives_up_after_max_rate_retries():
    handler, _ = fake_endpoint(fail_first_with_429=100)
    trial = Trial("x", 0)
    out = probe.call_with_backoff(fake_client(handler), trial, max_rate_retries=2, sleep=no_sleep,
                                  model="m", messages=[{"role": "user", "content": "hi"}])
    assert out is None and not trial.ok
    assert trial.n_429 == 3 and trial.error_type == "RateLimitError" and trial.http_status == 429


def test_429_then_connection_error_counts_once():
    state = {"n": 0}

    def handler(request):
        state["n"] += 1
        if state["n"] == 1:
            return httpx.Response(429, headers={"retry-after": "0"}, json={"error": {"message": "x"}})
        raise httpx.ConnectError("boom")

    trial = Trial("fetch_metadata", 0)
    probe.call_with_backoff(fake_client(handler), trial, max_rate_retries=4, sleep=no_sleep,
                            model="m", messages=[{"role": "user", "content": "hi"}])
    s = probe.summarise([trial], {}, [])
    assert trial.http_status is None and trial.error_type == "APIConnectionError"
    assert s["rate_limits"]["sequential_429_responses"] == 1
    assert s["rate_limits"]["sequential_requests_failed_on_429"] == 0


def test_failed_requests_count_against_correct():
    handler, _ = fake_endpoint()
    good = probe.run_one(fake_client(handler), Trial("fetch_metadata", 0), SCN["fetch_metadata"],
                         max_rate_retries=0, secrets=(), model="m", tools=probe.TOOLS,
                         messages=[{"role": "user", "content": SCN["fetch_metadata"].user}])
    failed = Trial("fetch_metadata", 1, http_status=500, error_type="InternalServerError")
    s = probe.summarise([good, failed], {}, [])
    assert s["tool_calls"]["correct_of_all_trials"] == {"count": 1, "of": 2, "rate": 0.5}
    assert s["tool_calls"]["correct_of_answered"] == {"count": 1, "of": 1, "rate": 1.0}
    assert s["requests"]["failures_by_type"] == {"InternalServerError (HTTP 500)": 1}


def test_malformed_body_is_recorded_not_raised():
    def handler(request):
        return httpx.Response(200, json={"unexpected": True})

    trial = probe.run_one(fake_client(handler), Trial("fetch_metadata", 0), SCN["fetch_metadata"],
                          max_rate_retries=0, secrets=(), model="m",
                          messages=[{"role": "user", "content": "hi"}])
    assert not trial.ok and trial.error_type is not None


def test_error_text_is_scrubbed():
    key = "sk-live-abcdef1234567890"

    def handler(request):
        return httpx.Response(401, json={"error": {"message": f"Incorrect API key provided: {key}"}})

    trial = Trial("x", 0)
    probe.call_with_backoff(fake_client(handler), trial, max_rate_retries=0, secrets=(key,),
                            model="m", messages=[{"role": "user", "content": "hi"}])
    assert trial.http_status == 401 and key not in trial.error and "abcdef" not in trial.error


def test_scrub_patterns():
    assert probe.scrub("Authorization: Bearer abc.def") == "Authorization: ***"
    assert "zzz" not in probe.scrub('api_key="zzz"')
    assert probe.scrub("my-key here", ("my-key",)) == "*** here"


def test_nearest_rank_never_exceeds_observed():
    assert probe.nearest_rank([1.0, 2.0], 90) == 2.0
    assert probe.nearest_rank([3.0, 1.0, 2.0], 50) == 2.0
    assert probe.nearest_rank([], 90) is None


def test_empty_arguments_are_invalid_json():
    t = Trial("fetch_metadata", 0)
    score_message(t, SCN["fetch_metadata"], message("get_run_metadata", ""))
    assert t.args_json_valid is False and not t.correct


def test_nan_confidence_fails_schema():
    errors = validate(json.loads('{"category": "unknown", "confidence": NaN, "evidence": ["x"]}'),
                      TOOL_SCHEMAS["classify_root_cause"])
    assert any("finite" in e for e in errors)


def test_main_writes_summary_and_raw(tmp_path, monkeypatch):
    handler, _ = fake_endpoint()
    monkeypatch.setenv("LLM_BASE_URL", "http://user:pw@fake/v1")
    monkeypatch.setenv("LLM_API_KEY", "k-secret")
    monkeypatch.setenv("LLM_MODEL", "fake")
    monkeypatch.setattr(probe, "make_client", lambda cfg, **kw: fake_client(handler))
    assert probe.main(["--repeats", "1", "--interval", "0", "--burst", "2", "--out", str(tmp_path)]) == 0
    summaries = list(tmp_path.glob("probe-*.json"))
    assert len(summaries) == 1
    text = summaries[0].read_text()
    data = json.loads(text)
    assert data["meta"]["endpoint_label"] == "third-party-gateway"
    assert "endpoint_host" not in data["meta"]
    assert all(v != "fake" for k, v in data["meta"].items() if k != "model")
    assert "k-secret" not in text and "pw" not in text
    raw = list((tmp_path / "raw").glob("*.jsonl"))[0].read_text().splitlines()
    assert len(raw) == len(SCENARIOS) + 2 + 2  # trials + tool_choice + burst


def test_burst_never_exceeds_concurrency_cap():
    import threading

    lock, live, peak = threading.Lock(), [0], [0]
    base, _ = fake_endpoint()

    def handler(request):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        import time as _t
        _t.sleep(0.05)
        try:
            return base(request)
        finally:
            with lock:
                live[0] -= 1

    records = probe.run_burst(fake_client(handler), "fake", 12)
    assert len(records) == 12 and peak[0] <= probe.MAX_CONCURRENCY == 4


def test_burst_rejects_concurrency_above_cap():
    handler, _ = fake_endpoint()
    with pytest.raises(ValueError):
        probe.run_burst(fake_client(handler), "fake", 6, concurrency=5)
    with pytest.raises(SystemExit):
        probe.main(["--concurrency", "5"])
