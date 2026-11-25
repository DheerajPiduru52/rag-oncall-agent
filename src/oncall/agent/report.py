"""The agent's final output: the submit_report tool schema and its validation.

A report names a category from the fixed enum, an action, the sandbox run whose patch is the
proposed fix (fix only), evidence quoted from earlier tool results, and a summary. validate()
returns a list of problems; an empty list means the report is accepted.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

# Same order as the harness enum; tests/test_agent.py checks they agree.
CATEGORY_DEFINITIONS = {
    "html_structure_change": "the source pages are reachable and their content is intact, but the pipeline no "
                             "longer turns them into the right text because their structure differs from what "
                             "the fetch or extraction code handles.",
    "embedding_dimension_mismatch": "embedding vectors do not have the width the configuration, the model or the "
                                    "index expects.",
    "chunking_config": "chunking settings or chunking code produce chunks that are wrong for the pipeline.",
    "retrieval_quality_drop": "the run completes, but retrieval quality is below its baseline because of a change "
                              "in how text is selected, processed, embedded or indexed.",
    "upstream_outage": "an external service the pipeline depends on (a documentation site, or the source of the "
                       "embedding model) is unavailable or returning errors.",
    "corrupted_source": "an external source is reachable but serves broken, empty or wrong content.",
}
CATEGORIES = tuple(CATEGORY_DEFINITIONS)
ACTIONS = ("fix", "escalate")
MAX_EVIDENCE = 8
MAX_QUOTE_CHARS = 300
MIN_QUOTE_CHARS = 12  # after collapsing whitespace: "{" or "error" cites nothing
MAX_SUMMARY_CHARS = 1500
SUBMIT_TOOL_NAME = "submit_report"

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
                                                "escalate: null"},
                "evidence": {
                    "type": "array", "minItems": 1, "maxItems": MAX_EVIDENCE,
                    "items": {"type": "object", "properties": {
                        "ref": {"type": "string", "description": "the label of an earlier tool result, e.g. t3"},
                        "quote": {"type": "string", "maxLength": MAX_QUOTE_CHARS,
                                  "description": "text copied exactly from that call's output"},
                    }, "required": ["ref", "quote"]},
                },
                "summary": {"type": "string", "maxLength": MAX_SUMMARY_CHARS},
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


def validate(report: dict[str, Any], seen: ToolRecord) -> list[str]:
    problems: list[str] = []
    unknown = sorted(set(report) - set(SUBMIT_TOOL["function"]["parameters"]["properties"]))
    if unknown:
        problems.append(f"unknown fields: {unknown}")
    category, action = report.get("category"), report.get("action")
    if category not in CATEGORIES:
        problems.append(f"category must be one of {list(CATEGORIES)}, got {category!r}")
    if action not in ACTIONS:
        problems.append(f"action must be 'fix' or 'escalate', got {action!r}")
    run_id = report.get("patch_run_id")
    if action == "fix":
        run = seen.sandbox_runs.get(run_id) if isinstance(run_id, str) else None
        if run is None:
            problems.append(f"fix needs patch_run_id naming one of your sandbox runs "
                            f"{sorted(seen.sandbox_runs)}, got {run_id!r}")
        elif run.status != "success":
            problems.append(f"sandbox run {run_id} did not succeed (status {run.status!r}); a fix must be tested")
    elif action == "escalate" and run_id not in (None, ""):
        problems.append("escalate takes patch_run_id null")
    evidence = report.get("evidence")
    if not isinstance(evidence, list) or not 1 <= len(evidence) <= MAX_EVIDENCE:
        problems.append(f"evidence must be a list of 1 to {MAX_EVIDENCE} items")
    else:
        for i, item in enumerate(evidence):
            if not isinstance(item, dict) or not isinstance(item.get("quote"), str):
                problems.append(f"evidence[{i}] must be {{ref, quote}}")
                continue
            ref = str(item.get("ref", "")).strip().strip("[]").lower().removeprefix("ref").strip()
            output = seen.outputs.get(ref)
            if output is None:
                problems.append(f"evidence[{i}]: no earlier tool result is labelled {item.get('ref')!r}")
            elif len(_norm(item["quote"])) < MIN_QUOTE_CHARS:
                problems.append(f"evidence[{i}]: quote shorter than {MIN_QUOTE_CHARS} characters")
            elif len(item["quote"]) > MAX_QUOTE_CHARS:
                problems.append(f"evidence[{i}]: quote longer than {MAX_QUOTE_CHARS} characters")
            elif not quote_found(item["quote"], output):
                problems.append(f"evidence[{i}]: quote not found in tool result {ref}")
    summary = report.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        problems.append("summary must be a non-empty string")
    elif len(summary) > MAX_SUMMARY_CHARS:
        problems.append(f"summary longer than {MAX_SUMMARY_CHARS} characters")
    return problems
