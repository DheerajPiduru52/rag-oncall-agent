"""Live trial: replay a failed daily run inside an incident sandbox (live-only code).

The frozen harness builds an incident's simulated web from the committed fixture corpus. A real
daily failure usually comes from the live web (a page changed, a host went down), so it would not
reproduce there. This module, which the harness never imports, does two things:

    uv run python -m oncall.live.replay capture --run-id <id> --data-dir data --out capture

1. capture: after a failed daily run, writes the pages that run actually fetched, and the fetch
   errors it actually got, as a corpus the sandbox's fixture fetcher can serve:
   - a page fetched in the run: its raw bytes, unmodified;
   - a page whose fetch failed: no body, with simulate_status / simulate_error set to what the
     run recorded (status 0 means no HTTP response at all);
   - a configured page the run never reached (it stopped before fetching it): the committed
     fixture copy, marked as such in capture.json.
2. build_incident: materialises an incident from main (no case, no mutation) and replaces its
   simulated web with the captured corpus, then runs the incident run exactly as the harness does.

Limits, stated plainly: the incident repo has the harness's synthetic git history, not this
repository's, so a real culprit commit on main is not shown to the agent as a commit; the repo's
content is main's. A failure that depends on the runner's environment (for example a model
download) does not reproduce, and then the incident's alert is "none" and the agent is not run.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any

from oncall.config import REPO_ROOT, load_config

FIXTURE = Path("harness") / "fixtures" / "corpus"


def _slug(url: str) -> str:
    from oncall.pipeline.bronze import slug
    return slug(url)


def capture(*, data_dir: Path, run_id: str, out: Path, root: Path = REPO_ROOT) -> dict[str, Any]:
    from oncall.pipeline.store import Store

    with Store(data_dir / "pipeline.duckdb") as store:
        rows = store.query("SELECT source, url, final_url, http_status, ok, raw_path, error, attempts "
                           "FROM bronze_pages WHERE run_id = ? ORDER BY source, url", [run_id])
    fetched = {r["url"]: r for r in rows}
    fixture = json.loads((root / FIXTURE / "manifest.json").read_text(encoding="utf-8"))
    fixture_pages = {p["url"]: p for p in fixture["pages"]}
    corpus = out / "corpus"
    if corpus.exists():
        shutil.rmtree(corpus)
    corpus.mkdir(parents=True)
    pages, failed, not_fetched = [], [], []
    for source in load_config(root).sources:
        for url in source.urls():
            row = fetched.get(url)
            rel = Path(source.name) / _slug(url)
            if row is not None and row["ok"]:
                (corpus / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(row["raw_path"], corpus / rel)
                pages.append({"source": source.name, "url": url, "final_url": row["final_url"],
                              "path": rel.as_posix(), "origin": "fetched"})
            elif row is not None:
                status = row["http_status"] or 0
                error = row["error"] or (f"HTTP {status}" if status else "no response")
                pages.append({"source": source.name, "url": url, "final_url": None, "path": rel.as_posix(),
                              "simulate_status": status, "simulate_error": error, "origin": "failed"})
                failed.append({"url": url, "status": status, "error": error[:300], "attempts": row["attempts"]})
            else:
                page = fixture_pages.get(url)
                if page is None:  # not in the fixture either: served as missing, like any unknown URL
                    not_fetched.append({"url": url, "fixture_copy": False})
                    continue
                (corpus / page["path"]).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(root / FIXTURE / page["path"], corpus / page["path"])
                pages.append({k: page[k] for k in ("source", "url", "final_url", "path")} | {"origin": "fixture"})
                not_fetched.append({"url": url, "fixture_copy": True})
    manifest = {"captured_from_run": run_id, "transform": "none (live trial replay)", "pages": pages}
    (corpus / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8", newline="\n")
    summary = {"run_id": run_id, "pages": len(pages), "fetched_ok": sum(p["origin"] == "fetched" for p in pages),
               "failed": failed, "not_fetched": not_fetched}
    (out / "capture.json").write_text(json.dumps(summary, indent=1), encoding="utf-8", newline="\n")
    return summary


def build_incident(capture_dir: Path, label: str, workroot: Path, cache_dir: Path | None) -> Path:
    """An incident from main whose simulated web is the captured corpus; returns its work directory."""
    from oncall import monitor
    from oncall.evaluation.verify import embedder_for
    from oncall.harness.cases import Case
    from oncall.harness.incident import INCIDENT_RUN, build_alert
    from oncall.harness.sandbox import incident_dirname, materialise, remove_tree, run_pipeline
    from oncall.pipeline.runlog import utc_now

    case = Case(id=f"live-{label}", category="", action="fix", summary="", mutations=(), commit_message=None,
                reference_fix=(), expect_broken={}, verify={})
    incident = materialise(case, workroot / incident_dirname(case.id))
    remove_tree(incident.upstream)
    shutil.copytree(capture_dir / "corpus", incident.upstream)
    meta = run_pipeline(incident, INCIDENT_RUN, cache_dir=cache_dir)
    monitor_alert = None
    if meta.get("status") == "success":
        monitor_alert = monitor.alert_for_run(REPO_ROOT, embedder_for(incident.repo), incident.data, INCIDENT_RUN)
    doc = {"created_utc": utc_now(), "incident_run_id": INCIDENT_RUN, "repo": "repo", "data": "data",
           "upstream": "upstream", "env": incident.env, "cache_dir": str(cache_dir) if cache_dir else None,
           "alert": build_alert(meta, monitor_alert)}
    (incident.workdir / "incident.json").write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return incident.workdir


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("capture")
    c.add_argument("--run-id", required=True)
    c.add_argument("--data-dir", type=Path, default=REPO_ROOT / "data")
    c.add_argument("--out", type=Path, required=True)
    args = p.parse_args(argv)
    summary = capture(data_dir=args.data_dir, run_id=args.run_id, out=args.out)
    print(json.dumps({k: (len(v) if isinstance(v, list) else v) for k, v in summary.items()}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
