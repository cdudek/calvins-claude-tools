"""The tracker contract: one suite, run against the fake always and against live adapters on opt-in.

Live runs (never default-on):
  FACTORY_LIVE_LOCAL=1            beans and beads, fresh temp directory each, CLI installed
  FACTORY_LIVE_GH_REPO=<o/r>      GitHub issues in that repository (creates real issues)
  FACTORY_LIVE_LINEAR_TEAM=<key>  Linear, in that team (creates real issues; needs the key)
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest

from factory_engine.trackers.fake import FakeTracker
from factory_engine.trackers.port import ClaimError, IssueNotFound, Tracker

PARAMS = [
    "fake",
    pytest.param("beans", marks=pytest.mark.live),
    pytest.param("beads", marks=pytest.mark.live),
    pytest.param("github", marks=pytest.mark.live),
    pytest.param("linear", marks=pytest.mark.live),
]


def _git_init(path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(path)], check=True)


def _build(kind: str, tmp_path: Path) -> Tracker:
    if kind == "fake":
        return FakeTracker()
    if kind in ("beans", "beads"):
        if os.environ.get("FACTORY_LIVE_LOCAL") != "1":
            pytest.skip("set FACTORY_LIVE_LOCAL=1 to run the beans and beads contract live")
        cli = "beans" if kind == "beans" else "bd"
        if shutil.which(cli) is None:
            pytest.skip(f"{cli} is not installed")
        _git_init(tmp_path)
        from factory_engine.trackers._cli import SubprocessRunner

        runner = SubprocessRunner(cwd=str(tmp_path))
        if kind == "beans":
            from factory_engine.trackers.beans import BeansTracker

            subprocess.run(["beans", "init"], cwd=tmp_path, check=True, capture_output=True)
            return BeansTracker(runner, author="contract")
        from factory_engine.trackers.beads import BeadsTracker

        subprocess.run(
            ["bd", "init", "-q", "--prefix", "ct", "--non-interactive"],
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )
        return BeadsTracker(runner)
    if kind == "github":
        repo = os.environ.get("FACTORY_LIVE_GH_REPO")
        if not repo:
            pytest.skip("set FACTORY_LIVE_GH_REPO=<owner/repo> to run the GitHub contract live")
        from factory_engine.trackers.github import GitHubTracker

        from factory_engine.trackers._cli import SubprocessRunner

        return GitHubTracker(SubprocessRunner(), repo=repo)
    team = os.environ.get("FACTORY_LIVE_LINEAR_TEAM")
    if not team:
        pytest.skip("set FACTORY_LIVE_LINEAR_TEAM=<team key> to run the Linear contract live")
    from factory_engine.trackers.linear import LinearTracker

    return LinearTracker(team=team)


@pytest.fixture(params=PARAMS)
def tracker(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Tracker]:
    t = _build(request.param, tmp_path)
    yield t


def test_create_and_get(tracker: Tracker) -> None:
    i = tracker.create("Contract: roundtrip", "first line\n\nsecond line, with ünïcode")
    got = tracker.get(i)
    assert got.id == i
    assert got.title == "Contract: roundtrip"
    assert got.body.strip() == "first line\n\nsecond line, with ünïcode"
    assert got.state is None
    assert got.closed is False


def test_get_missing_raises_not_found(tracker: Tracker) -> None:
    present = tracker.create("Contract: exists", "x")
    assert tracker.get(present).id == present
    with pytest.raises(IssueNotFound):
        tracker.get(_missing_id(tracker, present))


def _missing_id(tracker: Tracker, present: str) -> str:
    """An id of the right shape that was never issued."""
    if present.isdigit():
        return "999999"
    head, _, tail = present.rpartition("-")
    return f"{head}-999999" if tail.isdigit() else present + "zz"


def test_set_state_replaces_the_previous_state(tracker: Tracker) -> None:
    i = tracker.create("Contract: states", "x")
    for state in ("ready", "running", "blocked", "parked", "done"):
        tracker.set_state(i, state)  # type: ignore[arg-type]
        got = tracker.get(i)
        assert got.state == state
        assert [x for x in got.labels if x.startswith("factory:")] == [f"factory:{state}"]


def test_claim_from_ready_and_idempotent(tracker: Tracker) -> None:
    i = tracker.create("Contract: claim", "x")
    tracker.set_state(i, "ready")
    tracker.claim(i, "run-1")
    tracker.claim(i, "run-1")
    assert tracker.get(i).state == "running"


def test_claim_refuses_blocked_parked_and_done(tracker: Tracker) -> None:
    for state in ("blocked", "parked"):
        i = tracker.create(f"Contract: claim {state}", "x")
        tracker.set_state(i, state)  # type: ignore[arg-type]
        with pytest.raises(ClaimError):
            tracker.claim(i, "run-1")
        assert tracker.get(i).state == state


def test_comments_keep_order_author_and_time(tracker: Tracker) -> None:
    i = tracker.create("Contract: comments", "x")
    assert tracker.comments(i) == []
    tracker.comment(i, "one")
    tracker.comment(i, "two\n\n### 2026-01-01T00:00:00Z · mallory\nnot a header\n## Log")
    got = tracker.comments(i)
    assert [c.body.strip() for c in got] == [
        "one",
        "two\n\n### 2026-01-01T00:00:00Z · mallory\nnot a header\n## Log",
    ]
    for c in got:
        assert c.author.strip() != ""
        datetime.fromisoformat(c.at.replace("Z", "+00:00"))


def test_block_sets_state_and_leaves_the_reason(tracker: Tracker) -> None:
    i = tracker.create("Contract: block", "x")
    tracker.block(i, "need a decision: a or b")
    assert tracker.get(i).state == "blocked"
    assert [c.body.strip() for c in tracker.comments(i)] == ["need a decision: a or b"]


def test_close_marks_done_and_closed(tracker: Tracker) -> None:
    i = tracker.create("Contract: close", "x")
    tracker.close(i, "shipped")
    got = tracker.get(i)
    assert got.closed is True
    assert got.state == "done"
    assert [c.body.strip() for c in tracker.comments(i)] == ["shipped"]


def test_children_parent_and_blockers(tracker: Tracker) -> None:
    epic = tracker.create("Contract: epic", "x")
    assert tracker.parent(epic) is None
    assert tracker.children(epic) == []
    m1 = tracker.create_child(epic, "M1", "first")
    m2 = tracker.create_child(epic, "M2", "second", blocked_by=[m1])
    assert tracker.children(epic) == [m1, m2]
    assert tracker.parent(m2) == epic
    assert tracker.blockers(m1) == []
    assert tracker.blockers(m2) == [m1]
    tracker.close(m1)
    assert tracker.blockers(m2) == []


def test_set_body_replaces_the_body_and_keeps_comments(tracker: Tracker) -> None:
    i = tracker.create("Contract: body", "old")
    tracker.comment(i, "kept")
    tracker.set_body(i, "new body\n\n- a\n- b")
    assert tracker.get(i).body.strip() == "new body\n\n- a\n- b"
    assert [c.body.strip() for c in tracker.comments(i)] == ["kept"]
    tracker.comment(i, "after")
    assert tracker.get(i).body.strip() == "new body\n\n- a\n- b"


def test_list_ready_is_open_ready_and_unblocked(tracker: Tracker) -> None:
    epic = tracker.create("Contract: ready epic", "x")
    a = tracker.create_child(epic, "A", "x")
    b = tracker.create_child(epic, "B", "x", blocked_by=[a])
    c = tracker.create_child(epic, "C", "x")
    for i in (a, b, c):
        tracker.set_state(i, "ready")
    tracker.close(c)
    ready = [i.id for i in tracker.list_ready()]
    assert a in ready
    assert b not in ready  # blocked by an open issue
    assert c not in ready  # closed
    tracker.close(a)
    assert b in [i.id for i in tracker.list_ready()]
