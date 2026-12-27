"""Finding runs and printing their status. Reads only the run records and events.jsonl.

A run record lives at refs/factory/<run id>/run; a child run (a milestone of a release) has an id
`<parent>/<milestone>`. The band line is the 1.x shape: `<project> <milestone> · <step> #<visit> ·
❗ <short question> · <age>`. The `❗` means exactly: the run is blocked or parked and a question to
the owner is open. The record mirrors the issue's label and wins when they differ.
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any

from factory_engine.questions import ANSWERED, OPEN, short
from factory_engine.record import RunRecord
from factory_engine.store import GitRefStore


def list_runs(repo: Path) -> list[tuple[str, RunRecord]]:
    p = subprocess.run(
        ["git", "-C", str(repo), "for-each-ref", "--format=%(refname)", "refs/factory/"],
        capture_output=True, text=True,
    )  # fmt: skip
    ids = sorted(
        ref.removeprefix("refs/factory/").removesuffix("/run")
        for ref in p.stdout.split()
        if ref.endswith("/run")
    )
    runs = [(i, GitRefStore(repo, i).load()) for i in ids]
    return [(i, r) for i, r in runs if r is not None]


def current_runs(runs: list[tuple[str, RunRecord]]) -> list[tuple[str, RunRecord]]:
    """The runs that are not over. A run is over once its release merged (`released`) or its run
    issue was closed, e.g. replaced by another change (`closed`); `close.sweep` records both on the
    root run, and its milestone runs go with it."""
    over = {i for i, r in runs if r.issue.get("released") or r.issue.get("closed")}
    return [(i, r) for i, r in runs if i.split("/")[0] not in over]


def find_run(repo: Path, ident: str) -> tuple[str, RunRecord]:
    """A run by its id, or by the id of the tracker issue it works on."""
    runs = list_runs(repo)
    for key in (lambda i, r: str(r.issue.get("id") or ""), lambda i, r: i):
        for run_id, rec in runs:
            if key(run_id, rec) == ident:
                return run_id, rec
    raise LookupError(f"no run for `{ident}` in {repo}")


def open_question(rec: RunRecord) -> dict[str, Any] | None:
    stopped = rec.status in ("blocked", "park")
    return next((q for q in rec.questions if stopped and q["status"] == OPEN), None)


def age(secs: float) -> str:
    m = max(int(secs // 60), 0)
    return f"{m}m" if m < 60 else f"{m // 60}h{m % 60:02d}m" if m < 24 * 60 else f"{m // 1440}d"


def milestone_of(run_id: str) -> str:
    return run_id.rsplit("/", 1)[1] if "/" in run_id else ""


def line(project: str, run_id: str, rec: RunRecord, now: float) -> str:
    text = _line(project, run_id, rec, now)
    return f"{text} · off: {','.join(rec.off)}" if rec.off else text


def _line(project: str, run_id: str, rec: RunRecord, now: float) -> str:
    head = " ".join(x for x in (project, milestone_of(run_id)) if x)
    if rec.status == "done":
        return f"{head} · done"
    if rec.status == "ready":
        return f"{head} · ready"
    step = rec.current or "?"
    parts = [head, f"{step} #{rec.visits.get(step, 0)}"]
    if q := open_question(rec):
        parts += [f"❗ {short(q['text'])}", age(now - q["at"])]
    elif rec.status in ("blocked", "park"):
        parts += [rec.status, age(now - rec.started)]
    else:
        parts += [age(now - rec.started)]
    return " · ".join(p for p in parts if p)


def events_of(repo: Path, run_id: str) -> list[dict[str, Any]]:
    path = repo / ".factory" / "runs" / run_id / "events.jsonl"
    if not path.is_file():
        return []
    out = []
    for text in path.read_text().splitlines():
        try:
            event = json.loads(text)
        except ValueError:
            continue  # a half-written last line
        if "end" in event:  # span.open and run.end marks have an `at`, not an `end`
            out.append(event)
    return out


def stats(repo: Path, runs: list[tuple[str, RunRecord]]) -> dict[str, Any]:
    by_status: dict[str, int] = {}
    for _, r in runs:
        by_status[r.status] = by_status.get(r.status, 0) + 1
    events = [e for i, _ in runs for e in events_of(repo, i)]
    return {
        "runs": len(runs),
        "byStatus": by_status,
        "visits": sum(sum(r.visits.values()) for _, r in runs),
        "seconds": round(sum(e["end"] - e["start"] for e in events), 1),
        "cost": round(sum(e.get("cost", 0.0) for e in events), 4),
        "tokens": sum(e.get("tokens", 0) for e in events),
        "questionsOpen": sum(1 for _, r in runs for q in r.questions if q["status"] == OPEN),
        "questionsAnswered": sum(
            1 for _, r in runs for q in r.questions if q["status"] == ANSWERED
        ),
    }  # fmt: skip


def status_json(repo: Path, runs: list[tuple[str, RunRecord]], now: float) -> dict[str, Any]:
    project = repo.resolve().name
    board: dict[str, list[dict[str, Any]]] = {
        "needsYou": [], "ready": [], "running": [], "done": []
    }  # fmt: skip
    for run_id, rec in runs:
        q = open_question(rec)
        card = {
            "run": run_id, "flow": rec.flow, "issue": rec.issue.get("id"), "status": rec.status,
            "step": rec.current, "visit": rec.visits.get(rec.current or "", 0), "off": rec.off,
            "question": q and {k: q[k] for k in ("id", "text", "digest", "options")},
        }  # fmt: skip
        board[
            "needsYou"
            if q or rec.status in ("blocked", "park")
            else "done"
            if rec.status == "done"
            else "ready"
            if rec.status == "ready"
            else "running"
        ].append(card)
    return {
        "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "band": [line(project, i, r, now) for i, r in runs if r.status != "done"],
        "board": board,
        "stats": stats(repo, runs),
    }
