"""A milestone that needs an earlier milestone's unmerged PR waits for the owner's merge: it never
parks with a no-op retry, and it goes on by itself once the PR merged (a squash merge too)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from factory_engine import close
from factory_engine.questions import stop_question
from factory_engine.record import RunRecord
from factory_engine.stepkit import native
from factory_engine.stepkit.fake import FakeShell, FakeTasks
from factory_engine.stepkit.receipts import WAITING_FOR_MERGE
from factory_engine.store import GitRefStore
from factory_engine.tasks import Out
from factory_engine.trackers.fake import FakeTracker
from tests.test_native import FakeAgent, call, env

URL = "https://github.com/o/r/pull/182"
M3 = {"id": "M3", "tasks": [{"id": "T7"}]}
M4 = {"id": "M4", "tasks": [{"id": "T8", "needs": ["T7"]}]}
HAND = {"t": "handoff", "pr": "182", "url": URL, "M": "M3", "final": False}


def pr(state: str) -> FakeShell:
    info = {"state": state, "url": URL, "headRefOid": "h" * 40, "baseRefName": "main",
            "mergeCommit": {"oid": "m" * 40} if state == "MERGED" else None}  # fmt: skip
    return FakeShell({"gh pr": (0, json.dumps(info)), "git rev-parse": (0, "a" * 40)})


def build(tmp: Path, state: str) -> tuple[Any, FakeTasks]:
    tasks = FakeTasks({"runnable": Out(True, "")}, recs=[HAND])
    e = env(FakeAgent(), tasks, tmp, plan={"milestones": [M3, M4]}, shell=pr(state))
    return native.build_tasks(call("build_tasks", milestone=M4), e), tasks


def test_an_open_milestone_pr_makes_the_build_wait_and_name_it(tmp_path: Path) -> None:
    res, tasks = build(tmp_path, "OPEN")
    assert res.output["status"] == "waiting" and res.output["pr"] == [URL]
    assert res.log.startswith(f"{WAITING_FOR_MERGE} {URL}")
    assert not any(r["t"] == "merged" for r in tasks.recs)


def test_a_merged_milestone_pr_is_recorded_so_the_next_milestone_can_start(tmp_path: Path) -> None:
    res, tasks = build(tmp_path, "MERGED")  # a squash merge: no commit of M3 is on the base
    assert res.output["status"] == "none" and "pr" not in res.output
    assert {"t": "merged", "kind": "pr", "M": "M3"}.items() <= next(
        r for r in tasks.recs if r["t"] == "merged"
    ).items()


def parked(reason: str) -> RunRecord:
    return RunRecord(run_id="r", flow="change", status="park", current="milestones", reason=reason)


def test_the_stop_question_names_the_pr_and_offers_no_retry() -> None:
    q = stop_question(parked(f"M4 park: `build` -> waiting: {WAITING_FOR_MERGE} {URL}"), 30)
    assert URL in q["text"]
    assert [o["action"] for o in q["options"]] == ["park"]


def sweep_world(tmp: Path) -> tuple[FakeTracker, dict[str, str]]:
    subprocess.run(["git", "init", "-q", str(tmp)], check=True)
    t = FakeTracker()
    run = t.create("run", "b")
    kids = {"M4": t.create_child(run, "M4", "b")}
    reason = f"M4 park: `build` -> waiting: {WAITING_FOR_MERGE} {URL}"
    rec = RunRecord(run_id="slug", flow="change", status="park", reason=reason, started=1.0,
                    plan={"change": {"slug": "slug"}}, issue={"id": run, "children": kids})  # fmt: skip
    GitRefStore(tmp, "slug").init(rec)
    GitRefStore(tmp, "slug/M4").init(
        RunRecord(run_id="slug/M4", flow="milestone", status="park", reason=reason, started=1.0)
    )
    return t, kids


class Gh:
    def __init__(self, merged: bool) -> None:
        self.merged = merged

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        return 0, json.dumps({"state": "MERGED" if self.merged else "OPEN", "url": URL,
                              "mergedAt": "2026-12-20T10:00:00Z" if self.merged else None})  # fmt: skip


def test_the_sweep_shows_in_review_while_the_pr_is_open(tmp_path: Path) -> None:
    t, kids = sweep_world(tmp_path)
    close.sweep(tmp_path, t, Gh(False))
    assert t.status_set[kids["M4"]] == "in_review"
    assert GitRefStore(tmp_path, "slug").load().status == "park"


def test_the_sweep_resumes_the_run_once_the_pr_is_merged(tmp_path: Path) -> None:
    t, _ = sweep_world(tmp_path)
    lines = close.sweep(tmp_path, t, Gh(True))
    rec = GitRefStore(tmp_path, "slug").load()
    assert rec.status == "running" and rec.reopened and not rec.reason
    assert any("resumed" in x for x in lines)
