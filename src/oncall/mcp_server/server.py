"""PROTECTED: MCP server exposing one incident's tools (official MCP Python SDK, v2).

    uv run python -m oncall.mcp_server --incident <prepared incident dir>

Runs over stdio. Every tool returns JSON text produced by IncidentTools.call, which caps,
redacts and logs it.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from oncall.mcp_server.tools import MAX_SANDBOX_RUNS, IncidentTools

INSTRUCTIONS = (
    "Tools for one pipeline incident. Start with get_alert. Paths are virtual: repo/..., data/... "
    "(the incident run's outputs) and sandbox/<run_id>/data/... (your sandbox runs). Outputs are capped; "
    "follow the notes on truncation to page through more."
)


def build_server(tools: IncidentTools) -> MCPServer:
    server = MCPServer(name="oncall-incident", instructions=INSTRUCTIONS)

    @server.tool(description="The alert that opened this incident: a run failure, failed health checks, "
                             "or a retrieval-monitor drop.")
    def get_alert() -> str:
        return tools.call("get_alert")

    @server.tool(description="Run metadata (run.json) for 'incident' or a sandbox run id: per-step status, "
                             "timing, metrics and errors.")
    def get_run_metadata(run_id: str = "incident") -> str:
        return tools.call("get_run_metadata", run_id=run_id)

    @server.tool(description="Structured log lines for a run. Filter by step (setup, bronze, silver, gold, "
                             "checks) and level (INFO, WARNING, ERROR); page with offset/limit (max 200).")
    def read_logs(run_id: str = "incident", step: str | None = None, level: str | None = None,
                  offset: int = 0, limit: int = 40) -> str:
        return tools.call("read_logs", run_id=run_id, step=step, level=level, offset=offset, limit=limit)

    @server.tool(description="Visible health-check results for a run and golden-query retrieval summaries "
                             "with misses; per-page extracted lengths with include_pages=true.")
    def get_check_results(run_id: str = "incident", only_failed: bool = False, include_pages: bool = False) -> str:
        return tools.call("get_check_results", run_id=run_id, only_failed=only_failed, include_pages=include_pages)

    @server.tool(description="Recent commits in the incident repo, newest first, with capped diffs. "
                             "Pass sha (and diff_offset) to page through one commit's full diff.")
    def recent_commits(limit: int = 5, include_diff: bool = True, sha: str | None = None,
                       diff_offset: int = 0) -> str:
        return tools.call("recent_commits", limit=limit, include_diff=include_diff, sha=sha, diff_offset=diff_offset)

    @server.tool(description="List a directory under repo/, data/ or sandbox/.")
    def list_files(path: str = "repo") -> str:
        return tools.call("list_files", path=path)

    @server.tool(description="Read a text file under repo/, data/ or sandbox/<run_id>/data/ by line range "
                             "(max 400 lines).")
    def read_file(path: str, offset_line: int = 0, max_lines: int = 200) -> str:
        return tools.call("read_file", path=path, offset_line=offset_line, max_lines=max_lines)

    @server.tool(description="Retrieval monitor for a run: aggregate hits and MRR against the baseline. "
                             "Returns status 'unavailable' when the run has no usable vector index.")
    def get_monitor_score(run_id: str = "incident") -> str:
        return tools.call("get_monitor_score", run_id=run_id)

    @server.tool(description="Apply a patch to a copy of the repo and run the whole pipeline on the "
                             "incident's corpus. patch: list of {path, old, new} or {path, content}. "
                             "Only config/ and src/oncall/pipeline/{bronze,silver,gold,embed,chunking,fetch}.py "
                             "may change. Returns a sandbox run id to inspect with the other tools.")
    def run_pipeline_sandbox(patch: list[dict[str, Any]]) -> str:
        return tools.call("run_pipeline_sandbox", patch=patch)

    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--incident", type=Path, required=True)
    parser.add_argument("--max-sandbox-runs", type=int, default=MAX_SANDBOX_RUNS)
    args = parser.parse_args(argv)
    os.environ["ONCALL_AGENT"] = "1"  # human-only scripts refuse to run under the agent's tools
    build_server(IncidentTools(args.incident, args.max_sandbox_runs)).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
