"""The single place the project builds an LLM client.

Configuration comes only from environment variables, so switching provider is a
config change: LLM_BASE_URL, LLM_API_KEY, LLM_MODEL. Any OpenAI-compatible
chat-completions endpoint works.
"""

from __future__ import annotations

import math
import os
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import openai
from openai import OpenAI

ENV_VARS = ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL")

# The provider allows at most 5 parallel requests per account; a 6th gets
# 429 session_limit_reached. Every caller in this project keeps at least one slot free.
MAX_CONCURRENCY = 4


# Every call through chat_completion holds a slot only while its request is in flight.
_SLOTS = threading.BoundedSemaphore(MAX_CONCURRENCY)


class LLMConfigError(RuntimeError):
    """Raised when the LLM_* environment variables are missing or empty."""


@dataclass(frozen=True)
class LLMConfig:
    base_url: str
    api_key: str
    model: str

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> LLMConfig:
        env = os.environ if env is None else env
        values = {name: env.get(name, "").strip() for name in ENV_VARS}
        missing = [name for name, value in values.items() if not value]
        if missing:
            raise LLMConfigError(
                f"Missing environment variables: {', '.join(missing)}. "
                "Copy .env.example to .env and run with `uv run --env-file .env ...`."
            )
        return cls(
            base_url=values["LLM_BASE_URL"],
            api_key=values["LLM_API_KEY"],
            model=values["LLM_MODEL"],
        )

    def __repr__(self) -> str:  # never print the key
        return f"LLMConfig(base_url={self.base_url!r}, model={self.model!r}, api_key=***)"


DEFAULT_PROVIDER_LABEL = "third-party-gateway"


def provider_label(env=None) -> str:
    """Generic name for the endpoint, written to result files instead of its hostname.

    Override with LLM_PROVIDER_LABEL. The real base URL never leaves the environment.
    """
    env = os.environ if env is None else env
    return (env.get("LLM_PROVIDER_LABEL") or "").strip() or DEFAULT_PROVIDER_LABEL


def make_client(config: LLMConfig, *, max_retries: int = 0, timeout: float = 60.0) -> OpenAI:
    """Build an OpenAI-compatible client.

    max_retries defaults to 0 so the SDK never retries silently; chat_completion is the retry layer.
    """
    return OpenAI(
        base_url=config.base_url,
        api_key=config.api_key,
        max_retries=max_retries,
        timeout=timeout,
    )


# ---------------------------------------------------------------- retry with backoff


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 4
    base_delay_s: float = 2.0
    max_delay_s: float = 30.0


@dataclass
class CallResult:
    response: Any  # parsed ChatCompletion
    attempts: int
    retries: list[dict[str, Any]] = field(default_factory=list)  # one entry per failed attempt that was retried
    latency_s: float = 0.0  # of the successful attempt only
    total_s: float = 0.0  # including waits between attempts
    status_code: int = 200  # HTTP status of the successful attempt


def _retry_after_hint(headers: Any) -> float | None:
    """Seconds from retry-after-ms / retry-after (numeric form only), else None."""
    if headers is None:
        return None
    for name, scale in (("retry-after-ms", 1000.0), ("retry-after", 1.0)):
        raw = headers.get(name)
        if raw is None:
            continue
        try:
            value = float(raw) / scale
        except ValueError:
            continue  # HTTP-date form: fall back to exponential backoff
        if math.isfinite(value):
            return max(0.0, value)
    return None


def _retryable(exc: Exception) -> bool:
    if isinstance(exc, openai.APIConnectionError):  # includes timeouts
        return True
    if isinstance(exc, openai.APIStatusError):
        return exc.status_code == 429 or exc.status_code >= 500
    return False


def chat_completion(
    client: OpenAI,
    *,
    policy: RetryPolicy = RetryPolicy(),
    sleep: Callable[[float], None] = time.sleep,
    secrets: tuple[str, ...] = (),
    **kwargs: Any,
) -> CallResult:
    """chat.completions.create with retries on 5xx, connection errors/timeouts and 429.

    Other 4xx errors are raised at once. Delay is the Retry-After hint (capped) or
    base_delay_s * 2**(attempt-1) (capped); no jitter. After max_attempts the last
    exception is raised, with `oncall_attempts` and `oncall_retries` attached so callers
    can still count them. The concurrency slot is released while sleeping.
    `secrets` is accepted for symmetry with probe.scrub callers; nothing is stored here.
    """
    started = time.perf_counter()
    retries: list[dict[str, Any]] = []
    attempt = 0
    while True:
        attempt += 1
        try:
            with _SLOTS:
                t0 = time.perf_counter()
                raw = client.chat.completions.with_raw_response.create(**kwargs)
                parsed = raw.parse()
                latency = time.perf_counter() - t0
            return CallResult(parsed, attempt, retries, round(latency, 3),
                              round(time.perf_counter() - started, 3), raw.status_code)
        except Exception as exc:  # anything else (e.g. a malformed body) is raised, with counts attached
            exc.oncall_attempts = attempt  # type: ignore[attr-defined]
            exc.oncall_retries = retries  # type: ignore[attr-defined]
            if not _retryable(exc) or attempt >= policy.max_attempts:
                raise
            status = exc.status_code if isinstance(exc, openai.APIStatusError) else None
            hint = _retry_after_hint(exc.response.headers) if isinstance(exc, openai.APIStatusError) else None
            delay = hint if hint is not None else policy.base_delay_s * 2 ** (attempt - 1)
            delay = min(delay, policy.max_delay_s)
            retries.append({"status": status, "error_type": type(exc).__name__,
                            "waited_s": delay, "retry_after_hint_s": hint})
            sleep(delay)
