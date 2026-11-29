"""Live-mode demo: inject one failure on a demo branch, let the agent fix it, open a real pull request.

    uv run --env-file .env python -m oncall.live.demo_pr

The steps:
1. Creates the branch demo/live-<stamp> from origin/main on GitHub, with one commit that injects a
   failure (INJECTION: an embedding-dimension mismatch, a type from the tuning set, not a harness
   case).
2. Builds an incident sandbox from the same main plus the same commit, and runs the final agent
   (v6, frozen caps) on it.
3. Only if the report passed validation, its action is fix, and its patch run succeeded with every
   check passing, does it:
   - apply the patch to the branch demo/live-<stamp>-agent-fix;
   - write the description;
   - privacy-scan the description;
   - open a pull request into demo/live-<stamp>, never into main.
4. Records everything in results/demo/live-<stamp>/. This is not part of any metric.

Tokens:
- The model never receives a GitHub token. The prompts and tool results contain none.
- The MCP server never receives one either: its environment is built from an allowlist, and
  GH_TOKEN and GITHUB_TOKEN are also removed from this process while the agent runs.
- `gh` (with its own stored login) is called only after the session has ended.

The runner never merges, approves or closes a pull request. There is no code here that does.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from oncall.config import REPO_ROOT

# The injected failure, written once and used twice: as the commit on the GitHub demo branch,
# and as the edit the incident sandbox applies on top of the same main.
INJECTION = {"path": "config/pipeline.toml",
             "old": "dim = 384                  # vector width of the LanceDB table; must match the model's output",
             "new": "dim = 512                  # vector width of the LanceDB table"}
INJECTION_MESSAGE = "Update index settings"
DEMO_DIR = Path("results") / "demo"
TOKEN_VARS = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")


def sh(*args: str, cwd: Path = REPO_ROOT, env: dict[str, str] | None = None) -> str:
    return subprocess.run(list(args), cwd=cwd, capture_output=True, text=True, check=True, env=env).stdout.strip()


# ------------------------------------------------------------------ privacy scan of the description

def _strings(node: Any) -> list[str]:
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [s for v in node.values() for s in _strings(v)]
    if isinstance(node, list):
        return [s for v in node for s in _strings(v)]
    return []


def forbidden_texts(root: Path = REPO_ROOT) -> dict[str, list[str]]:
    """What must never appear in a pull request: case ids, query texts, harness paths, local details."""
    from oncall.harness.cases import load_cases
    queries = []
    for f in (root / "src" / "oncall" / "monitor" / "queries.toml", root / "eval" / "hidden_queries.toml"):
        # The query wording only: expected_url values are the public pages the pipeline fetches (listed
        # in config/pipeline.toml), which an outage report has every reason to name.
        queries += [s for s in _strings(tomllib.loads(f.read_text(encoding="utf-8")))
                    if len(s) >= 20 and not re.match(r"https?://", s)]
    local = [str(Path.home()), str(Path(tempfile.gettempdir()))]
    # A username is only a leak inside a path: on GitHub's servers it is "runner", an ordinary word.
    users = {Path.home().name, os.environ.get("USERNAME", ""), os.environ.get("USER", "")}
    host = re.sub(r"^https?://", "", os.environ.get("LLM_BASE_URL", "")).split("/")[0]
    secrets = [os.environ.get("LLM_API_KEY", ""), host]
    return {"case id": [c.id for c in load_cases("dev")],
            "query text": queries,
            "harness or eval path": ["harness/", "eval/", "src/oncall/monitor/", "hidden_queries", "FROZEN.json",
                                     "cases_heldout", "chunk-0"],
            "local detail": [x for x in local if len(x) >= 3],
            "local username": sorted(x for x in users if len(x) >= 3),
            "secret": [x for x in secrets if len(x) >= 6]}


EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
TOKEN = re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_-]{20,})\b")


def _present(item: str, text: str) -> bool:
    """Case-insensitive, and not inside a longer word ("eval/" is not found in "retrieval/")."""
    return re.search(r"(?<![A-Za-z0-9])" + re.escape(item), text, flags=re.I) is not None


def _in_path(name: str, text: str) -> bool:
    """A username after Users/ or home/, with either slash (C:\\Users\\name, /home/name, /Users/name)."""
    return re.search(r"(?:^|[\\/])(?:Users|home)[\\/]+" + re.escape(name) + r"(?![A-Za-z0-9._-])",
                     text, flags=re.I | re.M) is not None


def privacy_problems(text: str, forbidden: dict[str, list[str]]) -> list[str]:
    out = [f"{kind}: {item[:40]!r}" for kind, items in forbidden.items() for item in items
           if item and (_in_path(item, text) if kind == "local username" else _present(item, text))]
    out += [f"email address: {m!r}" for m in EMAIL.findall(text)]
    out += ["token-like string" for _ in TOKEN.findall(text)]
    return out


# ------------------------------------------------------------------ the description
#
# Everything here except the report's summary and quotes is runner text. The agent's text is
# inserted verbatim. Runner prose is one line per paragraph: GitHub shows each newline in a
# pull request description as a line break.

LABEL = "demo"
LINKS: dict[str, str] = {"README": "https://github.com/DheerajPiduru52/rag-oncall-agent#readme",
                         "Scoreboard": "https://dheerajpiduru52.github.io/rag-oncall-agent/"}

# What broke, in plain words, for each category the runner can open a pull request for (fix only).
PLAIN_BROKE = {
    "embedding_dimension_mismatch": "A settings change made the search index expect numbers of a different size "
                                    "than the model that turns text into numbers produces, so the pipeline stopped "
                                    "before it built the index.",
    "html_structure_change": "A change to how web pages are read made the pipeline pull the wrong text out of some "
                             "pages, so search got worse.",
    "chunking_config": "A change to how documents are cut into passages made search return the right page less "
                       "often.",
    "retrieval_quality_drop": "A change made search return the right page less often.",
}


def plural(n: int | None, word: str, many: str | None = None) -> str:
    if n is None:
        return f"unknown {many or word + 's'}"
    return f"{n:,} {word if n == 1 else (many or word + 's')}"


def _golden_settings() -> dict[str, Any]:
    from oncall.checks.health import load_golden
    return load_golden(REPO_ROOT)["settings"]


def _fmt_checks(c: dict[str, Any]) -> str:
    if "checks_total" not in c:
        return f"no check results ({c.get('note') or c.get('status')})"
    failed = [r for r in c["results"] if not r["passed"]]
    s = f"{c['checks_passed']:,} of {plural(c['checks_total'], 'health check')} passed"
    if failed:
        s += "; failed: " + ", ".join(f"{r['check']} ({r['scope']}: {r['value']} {r['op']} {r['threshold']})"
                                      for r in failed)
    return s


def _fmt_monitor(m: dict[str, Any]) -> str:
    if m.get("status") != "ok":
        return f"not scored ({m.get('reason', 'unavailable')})"
    sc, base, floor = m["score"], m["baseline"], m.get("floor") or {}
    return (f"{sc['hits']:,} of {sc['queries']:,} hits, MRR {sc['mrr']} (baseline {plural(base.get('hits'), 'hit')}, "
            f"MRR {base.get('mrr')}; alert below {plural(floor.get('hits_min'), 'hit')} or MRR {floor.get('mrr_min')})")


def _fmt_run(meta: dict[str, Any]) -> str:
    failed = next((s for s in meta.get("steps", []) if s["status"] == "failed"), None)
    if not failed:
        return f"status {meta.get('status')}"
    return f"status {meta.get('status')}: step `{failed['name']}` failed with `{failed['error']['code']}`"


def _diff_stats(diff: str) -> tuple[list[str], int, int]:
    """Files, added and removed lines; only lines inside hunks count (a removed "--" line is a line)."""
    files, plus, minus, in_hunk = [], 0, 0, False
    for ln in diff.splitlines():
        if ln.startswith("diff --git a/"):
            files.append(ln.split()[2][2:])
            in_hunk = False
        elif ln.startswith("@@"):
            in_hunk = True
        elif in_hunk and ln.startswith("+"):
            plus += 1
        elif in_hunk and ln.startswith("-"):
            minus += 1
    return files, plus, minus


def _patch_summary(diff: str) -> str:
    files, plus, minus = _diff_stats(diff)
    return (f"{plural(len(files), 'file')} changed ({', '.join(f'`{f}`' for f in files)}): "
            f"{plural(plus, 'line')} added, {plural(minus, 'line')} removed.")


def _code(text: str) -> str:
    """Inline code that survives backticks inside the quote."""
    text = " ".join(text.split("\n")).strip()
    fence = "`" * (max((len(m) for m in re.findall(r"`+", text)), default=0) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def evidence_lines(evidence: list[dict[str, Any]]) -> list[str]:
    """One line per distinct quote, listing every ref that cited it, in order of first appearance."""
    refs: dict[str, list[str]] = {}
    for e in evidence:
        refs.setdefault(e["quote"].strip(), []).append(e["ref"])
    return [f"- {_code(q)} ({', '.join(rs)})" for q, rs in refs.items()]


def plain_words(report: dict[str, Any], after: dict[str, Any], diff: str) -> list[str]:
    broke = PLAIN_BROKE.get(report["category"], "A change in the repository broke the pipeline.")
    files, plus, minus = _diff_stats(diff)
    what = (f"changed {plural(plus, 'line')}" if plus == minus else
            f"added {plural(plus, 'line')} and removed {plural(minus, 'line')}")
    changed = (f"It {what} in {plural(len(files), 'file')} ({', '.join(f'`{f}`' for f in files)}) "
               f"and put the change up for review here.")
    c, m = after["checks"], after["monitor"]
    parts = ["the run finished", f"all {plural(c['checks_total'], 'health check')} passed"]
    if m.get("status") == "ok":
        sc, base = m["score"], m["baseline"]
        same = sc["hits"] == base.get("hits") and sc["mrr"] == base.get("mrr")
        parts.append(f"search found the expected page for {sc['hits']:,} of {sc['queries']:,} test searches, "
                     f"{'the same as' if same else 'within the alert limits of'} the normal level")
    joined = ", ".join(parts[:-1]) + ", and " + parts[-1] if len(parts) > 2 else " and ".join(parts)
    verified = f"It ran the whole pipeline on a copy of the repository with the change: {joined}"
    return [f"- **What broke:** {broke}", f"- **What the agent changed:** {changed}",
            f"- **How it was checked:** {verified}."]


def glossary(after: dict[str, Any]) -> list[str]:
    g = _golden_settings()
    n = after["monitor"].get("score", {}).get("queries")
    searches = f"{n:,} fixed test searches" if n else "a fixed set of test searches"
    return [
        "- **Gold step:** the pipeline's last build step; it turns text passages into vectors (lists of numbers) "
        "and loads them into the search index.",
        "- **Sandbox run:** a run of the whole pipeline on a throwaway copy of the repository, with the agent's patch "
        "applied, on a saved snapshot of the source pages.",
        f"- **Retrieval monitor:** {searches} scored after a run; a hit means the expected page is in the top "
        f"{g['k']} results.",
        f"- **MRR (mean reciprocal rank):** 1 divided by the position of the expected page (1 if first, 0.5 if "
        f"second, 0 if not in the top {g['depth']}), averaged over the test searches; 1.0 is perfect.",
    ]


def body(report: dict[str, Any], before: dict[str, Any], after: dict[str, Any], diff: str,
         stats: dict[str, Any], demo_branch: str, hashes: dict[str, str]) -> str:
    """hashes: {"sandbox": the injected commit in the agent's sandbox, "branch": the same change on GitHub}."""
    tokens = (stats.get("tokens") or {}).get("total_tokens") or 0
    links = " · ".join(f"[{k}]({v})" for k, v in LINKS.items())
    nl = "\n"
    return f"""> **Demo, opened by the on-call agent, awaiting human review.** The failure fixed here was **injected on purpose** into the demo branch `{demo_branch}` to demonstrate live mode. This is not a production incident. The agent cannot merge, approve or close this pull request: a human decides. This run is not part of any reported metric.

## In plain words

{nl.join(plain_words(report, after, diff))}

<details><summary><b>Terms used below</b> (gold step, sandbox run, retrieval monitor, MRR)</summary>

{nl.join(glossary(after))}

</details>

## Diagnosis

The agent's report, verbatim.

**Category:** `{report['category']}` · **Action:** `{report['action']}`

{report['summary'].strip()}

## Evidence

Quotes from tool results the agent read, verbatim (line breaks inside a quote are shown as spaces). The refs in parentheses name the results each quote was checked against before the report was accepted.

{nl.join(evidence_lines(report['evidence']))}

## Sandbox result

The patch was applied to a copy of the repository and the pipeline was run on the incident's saved source pages (sandbox run `{report['patch_run_id']}`).

| | before (incident run) | after (patched sandbox run) |
|---|---|---|
| pipeline | {_fmt_run(before['meta'])} | {_fmt_run(after['meta'])} |
| health checks | {_fmt_checks(before['checks'])} | {_fmt_checks(after['checks'])} |
| retrieval monitor | {_fmt_monitor(before['monitor'])} | {_fmt_monitor(after['monitor'])} |

## Patch

{_patch_summary(diff)}

```diff
{diff.strip()}
```

## Commit hashes (added by the runner)

The agent worked in a sandbox copy of the repository with its own history, so its commit hashes differ from this repository's. The injected commit is `{hashes['sandbox']}` in the sandbox{" (the hash the agent's text cites)" if hashes['sandbox'] in report['summary'] else ""} and {hashes['branch']} on this branch: the same change.

---
Opened automatically by the agent's live-mode runner after the report passed validation (prompt {stats.get('prompt_version')}, {plural(stats.get('turns') or 0, 'model turn')}, {plural(stats.get('sandbox_runs') or 0, 'sandbox run')}, {tokens:,} tokens). Demo only, injected failure, awaiting human review.

{links}
"""


# ------------------------------------------------------------------ the run

TITLE = "[Demo] Agent fix for an injected pipeline failure: awaiting human review"


def sandbox_commit(repo: Path) -> str:
    """The injected commit in the incident sandbox's own history (found by its message)."""
    rows = [ln.split(" ", 1) for ln in sh("git", "log", "--format=%h %s", "--abbrev=7", cwd=repo).splitlines()]
    hits = [h for h, subject in rows if subject == INJECTION_MESSAGE]
    assert len(hits) == 1, f"expected one injected commit in the sandbox history, found {len(hits)}"
    return hits[0]


def main() -> int:
    from oncall.agent.graph import Caps, session_record
    from oncall.agent.runner import mark_agent_process, model_caller, run_incident
    from oncall.evaluation.agent_eval import path_scrubber
    from oncall.harness.cases import Case
    from oncall.harness.incident import prepare_incident
    from oncall.harness.sandbox import DEFAULT_WORKROOT, apply_patch
    from oncall.llm import LLMConfig
    from oncall.mcp_server.tools import IncidentTools

    import asyncio

    if sh("git", "status", "--porcelain", "--untracked-files=no"):
        raise SystemExit("refusing: commit first (the incident is built from the working tree, which must be main)")
    sh("git", "fetch", "-q", "origin", "main")
    if sh("git", "rev-parse", "HEAD") != sh("git", "rev-parse", "origin/main"):
        raise SystemExit("refusing: HEAD must equal origin/main")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    demo_branch, fix_branch = f"demo/live-{stamp}", f"demo/live-{stamp}-agent-fix"
    out = REPO_ROOT / DEMO_DIR / f"live-{stamp}"
    out.mkdir(parents=True)
    tmp = Path(tempfile.mkdtemp(prefix="oncall-live-"))
    wt = tmp / "branch"
    forbidden = forbidden_texts()

    # 1. the demo branch on GitHub: main plus the injected failure
    sh("git", "worktree", "add", "-q", "-b", demo_branch, str(wt), "origin/main")
    try:
        target = wt / INJECTION["path"]
        text = target.read_text(encoding="utf-8")
        assert text.count(INJECTION["old"]) == 1, "the injection no longer matches main"
        target.write_text(text.replace(INJECTION["old"], INJECTION["new"]), encoding="utf-8", newline="\n")
        sh("git", "commit", "-q", "-am", INJECTION_MESSAGE, cwd=wt)
        branch_hash = sh("git", "rev-parse", "--short=7", "HEAD", cwd=wt)
        sh("git", "push", "-q", "-u", "origin", demo_branch, cwd=wt)

        # 2. the incident: same main, same commit, in a sandbox outside the repo
        case = Case(id=f"live-demo-{stamp}", category="", action="fix", summary="",
                    mutations=({"op": "edit", **INJECTION},), commit_message=INJECTION_MESSAGE,
                    reference_fix=(), expect_broken={}, verify={})
        cache = (REPO_ROOT / "data" / "cache").resolve()
        workdir = prepare_incident(case, DEFAULT_WORKROOT / f"live-{stamp}", cache / "pipeline")
        sandbox_hash = sandbox_commit(workdir / "repo")  # read before the agent runs
        saved = {k: os.environ.pop(k) for k in TOKEN_VARS if k in os.environ}  # no token near the agent
        mark_agent_process()
        session = asyncio.run(run_incident(workdir, Caps(), model_caller(LLMConfig.from_env())))
        os.environ.pop("ONCALL_AGENT", None)
        os.environ.update(saved)
        scrub = path_scrubber(workdir, REPO_ROOT, Path.home(), Path(tempfile.gettempdir()), tmp)
        record = session_record(session)
        (out / "session.json").write_text(scrub(json.dumps(record, indent=1, default=str)) + "\n",
                                          encoding="utf-8", newline="\n")

        # 3. gate: an accepted fix report whose patch run passed every check
        report = session.report or {}
        tools = IncidentTools(workdir)
        gate = []
        if session.outcome != "report":
            gate.append(f"no accepted report (outcome {session.outcome}, cap {session.cap})")
        elif report.get("action") != "fix":
            gate.append(f"the report's action is {report.get('action')}, not fix: nothing to open")
        after: dict[str, Any] = {}
        if not gate:
            run_id = report["patch_run_id"]
            after = {"meta": tools._meta(run_id), "checks": tools.tool_get_check_results(run_id),
                     "monitor": tools.tool_get_monitor_score(run_id)}
            ok_checks = after["checks"].get("checks_total") and \
                after["checks"]["checks_passed"] == after["checks"]["checks_total"]
            if after["meta"].get("status") != "success" or not ok_checks:
                gate.append("the patch run did not succeed with every check passing")
        if gate:
            (out / "outcome.json").write_text(json.dumps({"pull_request": None, "reason": gate}, indent=1) + "\n",
                                              encoding="utf-8", newline="\n")
            print("no pull request:", gate)
            return 1
        before = {"meta": tools._meta("incident"), "checks": tools.tool_get_check_results("incident"),
                  "monitor": tools.tool_get_monitor_score("incident")}

        # the fix branch: the report's patch on top of the demo branch (allowlisted paths only)
        sh("git", "checkout", "-q", "-b", fix_branch, cwd=wt)
        refused = apply_patch(wt, session.seen.sandbox_runs[report["patch_run_id"]].patch)
        if refused:
            raise SystemExit(f"refusing: the patch touches {refused}")
        diff = sh("git", "diff", cwd=wt)
        hashes = {"sandbox": sandbox_hash, "branch": branch_hash}
        inputs = {"report": report, "before": before, "after": after, "diff": diff,
                  "stats": record["stats"] | {"prompt_version": record["prompt_version"]},
                  "demo_branch": demo_branch, "hashes": hashes}
        (out / "render_inputs.json").write_text(scrub(json.dumps(inputs, indent=1, default=str)) + "\n",
                                                encoding="utf-8", newline="\n")
        text = scrub(body(**inputs))
        problems = privacy_problems(TITLE + "\n" + text, forbidden)
        (out / "pr_body.md").write_text(text, encoding="utf-8", newline="\n")
        if problems:
            (out / "outcome.json").write_text(json.dumps({"pull_request": None, "privacy": problems}, indent=1) + "\n",
                                              encoding="utf-8", newline="\n")
            print("privacy scan failed, no pull request:", problems)
            return 1
        sh("git", "commit", "-q", "-am", f"Agent fix ({report['category']}): demo, awaiting human review", cwd=wt)
        sh("git", "push", "-q", "-u", "origin", fix_branch, cwd=wt)

        # 4. the pull request: into the demo branch, never main; nothing merges, approves or closes it
        assert demo_branch != "main" and demo_branch.startswith("demo/")
        labelled = subprocess.run(["gh", "label", "create", LABEL, "--color", "BFD4F2", "--description",
                                   "Demo pull request opened by the live-mode runner"], cwd=wt, capture_output=True)
        has_label = labelled.returncode == 0 or LABEL in sh("gh", "label", "list", "--json", "name", "--jq",
                                                            ".[].name", cwd=wt).split()
        label_args = ["--label", LABEL] if has_label else []  # the label is cosmetic: never block the PR on it
        url = sh("gh", "pr", "create", "--base", demo_branch, "--head", fix_branch, "--title", TITLE,
                 *label_args, "--body-file", str(out / "pr_body.md"), cwd=wt)
        (out / "outcome.json").write_text(json.dumps(
            {"pull_request": url, "base": demo_branch, "head": fix_branch, "injection": INJECTION,
             "privacy_scan": "passed", "not_a_metric": True}, indent=1) + "\n", encoding="utf-8", newline="\n")
        print(url)
        return 0
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=REPO_ROOT, capture_output=True)


if __name__ == "__main__":
    sys.exit(main())
