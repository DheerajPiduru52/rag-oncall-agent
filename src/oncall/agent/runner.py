"""Run the agent on one prepared incident: the MCP server over stdio plus the configured model.

The MCP server is started as a subprocess with a minimal environment: it never receives the
LLM_* variables, so neither the tools nor sandboxed pipeline runs can see the API key. Both the
server and this process run with ONCALL_AGENT=1, so the human-only freeze and re-baseline
scripts refuse to run while the agent does.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Any

import openai
from mcp import Client
from mcp.client.stdio import StdioServerParameters, get_default_environment

from oncall.agent.graph import Caps, ModelFn, Session, run_agent
from oncall.llm import LLMConfig, chat_completion, make_client
from oncall.probe import scrub

MODEL_TIMEOUT_S = 180.0
_SERVER_ENV_PASS = ("HF_HOME", "HF_HUB_CACHE", "SENTENCE_TRANSFORMERS_HOME", "HOME", "TMPDIR")


def mark_agent_process() -> None:
    os.environ["ONCALL_AGENT"] = "1"


def server_env() -> dict[str, str]:
    env = get_default_environment()
    env.update({k: os.environ[k] for k in _SERVER_ENV_PASS if os.environ.get(k)})
    env["ONCALL_AGENT"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return {k: v for k, v in env.items() if not k.startswith("LLM_")}


def openai_spec(tool: Any) -> dict[str, Any]:
    return {"type": "function", "function": {"name": tool.name, "description": tool.description or "",
                                             "parameters": tool.input_schema or {"type": "object", "properties": {}}}}


class MCPTools:
    def __init__(self, client: Client, specs: list[dict[str, Any]]):
        self.client, self.specs = client, specs

    async def call(self, name: str, args: dict[str, Any]) -> str:
        try:
            result = await self.client.call_tool(name, args)
        except Exception as exc:  # transport or protocol error: report it to the agent as a tool error
            return '{"error": "tool call failed: %s"}' % type(exc).__name__
        texts = [c.text for c in result.content if getattr(c, "type", None) == "text"]
        return "\n".join(texts) if texts else '{"error": "empty tool result"}'


def model_caller(config: LLMConfig):
    client = make_client(config, timeout=MODEL_TIMEOUT_S)
    secrets = (config.api_key,)

    async def call_model(messages: list[dict[str, Any]], tools: list[dict[str, Any]], max_tokens: int,
                         tool_choice: str | None = None) -> dict[str, Any]:
        # None: at least one tool call, any tool; a name: the reply must call that tool (graph phases)
        choice_arg: Any = ("required" if tool_choice is None
                           else {"type": "function", "function": {"name": tool_choice}})
        try:
            res = await asyncio.to_thread(chat_completion, client, model=config.model, messages=messages,
                                          tools=tools, tool_choice=choice_arg, max_tokens=max_tokens)
        except Exception as exc:
            safe = RuntimeError(scrub(str(exc), secrets)[:500])
            safe.oncall_attempts = getattr(exc, "oncall_attempts", None)  # type: ignore[attr-defined]
            safe.oncall_retries = getattr(exc, "oncall_retries", [])  # type: ignore[attr-defined]
            # Provider-side failures (HTTP errors incl. quota/429, connection errors, timeouts) are
            # infrastructure, not agent behaviour: recorded as infra_error and re-run.
            safe.oncall_infra = isinstance(exc, openai.APIError)  # type: ignore[attr-defined]
            raise safe from None
        choice = res.response.choices[0]
        msg = choice.message
        message: dict[str, Any] = {"role": "assistant", "content": msg.content}
        if msg.tool_calls:
            message["tool_calls"] = [{"id": tc.id, "type": "function",
                                      "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                                     for tc in msg.tool_calls]
        reasoning = getattr(msg, "reasoning_content", None) or (msg.model_extra or {}).get("reasoning_content")
        if reasoning:  # providers that return it expect it back within the same tool-calling exchange
            message["reasoning_content"] = reasoning
        usage = res.response.usage.model_dump() if res.response.usage else None
        return {"message": message, "usage": usage, "latency_s": res.latency_s, "attempts": res.attempts,
                "retries": res.retries, "finish_reason": choice.finish_reason}

    return call_model


async def run_incident(workdir: Path, caps: Caps, call_model: ModelFn) -> Session:
    mark_agent_process()
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "oncall.mcp_server", "--incident", str(workdir), "--max-sandbox-runs", str(caps.max_sandbox_runs)],
        env=server_env(), cwd=str(workdir))
    async with Client(params, read_timeout_seconds=float(caps.wall_clock_s)) as client:
        listed = await client.list_tools()
        tools = MCPTools(client, [openai_spec(t) for t in listed.tools])
        return await run_agent(tools, call_model, caps)
