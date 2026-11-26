"""The agent's final output: the submit_report tool schema and its validation.

A report names a category from the fixed enum, an action, the sandbox run whose patch is the
proposed fix (fix only), evidence quoted from earlier tool results, and a summary. validate()
returns a list of problems; an empty list means the report is accepted.
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

POLICY_FILE = Path(__file__).with_name("policy.toml")  # frozen: definitions and caps
POLICY = tomllib.loads(POLICY_FILE.read_text(encoding="utf-8"))

# Same order as the harness enum; tests/test_agent.py checks they agree.
CATEGORY_DEFINITIONS: dict[str, str] = dict(POLICY["categories"])
CATEGORIES = tuple(CATEGORY_DEFINITIONS)
# fix: a patch from a passing sandbox run. escalate: a problem outside the repository.
# handoff: a fix category that is not fixed (v6: at any point, no sandbox run required).
ACTIONS = ("fix", "escalate", "handoff")
# Operating policy (stated in the prompt and the README): the last two categories are outside the
# repository and always escalated; the other four are fixed in it.
ESCALATE_CATEGORIES = ("upstream_outage", "corrupted_source")
FIX_CATEGORIES = tuple(c for c in CATEGORIES if c not in ESCALATE_CATEGORIES)
assert set(ESCALATE_CATEGORIES) <= set(CATEGORIES) and len(FIX_CATEGORIES) == 4
MAX_EVIDENCE = 8
MAX_QUOTE_CHARS = 300
MIN_QUOTE_CHARS = 12  # after collapsing whitespace: "{" or "error" cites nothing
MAX_SUMMARY_CHARS = 1500
MIN_CONSIDERED_CHARS = 40  # stated in the prompt and the schema
SUBMIT_TOOL_NAME = "submit_report"
EVIDENCE_TOOL_NAME = "record_evidence"

EVIDENCE_TOOL = {
    "type": "function",
    "function": {
        "name": EVIDENCE_TOOL_NAME,
        "description": "Keep a quote from a tool result as evidence. Kept quotes are repeated in the status "
                       "message every turn and can be cited in submit_report.",
        "parameters": {
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "the label of the tool result, e.g. t3"},
                "quote": {"type": "string", "maxLength": MAX_QUOTE_CHARS,
                          "description": "12 to 300 characters copied exactly from that result"},
                "note": {"type": "string", "maxLength": 200, "description": "what this shows, briefly"},
            },
            "required": ["ref", "quote"],
        },
    },
}

COMMIT_TOOL_NAME = "commit_hypothesis"
COMMIT_TOOL = {
    "type": "function",
    "function": {
        "name": COMMIT_TOOL_NAME,
        "description": "End the investigation by committing to a hypothesis: the category, the results that "
                       "support it and the action it implies. Sandbox runs and the report come after it. "
                       "Committing again with a different category needs results obtained since the last "
                       "commit (new_evidence_refs) and a reason; every commit is recorded.",
        "parameters": {
            "type": "object",
            "properties": {
                "category": {"type": "string", "enum": list(CATEGORIES)},
                "intended_action": {"type": "string", "enum": ["fix", "escalate"],
                                    "description": "fix for the four categories fixed in the repository, "
                                                   "escalate for upstream_outage and corrupted_source"},
                "evidence_refs": {"type": "array", "minItems": 1, "maxItems": MAX_EVIDENCE,
                                  "items": {"type": "string"},
                                  "description": "labels of earlier tool results that support it, e.g. t3"},
                "new_evidence_refs": {"type": ["array", "null"], "items": {"type": "string"},
                                      "description": "when changing category: results obtained since the last "
                                                     "commit that justify the change"},
                "reason": {"type": ["string", "null"], "maxLength": 500,
                           "description": "when changing category: why the new evidence changes it"},
            },
            "required": ["category", "intended_action", "evidence_refs"],
        },
    },
}

SUBMIT_TOOL = {
    "type": "function",
    "function": {
        "name": SUBMIT_TOOL_NAME,
        "description": "Finish the incident with your diagnosis and decision. Call it once, alone.",
        "parameters": {
            "type": "object",
            "properties": {
                "category": {"type": "string", "enum": list(CATEGORIES)},
                "action": {"type": "string", "enum": list(ACTIONS)},
                "patch_run_id": {"type": ["string", "null"],
                                 "description": "fix: the sandbox run id (e.g. sbx-001) whose patch you propose; "
                                                "escalate and handoff: null"},
                "evidence": {
                    "type": "array", "minItems": 1, "maxItems": MAX_EVIDENCE,
                    "items": {"type": "object", "properties": {
                        "ref": {"type": "string", "description": "the label of an earlier tool result, e.g. t3"},
                        "quote": {"type": "string", "maxLength": MAX_QUOTE_CHARS,
                                  "description": "text copied exactly from that call's output"},
                    }, "required": ["ref", "quote"]},
                },
                "summary": {"type": "string", "maxLength": MAX_SUMMARY_CHARS},
                "repo_changes_considered": {
                    "type": ["string", "null"], "maxLength": MAX_SUMMARY_CHARS,
                    "description": "escalate (required): which changes inside this repo you considered and why "
                                   "none of them can restore the pipeline (at least 40 characters); fix and handoff: null"},
                "attempts": {
                    "type": ["string", "null"], "maxLength": MAX_SUMMARY_CHARS,
                    "description": "handoff (required): what you tried (name any sandbox run ids) and why it "
                                   "did not hold (at least 40 characters); fix and escalate: null"},
            },
            "required": ["category", "action", "patch_run_id", "evidence", "summary"],
        },
    },
}


@dataclass
class SandboxRun:
    run_id: str
    patch: list[dict[str, Any]]
    status: str | None


@dataclass
class ToolRecord:
    """What the agent has seen so far, for checking evidence and patch_run_id."""
    outputs: dict[str, str] = field(default_factory=dict)  # result label (t1, t2, ...) -> output text
    sandbox_runs: dict[str, SandboxRun] = field(default_factory=dict)
    kept: list[dict[str, str]] = field(default_factory=list)  # quotes kept with record_evidence


def _norm(text: str) -> str:
    return " ".join(text.split())


def _unescaped(text: str) -> str:
    """Tool outputs are JSON text; a quote may be copied from it with or without JSON escapes."""
    return text.replace('\\"', '"').replace("\\n", "\n").replace("\\t", "\t").replace("\\\\", "\\")


def quote_found(quote: str, output: str) -> bool:
    q = _norm(quote)
    return bool(q) and (q in _norm(output) or q in _norm(_unescaped(output)) or _norm(_unescaped(quote)) in _norm(output))


def parse_arguments(raw: str | None) -> tuple[dict[str, Any] | None, str | None]:
    try:
        value = json.loads(raw or "{}")
    except json.JSONDecodeError as exc:
        return None, f"arguments are not valid JSON: {exc}"
    if not isinstance(value, dict):
        return None, "arguments must be a JSON object"
    return value, None


def normalise_ref(ref: Any) -> str:
    return str(ref or "").strip().strip("[]").lower().removeprefix("ref").strip()


def evidence_problem(item: Any, seen: ToolRecord) -> str | None:
    """None when {ref, quote} cites an earlier tool result exactly, else what is wrong."""
    if not isinstance(item, dict) or not isinstance(item.get("quote"), str):
        return "must be {ref, quote}"
    ref = normalise_ref(item.get("ref"))
    output = seen.outputs.get(ref)
    if output is None:
        return f"no earlier tool result is labelled {item.get('ref')!r}"
    if len(_norm(item["quote"])) < MIN_QUOTE_CHARS:
        return f"quote shorter than {MIN_QUOTE_CHARS} characters"
    if len(item["quote"]) > MAX_QUOTE_CHARS:
        return f"quote longer than {MAX_QUOTE_CHARS} characters"
    if not quote_found(item["quote"], output):
        return f"quote not found in tool result {ref}"
    return None


def ref_index(ref: Any) -> int | None:
    r = normalise_ref(ref)
    return int(r[1:]) if r.startswith("t") and r[1:].isdigit() else None


def commit_problem(args: dict[str, Any], seen: ToolRecord, previous: dict[str, Any] | None) -> str | None:
    """None when a commit_hypothesis call is acceptable, else what is wrong."""
    category, action = args.get("category"), args.get("intended_action")
    if category not in CATEGORIES:
        return f"category must be one of {list(CATEGORIES)}, got {category!r}"
    expected = "escalate" if category in ESCALATE_CATEGORIES else "fix"
    if action != expected:
        return f"under the operating policy {category} implies intended_action {expected!r}, got {action!r}"
    refs = args.get("evidence_refs")
    if not isinstance(refs, list) or not 1 <= len(refs) <= MAX_EVIDENCE:
        return f"evidence_refs must list 1 to {MAX_EVIDENCE} labels of earlier tool results"
    missing = [r for r in refs if normalise_ref(r) not in seen.outputs]
    if missing:
        return f"no earlier tool result is labelled {missing}"
    if previous and previous["category"] != category:
        new = args.get("new_evidence_refs")
        if not isinstance(new, list):
            new = []
        fresh = [r for r in new if normalise_ref(r) in seen.outputs and (ref_index(r) or 0) > previous["refs_seen"]]
        if not fresh:
            return (f"changing the category from {previous['category']} needs new_evidence_refs: results obtained "
                    f"after the last commit (labels above t{previous['refs_seen']})")
        reason = args.get("reason")
        if not isinstance(reason, str) or len(reason.strip()) < MIN_QUOTE_CHARS:
            return "changing the category needs a reason: why the new evidence changes it"
    return None


def validate(report: dict[str, Any], seen: ToolRecord) -> list[str]:
    problems: list[str] = []
    unknown = sorted(set(report) - set(SUBMIT_TOOL["function"]["parameters"]["properties"]))
    if unknown:
        problems.append(f"unknown fields: {unknown}")
    category, action = report.get("category"), report.get("action")
    if category not in CATEGORIES:
        problems.append(f"category must be one of {list(CATEGORIES)}, got {category!r}")
    if action not in ACTIONS:
        problems.append(f"action must be one of {list(ACTIONS)}, got {action!r}")
    run_id = report.get("patch_run_id")
    if action == "fix":
        run = seen.sandbox_runs.get(run_id) if isinstance(run_id, str) else None
        if run is None:
            problems.append(f"fix needs patch_run_id naming one of your sandbox runs "
                            f"{sorted(seen.sandbox_runs)}, got {run_id!r}")
        elif run.status != "success":
            problems.append(f"sandbox run {run_id} did not succeed (status {run.status!r}); a fix must be tested")
    elif action in ("escalate", "handoff") and run_id not in (None, ""):
        problems.append(f"{action} takes patch_run_id null")
    # operating policy: the two outside categories are escalated; the four fix categories end in a
    # tested fix, or in a handoff when they are not fixed
    if action == "escalate" and category in FIX_CATEGORIES:
        problems.append(f"operating policy: {category} is fixed in the repository, so it is not escalated; "
                        "report a tested fix, or action handoff if it is not fixed")
    if action == "handoff" and category in ESCALATE_CATEGORIES:
        problems.append(f"handoff is for the categories fixed in the repository; {category} is escalated")
    considered = report.get("repo_changes_considered")
    if action == "escalate" and (not isinstance(considered, str) or len(considered.strip()) < MIN_CONSIDERED_CHARS):
        problems.append("escalate needs repo_changes_considered: the changes inside this repo you considered "
                        f"and why none can restore the pipeline (at least {MIN_CONSIDERED_CHARS} characters)")
    elif action in ("fix", "handoff") and considered not in (None, ""):
        problems.append(f"{action} takes repo_changes_considered null")
    attempts = report.get("attempts")
    if action == "handoff" and (not isinstance(attempts, str) or len(attempts.strip()) < MIN_CONSIDERED_CHARS):
        problems.append("handoff needs attempts: what you tried in the sandbox and why it did not hold "
                        f"(at least {MIN_CONSIDERED_CHARS} characters)")
    elif action in ("fix", "escalate") and attempts not in (None, ""):
        problems.append(f"{action} takes attempts null")
    evidence = report.get("evidence")
    if not isinstance(evidence, list) or not 1 <= len(evidence) <= MAX_EVIDENCE:
        problems.append(f"evidence must be a list of 1 to {MAX_EVIDENCE} items")
    else:
        for i, item in enumerate(evidence):
            problem = evidence_problem(item, seen)
            if problem:
                problems.append(f"evidence[{i}]: {problem}")
    summary = report.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        problems.append("summary must be a non-empty string")
    elif len(summary) > MAX_SUMMARY_CHARS:
        problems.append(f"summary longer than {MAX_SUMMARY_CHARS} characters")
    return problems
