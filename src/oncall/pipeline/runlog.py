"""Structured logs and run metadata.

Every run gets a directory data/runs/<run_id>/ holding:
  logs.jsonl  one JSON object per event: ts, level, run_id, step, event, plus fields
  run.json    run metadata: config hash, git commit, and per-step status, timing, metrics, error

run.json is rewritten after every step, so a crashed run still leaves an accurate record.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40}
RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def new_run_id() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def git_commit(root: Path) -> str | None:
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True,
                             text=True, timeout=10)
        return out.stdout.strip() or None if out.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


class StepFailed(RuntimeError):
    """Raised by a step to stop the run with a recorded, categorised error."""

    def __init__(self, message: str, *, code: str, metrics: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.metrics = metrics or {}  # what the step measured before failing; kept in run.json


@dataclass
class StepRecord:
    name: str
    status: str = "running"  # running | success | failed | skipped
    started_utc: str = field(default_factory=utc_now)
    finished_utc: str | None = None
    duration_s: float | None = None
    metrics: dict[str, Any] = field(default_factory=dict)
    warnings: int = 0
    error: dict[str, Any] | None = None


class RunContext:
    def __init__(self, run_id: str, run_dir: Path, *, mode: str, config_sha256: str | None,
                 commit: str | None, console: TextIO | None = sys.stderr,
                 console_level: str = "INFO"):
        if not RUN_ID_PATTERN.match(run_id):
            raise ValueError(f"invalid run id {run_id!r}: use letters, digits, '.', '_' or '-'")
        self.run_id = run_id
        self.run_dir = run_dir
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = run_dir / "logs.jsonl"
        self.meta_path = run_dir / "run.json"
        self._log = self.log_path.open("w", encoding="utf-8")  # a re-run replaces, like run.json
        self.warnings_by_event: dict[str, int] = {}
        self._console = console
        self._console_level = LEVELS[console_level]
        self.current_step: StepRecord | None = None
        self.meta: dict[str, Any] = {
            "run_id": run_id,
            "mode": mode,
            "status": "running",
            "started_utc": utc_now(),
            "finished_utc": None,
            "git_commit": commit,
            "config_sha256": config_sha256,
            "steps": [],
        }
        self._write_meta()

    # ------------------------------------------------------------ logging

    def log(self, level: str, event: str, **fields: Any) -> None:
        step = self.current_step.name if self.current_step else None
        record = {"ts": utc_now(), "level": level, "run_id": self.run_id, "step": step,
                  "event": event, **fields}
        self._log.write(json.dumps(record, default=str) + "\n")
        self._log.flush()
        if level == "WARNING":
            self.warnings_by_event[event] = self.warnings_by_event.get(event, 0) + 1
            if self.current_step:
                self.current_step.warnings += 1
        if self._console and LEVELS[level] >= self._console_level:
            extras = " ".join(f"{k}={v}" for k, v in fields.items())
            print(f"{record['ts']} {level:<7} [{step or '-'}] {event} {extras}".rstrip(),
                  file=self._console)

    def info(self, event: str, **fields: Any) -> None:
        self.log("INFO", event, **fields)

    def warning(self, event: str, **fields: Any) -> None:
        self.log("WARNING", event, **fields)

    def error(self, event: str, **fields: Any) -> None:
        self.log("ERROR", event, **fields)

    # ------------------------------------------------------------ steps

    @contextmanager
    def step(self, name: str) -> Iterator[StepRecord]:
        record = StepRecord(name)
        self.current_step = record
        self.meta["steps"].append(record)
        self.info("step_started")
        start = time.perf_counter()
        try:
            yield record
            record.status = "success"
        except BaseException as exc:  # includes Ctrl-C, so run.json never stays "running"
            record.status = "failed"
            if getattr(exc, "metrics", None):
                record.metrics = exc.metrics
            default_code = "interrupted" if isinstance(exc, KeyboardInterrupt) else "unhandled_exception"
            record.error = {
                "type": type(exc).__name__,
                "code": getattr(exc, "code", default_code),
                "message": str(exc)[:2000],
                "traceback_tail": traceback.format_exc().splitlines()[-6:],
            }
            self.error("step_failed", error_type=type(exc).__name__,
                       code=record.error["code"], message=str(exc)[:500])
            raise
        finally:
            record.finished_utc = utc_now()
            record.duration_s = round(time.perf_counter() - start, 3)
            if record.status == "success":
                self.info("step_finished", duration_s=record.duration_s, **record.metrics)
            self.current_step = None
            self._write_meta()

    def skip(self, name: str, reason: str) -> None:
        self.meta["steps"].append(StepRecord(name, status="skipped", finished_utc=utc_now(),
                                             error={"code": "skipped", "message": reason}))
        self._write_meta()

    def finish(self) -> dict[str, Any]:
        statuses = [s.status for s in self.meta["steps"]]
        self.meta["status"] = "failed" if "failed" in statuses else "success"
        self.meta["finished_utc"] = utc_now()
        self.meta["warnings_total"] = sum(self.warnings_by_event.values())
        self.meta["warnings_by_event"] = dict(sorted(self.warnings_by_event.items()))
        self.info("run_finished", status=self.meta["status"], warnings_total=self.meta["warnings_total"])
        self._write_meta()
        self._log.close()
        return self.metadata()

    # ------------------------------------------------------------ metadata

    def metadata(self) -> dict[str, Any]:
        meta = dict(self.meta)
        meta["steps"] = [vars(s).copy() for s in self.meta["steps"]]
        return meta

    def _write_meta(self) -> None:
        tmp = self.meta_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.metadata(), indent=2, default=str), encoding="utf-8")
        tmp.replace(self.meta_path)
