"""The on-call agent as a LangGraph state machine: model -> tools -> model ... -> END.

The graph is provider- and transport-agnostic: it takes a `call_model` function (one chat
completion with tools) and a `ToolPort` (the MCP client in production, a fake in tests).
Everything that is counted per incident (turns, tokens, tool calls, retries, sandbox runs,
wall time, time spent in model-request retries) and the full transcript live in Session.

Outcomes (Session.outcome):
    report          a valid submit_report was accepted
    cap_reached     a cap was hit (Session.cap names it: turns, sandbox_runs or wall_clock)
    invalid_output  submit_report was invalid twice (one retry is allowed)
    infra_error     the model provider failed (errors, quota, timeouts) after its retries;
                    excluded from accuracy and re-run
    agent_error     anything else that stopped the loop (a bug, a malformed reply)

Phases (v6, enforced here, not in the prompt):
    investigate  turns 1 to Caps.commit_by_turn. Sandbox runs and the report are refused until
                 commit_hypothesis (category, evidence refs, intended action) is accepted; if it
                 has not been by turn Caps.commit_by_turn, that turn's model call is forced to it
                 with tool_choice.
    act          after a commit with a category fixed in the repository: sandbox work. A later
                 commit that changes the category must cite results obtained after the previous
                 commit and give a reason; every commit is recorded.
    report       after a commit with an escalate category, the next model call is forced to
                 submit_report; from turn Caps.report_by_turn every model call is forced to it.
                 The report's category must equal the committed one.

Context: every tool result is labelled [ref tN] and sent in full (a size backstop elides the
oldest outputs beyond Caps.context_chars). An identical repeat of an earlier lookup is answered
with a short pointer to the earlier ref instead of calling the tool again, unless a sandbox run
has happened since (it can change what a lookup reads).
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
from oncall.agent.report import (COMMIT_TOOL, COMMIT_TOOL_NAME, ESCALATE_CATEGORIES, EVIDENCE_TOOL,
                                 EVIDENCE_TOOL_NAME, POLICY, SUBMIT_TOOL, SUBMIT_TOOL_NAME, SandboxRun, ToolRecord,
                                 commit_problem, evidence_problem, normalise_ref, parse_arguments,
                                 validate)

SANDBOX_TOOL = "run_pipeline_sandbox"
NEVER_REPLAYED = {SANDBOX_TOOL}  # every sandbox request is a new run
FORMAT_RETRIES = 1
_FROZEN_CAPS = POLICY["caps"]


@dataclass(frozen=True)
class Caps:
    max_turns: int = _FROZEN_CAPS["max_turns"]
    max_sandbox_runs: int = _FROZEN_CAPS["max_sandbox_runs"]
    wall_clock_s: int = _FROZEN_CAPS["wall_clock_s"]
    max_calls_per_turn: int = _FROZEN_CAPS["max_calls_per_turn"]
    max_tokens: int = 16384  # per model reply (v6; 4096 cut a patch off mid-call in v5)
    context_chars: int = 200_000  # backstop: oldest tool outputs are elided beyond this
    phases: bool = True  # v6 phase structure (tests of the plain loop switch it off)
    commit_by_turn: int = 8  # the investigate phase ends with commit_hypothesis by this turn
    report_by_turn: int = 19  # submit_report is forced from this turn (turn 20 is left for the retry)


class ToolPort(Protocol):
    specs: list[dict[str, Any]]  # OpenAI-style function specs of the lookup and sandbox tools

    async def call(self, name: str, args: dict[str, Any]) -> str: ...


# call_model(messages, tools, max_tokens, tool_choice=None) -> {"message", "usage", "latency_s", ...}
# tool_choice is None (any tool, at least one) or the name of the one tool the reply must call.
ModelFn = Callable[..., Awaitable[dict[str, Any]]]


@dataclass
class Session:
    caps: Caps
    started: float = field(default_factory=time.monotonic)
    turns: list[dict[str, Any]] = field(default_factory=list)  # one per model request
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    transcript: list[dict[str, Any]] = field(default_factory=list)  # every message, in order
    seen: ToolRecord = field(default_factory=ToolRecord)
    result_turn: dict[str, int] = field(default_factory=dict)  # tool_call_id -> turn it answered
    result_ref: dict[str, str] = field(default_factory=dict)  # tool_call_id -> tN
    lookup_cache: dict[str, str] = field(default_factory=dict)  # name+args -> ref
    phase: str = "investigate"  # investigate | act | report (only with Caps.phases)
    hypotheses: list[dict[str, Any]] = field(default_factory=list)  # every accepted commit, in order
    format_retries: int = 0
    invalid_tool_args: int = 0
    no_tool_call_turns: int = 0
    replayed_lookups: int = 0
    replay_ids: set[str] = field(default_factory=set)  # tool_call_ids answered with a pointer
    refused_for_phase: int = 0
    chars_sent: int = 0  # characters of message content sent to the model, summed over turns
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

    def sandbox_left(self) -> int:
        return self.caps.max_sandbox_runs - len(self.seen.sandbox_runs)

    def committed(self) -> dict[str, Any] | None:
        return self.hypotheses[-1] if self.hypotheses else None

    def stats(self) -> dict[str, Any]:
        usage_keys = ("prompt_tokens", "completion_tokens", "total_tokens")
        tokens = {k: sum((t.get("usage") or {}).get(k) or 0 for t in self.turns) for k in usage_keys}
        tokens["reasoning_tokens"] = sum(((t.get("usage") or {}).get("completion_tokens_details") or {})
                                         .get("reasoning_tokens") or 0 for t in self.turns)
        tokens["turns_without_usage"] = sum(1 for t in self.turns if not t.get("usage"))
        by_tool: dict[str, int] = {}
        for c in self.tool_calls:
            by_tool[c["name"]] = by_tool.get(c["name"], 0) + 1
        prompt_sizes = [(t.get("usage") or {}).get("prompt_tokens") for t in self.turns if t.get("usage")]
        return {
            "turns": len(self.turns),
            "tokens": tokens,
            "prompt_tokens_per_request": prompt_sizes,
            "tool_calls": len(self.tool_calls),
            "tool_calls_by_name": by_tool,
            "max_calls_in_one_turn": max((len(t["tool_calls"]) for t in self.turns), default=0),
            "sandbox_runs": len(self.seen.sandbox_runs),
            "http_retries": sum(len(t.get("retries") or []) for t in self.turns),
            "model_retry_s": round(sum(t.get("retry_s") or 0 for t in self.turns), 1),
            "format_retries": self.format_retries,
            "invalid_tool_args": self.invalid_tool_args,
            "no_tool_call_turns": self.no_tool_call_turns,
            "replayed_lookups": self.replayed_lookups,
            "refused_for_phase": self.refused_for_phase,
            "forced_turns": sum(1 for t in self.turns if t.get("forced")),
            "commit_turn": self.hypotheses[0]["turn"] if self.hypotheses else None,
            "category_changes": sum(1 for h in self.hypotheses if h.get("changed_from")),
            "evidence_kept": len(self.seen.kept),
            "chars_sent": self.chars_sent,
            "model_latency_s": [t["latency_s"] for t in self.turns],
            "wall_s": round(self.elapsed(), 1),
        }


class State(TypedDict):
    messages: Annotated[list[dict[str, Any]], operator.add]


def model_view(session: Session, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the model is sent: everything, with a size backstop that elides the oldest tool outputs."""
    caps = session.caps
    view = list(messages)
    total = sum(len(m.get("content") or "") for m in view)
    if total > caps.context_chars:
        tool_idx = [i for i, m in enumerate(view) if m["role"] == "tool"][:-6]
        for i in tool_idx:
            if total <= caps.context_chars:
                break
            old = len(view[i]["content"])
            view[i] = view[i] | {"content": '{"elided": "older output removed to save context"}'}
            total -= old - len(view[i]["content"])
            # a pointer to an elided result would point at nothing: let a repeat run the tool again
            if view[i]["tool_call_id"] in session.replay_ids:
                continue  # a pointer message: the result it points to is still where it was
            gone = session.result_ref.get(view[i]["tool_call_id"])
            session.lookup_cache = {k: v for k, v in session.lookup_cache.items() if v != gone}
    return view


def lookup_key(name: str, args: dict[str, Any]) -> str:
    return name + json.dumps(args, sort_keys=True, default=str)


def build_graph(session: Session, tools: ToolPort, call_model: ModelFn):
    caps = session.caps
    local = [EVIDENCE_TOOL, COMMIT_TOOL, SUBMIT_TOOL] if caps.phases else [EVIDENCE_TOOL, SUBMIT_TOOL]
    specs = [*tools.specs, *local]
    server_tools = {s["function"]["name"] for s in tools.specs}

    def record(*msgs: dict[str, Any]) -> list[dict[str, Any]]:
        session.transcript.extend(msgs)
        return list(msgs)

    def forced_tool(turn: int) -> str | None:
        """The one tool this turn's reply must call, or None."""
        if not caps.phases:
            return None
        if turn >= caps.report_by_turn or session.phase == "report":
            return SUBMIT_TOOL_NAME
        if session.phase == "investigate" and turn >= caps.commit_by_turn:
            return COMMIT_TOOL_NAME
        return None

    async def model_node(state: State) -> dict[str, Any]:
        if len(session.turns) >= caps.max_turns:
            session.stop("cap_reached", "turns")
            return {"messages": []}
        if session.elapsed() >= caps.wall_clock_s:
            session.stop("cap_reached", "wall_clock")
            return {"messages": []}
        view = model_view(session, state["messages"])
        session.chars_sent += sum(len(m.get("content") or "") for m in view)
        force = forced_tool(len(session.turns) + 1)
        t0 = time.monotonic()
        try:
            reply = await call_model(view, specs, caps.max_tokens, tool_choice=force)
        except Exception as exc:
            spent = time.monotonic() - t0
            session.turns.append({"turn": len(session.turns) + 1, "failed": True, "latency_s": None,
                                  "attempts": getattr(exc, "oncall_attempts", None), "forced": force,
                                  "retries": getattr(exc, "oncall_retries", []), "retry_s": round(spent, 2),
                                  "tool_calls": []})
            outcome = "infra_error" if getattr(exc, "oncall_infra", False) else "agent_error"
            session.stop(outcome, error=f"{type(exc).__name__}: {str(exc)[:300]}")
            return {"messages": []}
        spent = time.monotonic() - t0
        message = reply["message"]
        for i, tc in enumerate(message.get("tool_calls") or []):  # some providers omit or repeat ids
            used = {c["id"] for c in session.tool_calls} | {c["id"] for c in message["tool_calls"][:i]}
            if not tc.get("id") or tc["id"] in used:
                tc["id"] = f"call_{len(session.turns) + 1}_{i}"
        latency = reply.get("latency_s")
        session.turns.append({"turn": len(session.turns) + 1, "latency_s": latency,
                              "usage": reply.get("usage"), "attempts": reply.get("attempts"),
                              "retries": reply.get("retries") or [], "forced": force, "phase": session.phase,
                              # time in failed attempts and backoff waits, apart from the successful request
                              "retry_s": round(max(0.0, spent - (latency or spent)), 2) if reply.get("retries") else 0.0,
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
            return {"messages": record({"role": "user", "content": prompts.NO_TOOL_CALL_NUDGE + "\n" + status()})}

        def reply(tc: dict[str, Any], content: str, **meta: Any) -> None:
            out.append({"role": "tool", "tool_call_id": tc["id"], "content": content})
            session.result_turn[tc["id"]] = turn
            if meta.get("ref"):
                session.result_ref[tc["id"]] = meta["ref"]
            session.tool_calls.append({"turn": turn, "id": tc["id"], "name": tc["function"]["name"],
                                       "output_chars": len(content), **meta})

        def new_ref(text: str) -> str:
            ref = f"t{len(session.seen.outputs) + 1}"
            session.seen.outputs[ref] = text
            return ref

        def refuse(tc: dict[str, Any], args: Any, why: str) -> None:
            session.refused_for_phase += 1
            reply(tc, json.dumps({"error": why, "phase": session.phase}), args=args, error="phase")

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
            if name == EVIDENCE_TOOL_NAME:
                bad = evidence_problem(args, session.seen)
                if bad:
                    reply(tc, json.dumps({"kept": False, "problem": bad}), args=args, error="invalid_evidence")
                else:
                    session.seen.kept.append({"ref": normalise_ref(args["ref"]), "quote": args["quote"],
                                              "note": str(args.get("note") or "")[:200]})
                    reply(tc, json.dumps({"kept": True, "evidence_kept": len(session.seen.kept)}), args=args)
                continue
            if name == COMMIT_TOOL_NAME and caps.phases:
                if session.phase == "report":
                    refuse(tc, args, "the hypothesis is committed to an escalate category; call submit_report")
                    continue
                previous = session.committed()
                bad = commit_problem(args, session.seen, previous)
                if bad:
                    reply(tc, json.dumps({"committed": False, "problem": bad}), args=args, error="invalid_commit")
                    continue
                changed = bool(previous and previous["category"] != args["category"])
                # "new evidence" for a later change means results obtained after the category was set:
                # a re-commit of the same category keeps that boundary
                boundary = previous["refs_seen"] if previous and not changed else len(session.seen.outputs)
                entry = {"turn": turn, "category": args["category"], "intended_action": args["intended_action"],
                         "evidence_refs": [normalise_ref(r) for r in args["evidence_refs"]],
                         "refs_seen": boundary}
                if changed:
                    new_refs = args.get("new_evidence_refs")
                    new_refs = new_refs if isinstance(new_refs, list) else []
                    entry |= {"changed_from": previous["category"],
                              "new_evidence_refs": [normalise_ref(r) for r in new_refs],
                              "reason": args.get("reason")}
                session.hypotheses.append(entry)
                session.phase = "report" if args["category"] in ESCALATE_CATEGORIES else "act"
                nxt = ("call submit_report next (an escalate category goes straight to the report)"
                       if session.phase == "report" else
                       "test a patch with run_pipeline_sandbox; submit a fix, or a handoff if none passes")
                reply(tc, json.dumps({"committed": True, "phase": session.phase, "next": nxt}), args=args)
                continue
            if name not in server_tools:
                session.invalid_tool_args += 1
                reply(tc, json.dumps({"error": f"unknown tool {name!r}"}), args=args, error="unknown_tool")
                continue
            if name == SANDBOX_TOOL and caps.phases and session.phase != "act":
                refuse(tc, args, "not run: sandbox runs belong to the act phase; call commit_hypothesis first"
                       if session.phase == "investigate" else
                       "not run: the hypothesis is committed to an escalate category; call submit_report")
                continue
            if name == SANDBOX_TOOL and session.sandbox_left() <= 0:
                reply(tc, json.dumps({"error": "sandbox run cap reached"}), args=args, error="cap")
                session.stop("cap_reached", "sandbox_runs")
                answered = {m["tool_call_id"] for m in out}
                for rest in calls:  # answer every call so the transcript stays well-formed
                    if rest["id"] not in answered:
                        reply(rest, json.dumps({"error": "not run: the incident ended"}), error="not_run")
                return {"messages": record(*out)}
            key = lookup_key(name, args)
            if name not in NEVER_REPLAYED and key in session.lookup_cache:
                earlier = session.lookup_cache[key]
                session.replayed_lookups += 1
                session.replay_ids.add(tc["id"])
                reply(tc, f"[ref {earlier}] same call as {earlier}; nothing has changed since, so its result is "
                          f"the same. Read it at {earlier} above.", args=args, ref=earlier, replayed=True)
                continue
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
                session.lookup_cache.clear()  # a new run changes what listings under sandbox/ return
            ref = new_ref(text)
            if name not in NEVER_REPLAYED and "error" not in meta:
                session.lookup_cache[key] = ref
            reply(tc, f"[ref {ref}]\n{text}", ref=ref, **meta)

        for extra in submit[1:]:
            reply(extra, json.dumps({"error": "submit_report was called more than once; only the first counts"}),
                  error="duplicate_submit")
        if submit:
            tc = submit[0]
            args, problem = parse_arguments(tc["function"].get("arguments"))
            if caps.phases and session.phase == "investigate" and turn < caps.report_by_turn:
                refuse(tc, args, "commit_hypothesis first: the report comes after the hypothesis is committed")
            else:
                problems = [problem] if problem else validate(args or {}, session.seen)
                held = session.committed()
                if caps.phases and held and not problem and (args or {}).get("category") != held["category"]:
                    can_change = session.phase == "act" and forced_tool(turn + 1) is None
                    problems.append(f"the committed hypothesis is {held['category']}; the report must use it"
                                    + (" (to change the category, call commit_hypothesis with results obtained "
                                       "since the category was set and a reason, then report)" if can_change
                                       else "; it can no longer be changed"))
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
        if session.outcome is None:
            out_msgs += record({"role": "user", "content": status()})
        return {"messages": out_msgs}

    def status() -> str:
        turns_used = len(session.turns)
        phase = None
        if caps.phases:
            phase = prompts.phase_line(phase=session.phase, committed=session.committed(),
                                       next_forced=forced_tool(turns_used + 1), commit_by=caps.commit_by_turn,
                                       report_by=caps.report_by_turn)
        return prompts.status_message(turns_used=turns_used, max_turns=caps.max_turns,
                                      sandbox_left=session.sandbox_left(), max_sandbox=caps.max_sandbox_runs,
                                      kept=session.seen.kept, phase=phase)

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
                                   wall_clock_s=caps.wall_clock_s, commit_by=caps.commit_by_turn,
                                   report_by=caps.report_by_turn, phases=caps.phases)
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
        "hypotheses": session.hypotheses,
        "evidence_kept": session.seen.kept,
        "stats": session.stats(),
        "turns": session.turns, "tool_calls": session.tool_calls,
        "sandbox_runs": {k: {"status": v.status, "patch": v.patch} for k, v in session.seen.sandbox_runs.items()},
        "transcript": session.transcript,
    }
