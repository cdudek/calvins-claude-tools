"""A question the run moved past is closed on the tracker and no longer listed for the owner."""

from __future__ import annotations

from pathlib import Path

from factory_engine.cli_owner import _question_rows
from factory_engine.questions import stop_question, surfacer
from factory_engine.record import RunRecord
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker
from tests.test_owner_questions import repo  # noqa: F401

MOVED = "No longer asked: the run moved on"


def parked_run(repo: Path) -> tuple[GitRefStore, FakeTracker]:  # noqa: F811
    t = FakeTracker(author="owner")
    t.create("run", "b")
    t.separate_questions = True
    store = GitRefStore(repo, "r")
    store.init(RunRecord(run_id="r", flow="change", status="park", reason="M1 stopped",
                         current="build", issue={"id": "1"}))  # fmt: skip
    return store, t


def surface(store: GitRefStore, t: FakeTracker) -> RunRecord:
    return surfacer(store, t)(store.load())  # type: ignore[arg-type]


def stops_again(store: GitRefStore, t: FakeTracker, reason: str) -> RunRecord:
    store.update(lambda r: r.__dict__.update(status="park", reason=reason))
    return surface(store, t)


def test_an_open_stop_the_run_moved_past_has_its_issue_closed(repo: Path) -> None:  # noqa: F811
    store, t = parked_run(repo)
    surface(store, t)  # stop-1 asked on issue 2
    assert not t.get("2").closed
    store.update(lambda r: r.__dict__.update(status="running", reason=""))
    surface(store, t)  # the run went on by itself: stop-1 is superseded
    assert t.get("2").closed and t.comments("2")[-1].body == MOVED
    assert _question_rows(repo) == []
    surface(store, t)
    assert [c.body for c in t.comments("2")].count(MOVED) == 1  # told once


def test_older_defaulted_stops_close_when_a_later_stop_exists(repo: Path) -> None:  # noqa: F811
    store, t = parked_run(repo)
    surface(store, t)
    q1 = store.load().questions[0]  # type: ignore[union-attr]
    store.update(lambda r: r.questions[0].update(status="answered", answer="a", by="default",
                                                 applied=True))  # fmt: skip
    store.update(lambda r: r.__dict__.update(status="park", reason="M2 stopped"))
    store.update(lambda r: r.questions.append(stop_question(r, 2)))
    surface(store, t)
    assert t.get("2").closed and t.comments("2")[-1].body == MOVED  # stop-1: old default
    assert not t.get("3").closed  # stop-2 is the current question
    assert [row["id"] for row in _question_rows(repo)] == ["stop-2"]
    assert store.load().questions[0]["confirmed"] and q1["id"] == "stop-1"  # type: ignore[union-attr]


def test_the_newest_default_stays_listed_so_the_owner_can_still_change_it(
    repo: Path,  # noqa: F811
) -> None:
    store, t = parked_run(repo)
    surface(store, t)
    store.update(lambda r: r.questions[0].update(status="answered", answer="a", by="default",
                                                 applied=True))  # fmt: skip
    store.update(lambda r: r.__dict__.update(status="running", reason=""))
    surface(store, t)
    assert not t.get("2").closed
    (row,) = _question_rows(repo)
    assert row["id"] == "stop-1" and row["defaulted"] == {"key": "a", "by": "default"}
