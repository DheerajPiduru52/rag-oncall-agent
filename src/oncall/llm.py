"""The single place the project builds an LLM client.

Configuration comes only from environment variables, so switching provider is a
config change: LLM_BASE_URL, LLM_API_KEY, LLM_MODEL. Any OpenAI-compatible
chat-completions endpoint works.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

from openai import OpenAI

ENV_VARS = ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL")

# The provider allows at most 5 parallel requests per account; a 6th gets
# 429 session_limit_reached. Every caller in this project keeps at least one slot free.
MAX_CONCURRENCY = 4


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


def make_client(config: LLMConfig, *, max_retries: int = 2, timeout: float = 60.0) -> OpenAI:
    """Build an OpenAI-compatible client. Pass max_retries=0 to see raw errors such as 429s."""
    return OpenAI(
        base_url=config.base_url,
        api_key=config.api_key,
        max_retries=max_retries,
        timeout=timeout,
    )
