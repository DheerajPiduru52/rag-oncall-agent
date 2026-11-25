"""The on-call agent as a LangGraph state machine: model -> tools -> model ... -> END.

The graph is provider- and transport-agnostic: it takes a `call_model` function (one chat
completion with tools) and a `ToolPort` (the MCP client in production, a fake in tests).
Everything that is counted per incident (turns, tokens, tool calls, retries, sandbox runs,
wall time) and the full transcript live in Session.

Outcomes (Session.outcome):
    report          a valid submit_report was accepted
    cap_reached     a cap was hit (Session.cap names it: turns, sandbox_runs or wall_clock)
    invalid_output  submit_report was invalid twice (one retry is allowed)
    agent_error     the model endpoint failed after its retries, or another error stopped the loop
"""

from __future__ import annotations

import asyncio
import json
import operator
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Annotated, Any, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph

from oncall.agent import prompts
from oncall.agent.report import SUBMIT_TOOL, SUBMIT_TOOL_NAME, SandboxRun, ToolRecord, parse_arguments, validate

SANDBOX_TOOL = "run_pipeline_sandbox"
FORMAT_RETRIES = 1


@dataclass(frozen=True)
class Caps:
    max_turns: int = 20
    max_sandbox_runs: int = 3
    wall_clock_s: int = 900
    max_calls_per_turn: int = 8
    max_tokens: int = 4096  # per model reply
    context_chars: int = 240_000  # older tool outputs are elided beyond this


class ToolPort(Protocol):
    specs: list[dict[str, Any]]  # OpenAI-style function specs of the lookup and sandbox tools

    async def call(self, name: str, args: dict[str, Any]) -> str: ...


# call_model(messages, tools, max_tokens) -> {"message": {...}, "usage": {...}, "latency_s", "attempts", "retries"}
ModelFn = Callable[[list[dict[str, Any]], list[dict[str, Any]], int], Awaitable[dict[str, Any]]]


@dataclass
class Session:
    caps: Caps
    started: float = field(default_factory=time.monotonic)
    turns: list[dict[str, Any]] = field(default_factory=list)  # one per model request
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    transcript: list[dict[str, Any]] = field(default_factory=list)  # every message, in order
    seen: ToolRecord = field(default_factory=ToolRecord)
    format_retries: int = 0
    invalid_tool_args: int = 0
    no_tool_call_turns: int = 0
    outcome: str | None = None
    cap: str | None = None
    report: dict[str, Any] | None = None
    report_problems: list[list[str]] = field(default_factory=list)
    error: str | None = None

    def elapsed(self) -> float:
        return time.monotonic() - self.started

    def stop(self, outcome: str, cap: str | None = None, error: str | None = None) -> str:
        if self.outcome is None:
            self.outcome, self.cap, self.error = outcome, cap, error
        return self.outcome

    def stats(self) -> dict[str, Any]:
        usage_keys = ("prompt_tokens", "completion_tokens", "total_tokens")
        tokens = {k: sum((t.get("usage") or {}).get(k) or 0 for t in self.turns) for k in usage_keys}
        tokens["reasoning_tokens"] = sum(((t.get("usage") or {}).get("completion_tokens_details") or {})
                                         .get("reasoning_tokens") or 0 for t in self.turns)
        tokens["turns_without_usage"] = sum(1 for t in self.turns if not t.get("usage"))
        by_tool: dict[str, int] = {}
        for c in self.tool_calls:
            by_tool[c["name"]] = by_tool.get(c["name"], 0) + 1
        return {
            "turns": len(self.turns),
            "tokens": tokens,
            "tool_calls": len(self.tool_calls),
            "tool_calls_by_name": by_tool,
            "max_calls_in_one_turn": max((len(t["tool_calls"]) for t in self.turns), default=0),
            "sandbox_runs": len(self.seen.sandbox_runs),
            "http_retries": sum(len(t.get("retries") or []) for t in self.turns),
            "format_retries": self.format_retries,
            "invalid_tool_args": self.invalid_tool_args,
            "no_tool_call_turns": self.no_tool_call_turns,
            "model_latency_s": [t["latency_s"] for t in self.turns],
            "wall_s": round(self.elapsed(), 1),
        }


class State(TypedDict):
    messages: Annotated[list[dict[str, Any]], operator.add]


def _model_view(messages: list[dict[str, Any]], limit: int, keep_last: int = 6) -> list[dict[str, Any]]:
    """Elide the oldest tool outputs once the conversation exceeds `limit` characters."""
    total = sum(len(m.get("content") or "") for m in messages)
    if total <= limit:
        return messages
    view = [dict(m) for m in messages]
    tool_idx = [i for i, m in enumerate(view) if m["role"] == "tool"][:-keep_last or None]
    for i in tool_idx:
        if total <= limit:
            break
        old = len(view[i]["content"])
        view[i]["content"] = '{"elided": "older output removed to save context; call the tool again if needed"}'
        total -= old - len(view[i]["content"])
    return view


def build_graph(session: Session, tools: ToolPort, call_model: ModelFn):
    caps = session.caps
    specs = [*tools.specs, SUBMIT_TOOL]

    def record(*msgs: dict[str, Any]) -> list[dict[str, Any]]:
        session.transcript.extend(msgs)
        return list(msgs)

    async def model_node(state: State) -> dict[str, Any]:
        if len(session.turns) >= caps.max_turns:
            session.stop("cap_reached", "turns")
            return {"messages": []}
        if session.elapsed() >= caps.wall_clock_s:
            session.stop("cap_reached", "wall_clock")
            return {"messages": []}
        try:
            reply = await call_model(_model_view(state["messages"], caps.context_chars), specs, caps.max_tokens)
        except Exception as exc:
            session.turns.append({"turn": len(session.turns) + 1, "failed": True, "latency_s": None,
                                  "attempts": getattr(exc, "oncall_attempts", None),
                                  "retries": getattr(exc, "oncall_retries", []), "tool_calls": []})
            session.stop("agent_error", error=f"{type(exc).__name__}: {str(exc)[:300]}")
            return {"messages": []}
        message = reply["message"]
        for i, tc in enumerate(message.get("tool_calls") or []):  # some providers omit or repeat ids
            used = {c["id"] for c in session.tool_calls} | {c["id"] for c in message["tool_calls"][:i]}
            if not tc.get("id") or tc["id"] in used:
                tc["id"] = f"call_{len(session.turns) + 1}_{i}"
        session.turns.append({"turn": len(session.turns) + 1, "latency_s": reply.get("latency_s"),
                              "usage": reply.get("usage"), "attempts": reply.get("attempts"),
                              "retries": reply.get("retries") or [],
                              "finish_reason": reply.get("finish_reason"),
                              "tool_calls": [tc["function"]["name"] for tc in message.get("tool_calls") or []]})
        return {"messages": record(message)}

    async def tools_node(state: State) -> dict[str, Any]:
        message = state["messages"][-1]
        calls = message.get("tool_calls") or []
        turn = len(session.turns)
        out: list[dict[str, Any]] = []
        if not calls:
            session.no_tool_call_turns += 1
            return {"messages": record({"role": "user", "content": prompts.NO_TOOL_CALL_NUDGE})}

        def reply(tc: dict[str, Any], content: str, **meta: Any) -> None:
            out.append({"role": "tool", "tool_call_id": tc["id"], "content": content})
            session.tool_calls.append({"turn": turn, "id": tc["id"], "name": tc["function"]["name"],
                                       "output_chars": len(content), **meta})

        submit = [tc for tc in calls if tc["function"]["name"] == SUBMIT_TOOL_NAME]
        lookups = [tc for tc in calls if tc["function"]["name"] != SUBMIT_TOOL_NAME]
        for n, tc in enumerate(lookups):
            name = tc["function"]["name"]
            args, problem = parse_arguments(tc["function"].get("arguments"))
            if n >= caps.max_calls_per_turn:
                reply(tc, json.dumps({"error": f"more than {caps.max_calls_per_turn} calls in one turn; "
                                               "this one was not run"}), args=args, error="over_turn_limit")
                continue
            if problem:
                session.invalid_tool_args += 1
                reply(tc, json.dumps({"error": problem}), args=None, error="invalid_arguments")
                continue
            if name not in {s["function"]["name"] for s in tools.specs}:
                session.invalid_tool_args += 1
                reply(tc, json.dumps({"error": f"unknown tool {name!r}"}), args=args, error="unknown_tool")
                continue
            if name == SANDBOX_TOOL and len(session.seen.sandbox_runs) >= caps.max_sandbox_runs:
                reply(tc, json.dumps({"error": "sandbox run cap reached"}), args=args, error="cap")
                session.stop("cap_reached", "sandbox_runs")
                answered = {m["tool_call_id"] for m in out}
                for rest in calls:  # answer every call so the transcript stays well-formed
                    if rest["id"] not in answered:
                        reply(rest, json.dumps({"error": "not run: the incident ended"}), error="not_run")
                return {"messages": record(*out)}
            started = time.perf_counter()
            text = await tools.call(name, args)
            meta: dict[str, Any] = {"args": args, "duration_s": round(time.perf_counter() - started, 2)}
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, dict) and parsed.get("error"):
                meta["error"] = "tool_error"
            if name == SANDBOX_TOOL and isinstance(parsed, dict) and parsed.get("run_id"):
                session.seen.sandbox_runs[parsed["run_id"]] = SandboxRun(parsed["run_id"], args.get("patch") or [],
                                                                         parsed.get("status"))
            ref = f"t{len(session.seen.outputs) + 1}"
            session.seen.outputs[ref] = text
            reply(tc, f"[ref {ref}]\n{text}", ref=ref, **meta)

        for extra in submit[1:]:
            reply(extra, json.dumps({"error": "submit_report was called more than once; only the first counts"}),
                  error="duplicate_submit")
        if submit:
            tc = submit[0]
            args, problem = parse_arguments(tc["function"].get("arguments"))
            problems = [problem] if problem else validate(args or {}, session.seen)
            if not problems:
                session.report = args
                reply(tc, json.dumps({"accepted": True}), args=args)
                session.stop("report")
            else:
                session.report_problems.append(problems)
                if session.format_retries < FORMAT_RETRIES:
                    session.format_retries += 1
                    reply(tc, json.dumps({"accepted": False, "problems": problems,
                                          "note": "fix these and call submit_report again (one retry)"}),
                          args=args, error="invalid_report")
                else:
                    reply(tc, json.dumps({"accepted": False, "problems": problems}), args=args,
                          error="invalid_report")
                    session.stop("invalid_output")
        out_msgs = record(*out)
        left = caps.max_turns - len(session.turns)
        if session.outcome is None and left in (3, 1):
            out_msgs += record({"role": "user", "content": prompts.budget_note(left)})
        return {"messages": out_msgs}

    def after_model(state: State) -> str:
        return END if session.outcome else "tools"

    def after_tools(state: State) -> str:
        return END if session.outcome else "model"

    graph = StateGraph(State)
    graph.add_node("model", model_node)
    graph.add_node("tools", tools_node)
    graph.add_edge(START, "model")
    graph.add_conditional_edges("model", after_model, ["tools", END])
    graph.add_conditional_edges("tools", after_tools, ["model", END])
    return graph.compile()


async def run_agent(tools: ToolPort, call_model: ModelFn, caps: Caps = Caps()) -> Session:
    session = Session(caps)
    system = prompts.system_prompt(max_turns=caps.max_turns, max_sandbox_runs=caps.max_sandbox_runs,
                                   wall_clock_s=caps.wall_clock_s)
    first = [{"role": "system", "content": system}, {"role": "user", "content": prompts.FIRST_USER_MESSAGE}]
    session.transcript.extend(first)
    app = build_graph(session, tools, call_model)
    try:
        await asyncio.wait_for(app.ainvoke({"messages": first}, {"recursion_limit": 4 * caps.max_turns + 10}),
                               timeout=caps.wall_clock_s)
    except TimeoutError:
        session.stop("cap_reached", "wall_clock")
    except Exception as exc:  # a bug or transport failure is an outcome, never a lost incident
        session.stop("agent_error", error=f"{type(exc).__name__}: {str(exc)[:300]}")
    if session.outcome is None:
        session.stop("agent_error", error="graph ended without an outcome")
    return session


def session_record(session: Session) -> dict[str, Any]:
    return {
        "outcome": session.outcome, "cap": session.cap, "error": session.error,
        "caps": asdict(session.caps), "prompt_version": prompts.PROMPT_VERSION,
        "report": session.report,
        "patch": (session.seen.sandbox_runs[session.report["patch_run_id"]].patch
                  if session.report and session.report.get("action") == "fix" else None),
        "report_problems": session.report_problems,
        "stats": session.stats(),
        "turns": session.turns, "tool_calls": session.tool_calls,
        "sandbox_runs": {k: {"status": v.status, "patch": v.patch} for k, v in session.seen.sandbox_runs.items()},
        "transcript": session.transcript,
    }
