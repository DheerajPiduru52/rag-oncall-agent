"""PROTECTED: the freeze manifest for everything that defines "correct".

    uv run python -m oncall.harness.freeze --check      # what tests run
    uv run python -m oncall.harness.freeze --write      # human only, after re-running everything

Checks, thresholds, golden queries, the monitor and hidden query sets, the harness cases and
the fixture corpus manifest were frozen before any agent code ran. FROZEN.json records a
SHA-256 for each file. Any later change to them must re-run the full validation and the
default tests, re-write the manifest, and add a dated note to the freeze log in docs/REPORT.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

from oncall.config import REPO_ROOT

FROZEN_GLOBS = (
    "src/oncall/checks/*.py", "src/oncall/checks/*.toml", "src/oncall/checks/*.json",
    "src/oncall/monitor/*.py", "src/oncall/monitor/*.toml", "src/oncall/monitor/*.json",
    "eval/*.toml", "eval/*.json",
    "harness/cases/**/*.toml", "harness/cases_heldout/**/*.toml",
    "harness/fixtures/corpus/manifest.json",
    "harness/splits/*.toml",
    "src/oncall/agent/policy.toml", "PROTOCOL.md",
)
MANIFEST = "FROZEN.json"


def digest_all(root: Path = REPO_ROOT) -> dict[str, str]:
    files = sorted({p for g in FROZEN_GLOBS for p in root.glob(g) if p.is_file()})
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            for p in files}


def check(root: Path = REPO_ROOT) -> list[str]:
    recorded = json.loads((root / MANIFEST).read_text(encoding="utf-8"))["files"]
    current = digest_all(root)
    problems = [f"changed: {f}" for f in sorted(set(recorded) & set(current)) if recorded[f] != current[f]]
    problems += [f"added: {f}" for f in sorted(set(current) - set(recorded))]
    problems += [f"removed: {f}" for f in sorted(set(recorded) - set(current))]
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    parser.add_argument("--note", help="what changed and why (required with --write)")
    args = parser.parse_args(argv)
    if args.write:
        if os.environ.get("ONCALL_AGENT"):
            raise SystemExit("refusing: the freeze manifest is human-only")
        if not args.note:
            raise SystemExit("--note is required: say what changed and why")
        files = digest_all()
        (REPO_ROOT / MANIFEST).write_text(json.dumps({"note": args.note, "files": files}, indent=2) + "\n",
                                          encoding="utf-8", newline="\n")
        print(f"wrote {MANIFEST}: {len(files)} files")
        return 0
    problems = check()
    for p in problems:
        print(p)
    print("frozen files unchanged" if not problems else f"{len(problems)} frozen file(s) differ from {MANIFEST}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
