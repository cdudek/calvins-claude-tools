"""GitHub native issue statuses: lookup by name, the mapping, and the repair, against a stub gh."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from factory_engine import close, statuses
from factory_engine.trackers._cli import RunResult
from factory_engine.trackers.fake import FakeTracker
from factory_engine.trackers.github import GitHubTracker
from factory_engine.trackers.github_status import status_for

NAMES = ["Draft", "Backlog", "Todo", "In progress", "In review", "Done", "Not planned", "Duplicate"]


class StubGh:
    """A repository with statuses: answers the GraphQL calls, the issue views and the edits."""

    def __init__(self, issues: dict[int, dict[str, Any]], statuses_on: bool = True) -> None:
        self.issues = issues  # number -> {"state", "labels", "status", "title", "body"}
        self.on = statuses_on
        self.calls: list[list[str]] = []
        self.set: list[tuple[int, str]] = []  # (issue, status name) per mutation

    def __call__(self, argv: Sequence[str], stdin: str | None = None) -> RunResult:
        self.calls.append(list(argv))
        args = list(argv[1:])
        if args[:2] == ["api", "graphql"]:
            return self._graphql(args)
        if args[:2] == ["issue", "view"]:
            i = self.issues[int(args[2])]
            return _ok({"number": int(args[2]), "title": "T", "body": "", "state": i["state"],
                        "labels": [{"name": n} for n in i["labels"]], "url": ""})  # fmt: skip
        if args[:2] == ["issue", "close"]:
            self.issues[int(args[2])]["state"] = "CLOSED"
        if args[:2] == ["issue", "create"]:
            n = max(self.issues, default=0) + 1
            labels = [args[k + 1] for k, a in enumerate(args) if a == "--label"]
            self.issues[n] = {"state": "OPEN", "labels": labels, "status": "Backlog"}
            return RunResult(0, f"https://github.com/o/r/issues/{n}\n", "")
        return RunResult(0, "", "")

    def _graphql(self, args: list[str]) -> RunResult:
        query = next(a for a in args if a.startswith("query="))
        if not self.on:
            return RunResult(1, "", "Field 'planningStatuses' doesn't exist")
        if "planningStatuses" in query:
            nodes = [{"id": f"S{n}", "name": name} for n, name in enumerate(NAMES)]
            return _ok({"data": {"repository": {"planningStatuses": {"nodes": nodes}}}})
        if "setIssueStatus" in query:
            issue = int(next(a for a in args if a.startswith("issue=")).split("=")[1][1:])
            status = NAMES[int(next(a for a in args if a.startswith("status=")).split("S")[1])]
            self.set.append((issue, status))
            self.issues[issue]["status"] = status
            if status in ("Done", "Not planned", "Duplicate"):
                self.issues[issue]["state"] = "CLOSED"
            return _ok({"data": {"setIssueStatus": {"issue": {"number": issue}}}})
        number = int(next(a for a in args if a.startswith("number=")).split("=")[1])
        status = self.issues[number].get("status")
        node = {"id": f"I{number}", "status": {"name": status} if status else None}
        return _ok({"data": {"repository": {"issue": node}}})


def _ok(data: Any) -> RunResult:
    return RunResult(0, json.dumps(data), "")


def world(**issues: dict[str, Any]) -> tuple[GitHubTracker, StubGh]:
    gh = StubGh({int(k[1:]): v for k, v in issues.items()})
    return GitHubTracker(gh, repo="o/r"), gh


def issue(*labels: str, state: str = "OPEN", status: str | None = "Backlog") -> dict[str, Any]:
    return {"state": state, "labels": list(labels), "status": status}


def test_status_ids_are_looked_up_by_name_once_per_repo() -> None:
    t, gh = world(i1=issue(), i2=issue())
    t.set_state("1", "ready")
    t.set_state("2", "ready")
    assert gh.set == [(1, "Todo"), (2, "Todo")]
    lookups = [c for c in gh.calls if any("planningStatuses" in a for a in c)]
    assert len(lookups) == 1


@pytest.mark.parametrize(
    ("state", "want"),
    [("ready", "Todo"), ("queued", "Todo"), ("running", "In progress"), ("blocked", "In progress"),
     ("parked", "In progress"), ("done", "In progress")],
)  # fmt: skip
def test_open_issue_state_maps_to_a_status(state: str, want: str) -> None:
    t, gh = world(i1=issue())
    t.set_state("1", state)  # type: ignore[arg-type]
    assert gh.issues[1]["status"] == want


def test_done_state_does_not_undo_in_review() -> None:
    t, gh = world(i1=issue("factory:done", status="In review"))
    t.set_state("1", "done")
    assert gh.issues[1]["status"] == "In review"
    t.set_state("1", "parked")  # the run is dropped: back In progress
    assert gh.issues[1]["status"] == "In progress"


def test_close_ends_done_and_a_closed_issue_marked_done_shows_done() -> None:
    t, gh = world(i1=issue("factory:running", status="In progress"), i2=issue(state="CLOSED"))
    t.close("1")
    assert (gh.issues[1]["status"], gh.issues[1]["state"]) == ("Done", "CLOSED")
    t.set_state("2", "done")  # closed natively by the release PR
    assert gh.issues[2]["status"] == "Done"


def test_questions_are_todo_and_follow_ups_backlog_and_decided_is_done() -> None:
    t, gh = world(i1=issue())
    q = t.ask("1", "Q", "body")
    assert gh.issues[int(q)]["status"] == "Todo"
    t.decided("1", q, "Decided: yes")
    assert gh.issues[int(q)]["status"] == "Done"
    f = t.create("F", "b", labels=("factory:followup",))
    assert gh.issues[int(f)]["status"] == "Backlog"


def test_set_status_not_planned_and_in_review() -> None:
    t, gh = world(i1=issue(), i2=issue())
    t.set_status("1", "not_planned")
    t.set_status("2", "in_review")
    assert (gh.issues[1]["status"], gh.issues[2]["status"]) == ("Not planned", "In review")


def test_name_lookup_is_case_insensitive_and_unknown_status_does_nothing() -> None:
    t, gh = world(i1=issue())
    t._status_ids = {"in progress": "S3"}  # a repository that has only some names
    t.set_status("1", "in_progress")
    t.set_status("1", "done")
    assert gh.set == [(1, "In progress")]


def test_no_statuses_or_an_api_error_never_fails_the_run() -> None:
    gh = StubGh({1: issue()}, statuses_on=False)
    t = GitHubTracker(gh, repo="o/r")
    t.set_state("1", "running")
    t.close("1", "bye")
    assert t.get("1").closed is True
    assert gh.set == []


def test_status_for_table() -> None:
    assert status_for("followup", None, False) == "backlog"
    assert status_for("question", None, False) == "todo"
    assert status_for("check", "ready", False) == "todo"
    assert status_for("run", "parked", False) == "in_progress"
    assert status_for("milestone", "done", False) == "in_progress"
    assert status_for("run", None, False) == "todo"  # approved, not started: Todo, never Backlog
    assert status_for("milestone", None, False) == "todo"  # not reached yet
    assert status_for("run", "queued", False) == "todo"
    assert status_for("question", None, True) == "done"


class ListShell:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        assert argv[:3] == ["gh", "issue", "list"]
        return 0, json.dumps(self.rows)


def repair_world() -> tuple[GitHubTracker, StubGh, ListShell]:
    slug = "2026-12-03-e4-redesign"
    plan = f"Plan `changes/{slug}/plan.md`, approved at `abc1234`."
    rows = [
        ("run", f"## Milestones\n{plan}", ["factory:running"], "OPEN", "Backlog"),
        ("ms", f"M1a (ui): covers req-1; tasks T1\n{plan}", ["factory:done"], "OPEN", "Backlog"),
        ("ms2", f"M2a (ui): covers req-1; tasks T1\n{plan}", ["factory:done"], "CLOSED", "Done"),
        ("q", f"<!-- factory:question run={slug} id=stop-1 rev=x -->", [], "OPEN", "Backlog"),
        ("f", f"<!-- factory:followup run={slug} ship=s -->", [], "OPEN", "Backlog"),
        ("chk", "b", ["factory", "factory:ready"], "OPEN", "Backlog"),
        ("bug", "unrelated", [], "OPEN", "Backlog"),
    ]
    titles = [slug, f"{slug} M1a", f"{slug} M2a", "Q", "F", "Add a check: x", "Bug"]
    stub, listing = {}, []
    for n, ((_, body, labels, state, status), title) in enumerate(
        zip(rows, titles, strict=True), start=1
    ):
        stub[n] = issue(*labels, state=state, status=status)
        listing.append({"number": n, "title": title, "body": body, "state": state,
                        "labels": [{"name": x} for x in labels]})  # fmt: skip
    gh = StubGh(stub)
    return GitHubTracker(gh, repo="o/r"), gh, ListShell(listing)


def test_repair_dry_run_counts_and_writes_nothing() -> None:
    t, gh, shell = repair_world()
    counts, changed, _ = statuses.repair("o/r", t, shell, dry_run=True)  # type: ignore[arg-type]
    assert dict(counts) == {"in_progress": 2, "done": 1, "todo": 2, "backlog": 1}
    assert changed == 4  # the run, the open milestone, the question, the check
    assert gh.set == []


def test_repair_sets_each_status_and_a_second_run_changes_nothing() -> None:
    t, gh, shell = repair_world()
    statuses.repair("o/r", t, shell)  # type: ignore[arg-type]
    assert [gh.issues[n]["status"] for n in range(1, 8)] == [
        "In progress", "In progress", "Done", "Todo", "Backlog", "Todo", "Backlog",
    ]  # fmt: skip
    assert statuses.repair("o/r", t, shell)[1] == 0  # type: ignore[arg-type]


def test_release_sweep_moves_run_and_milestones_to_in_review_then_back() -> None:
    t = FakeTracker()
    rid = t.create("run", "b")
    cid = t.create_child(rid, "m", "b")
    rec = type("R", (), {"issue": {"id": rid, "children": {"M1": cid}}})()
    close._status_all(t, rec, "in_review")  # type: ignore[arg-type]
    assert t.status_set == {rid: "in_review", cid: "in_review"}
    t.close(cid)
    close._status_all(t, rec, "in_progress")  # type: ignore[arg-type]
    assert t.status_set == {rid: "in_progress", cid: "in_review"}  # a closed one is left alone


def test_created_run_and_milestone_issues_start_in_todo_not_backlog() -> None:
    t, gh = world()
    run = t.create("run", "b", labels=("factory:run",))  # a milestone issue is made the same way
    assert gh.issues[int(run)]["status"] == "Todo"


def test_repair_keeps_in_review_and_moves_unlabelled_backlog_milestones_to_todo() -> None:
    slug = "2026-12-03-e4-redesign"
    plan = f"Plan `changes/{slug}/plan.md`, approved at `abc1234`."
    rows = [  # (title, labels, status)
        (slug, ["factory:done"], "In review"),  # the release PR is open: the label cannot say it
        (f"{slug} M1a", [], "Backlog"),  # a milestone not reached yet
        (f"{slug} M2a", [], "In progress"),  # one the run is building: progress.py set it
    ]
    stub = {n: issue(*lab, status=st) for n, (_, lab, st) in enumerate(rows, start=1)}
    listing = [
        {
            "number": n,
            "title": t,
            "state": "OPEN",
            "labels": [{"name": x} for x in lab],
            "body": (
                f"## Milestones\n{plan}"
                if n == 1
                else f"M{n - 1}a (ui): covers req-1; tasks T1\n{plan}"
            ),
        }
        for n, (t, lab, _) in enumerate(rows, start=1)
    ]
    gh = StubGh(stub)
    statuses.repair("o/r", GitHubTracker(gh, repo="o/r"), ListShell(listing))  # type: ignore[arg-type]
    assert [gh.issues[n]["status"] for n in (1, 2, 3)] == ["In review", "Todo", "In progress"]


class DepsGh:
    """Issue 2 (M2) is blocked by issue 1 (M1, merged); records every DELETE."""

    def __init__(self) -> None:
        self.deleted: list[str] = []
        self.blocking = [{"number": 2, "state": "open"}]

    def __call__(self, argv: Sequence[str], stdin: str | None = None) -> RunResult:
        path = next(a for a in argv if a.startswith("repos/"))
        if "--method" in argv and "DELETE" in argv:
            self.deleted.append(path)
            return _ok({})
        if path.endswith("/dependencies/blocking?per_page=100"):
            return _ok(self.blocking)
        return _ok({"id": 1001})


def test_unblock_deletes_every_blocked_by_link_that_points_at_the_issue() -> None:
    gh = DepsGh()
    assert GitHubTracker(gh, repo="o/r").unblock("1") == ["2"]  # type: ignore[arg-type]
    assert gh.deleted == ["repos/o/r/issues/2/dependencies/blocked_by/1001"]
    gh.deleted.clear()
    gh.blocking = []
    assert GitHubTracker(gh, repo="o/r").unblock("1") == []  # type: ignore[arg-type]
    assert gh.deleted == []


def test_repair_counts_and_removes_stale_links_of_merged_milestones() -> None:
    t, gh, shell = repair_world()
    t.blocking = lambda n: ["9"] if n == "2" else []  # type: ignore[method-assign]
    freed: list[str] = []
    t.unblock = lambda n: freed.append(n) or []  # type: ignore[method-assign]
    assert statuses.repair("o/r", t, shell, dry_run=True)[2] == 1  # type: ignore[arg-type]
    assert freed == []
    assert statuses.repair("o/r", t, shell)[2] == 1  # type: ignore[arg-type]
    assert freed == ["2"]  # the open `done` milestone; the closed one links nothing live
