"""PROTECTED: turn a case into an incident the agent can work on, and build its alert.

prepare_incident() materialises the case, runs the pipeline once ("incident" run) and writes
<workdir>/incident.json, which the MCP server reads. Nothing in incident.json or the alert
names the case, its category, its severity or its reference fix: the alert is built only from
what the run itself recorded, routed as:

    a step failed (other than failing health checks) -> the run failure only
    health checks failed                             -> the failed checks
    checks passed, retrieval monitor below its floor -> the monitor drop (aggregate only)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from oncall import monitor
from oncall.config import REPO_ROOT
from oncall.evaluation.verify import embedder_for
from oncall.harness.cases import Case
from oncall.harness.sandbox import DEFAULT_WORKROOT, Incident, incident_dirname, materialise, run_pipeline
from oncall.pipeline.runlog import utc_now

INCIDENT_RUN = "incident"


def build_alert(meta: dict[str, Any], monitor_alert: dict[str, Any] | None) -> dict[str, Any]:
    run_id = meta.get("run_id")
    failed = next((s for s in meta.get("steps", []) if s["status"] == "failed"), None)
    if meta.get("status") == "crashed":
        return {"kind": "run_failed", "run_id": run_id, "failed_step": None, "error_code": "crashed",
                "message": "the pipeline process exited without writing run metadata"}
    if failed and not (failed["name"] == "checks" and failed["error"]["code"] == "health_check_failed"):
        return {"kind": "run_failed", "run_id": run_id, "failed_step": failed["name"],
                "error_code": failed["error"]["code"], "message": failed["error"]["message"][:500]}
    if failed:
        results = failed.get("metrics", {}).get("results", [])
        return {"kind": "checks_failed", "run_id": run_id,
                "failed_checks": [{k: r[k] for k in ("check", "scope", "value", "op", "threshold")}
                                  for r in results if not r["passed"]]}
    if monitor_alert and monitor_alert.get("alert"):
        return {"kind": "retrieval_monitor_drop", "run_id": run_id, "monitor": {
            "score": monitor_alert["score"], "baseline": monitor_alert["baseline"], "floor": monitor_alert["floor"]}}
    return {"kind": "none", "run_id": run_id}


def prepare_incident(case: Case, workroot: Path = DEFAULT_WORKROOT, cache_dir: Path | None = None) -> Path:
    incident = materialise(case, workroot / incident_dirname(case.id))
    meta = run_pipeline(incident, INCIDENT_RUN, cache_dir=cache_dir)
    monitor_alert = None
    if meta.get("status") == "success":
        monitor_alert = monitor.alert_for_run(REPO_ROOT, embedder_for(incident.repo), incident.data, INCIDENT_RUN)
    doc = {
        "created_utc": utc_now(),
        "incident_run_id": INCIDENT_RUN,
        "repo": "repo", "data": "data", "upstream": "upstream",
        "env": incident.env,
        "cache_dir": str(cache_dir) if cache_dir else None,
        "alert": build_alert(meta, monitor_alert),
    }
    (incident.workdir / "incident.json").write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return incident.workdir


def load_incident(workdir: Path, case: Case | None = None) -> tuple[dict[str, Any], Incident]:
    """For the MCP server: the incident document and an Incident (the case is not needed)."""
    doc = json.loads((workdir / "incident.json").read_text(encoding="utf-8"))
    inc = Incident(case, workdir, workdir / doc["repo"], workdir / doc["upstream"], workdir / doc["data"],  # type: ignore[arg-type]
                   dict(doc.get("env") or {}))
    return doc, inc
