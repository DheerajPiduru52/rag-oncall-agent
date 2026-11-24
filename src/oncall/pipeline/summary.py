"""Render a run.json as a short Markdown table (used for the GitHub Actions job summary).

    uv run python -m oncall.pipeline.summary data/runs/<run_id>/run.json >> "$GITHUB_STEP_SUMMARY"
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


def render(meta: dict[str, Any]) -> str:
    lines = [
        f"### Pipeline run `{meta['run_id']}`: **{meta['status']}**",
        "",
        f"mode `{meta['mode']}`, commit `{(meta.get('git_commit') or '')[:7]}`, "
        f"warnings {meta.get('warnings_total', 0)}",
        "",
        "| step | status | seconds | note |",
        "|---|---|---:|---|",
    ]
    for s in meta["steps"]:
        note = ""
        if s.get("error"):
            note = f"`{s['error'].get('code')}` {s['error'].get('message', '')[:120]}"
        elif s["name"] == "checks" and "passed" in s.get("metrics", {}):
            r = s["metrics"]["measurements"]["retrieval"]
            note = (f"{s['metrics']['passed']} checks passed; golden hit@{r['k']} "
                    f"{r['hits']}/{r['queries']}, MRR {r['mrr']}")
        duration = "" if s.get("duration_s") is None else f"{s['duration_s']:.1f}"
        lines.append(f"| {s['name']} | {s['status']} | {duration} | {note} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    sys.stdout.write(render(json.loads(Path(args[0]).read_text(encoding="utf-8"))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
