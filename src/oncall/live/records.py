"""Live trial: plans, records and counts. Standard library only (the plan and record jobs run it
with plain python3 and no secrets; the scoreboard imports it).

    PYTHONPATH=src python3 -m oncall.live.records plan-real --created-utc 2026-11-30T16:40:00Z --event schedule --open-agent-prs 0
    PYTHONPATH=src python3 -m oncall.live.records plan-drill --created-utc 2026-12-02T09:00:00Z --event schedule --open-agent-prs 0

A scheduled run is counted for the day of its slot: the latest scheduled time (06:17 UTC for the daily
run, 03:17 UTC for a drill) at or before the run was created. GitHub creates scheduled runs late, so
the run of 29 November can start on 30 November; it still belongs to 29 November. Nothing scheduled
goes ahead unless docs/LIVE_TRIAL.md is committed and states the plan's start date as day 1.
    PYTHONPATH=src python3 -m oncall.live.records record --plan plan.json --artifacts in/ --actions-run-id 1 ...

Records go to results/live/<id>/ (counted) or results/live/dry-run/<id>/ (never counted). The
owner's review verdicts go in results/live/reviews.toml, one [[review]] per pull request or issue:

    [[review]]
    url = "https://github.com/DheerajPiduru52/rag-oncall-agent/pull/7"
    verdict = "correct"          # correct | wrong | partly_correct | not_a_fix
    reviewed_utc = "2026-12-01T14:00:00Z"
    note = "optional, one line"
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tomllib
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from oncall.config import REPO_ROOT

PLAN = Path("src") / "oncall" / "live" / "trial_plan.toml"
LIVE = Path("results") / "live"
HISTORY = Path("results") / "pipeline" / "history.jsonl"
REGISTRATION = "docs/LIVE_TRIAL.md"
VERDICTS = ("correct", "wrong", "partly_correct", "not_a_fix")


def load_plan(root: Path = REPO_ROOT) -> dict[str, Any]:
    return tomllib.loads((root / PLAN).read_text(encoding="utf-8"))


def _d(s: str) -> date:
    return date.fromisoformat(s[:10])


def trial_day(day: date, plan: dict[str, Any]) -> int | None:
    """1..30 inside the trial window, else None."""
    start, end = _d(plan["start"]), _d(plan["end"])
    return (day - start).days + 1 if start <= day <= end else None


def slot_date(created_utc: str, cron_utc: str) -> date:
    """The day of the scheduled slot a run belongs to: the latest hh:mm UTC at or before its creation."""
    hh, mm = (int(x) for x in cron_utc.split(":"))
    return (_utc(created_utc) - timedelta(hours=hh, minutes=mm)).date()


def registered_start(root: Path = REPO_ROOT) -> date | None:
    """Day 1 as written in docs/LIVE_TRIAL.md at the committed HEAD ("day 1 is ... (YYYY-MM-DD)"), or None
    if the file is not committed or states no start date. An uncommitted draft does not count."""
    try:
        r = subprocess.run(["git", "show", f"HEAD:{REGISTRATION}"], cwd=root, capture_output=True, text=True,
                           encoding="utf-8", check=False)
    except OSError:
        return None
    m = re.search(r"day 1 is [^()\n]*\((\d{4}-\d{2}-\d{2})\)", r.stdout) if r.returncode == 0 else None
    return date.fromisoformat(m.group(1)) if m else None


def _unregistered(plan: dict[str, Any], root: Path) -> str | None:
    """Why a scheduled run may not go ahead under the registration, or None if it may."""
    start = registered_start(root)
    if start is None:
        return f"not registered: {REGISTRATION} is not committed or states no start date"
    if start != _d(plan["start"]):
        return f"not registered: {REGISTRATION} gives day 1 as {start}, the plan as {plan['start']}"
    return None


def records(root: Path = REPO_ROOT, dry_run: bool = False) -> list[dict[str, Any]]:
    base = root / LIVE / ("dry-run" if dry_run else "")
    if not base.is_dir():
        return []
    out = []
    for f in sorted(base.glob("*/record.json")):
        if not dry_run and f.parent.parent.name == "dry-run":
            continue
        out.append(json.loads(f.read_text(encoding="utf-8")))
    return out


# ------------------------------------------------------------------ plans (decided before any model call)

def plan_real(day: date, event: str, open_agent_prs: int, root: Path = REPO_ROOT) -> dict[str, Any]:
    plan = load_plan(root)
    dry = event != "schedule"
    p = {"kind": "real", "dry_run": dry, "date": day.isoformat(), "event": event,
         "trial_day": None if dry else trial_day(day, plan)}
    if not dry and p["trial_day"] is None:
        return p | {"go": False, "reason": "outside the trial window", "record": False}
    if not dry and (why := _unregistered(plan, root)):
        return p | {"go": False, "reason": why, "record": False}
    if open_agent_prs:
        return p | {"go": False, "reason": "skipped: an agent pull request is still open", "record": True}
    if not dry and any(r["kind"] == "real" and r["date"] == p["date"] and r.get("ran_agent")
                       for r in records(root)):
        return p | {"go": False, "reason": "skipped: the agent already ran today", "record": True}
    return p | {"go": True, "reason": "the daily pipeline failed", "record": True}


def plan_drill(day: date, event: str, open_agent_prs: int, drill_n: int | None = None,
               root: Path = REPO_ROOT) -> dict[str, Any]:
    plan = load_plan(root)
    dry = event != "schedule"
    if dry:
        drill = next((d for d in plan["drills"] if d["n"] == drill_n), None)
        if drill is None:
            return {"kind": "drill", "dry_run": True, "go": False, "record": False,
                    "reason": f"no drill number {drill_n} in the plan", "date": day.isoformat(), "event": event}
    else:
        drill = next((d for d in plan["drills"] if _d(d["date"]) == day), None)
        if drill is None:
            return {"kind": "drill", "dry_run": False, "go": False, "record": False,
                    "reason": "no drill scheduled today", "date": day.isoformat(), "event": event}
    p = {"kind": "drill", "dry_run": dry, "date": day.isoformat(), "event": event,
         "trial_day": None if dry else trial_day(day, plan), "drill": {"n": drill["n"], "case": drill["case"]}}
    if not dry and p["trial_day"] is None:
        return p | {"go": False, "reason": "outside the trial window", "record": False}
    if not dry and (why := _unregistered(plan, root)):
        return p | {"go": False, "reason": why, "record": False}
    if open_agent_prs:
        return p | {"go": False, "reason": "skipped: an agent pull request is still open", "record": True}
    return p | {"go": True, "reason": f"drill {drill['n']}", "record": True}


# ------------------------------------------------------------------ records

def record_id(p: dict[str, Any], actions_run_id: str) -> str:
    kind = "real" if p["kind"] == "real" else f"drill-{p['drill']['n']}"
    return f"{p['date']}-{kind}-{actions_run_id}"


def _read(path: Path) -> dict[str, Any] | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def write_record(p: dict[str, Any], artifacts: Path, *, actions_run_id: str, live_commit: str,
                 jobs: dict[str, str], root: Path = REPO_ROOT) -> Path:
    """Merge the plan and whatever the agent, score and publish jobs left into one record."""
    rid = record_id(p, actions_run_id)
    out = root / LIVE / ("dry-run" if p["dry_run"] else "") / rid
    out.mkdir(parents=True, exist_ok=True)
    result = _read(artifacts / "agent" / "result.json")
    score = _read(artifacts / "score" / "score.json")
    published = _read(artifacts / "publish" / "publish.json")
    capture = _read(artifacts / "capture" / "capture.json")
    for sub, names in (("agent", ("session.json", "attempts.jsonl", "alert.json")),
                       ("publish", ("publish.json", "pr_body.md", "issue_body.md")), ("score", ("score.json",)), ("capture", ("capture.json",))):
        for name in names:
            if (artifacts / sub / name).is_file():
                shutil.copyfile(artifacts / sub / name, out / name)
    rec: dict[str, Any] = {
        "id": rid, "kind": p["kind"], "dry_run": p["dry_run"], "date": p["date"], "trial_day": p.get("trial_day"),
        "event": p["event"], "actions_run_id": str(actions_run_id), "live_code_commit": live_commit[:12],
        "plan": {"go": p["go"], "reason": p["reason"]}, "drill": p.get("drill"),
        "ran_agent": bool(result and result.get("ran_agent")),
        "jobs": jobs,
    }
    if capture:
        rec["capture"] = {"pages": capture["pages"], "fetched_ok": capture["fetched_ok"],
                          "failed": len(capture["failed"]), "not_fetched": len(capture["not_fetched"])}
    if result:
        rec |= {k: result.get(k) for k in ("reproduced", "alert_kind", "attempts", "gateway_failure", "outcome",
                                            "action", "category", "cap", "gate", "stats", "prompt_version")}
    elif p["go"]:
        rec["outcome"] = "no agent result (the agent job did not finish; see the Actions run)"
    else:
        rec["outcome"] = p["reason"]
    rec["published"] = published
    rec["score"] = score
    (out / "record.json").write_text(json.dumps(rec, indent=1) + "\n", encoding="utf-8", newline="\n")
    return out


# ------------------------------------------------------------------ counts (the scoreboard's "Live trial" section)

def _history(root: Path) -> list[dict[str, Any]]:
    f = root / HISTORY
    return [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()] if f.is_file() else []


def reviews(root: Path = REPO_ROOT) -> dict[str, dict[str, Any]]:
    f = root / LIVE / "reviews.toml"
    if not f.is_file():
        return {}
    out = {}
    for r in tomllib.loads(f.read_text(encoding="utf-8")).get("review", []):
        if r.get("verdict") not in VERDICTS:
            raise ValueError(f"review verdict must be one of {VERDICTS}: {r}")
        out[r["url"]] = r
    return out


def _utc(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def slot_of(h: dict[str, Any], plan: dict[str, Any]) -> date | None:
    """A history row's slot day (its "date" is the day it started, which for a late run is the next day).
    None for a row with no time at all, which cannot be placed on a day."""
    if h.get("started_utc"):
        return slot_date(h["started_utc"], plan["daily_cron_utc"])
    return _d(h["date"]) if h.get("date") else None


def summary(today: date, root: Path = REPO_ROOT) -> dict[str, Any]:
    plan = load_plan(root)
    start, end = _d(plan["start"]), _d(plan["end"])
    hh, mm = (int(x) for x in plan["daily_cron_utc"].split(":"))
    # One scheduled run per slot: if GitHub ever starts two for the same slot, the first one counts.
    first: dict[date, dict[str, Any]] = {}
    for h in sorted(_history(root), key=lambda r: r.get("started_utc") or ""):
        s = slot_of(h, plan) if h["event"] == "schedule" else None
        if s is not None and start <= s <= end and s not in first:
            first[s] = h
    in_window = list(first.values())
    late = []
    for h in in_window:
        if not h.get("started_utc"):
            continue
        due = datetime.combine(slot_of(h, plan), datetime.min.time(), UTC) + timedelta(hours=hh, minutes=mm)
        minutes = (_utc(h["started_utc"]) - due).total_seconds() / 60
        if minutes > plan["late_after_minutes"]:
            late.append(round(minutes))
    elapsed = [start + timedelta(days=i) for i in range((min(today, end + timedelta(days=1)) - start).days)]
    seen = {slot_of(h, plan) for h in in_window}
    recs = records(root)
    real = [r for r in recs if r["kind"] == "real"]
    drills = [r for r in recs if r["kind"] == "drill"]
    rv = reviews(root)

    def verdict(r: dict[str, Any]) -> dict[str, Any] | None:
        url = (r.get("published") or {}).get("url")
        return rv.get(url) if url else None

    def count(rs: list[dict[str, Any]], pred) -> int:
        return sum(1 for r in rs if pred(r))

    def opened(r: dict[str, Any], kind: str) -> bool:  # a post blocked by a scan or a failed push has no url
        pub = r.get("published") or {}
        return pub.get("type") == kind and bool(pub.get("url"))

    prs = [r for r in real if opened(r, "pr")]
    return {
        "day": trial_day(today, plan), "started": today >= start, "finished": today > end,
        "start": plan["start"], "end": plan["end"], "scheduled_runs_planned": plan["scheduled_runs"],
        "scheduled_runs": len(in_window),
        "missed_runs": sum(1 for d in elapsed if d not in seen),
        "late_runs": len(late), "late_minutes_median": sorted(late)[len(late) // 2] if late else None,
        "late_after_minutes": plan["late_after_minutes"],
        "real_failures": count(in_window, lambda h: h["pipeline"] == "failed"),
        "not_run": count(in_window, lambda h: h["pipeline"] == "not run"),
        "triggers": len(real),
        "agent_runs": count(real, lambda r: r.get("ran_agent") and not r.get("gateway_failure")),
        "not_reproduced": count(real, lambda r: r.get("reproduced") is False),
        "skipped": count(real, lambda r: not r["plan"]["go"]),
        "gateway_failures": count(real, lambda r: r.get("gateway_failure")),
        "prs_opened": len(prs),
        "issues_opened": count(real, lambda r: opened(r, "issue")),
        "posts_blocked": count(real, lambda r: (r.get("published") or {}).get("problem") is not None),
        "turn_caps": count(real, lambda r: r.get("outcome") == "cap_reached" and r.get("cap") == "turns"),
        "other_caps": count(real, lambda r: r.get("outcome") == "cap_reached" and r.get("cap") != "turns"),
        "reviewed": count(real, lambda r: verdict(r) is not None),
        "awaiting_review": count(real, lambda r: (opened(r, "pr") or opened(r, "issue")) and verdict(r) is None),
        "wrong_fixes": count(prs, lambda r: (verdict(r) or {}).get("verdict") == "wrong"),
        "verdicts": {v: count(real, lambda r, v=v: (verdict(r) or {}).get("verdict") == v) for v in VERDICTS},
        "drills": [{"n": d["n"], "date": d["date"], "case": d["case"],
                    "record": next((r for r in drills if (r.get("drill") or {}).get("n") == d["n"]), None)}
                   for d in plan["drills"]],
        "reviews": rv,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("plan-real", "plan-drill"):
        a = sub.add_parser(name)
        a.add_argument("--date", default=None, help="the slot day; default: from --created-utc, else today (UTC)")
        a.add_argument("--created-utc", default=None, help="when GitHub created this run (its slot is derived)")
        a.add_argument("--event", required=True)
        a.add_argument("--open-agent-prs", type=int, required=True)
        a.add_argument("--drill", type=int, default=None)
        a.add_argument("--out", type=Path, required=True)
    r = sub.add_parser("record")
    r.add_argument("--plan", type=Path, required=True)
    r.add_argument("--artifacts", type=Path, required=True)
    r.add_argument("--actions-run-id", required=True)
    r.add_argument("--live-commit", required=True)
    r.add_argument("--job", action="append", default=[], help="name=result, for each job")
    args = p.parse_args(argv)
    if args.cmd in ("plan-real", "plan-drill"):
        if args.event == "schedule" and not (args.date or args.created_utc):
            raise SystemExit("a scheduled run needs --created-utc (its slot day), never the clock")
        plan_t = load_plan()
        cron = plan_t["daily_cron_utc"] if args.cmd == "plan-real" else plan_t["drill_cron_utc"]
        day = (_d(args.date) if args.date else slot_date(args.created_utc, cron) if args.created_utc
               else datetime.now(UTC).date())
        plan = (plan_real(day, args.event, args.open_agent_prs) if args.cmd == "plan-real"
                else plan_drill(day, args.event, args.open_agent_prs, args.drill))
        args.out.write_text(json.dumps(plan, indent=1) + "\n", encoding="utf-8")
        print(json.dumps(plan))
        return 0
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    jobs = dict(j.split("=", 1) for j in args.job)
    print(write_record(plan, args.artifacts, actions_run_id=args.actions_run_id, live_commit=args.live_commit,
                       jobs=jobs))
    return 0


if __name__ == "__main__":
    sys.exit(main())
