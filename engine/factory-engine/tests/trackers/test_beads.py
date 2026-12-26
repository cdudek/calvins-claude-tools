"""beads adapter against a fake `bd`: argv shape and response parsing."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest

from factory_engine.trackers import beads
from factory_engine.trackers._cli import RunResult
from factory_engine.trackers.beads import BeadsTracker
from factory_engine.trackers.port import ClaimError, IssueNotFound, TrackerError


class FakeBd:
    def __init__(self, *routes: tuple[str, RunResult]) -> None:
        self.routes = list(routes)
        self.calls: list[tuple[list[str], str | None]] = []

    def __call__(self, argv: Sequence[str], stdin: str | None = None) -> RunResult:
        self.calls.append((list(argv), stdin))
        line = " ".join(argv)
        for needle, reply in self.routes:
            if line == f"bd {needle}" or line.startswith(f"bd {needle} "):
                return reply
        raise AssertionError(f"unexpected call: {line}")

    def lines(self) -> list[str]:
        return [" ".join(argv) for argv, _ in self.calls]


def out(data: Any) -> RunResult:
    return RunResult(0, data if isinstance(data, str) else json.dumps(data), "")


def bead(
    id_: str = "t-1", labels: tuple[str, ...] = (), status: str = "open", **extra: Any
) -> dict[str, Any]:
    return {
        "id": id_,
        "title": "T",
        "description": "B\n",
        "status": status,
        "labels": list(labels),
        "priority": 2,
        "created_at": "2026-01-01T00:00:00Z",
        **extra,
    }


def test_get_parses_and_trims_the_trailing_newline() -> None:
    bd = FakeBd(("show t-1 --json", out([bead(labels=("factory:parked",))])))
    issue = BeadsTracker(bd).get("t-1")
    assert (issue.id, issue.body, issue.state, issue.closed) == ("t-1", "B", "parked", False)


def test_missing_and_malformed_ids_are_not_found() -> None:
    miss = RunResult(1, '{"error": "no issues found matching the provided IDs"}', "")
    t = BeadsTracker(FakeBd(("show nope-1 --json", miss)))
    with pytest.raises(IssueNotFound):
        t.get("nope-1")
    with pytest.raises(IssueNotFound):
        t.get("--help")


def test_children_sort_by_priority_then_creation_then_natural_id() -> None:
    kids = [
        bead("t-1.10", created_at="2026-01-01T00:00:00Z"),
        bead("t-1.2", created_at="2026-01-01T00:00:00Z"),
        bead("t-1.9", priority=1, created_at="2026-01-05T00:00:00Z"),
    ]
    bd = FakeBd(
        ("show t-1 --json", out([bead()])), ("list --parent t-1 --all -n 0 --json", out(kids))
    )
    assert BeadsTracker(bd).children("t-1") == ["t-1.9", "t-1.2", "t-1.10"]


def test_parent_and_open_blockers() -> None:
    deps = [
        {"id": "t-1", "dependency_type": "parent-child", "status": "open"},
        {"id": "t-1.1", "dependency_type": "blocks", "status": "open"},
        {"id": "t-1.2", "dependency_type": "blocks", "status": "closed"},
    ]
    bd = FakeBd(("show t-1.3 --json", out([bead("t-1.3", parent="t-1", dependencies=deps)])))
    t = BeadsTracker(bd)
    assert t.parent("t-1.3") == "t-1"
    assert t.blockers("t-1.3") == ["t-1.1"]


def test_claim_is_atomic_through_bd_and_swaps_the_label() -> None:
    bd = FakeBd(
        ("show t-1 --json", out([bead(labels=("factory:ready", "bug"))])),
        ("update t-1", out("")),
    )
    BeadsTracker(bd).claim("t-1", "run-7")
    assert bd.lines()[1] == (
        "bd update t-1 --claim --actor run-7 --add-label factory:running "
        "--remove-label factory:ready"
    )


def test_claim_by_another_run_and_by_state_is_refused() -> None:
    taken = RunResult(1, "", "Error claiming t-1: issue already claimed by runA")
    t = BeadsTracker(FakeBd(("show t-1 --json", out([bead()])), ("update t-1", taken)))
    with pytest.raises(ClaimError, match="another run"):
        t.claim("t-1", "runB")
    t = BeadsTracker(FakeBd(("show t-1 --json", out([bead(labels=("factory:blocked",))]))))
    with pytest.raises(ClaimError):
        t.claim("t-1", "runB")


def test_set_state_releases_the_bead_unless_running_or_done() -> None:
    bd = FakeBd(
        ("show t-1 --json", out([bead(labels=("factory:running",))])), ("update t-1", out(""))
    )
    t = BeadsTracker(bd)
    t.set_state("t-1", "ready")
    t.set_state("t-1", "done")
    assert bd.lines()[1] == (
        "bd update t-1 --add-label factory:ready --remove-label factory:running "
        "--status open --assignee "
    )
    assert "--status" not in bd.lines()[3]


def test_reopen_sets_the_bead_open() -> None:
    bd = FakeBd(("show t-1 --json", out([bead(status="closed")])), ("update t-1", out("")))
    BeadsTracker(bd).reopen("t-1")
    assert bd.lines()[-1] == "bd update t-1 --status open"


def test_comments_and_bodies_use_stdin_and_bd_authors() -> None:
    rows = [
        {"author": "b", "text": "two", "created_at": "2026-01-02T00:00:00Z"},
        {"author": "a", "text": "one", "created_at": "2026-01-01T00:00:00Z"},
    ]
    bd = FakeBd(
        ("comments t-1 --json", out(rows)),
        ("comment t-1 --stdin", out("")),
        ("update t-1", out("")),
    )
    t = BeadsTracker(bd)
    assert [(c.author, c.body) for c in t.comments("t-1")] == [("a", "one"), ("b", "two")]
    t.comment("t-1", "hello\nthere")
    t.set_body("t-1", "new")
    assert bd.calls[1] == (["bd", "comment", "t-1", "--stdin"], "hello\nthere")
    assert bd.calls[2] == (
        ["bd", "update", "t-1", "--body-file", "-", "--allow-empty-description"],
        "new",
    )


def test_create_child_uses_parent_blocked_by_and_a_safe_title() -> None:
    bd = FakeBd(
        ("show t-1.1 --json", out([bead("t-1.1")])),
        ("create", out({"id": "t-1.2"})),
        ("dep add", out("")),
    )
    assert BeadsTracker(bd).create_child("t-1", "-odd", "body", blocked_by=["t-1.1"]) == "t-1.2"
    assert bd.calls[1] == (
        [
            "bd", "create", "--title", "-odd", "--body-file", "-", "--type", "task",
            "--parent", "t-1", "--no-inherit-labels", "--labels", "factory", "--json",
        ],
        "body",
    )  # fmt: skip
    assert bd.lines()[2] == "bd dep add t-1.2 --blocked-by t-1.1"


def test_other_failures_do_not_leak_the_body() -> None:
    bd = FakeBd(("update t-1", RunResult(1, "", "database locked")))
    with pytest.raises(TrackerError, match="database locked") as raised:
        BeadsTracker(bd).set_body("t-1", "SECRET BODY")
    assert "SECRET BODY" not in str(raised.value)


def test_list_ready_asks_bd_by_label_and_drops_closed_and_blocked() -> None:
    ready = [
        bead("t-10", ("factory:ready",)),
        bead("t-9", ("factory:ready",)),
        bead("t-8", status="closed"),
    ]
    blocked = [{"id": "t-1", "dependency_type": "blocks", "status": "open"}]
    bd = FakeBd(
        ("list --label factory:ready -n 0 --json", out(ready)),
        ("show t-9 --json", out([bead("t-9")])),
        ("show t-10 --json", out([bead("t-10", dependencies=blocked)])),
    )
    assert [i.id for i in BeadsTracker(bd).list_ready()] == ["t-9"]


def test_find_open_keeps_open_beads_whose_description_holds_the_text() -> None:
    hit = {**bead("t-2"), "description": "x\nfuzz-fingerprint: ab12\n"}
    closed = {**bead("t-3", status="closed"), "description": "fuzz-fingerprint: ab12"}
    bd = FakeBd(("list -n 0 --json", out([bead("t-1"), hit, closed])))
    assert [i.id for i in BeadsTracker(bd).find_open("fuzz-fingerprint: ab12")] == ["t-2"]


def test_a_locked_database_is_waited_for_and_another_failure_is_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waits: list[float] = []
    monkeypatch.setattr(beads.time, "sleep", waits.append)
    locked = RunResult(1, '{"error": "embeddeddolt: another process holds the exclusive lock"}', "")
    answers = [locked, locked, RunResult(0, "ok", "")]
    assert BeadsTracker(lambda argv, stdin: answers.pop(0))._bd("list") == "ok"
    assert len(waits) == 2
    with pytest.raises(TrackerError):
        BeadsTracker(lambda argv, stdin: RunResult(1, "", "boom"))._bd("list")
    with pytest.raises(TrackerError, match="exclusive lock"):
        BeadsTracker(lambda argv, stdin: locked)._bd("list")
    assert len(waits) == 2 + beads.LOCK_WAITS
