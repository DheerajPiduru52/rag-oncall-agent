"""chat_completion retry/backoff tested against a fake endpoint (httpx2 MockTransport)."""

import threading
import time

import httpx2 as httpx  # openai>=3 ships its HTTP layer as httpx2
import openai
import pytest

from oncall import llm
from oncall.llm import LLMConfig, RetryPolicy, chat_completion, make_client

OK_BODY = {
    "id": "x", "object": "chat.completion", "created": 0, "model": "fake",
    "choices": [{"index": 0, "message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
}
MSG = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}


def client_for(handler):
    return openai.OpenAI(base_url="http://fake/v1", api_key="k", max_retries=0,
                         http_client=httpx.Client(transport=httpx.MockTransport(handler)))


def scripted(*steps):
    """Handler that plays one step per request: a status, (status, headers), or 'conn'. Last step repeats."""
    state = {"n": 0}

    def handler(request):
        step = steps[min(state["n"], len(steps) - 1)]
        state["n"] += 1
        if step == "conn":
            raise httpx.ConnectError("boom")
        if isinstance(step, tuple):
            status, headers = step
            return httpx.Response(status, headers=headers, json={"error": {"message": "err"}})
        if step == 200:
            return httpx.Response(200, json=OK_BODY)
        return httpx.Response(step, json={"error": {"message": "err"}})

    return handler, state


class Sleeps:
    def __init__(self):
        self.waits = []

    def __call__(self, seconds):
        self.waits.append(seconds)


def test_make_client_honours_max_retries():
    cfg = LLMConfig("http://x/v1", "k", "m")
    assert make_client(cfg).max_retries == 0  # default: the SDK never retries silently
    assert make_client(cfg, max_retries=3).max_retries == 3


def test_503_503_200_succeeds_with_exponential_waits():
    handler, state = scripted(503, 503, 200)
    sleeps = Sleeps()
    result = chat_completion(client_for(handler), sleep=sleeps, **MSG)
    assert result.attempts == 3 and state["n"] == 3
    assert sleeps.waits == [2.0, 4.0]
    assert result.response.choices[0].message.content == "hi"
    assert [r["status"] for r in result.retries] == [503, 503]
    assert [r["waited_s"] for r in result.retries] == [2.0, 4.0]
    assert all(r["retry_after_hint_s"] is None for r in result.retries)
    assert result.latency_s <= result.total_s


def test_retry_after_header_is_honoured_and_capped():
    handler, _ = scripted((502, {"Retry-After": "7"}), 200)
    sleeps = Sleeps()
    result = chat_completion(client_for(handler), sleep=sleeps, **MSG)
    assert sleeps.waits == [7.0] and result.retries[0]["retry_after_hint_s"] == 7.0

    handler, _ = scripted((503, {"retry-after-ms": "1500"}), (503, {"Retry-After": "99"}), 200)
    sleeps = Sleeps()
    chat_completion(client_for(handler), sleep=sleeps, **MSG)
    assert sleeps.waits == [1.5, 30.0]  # second hint capped at max_delay_s


def test_backoff_capped_at_max_delay():
    handler, _ = scripted(503, 503, 503, 200)
    sleeps = Sleeps()
    chat_completion(client_for(handler), policy=RetryPolicy(max_attempts=4, base_delay_s=10, max_delay_s=15),
                    sleep=sleeps, **MSG)
    assert sleeps.waits == [10.0, 15.0, 15.0]


def test_connection_error_then_200():
    handler, state = scripted("conn", 200)
    sleeps = Sleeps()
    result = chat_completion(client_for(handler), sleep=sleeps, **MSG)
    assert result.attempts == 2 and state["n"] == 2 and sleeps.waits == [2.0]
    assert result.retries[0]["status"] is None
    assert result.retries[0]["error_type"] == "APIConnectionError"


def test_400_raises_immediately():
    handler, state = scripted(400)
    sleeps = Sleeps()
    with pytest.raises(openai.BadRequestError) as info:
        chat_completion(client_for(handler), sleep=sleeps, **MSG)
    assert state["n"] == 1 and sleeps.waits == []
    assert info.value.oncall_attempts == 1


def test_503_four_times_raises_after_exactly_four_requests():
    handler, state = scripted(503)
    sleeps = Sleeps()
    with pytest.raises(openai.InternalServerError) as info:
        chat_completion(client_for(handler), sleep=sleeps, **MSG)
    assert state["n"] == 4 and sleeps.waits == [2.0, 4.0, 8.0]
    assert info.value.oncall_attempts == 4 and len(info.value.oncall_retries) == 3


def test_429_is_retried():
    handler, state = scripted((429, {"retry-after": "3"}), 200)
    sleeps = Sleeps()
    result = chat_completion(client_for(handler), sleep=sleeps, **MSG)
    assert state["n"] == 2 and sleeps.waits == [3.0]
    assert result.retries[0]["status"] == 429 and result.retries[0]["error_type"] == "RateLimitError"


def test_slot_is_free_while_sleeping():
    handler, _ = scripted(503, 200)
    free_during_sleep = []

    def sleep(_seconds):
        got = [llm._SLOTS.acquire(blocking=False) for _ in range(llm.MAX_CONCURRENCY)]
        free_during_sleep.append(all(got))
        for g in got:
            if g:
                llm._SLOTS.release()

    chat_completion(client_for(handler), sleep=sleep, **MSG)
    assert free_during_sleep == [True]


def test_semaphore_caps_in_flight_requests_at_four():
    lock, live, peak = threading.Lock(), [0], [0]

    def handler(request):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(0.05)
        with lock:
            live[0] -= 1
        return httpx.Response(200, json=OK_BODY)

    client = client_for(handler)
    results = []

    def work():
        results.append(chat_completion(client, **MSG))

    threads = [threading.Thread(target=work) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 12
    assert 2 <= peak[0] <= llm.MAX_CONCURRENCY == 4  # never above the cap; >=2 proves overlap
