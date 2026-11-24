"""Probe an OpenAI-compatible model for reliable structured tool calls and rate-limit behaviour.

Usage:
    uv run --env-file .env python scripts/probe_llm.py [--repeats 5] [--burst 8] [--concurrency 4]

Three phases:
1. Tool-call trials: fixed scenarios shaped like the on-call agent's real decisions, each
   with a known correct tool and arguments. Every reply is checked for JSON validity,
   schema conformance and correct tool and arguments.
2. tool_choice support: whether "required" and forcing one named function are accepted.
3. Burst: N small requests sent through at most MAX_CONCURRENCY (4) parallel workers,
   to see how the provider rate-limits a short spike without breaking its parallel cap.

The client runs with max_retries=0, so every 429 and timeout is observed and recorded.
The probe's own backoff obeys Retry-After when the provider sends it.

Every number in the summary is counted from the recorded trials. Nothing is estimated.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import openai

from urllib.parse import urlparse

from oncall.llm import MAX_CONCURRENCY, LLMConfig, provider_label, make_client

# Draft enum for the probe only; the real enum is fixed on Day 4 with the harness.
CATEGORIES = [
    "html_structure_change",
    "embedding_dimension_mismatch",
    "chunking_config",
    "retrieval_quality_drop",
    "upstream_outage",
    "corrupted_source",
    "unknown",
]

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_run_metadata",
            "description": "Return the run-metadata JSON for one pipeline run.",
            "parameters": {
                "type": "object",
                "properties": {"run_id": {"type": "string", "description": "Pipeline run id."}},
                "required": ["run_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_logs",
            "description": "Read structured log lines for one step of a pipeline run.",
            "parameters": {
                "type": "object",
                "properties": {
                    "run_id": {"type": "string"},
                    "step": {"type": "string", "enum": ["bronze", "silver", "gold"]},
                    "level": {"type": "string", "enum": ["INFO", "WARNING", "ERROR"]},
                },
                "required": ["run_id", "step"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "classify_root_cause",
            "description": "Record the root-cause category of an incident that can be fixed in code or config.",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "enum": CATEGORIES},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                    "evidence": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                },
                "required": ["category", "confidence", "evidence"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "escalate",
            "description": "Hand the incident to a human because it cannot be fixed by changing this repo.",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "enum": CATEGORIES},
                    "summary": {"type": "string"},
                },
                "required": ["category", "summary"],
                "additionalProperties": False,
            },
        },
    },
]
TOOL_SCHEMAS = {t["function"]["name"]: t["function"]["parameters"] for t in TOOLS}

SYSTEM_PROMPT = (
    "You are the on-call agent for a RAG ingestion pipeline (bronze: fetch docs pages, "
    "silver: extract text and chunk, gold: embed, load into a vector store, run golden "
    "retrieval queries). Use the provided tools. Use classify_root_cause for problems that "
    "can be fixed by changing this repo's code or config. Use escalate for problems outside "
    "the repo, such as outages or broken upstream content. If no tool is needed, answer in text."
)


@dataclass(frozen=True)
class Scenario:
    id: str
    user: str
    expect_tool: str | None  # None means the right answer is no tool call
    expect_args: dict[str, Any] = field(default_factory=dict)  # subset that must match exactly


SCENARIOS: list[Scenario] = [
    Scenario(
        "fetch_metadata",
        "Get the run metadata for run 2026-11-20-a.",
        "get_run_metadata",
        {"run_id": "2026-11-20-a"},
    ),
    Scenario(
        "read_error_logs",
        "Show me the ERROR level logs from the silver step of run r-17.",
        "read_logs",
        {"run_id": "r-17", "step": "silver", "level": "ERROR"},
    ),
    Scenario(
        "html_change",
        "Run r-21 evidence: bronze fetched 30 pages with HTTP 200. Silver extracted 0 characters "
        "from all 30. A diff of the raw HTML shows the main content moved from <main> into a new "
        "<div class='md-content'> wrapper. Classify the root cause.",
        "classify_root_cause",
        {"category": "html_structure_change"},
    ),
    Scenario(
        "dim_mismatch",
        "Run r-22 evidence: gold failed with 'ValueError: vector dimension 768 does not match "
        "table schema 384'. Yesterday's commit changed pipeline.yaml embedding model from "
        "all-MiniLM-L6-v2 to all-mpnet-base-v2. Classify the root cause.",
        "classify_root_cause",
        {"category": "embedding_dimension_mismatch"},
    ),
    Scenario(
        "chunking",
        "Run r-23 evidence: silver extracted text normally, but the chunker produced 1 chunk of "
        "184,000 characters per page. pipeline.yaml shows chunk_size: 0. Classify the root cause.",
        "classify_root_cause",
        {"category": "chunking_config"},
    ),
    Scenario(
        "silent_drop",
        "Run r-24 evidence: every step succeeded with no errors or warnings, but the golden query "
        "health check shows hit rate at 5 fell from 0.90 to 0.35. A commit changed the text "
        "normaliser to drop every line containing a code token. Classify the root cause.",
        "classify_root_cause",
        {"category": "retrieval_quality_drop"},
    ),
    Scenario(
        "outage",
        "Run r-25 evidence: bronze got HTTP 503 Service Unavailable from duckdb.org for every page, "
        "on all 3 retries. No commits to this repo since the last green run. Decide what to do.",
        "escalate",
        {"category": "upstream_outage"},
    ),
    Scenario(
        "corrupted",
        "Run r-26 evidence: bronze got HTTP 200 for every page, but 28 of 30 bodies are blank "
        "templates with no text, and the same pages served normal content yesterday. No commits "
        "to this repo since the last green run. Decide what to do.",
        "escalate",
        {"category": "corrupted_source"},
    ),
    Scenario(
        "no_tool",
        "In one sentence and without calling any tool: what does the silver step do?",
        None,
    ),
]


# ---------------------------------------------------------------- schema validation


def validate(value: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """Validate against the JSON-Schema subset these tools use. Returns a list of errors."""
    errors: list[str] = []
    expected = schema.get("type")
    type_ok = {
        "object": lambda v: isinstance(v, dict),
        "array": lambda v: isinstance(v, list),
        "string": lambda v: isinstance(v, str),
        "boolean": lambda v: isinstance(v, bool),
        "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
        "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    }
    if expected and not type_ok[expected](value):
        return [f"{path}: expected {expected}, got {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} not in enum")
    if expected == "number" or expected == "integer":
        if not math.isfinite(value):
            return [f"{path}: {value} is not a finite number"]
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: {value} < minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: {value} > maximum {schema['maximum']}")
    if expected == "object":
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}: missing required {key!r}")
        for key, item in value.items():
            if key in props:
                errors.extend(validate(item, props[key], f"{path}.{key}"))
            elif schema.get("additionalProperties") is False:
                errors.append(f"{path}: unexpected property {key!r}")
    if expected == "array":
        if len(value) < schema.get("minItems", 0):
            errors.append(f"{path}: fewer than {schema['minItems']} items")
        if "items" in schema:
            for i, item in enumerate(value):
                errors.extend(validate(item, schema["items"], f"{path}[{i}]"))
    return errors


# ---------------------------------------------------------------- trial records


@dataclass
class Trial:
    scenario: str
    attempt: int
    ok: bool = False  # got an HTTP 200 with a parseable body
    http_status: int | None = None  # status of the last attempt (None for connection errors)
    error_type: str | None = None
    error: str | None = None  # scrubbed; kept in the raw file only
    n_429: int = 0  # 429 responses received for this logical request
    rate_limit_events: list[dict[str, Any]] = field(default_factory=list)  # one per 429
    latency_s: float | None = None  # of the successful attempt only
    finish_reason: str | None = None
    n_tool_calls: int = 0
    tool_name: str | None = None
    args_json_valid: bool | None = None
    schema_errors: list[str] = field(default_factory=list)
    args_match: bool | None = None
    tool_json_in_content: bool = False  # a tool call written as text instead of a real tool call
    correct: bool = False  # right tool (or no tool), valid JSON, schema-valid, args match
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    content_preview: str | None = None
    raw_arguments: str | None = None
    rate_limit_headers: dict[str, str] = field(default_factory=dict)  # from the successful attempt


_TOKEN_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-*.]{4,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9_\-.=]+"),
    re.compile(r"(?i)(api[_-]?key[\"'=:\s]+)[^\s\"',}]+"),
]


def scrub(text: str, secrets: tuple[str, ...] = ()) -> str:
    """Remove the configured key and anything that looks like a credential from error text."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    for pattern in _TOKEN_PATTERNS:
        text = pattern.sub(lambda m: (m.group(1) if m.groups() else "") + "***", text)
    return text


def rate_headers(headers: Any) -> dict[str, str]:
    if headers is None:
        return {}
    return {
        k.lower(): v
        for k, v in headers.items()
        if "ratelimit" in k.lower() or k.lower() in ("retry-after", "retry-after-ms")
    }


def retry_after_seconds(headers: dict[str, str]) -> float | None:
    if "retry-after-ms" in headers:
        try:
            return float(headers["retry-after-ms"]) / 1000
        except ValueError:
            pass
    if "retry-after" in headers:
        try:
            return float(headers["retry-after"])
        except ValueError:
            return None  # HTTP-date form: fall back to exponential backoff
    return None


def score_message(trial: Trial, scenario: Scenario, message: Any) -> None:
    """Fill in the tool-call fields of a trial from a parsed chat-completion message."""
    calls = [c for c in (message.tool_calls or []) if getattr(c, "function", None) is not None]
    trial.n_tool_calls = len(message.tool_calls or [])
    content = message.content or ""
    trial.content_preview = content[:300] or None
    if not calls:
        trial.tool_json_in_content = (
            trial.n_tool_calls == 0
            and any(re.search(rf"\b{name}\s*[({{]", content) for name in TOOL_SCHEMAS)
        )
        trial.correct = (
            scenario.expect_tool is None and trial.n_tool_calls == 0 and not trial.tool_json_in_content
        )
        return
    call = calls[0]
    trial.tool_name = call.function.name
    trial.raw_arguments = call.function.arguments
    try:
        args = json.loads(call.function.arguments)  # empty or None arguments count as invalid
        trial.args_json_valid = isinstance(args, dict)
    except (json.JSONDecodeError, TypeError):
        trial.args_json_valid = False
    if not trial.args_json_valid:
        return
    schema = TOOL_SCHEMAS.get(trial.tool_name)
    trial.schema_errors = validate(args, schema) if schema else [f"unknown tool {trial.tool_name!r}"]
    trial.args_match = all(args.get(k) == v for k, v in scenario.expect_args.items())
    trial.correct = (
        scenario.expect_tool is not None
        and trial.tool_name == scenario.expect_tool
        and trial.n_tool_calls == 1
        and not trial.schema_errors
        and trial.args_match
    )


# ---------------------------------------------------------------- calling the model


def call_with_backoff(
    client: openai.OpenAI,
    trial: Trial,
    *,
    max_rate_retries: int,
    secrets: tuple[str, ...] = (),
    sleep: Callable[[float], None] = time.sleep,
    **kwargs: Any,
) -> Any | None:
    """One logical request. Retries only on 429, honouring Retry-After. Returns the parsed response."""
    backoff = 2.0
    while True:
        start = time.perf_counter()
        try:
            raw = client.chat.completions.with_raw_response.create(**kwargs)
            trial.http_status = raw.status_code
            trial.rate_limit_headers = rate_headers(raw.headers)
            parsed = raw.parse()
            trial.latency_s = round(time.perf_counter() - start, 3)
            trial.ok = True
            trial.error_type = trial.error = None
            return parsed
        except openai.RateLimitError as exc:
            headers = rate_headers(exc.response.headers)
            trial.http_status = 429
            trial.n_429 += 1
            event: dict[str, Any] = {"headers": headers, "waited_s": None}
            trial.rate_limit_events.append(event)
            if trial.n_429 > max_rate_retries:
                trial.error_type = "RateLimitError"
                trial.error = scrub(str(exc)[:300], secrets)
                return None
            hinted = retry_after_seconds(headers)
            wait = min(hinted if hinted is not None else backoff, 60)
            event["waited_s"] = wait
            event["retry_after_hint_s"] = hinted
            sleep(wait)
            backoff = min(backoff * 2, 60)
        except openai.APIStatusError as exc:
            trial.http_status = exc.status_code
            trial.error_type = type(exc).__name__
            trial.error = scrub(str(exc)[:300], secrets)
            return None
        except openai.APIError as exc:  # connection errors and timeouts
            trial.http_status = None
            trial.error_type = type(exc).__name__
            trial.error = scrub(str(exc)[:300], secrets)
            return None
        except Exception as exc:  # malformed body etc.: record it, never lose the run
            trial.ok = False
            trial.error_type = type(exc).__name__
            trial.error = scrub(str(exc)[:300], secrets)
            return None


def run_one(
    client: openai.OpenAI,
    trial: Trial,
    scenario: Scenario,
    *,
    max_rate_retries: int,
    secrets: tuple[str, ...],
    sleep: Callable[[float], None] = time.sleep,
    **kwargs: Any,
) -> Trial:
    response = call_with_backoff(client, trial, max_rate_retries=max_rate_retries,
                                 secrets=secrets, sleep=sleep, **kwargs)
    if response is None:
        return trial
    try:
        choice = response.choices[0]
        trial.finish_reason = choice.finish_reason
        if response.usage:
            trial.prompt_tokens = response.usage.prompt_tokens
            trial.completion_tokens = response.usage.completion_tokens
        score_message(trial, scenario, choice.message)
    except Exception as exc:  # unexpected response shape counts as a failed answer
        trial.ok = False
        trial.correct = False
        trial.error_type = f"ScoringError:{type(exc).__name__}"
        trial.error = scrub(str(exc)[:300], secrets)
    return trial


def run_trials(
    client: openai.OpenAI,
    model: str,
    *,
    repeats: int,
    interval: float,
    max_rate_retries: int,
    temperature: float,
    secrets: tuple[str, ...] = (),
    sink: Callable[[dict[str, Any]], None] = lambda record: None,
    sleep: Callable[[float], None] = time.sleep,
) -> list[Trial]:
    trials: list[Trial] = []
    for attempt in range(repeats):
        for scenario in SCENARIOS:
            trial = run_one(
                client, Trial(scenario=scenario.id, attempt=attempt), scenario,
                max_rate_retries=max_rate_retries, secrets=secrets, sleep=sleep,
                model=model,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": scenario.user},
                ],
                tools=TOOLS,
                tool_choice="auto",
                temperature=temperature,
            )
            trials.append(trial)
            sink({"phase": "trial", **asdict(trial)})
            mark = "ok " if trial.correct else "BAD"
            print(f"  [{mark}] {scenario.id:<16} try {attempt + 1}/{repeats}  "
                  f"status={trial.http_status} tool={trial.tool_name} 429s={trial.n_429}", flush=True)
            sleep(interval)
    return trials


def probe_tool_choice(
    client: openai.OpenAI,
    model: str,
    max_rate_retries: int,
    *,
    secrets: tuple[str, ...] = (),
    sink: Callable[[dict[str, Any]], None] = lambda record: None,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[dict[str, Any], list[Trial]]:
    """Does the endpoint accept tool_choice='required' and forcing a named function?"""
    scenario = next(s for s in SCENARIOS if s.id == "fetch_metadata")
    results: dict[str, Any] = {}
    trials: list[Trial] = []
    for label, choice in [
        ("required", "required"),
        ("named_function", {"type": "function", "function": {"name": "get_run_metadata"}}),
    ]:
        trial = run_one(
            client, Trial(scenario=f"tool_choice_{label}", attempt=0), scenario,
            max_rate_retries=max_rate_retries, secrets=secrets, sleep=sleep,
            model=model,
            messages=[{"role": "user", "content": scenario.user}],
            tools=TOOLS,
            tool_choice=choice,
            temperature=0,
        )
        trials.append(trial)
        sink({"phase": "tool_choice", **asdict(trial)})
        results[label] = {
            "accepted": trial.ok,
            "http_status": trial.http_status,
            "error_type": trial.error_type,
            "returned_tool_call": trial.n_tool_calls > 0,
            "correct": trial.correct,
        }
    return results, trials


def run_burst(
    client: openai.OpenAI,
    model: str,
    n: int,
    *,
    concurrency: int = MAX_CONCURRENCY,
    secrets: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    """Send n tiny requests through at most `concurrency` workers, no retries, and record each."""
    if not 1 <= concurrency <= MAX_CONCURRENCY:
        raise ValueError(f"concurrency must be between 1 and {MAX_CONCURRENCY}, got {concurrency}")

    def one(i: int) -> dict[str, Any]:
        start = time.perf_counter()
        record: dict[str, Any] = {"i": i}
        try:
            raw = client.chat.completions.with_raw_response.create(
                model=model,
                messages=[{"role": "user", "content": "Reply with the single word: ok"}],
                max_tokens=5,
            )
            record["status"] = raw.status_code
            record["headers"] = rate_headers(raw.headers)
        except openai.APIStatusError as exc:
            record["status"] = exc.status_code
            record["headers"] = rate_headers(exc.response.headers)
            record["error_type"] = type(exc).__name__
            record["error"] = scrub(str(exc)[:200], secrets)
        except Exception as exc:  # connection errors, timeouts, anything else
            record["status"] = None
            record["error_type"] = type(exc).__name__
            record["error"] = scrub(str(exc)[:200], secrets)
        record["latency_s"] = round(time.perf_counter() - start, 3)
        return record

    with ThreadPoolExecutor(max_workers=min(n, concurrency)) as pool:
        return list(pool.map(one, range(n)))


# ---------------------------------------------------------------- summary


def frac(k: int, n: int) -> dict[str, Any]:
    return {"count": k, "of": n, "rate": round(k / n, 3) if n else None}


def nearest_rank(values: list[float], pct: float) -> float | None:
    """Percentile by nearest rank: always one of the observed values, never extrapolated."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return ordered[rank - 1]


def summarise(
    trials: list[Trial],
    tool_choice: dict[str, Any],
    burst: list[dict[str, Any]],
    tool_choice_trials: list[Trial] | None = None,
    burst_parallel: int | None = None,
) -> dict[str, Any]:
    tool_choice_trials = tool_choice_trials or []
    expected_tool = {s.id: s.expect_tool for s in SCENARIOS}
    answered = [t for t in trials if t.ok]
    with_calls = [t for t in answered if t.n_tool_calls > 0]
    expected_call_all = [t for t in trials if expected_tool[t.scenario]]
    expected_call = [t for t in expected_call_all if t.ok]
    latencies = [t.latency_s for t in answered if t.latency_s is not None]

    per_scenario = {
        s.id: frac(
            sum(t.correct for t in trials if t.scenario == s.id),
            sum(1 for t in trials if t.scenario == s.id),
        )
        for s in SCENARIOS
    }
    failures: dict[str, int] = {}
    for t in trials + tool_choice_trials:
        if not t.ok:
            key = f"{t.error_type} (HTTP {t.http_status})"
            failures[key] = failures.get(key, 0) + 1

    sequential = trials + tool_choice_trials
    events = [e for t in sequential for e in t.rate_limit_events]
    hints = [e["retry_after_hint_s"] for e in events if e.get("retry_after_hint_s") is not None]
    waits = [e["waited_s"] for e in events if e.get("waited_s") is not None]
    burst_statuses: dict[str, int] = {}
    for record in burst:
        key = str(record.get("status"))
        burst_statuses[key] = burst_statuses.get(key, 0) + 1
    headers_on_200 = sorted({h for t in sequential for h in t.rate_limit_headers}
                            | {h for r in burst if r.get("status") == 200 for h in r.get("headers", {})})
    headers_on_429 = sorted({h for e in events for h in e["headers"]}
                            | {h for r in burst if r.get("status") == 429 for h in r.get("headers", {})})
    return {
        "requests": {
            "trials": len(trials),
            "answered_http_200": frac(len(answered), len(trials)),
            "failures_by_type": failures,  # includes the tool_choice requests
        },
        "tool_calls": {
            # Headline: failed requests count as not correct.
            "correct_of_all_trials": frac(sum(t.correct for t in trials), len(trials)),
            "correct_of_answered": frac(sum(t.correct for t in answered), len(answered)),
            "called_a_tool_when_expected_of_answered": frac(
                sum(t.n_tool_calls > 0 for t in expected_call), len(expected_call)),
            "right_tool_name_of_answered": frac(
                sum(t.tool_name == expected_tool[t.scenario] for t in expected_call), len(expected_call)),
            "args_valid_json_of_replies_with_calls": frac(
                sum(bool(t.args_json_valid) for t in with_calls), len(with_calls)),
            "args_schema_valid_of_replies_with_calls": frac(
                sum(bool(t.args_json_valid) and not t.schema_errors for t in with_calls), len(with_calls)),
            "replies_with_more_than_one_tool_call": sum(t.n_tool_calls > 1 for t in answered),
            "tool_call_written_as_text": sum(t.tool_json_in_content for t in answered),
            "per_scenario_correct_of_all_trials": per_scenario,
        },
        "tool_choice_support": tool_choice,
        "latency_s": {
            "n": len(latencies),
            "method": "nearest-rank over successful trial requests",
            "median": round(statistics.median(latencies), 3) if latencies else None,
            "p90": nearest_rank(latencies, 90),
            "min": min(latencies) if latencies else None,
            "max": max(latencies) if latencies else None,
        },
        "tokens": {
            "prompt_total": sum(t.prompt_tokens or 0 for t in answered),
            "completion_total": sum(t.completion_tokens or 0 for t in answered),
            "trials_with_usage": sum(t.prompt_tokens is not None for t in answered),
        },
        "rate_limits": {
            "sequential_requests_scope": "tool-call trials + tool_choice checks",
            "sequential_429_responses": len(events),
            "sequential_requests_that_hit_429": sum(t.n_429 > 0 for t in sequential),
            "sequential_requests_failed_on_429": sum(t.error_type == "RateLimitError" for t in sequential),
            "retry_after_hints_s": hints,
            "total_backoff_wait_s": round(sum(waits), 3),
            "burst_size": len(burst),
            "burst_max_parallel": burst_parallel,
            "burst_status_counts": burst_statuses,
            "burst_latency_s_max": max((r["latency_s"] for r in burst), default=None),
            "rate_limit_headers_on_200": headers_on_200,
            "rate_limit_headers_on_429": headers_on_429,
            "example_200_headers": next((t.rate_limit_headers for t in sequential if t.rate_limit_headers), {}),
            "example_429_headers": next((e["headers"] for e in events if e["headers"]), {}),
        },
    }


def print_summary(summary: dict[str, Any]) -> None:
    def show(label: str, f: dict[str, Any]) -> None:
        rate = "n/a" if f["rate"] is None else f"{f['rate']:.1%}"
        print(f"  {label:<44} {f['count']:>3}/{f['of']:<3} {rate}")

    tc, rl, lat = summary["tool_calls"], summary["rate_limits"], summary["latency_s"]
    print("\n=== Tool calls ===")
    show("answered (HTTP 200)", summary["requests"]["answered_http_200"])
    show("fully correct, of ALL trials", tc["correct_of_all_trials"])
    show("fully correct, of answered", tc["correct_of_answered"])
    show("called a tool when expected (answered)", tc["called_a_tool_when_expected_of_answered"])
    show("right tool name (answered)", tc["right_tool_name_of_answered"])
    show("arguments are valid JSON", tc["args_valid_json_of_replies_with_calls"])
    show("arguments match the schema", tc["args_schema_valid_of_replies_with_calls"])
    print(f"  {'replies with >1 tool call':<44} {tc['replies_with_more_than_one_tool_call']}")
    print(f"  {'tool call written as text':<44} {tc['tool_call_written_as_text']}")
    print("  per scenario (of all trials):")
    for sid, f in tc["per_scenario_correct_of_all_trials"].items():
        show(f"  {sid}", f)
    if summary["requests"]["failures_by_type"]:
        print(f"  failed requests: {summary['requests']['failures_by_type']}")
    print("\n=== tool_choice support ===")
    for label, r in summary["tool_choice_support"].items():
        print(f"  {label:<16} accepted={r['accepted']} status={r['http_status']} correct={r['correct']}")
    print("\n=== Latency (s, successful trial requests, nearest rank) ===")
    print(f"  n={lat['n']} median={lat['median']} p90={lat['p90']} min={lat['min']} max={lat['max']}")
    print("\n=== Rate limits ===")
    print(f"  sequential: {rl['sequential_429_responses']} x 429 across "
          f"{rl['sequential_requests_that_hit_429']} requests; "
          f"{rl['sequential_requests_failed_on_429']} gave up; waited {rl['total_backoff_wait_s']}s in total")
    print(f"  Retry-After hints seen (s): {rl['retry_after_hints_s'] or 'none'}")
    print(f"  burst of {rl['burst_size']} requests, {rl['burst_max_parallel']} in parallel: "
          f"{rl['burst_status_counts']}, "
          f"slowest {rl['burst_latency_s_max']}s")
    print(f"  rate-limit headers on 200: {rl['rate_limit_headers_on_200'] or 'none'}")
    print(f"  rate-limit headers on 429: {rl['rate_limit_headers_on_429'] or 'none'}")


# ---------------------------------------------------------------- entry point


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repeats", type=int, default=5, help="times to run each scenario")
    parser.add_argument("--interval", type=float, default=1.0, help="seconds between sequential requests")
    parser.add_argument("--burst", type=int, default=8, help="requests in the burst phase (0 skips)")
    parser.add_argument("--concurrency", type=int, default=MAX_CONCURRENCY,
                        help=f"parallel workers in the burst phase (1-{MAX_CONCURRENCY})")
    parser.add_argument("--max-rate-retries", type=int, default=4, help="429 retries per request")
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--out", type=Path, default=Path("results/probe"))
    args = parser.parse_args(argv)
    if not 1 <= args.concurrency <= MAX_CONCURRENCY:
        parser.error(f"--concurrency must be between 1 and {MAX_CONCURRENCY} (provider parallel cap)")

    config = LLMConfig.from_env()
    secrets = (config.api_key, urlparse(config.base_url).hostname or "")  # keep both out of raw files
    client = make_client(config, max_retries=0, timeout=120)
    host = provider_label()
    started = datetime.now(UTC)
    stamp = started.strftime("%Y%m%dT%H%M%SZ")
    raw_dir = args.out / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_path = raw_dir / f"probe-{stamp}.jsonl"
    print(f"Probing {config.model} at {host}: {len(SCENARIOS)} scenarios x {args.repeats}, "
          f"then tool_choice checks, then burst of {args.burst} at {args.concurrency} parallel")

    # Raw records are appended as each request finishes, so an interrupted run keeps its data.
    with raw_path.open("w", encoding="utf-8") as fh:
        def sink(record: dict[str, Any]) -> None:
            fh.write(json.dumps(record) + "\n")
            fh.flush()

        trials = run_trials(client, config.model, repeats=args.repeats, interval=args.interval,
                            max_rate_retries=args.max_rate_retries, temperature=args.temperature,
                            secrets=secrets, sink=sink)
        tool_choice, tc_trials = probe_tool_choice(client, config.model, args.max_rate_retries,
                                                   secrets=secrets, sink=sink)
        burst = (run_burst(client, config.model, args.burst, concurrency=args.concurrency, secrets=secrets)
                 if args.burst > 0 else [])
        for r in burst:
            sink({"phase": "burst", **r})

    summary = summarise(trials, tool_choice, burst, tc_trials,
                        burst_parallel=min(args.burst, args.concurrency) if burst else 0)
    finished = datetime.now(UTC)
    meta = {
        "model": config.model,
        "endpoint_label": host,
        "started_utc": started.isoformat(timespec="seconds"),
        "finished_utc": finished.isoformat(timespec="seconds"),
        "duration_s": round((finished - started).total_seconds(), 1),
        "settings": {k: (str(v) if isinstance(v, Path) else v) for k, v in vars(args).items()},
    }
    summary_path = args.out / f"probe-{stamp}.json"
    summary_path.write_text(json.dumps({"meta": meta, "summary": summary}, indent=2), encoding="utf-8")

    print_summary(summary)
    print(f"\nSummary: {summary_path}\nRaw records: {raw_path}  (git-ignored)")
    return 0
