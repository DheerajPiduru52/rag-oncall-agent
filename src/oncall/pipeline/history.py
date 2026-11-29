"""The daily pipeline's run history: one JSON line per Actions run in results/pipeline/history.jsonl.

    uv run python -m oncall.pipeline.history append --run-json data/runs/<id>/run.json \
        --actions-run-id <id> --event schedule --commit <sha> \
        --pipeline-step success --summary-step success --job success

Two outcomes are kept apart on purpose:
- pipeline: the pipeline's own result, from its run record (success or failed), or "not run";
- job: the GitHub Actions job result.
They differ when something around the pipeline failed (setup, or the job summary before it was made
non-fatal), and then `cause` says why. A reporting failure is recorded in `summary_step`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from oncall.config import REPO_ROOT

HISTORY = REPO_ROOT / "results" / "pipeline" / "history.jsonl"


def checks_of(meta: dict[str, Any] | None) -> tuple[int | None, int | None]:
    step = next((s for s in (meta or {}).get("steps", []) if s.get("name") == "checks"), None)
    m = (step or {}).get("metrics") or {}
    if "passed" not in m:
        return None, None
    return m["passed"], m["passed"] + m.get("failed", 0)


def entry(meta: dict[str, Any] | None, *, actions_run_id: str, event: str, commit: str, pipeline_step: str,
          summary_step: str | None, job: str, started_utc: str | None = None, cause: str | None = None,
          cause_prefix: str | None = None, fallback_started_utc: str | None = None) -> dict:
    pipeline = (meta or {}).get("status") or ("not run" if pipeline_step in ("skipped", "", None) else "failed")
    passed, total = checks_of(meta)
    if cause is None:
        failed = next((s for s in (meta or {}).get("steps", []) if s.get("status") == "failed"), None)
        if failed:
            cause = f"step {failed['name']} failed: {(failed.get('error') or {}).get('code')}"
        elif pipeline == "not run":
            cause = "the job failed before the pipeline started"
        elif pipeline == "success" and job != "success":
            cause = "the pipeline succeeded; a step around it failed the job"
        elif summary_step == "failure":
            cause = "the job summary failed to render; the pipeline result is unaffected"
    if cause_prefix:  # e.g. a dry run that blocked a host on purpose: said first, in the same field
        cause = f"{cause_prefix}; {cause}" if cause else cause_prefix
    # With no run record (the job failed before the pipeline started), the run's creation time dates it.
    started = started_utc or (meta or {}).get("started_utc") or fallback_started_utc or ""
    return {"date": started[:10], "started_utc": started, "actions_run_id": str(actions_run_id), "event": event,
            "commit": commit[:7], "pipeline": pipeline, "checks_passed": passed, "checks_total": total,
            "summary_step": summary_step, "job": job, "cause": cause}


def read(path: Path = HISTORY) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def append(row: dict[str, Any], path: Path = HISTORY) -> bool:
    """Adds the row unless that Actions run is already recorded. Returns whether it was added."""
    rows = read(path)
    if any(r["actions_run_id"] == row["actions_run_id"] for r in rows):
        return False
    rows.append(row)
    rows.sort(key=lambda r: r["started_utc"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, sort_keys=False) + "\n" for r in rows), encoding="utf-8", newline="\n")
    return True


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("append")
    a.add_argument("--run-json", type=Path, help="the run record; may be missing")
    a.add_argument("--actions-run-id", required=True)
    a.add_argument("--event", required=True)
    a.add_argument("--commit", required=True)
    a.add_argument("--pipeline-step", default="")
    a.add_argument("--summary-step", default=None)
    a.add_argument("--job", required=True)
    a.add_argument("--started-utc", default=None)
    a.add_argument("--fallback-started-utc", default=None,
                   help="when the run record is missing: the Actions run's creation time")
    a.add_argument("--cause-prefix", default=None, help="said before the cause, e.g. for a forced dry-run failure")
    a.add_argument("--out", type=Path, default=HISTORY)
    args = p.parse_args(argv)
    meta = None
    if args.run_json and args.run_json.is_file():
        meta = json.loads(args.run_json.read_text(encoding="utf-8"))
    row = entry(meta, actions_run_id=args.actions_run_id, event=args.event, commit=args.commit,
                pipeline_step=args.pipeline_step, summary_step=args.summary_step or None, job=args.job,
                started_utc=args.started_utc, cause_prefix=args.cause_prefix or None,
                fallback_started_utc=args.fallback_started_utc or None)
    added = append(row, args.out)
    print(json.dumps(row), "(added)" if added else "(already recorded)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
