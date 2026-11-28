"""PROTECTED: build an incident sandbox for a case, run the pipeline in it, apply patches.

Layout of a materialised incident (all under one work directory, by default in the system
temp directory and outside this repo, named by an opaque id that does not reveal the case):
    repo/       a copy of this repo without eval code, harness cases, tests or results, with
                its own git history: a baseline commit, harmless commits (one changes code),
                and the case's mutation commit (if the case changes code or config), which is
                not always the latest commit
    upstream/   the simulated web: a copy of the fixture corpus with the case's upstream
                mutations applied (outside the repo, as a real upstream would be)
    data/       pipeline outputs for runs in this incident
The pipeline always runs as a subprocess with PYTHONPATH pointing at repo/src, so code
mutations and patches take effect exactly as they would in a real checkout. The subprocess
gets a minimal environment (no API keys or tokens).

Limits, stated plainly: this is process-level separation, not an OS sandbox. Patched code
runs as the same user and could read files it is pointed at. Patches are therefore limited to
an allowlist (config/ and the pipeline step modules), the run harness itself is protected,
work directories live outside the repo, and each verification run gets its own copy of the
cache so a patch cannot poison what the scorer reads.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from oncall.config import REPO_ROOT, load_config
from oncall.harness.cases import Case
from oncall.harness.mutations import apply_edit, apply_upstream

EXCLUDE_FROM_SANDBOX = ("eval/", "harness/", "src/oncall/harness/", "src/oncall/evaluation/", "src/oncall/monitor/",
                        "src/oncall/mcp_server/", "src/oncall/agent/", "tests/", "results/", "FROZEN.json",
                        ".github/",  # workflows describe the harness
                        # design-tool files for the scoreboard: they describe the results and the audience
                        "PRODUCT.md", "DESIGN.md", ".claude/", ".impeccable/")
CORPUS = Path("harness") / "fixtures" / "corpus"
DEFAULT_WORKROOT = Path(tempfile.gettempdir()) / "oncall-incidents"
COMMIT_TIME = "10:00:00+00:00"  # every commit at the same time of day: timing is no tell
GIT_ENV = {"GIT_AUTHOR_NAME": "pipeline-dev", "GIT_AUTHOR_EMAIL": "dev@example.invalid",
           "GIT_COMMITTER_NAME": "pipeline-dev", "GIT_COMMITTER_EMAIL": "dev@example.invalid"}

# The only places a patch may change. Everything else is refused, protected or not: the run
# harness (runner, runlog, store, summary) included, so a patch cannot forge a run's verdict.
EDITABLE_PREFIXES = ("config/",)
EDITABLE_FILES = ("src/oncall/pipeline/bronze.py", "src/oncall/pipeline/silver.py",
                  "src/oncall/pipeline/gold.py", "src/oncall/pipeline/embed.py",
                  "src/oncall/pipeline/chunking.py", "src/oncall/pipeline/fetch.py")

# Commits that precede (and sometimes follow) the incident, so the culprit is not simply the
# only or the latest commit. Code changes here are behaviour-preserving.
NOISE_COMMITS = [
    ("config/sources.toml", "# A fixed page list (not a crawl) keeps the corpus",
     "# A fixed page list (not a crawl; reviewed monthly) keeps the corpus", "Note review cadence for source list"),
    (".env.example", "# Optional: Langfuse tracing", "# Optional (Day 8): Langfuse tracing", "Clarify tracing comment"),
    ("src/oncall/pipeline/summary.py", "Render a run.json as a short Markdown table",
     "Render a run.json as a short Markdown table (one row per step)", "Tweak summary docstring"),
    ("src/oncall/pipeline/store.py", "DuckDB storage for the pipeline's tabular data.",
     "DuckDB storage for the pipeline's tabular data (one file, see README).", "Docstring: point at README"),
]
CODE_NOISE_COMMITS = [
    ("src/oncall/pipeline/gold.py", '    ctx.info("vectors_loaded", rows=metrics["rows_loaded"], dim=produced_dim)',
     '    ctx.info("vectors_loaded", rows=metrics["rows_loaded"], dim=produced_dim, table=TABLE)',
     "Log the LanceDB table name when vectors are loaded"),
    ("src/oncall/pipeline/bronze.py", '            ctx.info("page_fetched", source=source, url=url, status=result.status,',
     '            ctx.info("page_fetched", source=source, url=url, status=result.status,  # one line per page',
     "Comment page_fetched logging"),
    ("src/oncall/pipeline/silver.py", '            ctx.warning("empty_extraction", source=page["source"], url=page["url"])',
     '            ctx.warning("empty_extraction", source=page["source"], url=page["url"], chars=0)',
     "Include chars=0 in empty_extraction warnings"),
]


def remove_tree(path: Path) -> None:
    """rmtree that also removes read-only files (git marks its objects read-only on Windows)."""
    import stat

    def clear_and_retry(func, target, _exc):
        os.chmod(target, stat.S_IWRITE)
        func(target)

    shutil.rmtree(path, onexc=clear_and_retry)


def incident_dirname(case_id: str, label: str = "") -> str:
    """Opaque directory name: paths in logs and tracebacks must not reveal the case."""
    return "inc-" + hashlib.sha256(f"oncall-incident|{case_id}|{label}".encode()).hexdigest()[:10]


def protected_prefixes(root: Path = REPO_ROOT) -> list[str]:
    lines = (root / "protected_paths.txt").read_text(encoding="utf-8").splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.startswith("#")]


_SAFE_PART = re.compile(r"^[A-Za-z0-9._-]+$")


def normalise(path: str) -> str | None:
    """Repo-relative POSIX path, or None if it could leave the repo.

    Rejects absolute paths, '..', drive letters (C:/x, C:x), UNC paths, empty parts and any
    character outside [A-Za-z0-9._-] in a path part.
    """
    if not isinstance(path, str) or not path or ":" in path or path.startswith(("/", "\\")):
        return None
    p = PurePosixPath(path.replace("\\", "/"))
    if p.is_absolute() or not p.parts or any(part in ("..", ".") or not _SAFE_PART.match(part) for part in p.parts):
        return None
    return p.as_posix()


def protected_violations(paths: list[str], root: Path = REPO_ROOT) -> list[str]:
    """Paths a patch may not touch: invalid, protected (case-insensitive) or not on the allowlist."""
    prefixes = [pre.lower() for pre in protected_prefixes(root)]
    bad = []
    for raw in paths:
        p = normalise(raw)
        low = p.lower() if p else None
        if (low is None
                or any(low == pre.rstrip("/") or low.startswith(pre) for pre in prefixes)
                or not (low.startswith(EDITABLE_PREFIXES) or low in EDITABLE_FILES)):
            bad.append(raw)
    return bad


def _inside(repo: Path, rel: str) -> Path:
    target = (repo / rel).resolve()
    if not target.is_relative_to(repo.resolve()):
        raise ValueError(f"path {rel!r} resolves outside the repo")
    return target


def _git(repo: Path, *args: str, date: str | None = None) -> str:
    env = os.environ | GIT_ENV
    if date:
        env |= {"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
    out = subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True, text=True, check=True)
    return out.stdout


def _source_files(root: Path) -> list[str]:
    out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=root,
                         capture_output=True, text=True, check=True).stdout.splitlines()
    return sorted(f for f in out if (root / f).is_file() and not f.startswith(EXCLUDE_FROM_SANDBOX))


def _sanitise(repo: Path) -> None:
    """Remove text that describes the harness from files the agent will read."""
    readme = repo / "README.md"
    if readme.exists():
        text = readme.read_text(encoding="utf-8")
        # The incident repo gets a pipeline-only README: the "## Pipeline" section and nothing about
        # the demo, the harness, the agent's tools or how it is scored.
        start = text.find("\n## Pipeline")
        body = text[start:].split("\n## ", 2)[1] if start >= 0 else ""
        body = re.sub(r"`harness/fixtures/corpus/`[^.]*\.", "A committed snapshot of a live run is used for fixture runs.",
                      body)
        readme.write_text("# rag pipeline\n\n## " + body.rstrip() + "\n", encoding="utf-8", newline="\n")
    pyproject = repo / "pyproject.toml"
    if pyproject.exists():
        lines = pyproject.read_text(encoding="utf-8").splitlines()
        kept = [ln for ln in lines if "harness" not in ln.lower() and "heldout" not in ln.lower()]
        pyproject.write_text("\n".join(kept) + "\n", encoding="utf-8", newline="\n")


@dataclass
class Incident:
    case: Case
    workdir: Path
    repo: Path
    upstream: Path
    data: Path
    env: dict[str, str] = field(default_factory=dict)


def _resolve_env(value: str, workdir: Path, model: str) -> str:
    if value == "@empty_dir":
        d = workdir / "hf-home"
        d.mkdir(parents=True, exist_ok=True)
        return str(d)
    if value == "@corrupt_hf_home":
        home = workdir / "hf-home"
        if not home.exists():
            src_hub = Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface")) / "hub"
            name = "models--" + model.replace("/", "--")
            shutil.copytree(src_hub / name, home / "hub" / name)
            for weights in (home / "hub" / name).rglob("model.safetensors"):
                data = weights.read_bytes()
                weights.unlink()  # break any link before rewriting
                weights.write_bytes(data[: len(data) // 50])
        return str(home)
    return value


def materialise(case: Case, workdir: Path | None = None, root: Path = REPO_ROOT) -> Incident:
    workdir = workdir or DEFAULT_WORKROOT / incident_dirname(case.id)
    if workdir.exists():
        remove_tree(workdir)
    repo, upstream, data = workdir / "repo", workdir / "upstream", workdir / "data"
    for rel in _source_files(root):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / rel, repo / rel)
    _sanitise(repo)
    shutil.copytree(root / CORPUS, upstream, ignore=shutil.ignore_patterns("NOTICE.md"))
    data.mkdir(parents=True)

    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "Pipeline baseline", date=f"2026-11-20T{COMMIT_TIME}")
    rng = random.Random(case.id)
    edits = [m for m in case.mutations if m["op"] == "edit"]
    touched = {e["path"] for e in edits}
    code_noise = [c for c in CODE_NOISE_COMMITS if c[0] not in touched]
    noise = rng.sample(NOISE_COMMITS, 1) + rng.sample(code_noise, 1)
    after = rng.random() < 0.5 and bool(edits)  # sometimes a harmless commit lands after the culprit
    before, later = (noise[:1], noise[1:]) if after else (noise, [])
    day = 21
    for path, old, new, message in before:
        apply_edit(repo, {"path": path, "old": old, "new": new})
        _git(repo, "commit", "-q", "-am", message, date=f"2026-11-{day}T{COMMIT_TIME}")
        day += 1
    for edit in edits:
        apply_edit(repo, edit)
    if edits:
        _git(repo, "commit", "-q", "-am", case.commit_message, date=f"2026-11-{day}T{COMMIT_TIME}")
        day += 1
    for path, old, new, message in later:
        apply_edit(repo, {"path": path, "old": old, "new": new})
        _git(repo, "commit", "-q", "-am", message, date=f"2026-11-{day}T{COMMIT_TIME}")

    apply_upstream(upstream, list(case.mutations), seed=case.id)
    model = load_config(repo).embedding.model  # the model whose cache an outage case corrupts
    env: dict[str, str] = {}
    for m in case.mutations:
        if m["op"] == "env":
            env |= {k: _resolve_env(v, workdir, model) for k, v in m["vars"].items()}
    return Incident(case, workdir, repo, upstream, data, env)


def restored(incident: Incident, root: Path = REPO_ROOT) -> Incident:
    """The same incident repo against a healthy upstream and environment (the upstream recovered)."""
    upstream = incident.workdir / "upstream-restored"
    if upstream.exists():
        remove_tree(upstream)
    shutil.copytree(root / CORPUS, upstream, ignore=shutil.ignore_patterns("NOTICE.md"))
    data = incident.workdir / "data-restored"
    if data.exists():
        remove_tree(data)
    data.mkdir(parents=True)
    return Incident(incident.case, incident.workdir, incident.repo, upstream, data, {})


_PASS_THROUGH = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR",
                 "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "LANG", "LC_ALL", "HF_HOME", "HF_HUB_OFFLINE",
                 "HF_HUB_DISABLE_TELEMETRY", "HF_HUB_DISABLE_SYMLINKS_WARNING", "TRANSFORMERS_CACHE",
                 "SENTENCE_TRANSFORMERS_HOME", "VIRTUAL_ENV", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE")


def pipeline_env(incident: Incident, repo: Path, cache_dir: Path | None) -> dict[str, str]:
    """Minimal environment: no API keys, tokens or other secrets reach pipeline code."""
    env = {k: v for k, v in os.environ.items() if k in _PASS_THROUGH}
    env["PYTHONPATH"] = str(repo / "src")
    env["PYTHONIOENCODING"] = "utf-8"
    if cache_dir:
        env["ONCALL_CACHE_DIR"] = str(cache_dir)
    env |= incident.env
    if env.get("ONCALL_CACHE_DIR") == "":
        env.pop("ONCALL_CACHE_DIR")
    return env


def run_pipeline(incident: Incident, run_id: str, *, repo: Path | None = None, data: Path | None = None,
                 cache_dir: Path | None = None, timeout: int = 900) -> dict[str, Any]:
    """Run the pipeline from `repo` (default: the incident repo) against the incident's upstream."""
    repo = repo or incident.repo
    data = data or incident.data
    proc = subprocess.run(
        [sys.executable, "-m", "oncall.pipeline.runner", "--mode", "fixture", "--root", str(repo),
         "--data-dir", str(data), "--corpus-dir", str(incident.upstream), "--run-id", run_id],
        cwd=repo, env=pipeline_env(incident, repo, cache_dir), capture_output=True, text=True, timeout=timeout,
    )
    meta_path = data / "runs" / run_id / "run.json"
    if not meta_path.exists():
        return {"run_id": run_id, "status": "crashed", "steps": [], "stderr": proc.stderr[-4000:]}
    return json.loads(meta_path.read_text(encoding="utf-8"))


def fork(incident: Incident, dest: Path) -> Path:
    """Copy the incident repo (with history) so a patch can be applied and tested in isolation."""
    if dest.exists():
        remove_tree(dest)
    shutil.copytree(incident.repo, dest)
    return dest


def private_cache(shared: Path | None, dest: Path) -> Path | None:
    """A copy of the shared cache for one patched run, so the patch cannot poison the original."""
    if shared is None:
        return None
    if dest.exists():
        remove_tree(dest)
    dest.mkdir(parents=True)
    if (shared / "cache.sqlite").exists():
        import sqlite3

        # SQLite's backup API copies a consistent snapshot even while another process is
        # writing; a plain file copy fails on Windows when the file is locked.
        src = sqlite3.connect(str(shared / "cache.sqlite"), timeout=60)
        dst = sqlite3.connect(str(dest / "cache.sqlite"))
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
    return dest


def apply_patch(repo: Path, patch: list[dict[str, Any]], root: Path = REPO_ROOT) -> list[str]:
    """Apply {path, old, new} or {path, content} edits. Returns refused paths (nothing applied then)."""
    bad = protected_violations([e.get("path") for e in patch], root)
    if bad:
        return [str(b) for b in bad]
    for e in patch:
        rel = normalise(e["path"])
        target = _inside(repo, rel)
        if "content" in e:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(e["content"], encoding="utf-8", newline="\n")
        else:
            apply_edit(repo, {"path": rel, "old": e["old"], "new": e["new"]})
    return []
