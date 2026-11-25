"""PROTECTED: the on-call agent's tools for one incident.

Everything the agent can learn comes through these methods. The agent sees a virtual tree:
    repo/...                    the incident repo (code, config, docs)
    data/...                    pipeline outputs of the incident run (run.json, logs, raw pages)
    sandbox/<run_id>/data/...   pipeline outputs of the agent's own sandbox runs
Nothing else is reachable: no harness, eval, monitor or freeze files, no case labels or
reference fixes, no simulated upstream, no tool-call log, no git internals. Paths are
checked as strings and again after resolving symlinks.

Every tool result is JSON text, capped at MAX_OUTPUT_CHARS, with explicit notes on what was
truncated. Absolute local paths are replaced with placeholders. Every call is logged to
<incident>/tool_calls.jsonl with its arguments, output size and duration.
"""

from __future__ import annotations

import inspect
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path, PurePosixPath
from typing import Any

from oncall import monitor
from oncall.config import REPO_ROOT
from oncall.evaluation.verify import embedder_for
from oncall.harness.incident import load_incident
from oncall.harness.sandbox import (apply_patch, fork, private_cache, protected_violations, remove_tree,
                                    run_pipeline)
from oncall.pipeline.runlog import RUN_ID_PATTERN, utc_now

MAX_OUTPUT_CHARS = 8000
LOG_LINE_CHARS = 400
DEFAULT_LOG_LINES = 40
MAX_LOG_LINES = 200
DEFAULT_FILE_LINES = 200
MAX_FILE_LINES = 400
FILE_LINE_CHARS = 500
DIFF_CHARS_PER_COMMIT = 3000
MAX_SANDBOX_RUNS = 5
PAGE_BUDGET_CHARS = 6000  # log lines / file text per page, leaving room for the JSON envelope

TOP_LEVEL = ("repo", "data", "sandbox")
DENIED_PARTS = {"harness", "eval", "monitor", "frozen.json", ".git", "upstream", "upstream-restored", "cases",
                "cases_heldout", "hidden_queries.toml", "hidden_baseline.json", "tool_calls.jsonl",
                "incident.json", "lancedb", "pipeline.duckdb", "pipeline.duckdb.wal", "cache.sqlite", "evaluation",
                "mcp_server", "hf-home", "patch.json"}
_PART = re.compile(r"^[A-Za-z0-9._-]+$")


MAX_PATCH_CHARS = 200_000
SANDBOX_TIMEOUT_S = 600


def _path_parts(root: Path) -> list[str]:
    """Components of an absolute path, drive included ('G:' or '' for POSIX root)."""
    p = Path(root)
    return [p.drive or ""] + [part for part in p.parts[1:]] if p.drive else [""] + list(p.parts[1:])


class ToolError(Exception):
    """A refused or invalid request; reported to the agent as {"error": ...}."""


class IncidentTools:
    def __init__(self, workdir: Path, max_sandbox_runs: int = MAX_SANDBOX_RUNS):
        if not 1 <= max_sandbox_runs <= MAX_SANDBOX_RUNS:
            raise ValueError(f"max_sandbox_runs must be 1..{MAX_SANDBOX_RUNS}")
        self.max_sandbox_runs = max_sandbox_runs
        self.workdir = Path(workdir).resolve()
        self.doc, self.incident = load_incident(self.workdir)
        self.sandbox_root = self.workdir / "sandbox"
        self.cache_dir = Path(self.doc["cache_dir"]) if self.doc.get("cache_dir") else None
        self.log_path = self.workdir / "tool_calls.jsonl"
        self._lock = threading.RLock()  # one tool call at a time: sandbox ids and env swaps stay consistent
        self._sandbox_runs = len(list(self.sandbox_root.glob("sbx-*"))) if self.sandbox_root.exists() else 0
        roots = {self.workdir, REPO_ROOT, Path.home(), Path(tempfile.gettempdir()).resolve()}
        # One pattern per root: any separator run (/, \, JSON-escaped \\), any case.
        self._redactions = [
            re.compile(r"[\\/]+".join(re.escape(part) for part in _path_parts(root)), re.IGNORECASE)
            for root in sorted(roots, key=lambda r: len(str(r)), reverse=True)
        ]

    # ------------------------------------------------------------------ plumbing

    def call(self, tool: str, **args: Any) -> str:
        """Run one tool, cap and redact its output, and log the call. Always returns JSON text."""
        with self._lock:
            started = time.perf_counter()
            error = None
            fn = getattr(self, f"tool_{tool}", None)
            try:
                if fn is None:
                    raise ToolError(f"unknown tool {tool!r}")
                try:
                    inspect.signature(fn).bind(**args)
                except TypeError as exc:
                    raise ToolError(f"bad arguments: {exc}") from exc
                result = fn(**args)
            except ToolError as exc:
                result, error = {"error": str(exc)}, "refused"
            except Exception as exc:  # never crash the server on one call
                result, error = {"error": f"{type(exc).__name__}: {exc}"[:500]}, "exception"
            text, truncated = self._finish(result)
            self._log({"ts": utc_now(), "tool": tool, "args": json.loads(self._redact(json.dumps(args, default=str))),
                       "output_chars": len(text), "truncated": truncated, "error": error,
                       "duration_ms": round((time.perf_counter() - started) * 1000)})
            return text

    def _redact(self, text: str) -> str:
        for pattern in self._redactions:
            text = pattern.sub("<local>", text)
        return text

    def _finish(self, result: Any) -> tuple[str, bool]:
        text = self._redact(json.dumps(result, indent=1, default=str))
        if len(text) <= MAX_OUTPUT_CHARS:
            return text, bool(isinstance(result, dict) and result.get("truncated"))
        keep = MAX_OUTPUT_CHARS - 400
        while True:  # JSON escaping grows the partial text, so shrink until the whole reply fits
            note = {"truncated": True,
                    "note": f"output cut from {len(text)} to {keep} characters; narrow the request "
                            f"(offset/limit, a single step, a smaller file range)",
                    "partial": text[:keep]}
            out = json.dumps(note, indent=1)
            if len(out) <= MAX_OUTPUT_CHARS:
                return out, True
            keep -= len(out) - MAX_OUTPUT_CHARS + 50

    def _log(self, record: dict[str, Any]) -> None:
        with self._lock, self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")

    # ------------------------------------------------------------------ paths

    def _resolve(self, path: str) -> Path:
        """Map a virtual path to a real file, refusing anything outside the allowed tree."""
        if not isinstance(path, str) or not path or len(path) > 300:
            raise ToolError("path must be a non-empty string")
        if any(c in path for c in (":", "\x00", "%", "~", "*", "?")) or path.startswith(("/", "\\")):
            raise ToolError("path must be relative: repo/..., data/... or sandbox/<run_id>/...")
        parts = PurePosixPath(path.replace("\\", "/")).parts
        if not parts or parts[0] not in TOP_LEVEL:
            raise ToolError("path must start with repo/, data/ or sandbox/")
        for part in parts:
            if part in (".", "..") or not _PART.match(part):
                raise ToolError(f"invalid path part {part!r}")
            if part.lower() in DENIED_PARTS:
                raise ToolError("that path is not available to the on-call agent")
        roots = {"repo": self.incident.repo, "data": self.incident.data, "sandbox": self.sandbox_root}
        root = roots[parts[0]].resolve()
        target = root.joinpath(*parts[1:]).resolve()
        if not target.is_relative_to(root):
            raise ToolError("that path is not available to the on-call agent")
        for part in target.relative_to(root).parts:  # after symlinks too
            if part.lower() in DENIED_PARTS:
                raise ToolError("that path is not available to the on-call agent")
        if parts[0] == "sandbox":  # judged on the resolved path, so a symlink cannot step outside data/
            rel = target.relative_to(root).parts
            if len(rel) > 1 and rel[1] != "data":
                raise ToolError("sandbox paths are sandbox/<run_id>/data/...")
        return target

    def _run_dir(self, run_id: str) -> tuple[Path, Path]:
        """(data dir, repo dir) for the incident run or one of the agent's sandbox runs."""
        if not isinstance(run_id, str) or not RUN_ID_PATTERN.match(run_id):
            raise ToolError("unknown run_id")
        if run_id == self.doc["incident_run_id"]:
            return self.incident.data, self.incident.repo
        base = self.sandbox_root / run_id
        if run_id.startswith("sbx-") and (base / "data").is_dir():
            return base / "data", base / "repo"
        raise ToolError(f"unknown run_id {run_id!r}; known: {', '.join(self._known_runs())}")

    def _known_runs(self) -> list[str]:
        runs = [self.doc["incident_run_id"]]
        if self.sandbox_root.exists():
            runs += sorted(p.name for p in self.sandbox_root.glob("sbx-*") if (p / "data").is_dir())
        return runs

    def _meta(self, run_id: str) -> dict[str, Any]:
        data, _ = self._run_dir(run_id)
        path = data / "runs" / run_id / "run.json"
        if not path.exists():
            raise ToolError(f"run {run_id} wrote no run.json (the pipeline process crashed)")
        return json.loads(path.read_text(encoding="utf-8"))

    # ------------------------------------------------------------------ tools

    def tool_get_alert(self) -> dict[str, Any]:
        """The alert that opened this incident."""
        return self.doc["alert"]

    def tool_get_run_metadata(self, run_id: str = "incident") -> dict[str, Any]:
        """run.json, with bulky per-page and per-query detail left out (see get_check_results)."""
        meta = self._meta(run_id)
        for step in meta.get("steps", []):
            m = step.get("metrics", {}).get("measurements")
            if isinstance(m, dict):
                m.pop("per_page", None)
                for r in (m.get("retrieval") or {}).values():
                    r.pop("per_query", None)
            step.get("metrics", {}).pop("results", None)
        meta["note"] = "per-page lengths, per-query ranks and check results are in get_check_results"
        return meta

    def tool_read_logs(self, run_id: str = "incident", step: str | None = None, level: str | None = None,
                       offset: int = 0, limit: int = DEFAULT_LOG_LINES) -> dict[str, Any]:
        """Structured log lines for a run, filtered by step and/or level, paginated."""
        data, _ = self._run_dir(run_id)
        path = data / "runs" / run_id / "logs.jsonl"
        if not path.exists():
            raise ToolError(f"run {run_id} has no logs")
        limit = max(1, min(int(limit), MAX_LOG_LINES))
        offset = max(0, int(offset))
        lines = []
        for raw in path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if step and rec.get("step") != step:
                continue
            if level and rec.get("level") != level.upper():
                continue
            lines.append(rec)  # records, not raw text: redaction then sees each path exactly once
        page, used, cut = [], 0, 0
        for rec in lines[offset: offset + limit]:
            size = len(json.dumps(rec, default=str))
            if size > LOG_LINE_CHARS:
                rec = {k: (v[:150] + " ...[cut]" if isinstance(v, str) and len(v) > 150 else v)
                       for k, v in rec.items()}
                if len(json.dumps(rec, default=str)) > LOG_LINE_CHARS:
                    rec = {k: rec[k] for k in ("ts", "level", "step", "event") if k in rec} | {"cut": "fields omitted"}
                size, cut = len(json.dumps(rec, default=str)), cut + 1
            if used + size > PAGE_BUDGET_CHARS and page:
                break
            page.append(rec)
            used += size + 4
        out = {"run_id": run_id, "matched_lines": len(lines), "offset": offset, "lines": page}
        rest = len(lines) - offset - len(page)
        if rest > 0 or cut:
            out["truncated"] = True
            out["note"] = (f"{rest} more matching lines after this page (use offset={offset + len(page)})"
                           if rest > 0 else "") + (f"; {cut} long lines cut to {LOG_LINE_CHARS} chars" if cut else "")
        return out

    def tool_get_check_results(self, run_id: str = "incident", only_failed: bool = False,
                               include_pages: bool = False) -> dict[str, Any]:
        """Visible health-check results and retrieval summaries; per-page lengths on request."""
        meta = self._meta(run_id)
        checks = next((s for s in meta.get("steps", []) if s["name"] == "checks"), None)
        if not checks or "measurements" not in checks.get("metrics", {}):
            return {"run_id": run_id, "status": "no check results",
                    "checks_step": checks and checks["status"], "note": "the run stopped before health checks"}
        metrics = checks["metrics"]
        results = metrics.get("results", [])
        passed = sum(r["passed"] for r in results)
        if only_failed:
            results = [r for r in results if not r["passed"]]
        results = [{"check": r["check"], "scope": r["scope"], "value": r["value"], "op": r["op"],
                    "threshold": r["threshold"], "passed": r["passed"]} for r in results]
        m = metrics["measurements"]
        retrieval = {name: {"hits": r["hits"], "queries": r["queries"], "mrr": r["mrr"],
                            "misses": [{"id": q["id"], "rank": q["rank"], "top_url": q["top_url"]}
                                       for q in r["per_query"] if not q["hit"]]}
                     for name, r in m.get("retrieval", {}).items()}
        out = {"run_id": run_id, "checks_step": checks["status"], "checks_passed": passed,
               "checks_total": len(metrics.get("results", [])), "results": results, "retrieval": retrieval,
               "per_source": m.get("per_source"), "chunks": m.get("chunks"), "chars_total": m.get("chars_total")}
        if include_pages:
            out["per_page_chars"] = {"/" + u.split("://", 1)[-1].split("/", 1)[-1]: p["chars"]  # path only
                                     for u, p in (m.get("per_page") or {}).items()}
        else:
            out["note"] = "per-page extracted lengths: call again with include_pages=true"
        return out

    def _git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.incident.repo, capture_output=True, text=True,
                              check=True).stdout

    def tool_recent_commits(self, limit: int = 5, include_diff: bool = True, sha: str | None = None,
                            diff_offset: int = 0) -> dict[str, Any]:
        """git log, newest first, each diff capped; or one commit's full diff, paged, with sha=..."""
        if sha is not None:
            if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{7,40}", sha):
                raise ToolError("sha must be 7-40 lowercase hex characters")
            diff = self._git("show", "--format=%H%x1f%ad%x1f%s", "--date=iso-strict", "--stat", "--patch", sha)
            offset = max(0, int(diff_offset))
            chunk = diff[offset: offset + PAGE_BUDGET_CHARS]
            out: dict[str, Any] = {"sha": sha, "diff_offset": offset, "diff_chars": len(diff), "diff": chunk}
            if offset + len(chunk) < len(diff):
                out |= {"truncated": True, "note": f"use diff_offset={offset + len(chunk)} for the rest"}
            return out
        limit = max(1, min(int(limit), 10))
        log = self._git("log", f"-{limit}", "--format=%H%x1f%ad%x1f%s%x1f%P", "--date=iso-strict")
        commits = []
        for line in log.splitlines():
            full, date, subject, parents = line.split("\x1f")
            item: dict[str, Any] = {"sha": full[:10], "date": date, "message": subject}
            if include_diff and not parents:  # the root commit adds the whole repo: summary only
                files = self._git("show", "--format=", "--name-only", full).split()
                item["diff_summary"] = f"initial commit adding {len(files)} files"
            elif include_diff:
                diff = self._git("show", "--format=", "--stat", "--patch", full)
                item["diff"] = diff[:DIFF_CHARS_PER_COMMIT]
                if len(diff) > DIFF_CHARS_PER_COMMIT:
                    item["diff_truncated"] = (f"diff cut from {len(diff)} to {DIFF_CHARS_PER_COMMIT} chars; "
                                              f"call recent_commits(sha='{full[:10]}') for all of it")
            commits.append(item)
        return {"commits": commits}

    def tool_list_files(self, path: str = "repo") -> dict[str, Any]:
        """Directory listing inside repo/, data/ or sandbox/ (denied entries are not shown)."""
        target = self._resolve(path)
        if not target.is_dir():
            raise ToolError(f"{path} is not a directory")
        entries = []
        in_sandbox_run = target.parent.resolve() == self.sandbox_root.resolve()
        for child in sorted(target.iterdir()):
            if child.name.lower() in DENIED_PARTS or child.name.startswith("."):
                continue
            if in_sandbox_run and child.name != "data":
                continue
            entries.append(child.name + ("/" if child.is_dir() else ""))
        out: dict[str, Any] = {"path": path, "entries": entries[:200]}
        if len(entries) > 200:
            out |= {"truncated": True, "note": f"{len(entries) - 200} more entries not shown"}
        return out

    def tool_read_file(self, path: str, offset_line: int = 0, max_lines: int = DEFAULT_FILE_LINES) -> dict[str, Any]:
        """Text file contents by line range. Binary files are not shown."""
        target = self._resolve(path)
        if not target.is_file():
            raise ToolError(f"{path} is not a file")
        raw = target.read_bytes()
        if b"\x00" in raw[:4096]:
            raise ToolError(f"{path} is binary and is not shown")
        text = raw.decode("utf-8", errors="replace")
        lines = text.splitlines()
        max_lines = max(1, min(int(max_lines), MAX_FILE_LINES))
        offset_line = max(0, int(offset_line))
        page, used, cut = [], 0, 0
        for ln in lines[offset_line: offset_line + max_lines]:
            if len(ln) > FILE_LINE_CHARS:
                ln, cut = ln[:FILE_LINE_CHARS] + " ...[cut]", cut + 1
            if used + len(ln) > PAGE_BUDGET_CHARS and page:
                break
            page.append(ln)
            used += len(ln) + 2
        out: dict[str, Any] = {"path": path, "total_lines": len(lines), "offset_line": offset_line,
                               "text": "\n".join(page)}
        rest = len(lines) - offset_line - len(page)
        if rest > 0 or cut:
            out["truncated"] = True
            out["note"] = (f"{rest} more lines (use offset_line={offset_line + len(page)})" if rest > 0 else "") + (
                f"; {cut} long lines cut to {FILE_LINE_CHARS} chars" if cut else "")
        return out

    def tool_get_monitor_score(self, run_id: str = "incident") -> dict[str, Any]:
        """Retrieval monitor for a run: aggregate hits and MRR against its baseline. No queries."""
        data, repo = self._run_dir(run_id)
        # No cache (so no monitor-query vectors are ever written where pipeline code could read them),
        # offline (a patched config cannot trigger a download), and no hub token in the environment.
        saved = {k: os.environ.get(k) for k in ("ONCALL_CACHE_DIR", "HF_HUB_OFFLINE", "HF_TOKEN",
                                               "HUGGING_FACE_HUB_TOKEN")}
        os.environ.pop("ONCALL_CACHE_DIR", None)
        os.environ.pop("HF_TOKEN", None)
        os.environ.pop("HUGGING_FACE_HUB_TOKEN", None)
        os.environ["HF_HUB_OFFLINE"] = "1"
        try:
            result = monitor.alert_for_run(REPO_ROOT, embedder_for(repo), data, run_id)
        except (Exception, SystemExit):
            return {"run_id": run_id, "status": "unavailable", "reason": "monitor could not score this run"}
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        score = result["score"]
        if score["status"] != "ok":
            return {"run_id": run_id, "status": "unavailable", "reason": score["reason"]}
        return {"run_id": run_id, "status": "ok", "score": score, "baseline": result["baseline"],
                "floor": result["floor"], "below_floor": bool(result["alert"])}

    def tool_run_pipeline_sandbox(self, patch: list[dict[str, Any]]) -> dict[str, Any]:
        """Apply a patch to a copy of the repo and run the pipeline on the incident's fixture corpus.

        patch: list of {"path", "old", "new"} (exact, unique match) or {"path", "content"} edits.
        Only config/ and the pipeline step modules may change. The repo itself is never modified.
        """
        if not isinstance(patch, list) or not all(isinstance(e, dict) and "path" in e for e in patch):
            raise ToolError('patch must be a list of {"path", "old", "new"} or {"path", "content"} objects')
        if len(json.dumps(patch)) > MAX_PATCH_CHARS:
            raise ToolError(f"patch is larger than {MAX_PATCH_CHARS} characters")
        refused = protected_violations([e["path"] for e in patch])  # before any copying work
        if refused:
            return {"run_id": None, "applied": False, "refused_paths": refused,
                    "error": "only config/ and src/oncall/pipeline/{bronze,silver,gold,embed,chunking,fetch}.py "
                             "may be changed"}
        if self._sandbox_runs >= self.max_sandbox_runs:
            raise ToolError(f"sandbox run limit reached ({self.max_sandbox_runs} per incident)")
        run_id = f"sbx-{self._sandbox_runs + 1:03d}"
        base = self.sandbox_root / run_id
        repo = fork(self.incident, base / "repo")
        try:
            refused = apply_patch(repo, patch)
            error = None
        except Exception as exc:
            refused, error = [], f"patch did not apply: {exc}"[:500]
        if refused or error:  # a refused or unappliable patch does not use a sandbox run
            remove_tree(base)
            if refused:
                return {"run_id": None, "applied": False, "refused_paths": refused,
                        "error": "only config/ and src/oncall/pipeline/{bronze,silver,gold,embed,chunking,fetch}.py "
                                 "may be changed"}
            return {"run_id": None, "applied": False, "error": error}
        self._sandbox_runs += 1
        (base / "patch.json").write_text(json.dumps(patch, indent=1), encoding="utf-8")
        cache = private_cache(self.cache_dir, base / "cache")
        try:
            meta = run_pipeline(self.incident, run_id, repo=repo, data=base / "data", cache_dir=cache,
                                timeout=SANDBOX_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            return {"run_id": run_id, "applied": True, "status": "timed_out",
                    "error": f"the sandbox pipeline run took longer than {SANDBOX_TIMEOUT_S} s and was stopped",
                    "sandbox_runs_left": self.max_sandbox_runs - self._sandbox_runs}
        failed = next((s for s in meta.get("steps", []) if s["status"] == "failed"), None)
        checks = next((s for s in meta.get("steps", []) if s["name"] == "checks"), {})
        return {"run_id": run_id, "applied": True, "status": meta["status"],
                "failed_step": failed and failed["name"],
                "error_code": failed and failed["error"]["code"],
                "error_message": failed and failed["error"]["message"][:500],
                "failed_checks": [{k: r[k] for k in ("check", "scope", "value", "op", "threshold")}
                                  for r in checks.get("metrics", {}).get("results", []) if not r["passed"]],
                "sandbox_runs_left": self.max_sandbox_runs - self._sandbox_runs}


TOOL_NAMES = [n[len("tool_"):] for n in dir(IncidentTools) if n.startswith("tool_")]
