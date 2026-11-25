"""PROTECTED: the fixed tuning / validation split of the development cases.

    uv run python -m oncall.harness.splits --write    # once, before any prompt work
    uv run python -m oncall.harness.splits --check

Prompts are iterated on the tuning set only. The validation set is run with whatever prompt
the tuning set produced, and the two are reported separately. The split is stratified by
failure type (and, for retrieval drops, by severity) and drawn with a fixed seed, so it can be
regenerated and compared with the committed file. Only load_cases("dev") is used: the
held-out directory is never opened here.
"""

from __future__ import annotations

import argparse
import random
import sys
import tomllib
from collections import defaultdict
from pathlib import Path

from oncall.config import REPO_ROOT
from oncall.harness.cases import Case, load_cases

SPLIT_FILE = Path("harness") / "splits" / "dev.toml"
SEED = 20261125
SPLITS = ("tuning", "validation")


def stratum(case: Case) -> str:
    return f"{case.category}/{case.severity}" if case.severity else case.category


def generate(cases: list[Case], seed: int = SEED) -> dict[str, list[str]]:
    """Half of each stratum (rounded down) goes to tuning, the rest to validation."""
    groups: dict[str, list[str]] = defaultdict(list)
    for c in cases:
        groups[stratum(c)].append(c.id)
    rng = random.Random(seed)
    out: dict[str, list[str]] = {s: [] for s in SPLITS}
    for key in sorted(groups):
        ids = sorted(groups[key])
        rng.shuffle(ids)
        half = len(ids) // 2
        out["tuning"] += sorted(ids[:half])
        out["validation"] += sorted(ids[half:])
    return {s: sorted(v) for s, v in out.items()}


def render(split: dict[str, list[str]], seed: int = SEED) -> str:
    lines = [
        "# PROTECTED and frozen: the development-case split for prompt work (see src/oncall/harness/splits.py).",
        "# Prompts are tuned on [tuning] only; [validation] is reported separately.",
        f"seed = {seed}",
        "",
    ]
    for name in SPLITS:
        lines.append(f"[{name}]")
        lines.append("cases = [")
        lines += [f'    "{cid}",' for cid in split[name]]
        lines.append("]")
        lines.append("")
    return "\n".join(lines)


def load_split(root: Path = REPO_ROOT) -> dict[str, list[str]]:
    raw = tomllib.loads((root / SPLIT_FILE).read_text(encoding="utf-8"))
    return {name: list(raw[name]["cases"]) for name in SPLITS}


def cases_for(split_name: str, root: Path = REPO_ROOT) -> list[Case]:
    if split_name not in SPLITS:
        raise ValueError(f"unknown split {split_name!r}; expected one of {SPLITS}")
    ids = load_split(root)[split_name]
    by_id = {c.id: c for c in load_cases("dev", root)}
    missing = [i for i in ids if i not in by_id]
    if missing:
        raise ValueError(f"split names cases that are not development cases: {missing}")
    return [by_id[i] for i in ids]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    split = generate(load_cases("dev"))
    path = REPO_ROOT / SPLIT_FILE
    if args.write:
        if path.exists():
            raise SystemExit(f"refusing: {SPLIT_FILE} already exists and is frozen")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render(split), encoding="utf-8", newline="\n")
        print(f"wrote {SPLIT_FILE}: " + ", ".join(f"{k} {len(v)}" for k, v in split.items()))
        return 0
    same = load_split() == split
    print("split matches its seed" if same else "split differs from generate(seed)")
    return 0 if same else 1


if __name__ == "__main__":
    sys.exit(main())
