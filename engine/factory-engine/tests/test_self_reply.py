"""The engine posts with the owner's own login; nothing it writes is ever read back as a reply."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from factory_engine.questions import comment_answers
from factory_engine.trackers import FakeTracker
from factory_engine.trackers._cli import RunResult
from factory_engine.trackers.beads import BeadsTracker
from factory_engine.trackers.github import GitHubTracker
from factory_engine.trackers.linear import LinearTracker
from factory_engine.trackers.port import ENGINE_MARK, Comment, stamped
from tests.test_listen import repo  # noqa: F401
from tests.test_owner_questions import asked
from tests.trackers.test_linear import Scripted, node, ok

# engine text that holds the words of an option ("Take it up again") and no legacy prefix
ENGINE_TEXT = "Take it up again after the check: the run goes on"


def _open_on_run_issue(repo: Path) -> Any:  # noqa: F811
    store, t = asked(repo, separate=False)  # the question is a comment on run issue "1"
    return store, t


def _recorded(store: Any, t: FakeTracker, body: str) -> bool:
    c = Comment("owner", "2999-01-01T00:00:00Z", body)
    done, _ = comment_answers(store, t, "1", "owner", incoming={"1": [c]})
    return bool(done)


def test_every_write_through_the_stamped_tracker_carries_the_marker_once() -> None:
    t = stamped(FakeTracker())
    t.create("run", "intent")
    t.comment("1", "hello")
    t.comment("1", "again")
    t.block("1", "why")
    t.close("1")  # no comment: nothing to stamp, nothing to fail
    t.close("1", "bye")
    t.set_body("1", "new body")
    t.upsert_status("1", "status")
    t.decided("1", "1", "Decided: x")
    t.ask("1", "Q?", "body")
    t.create_child("1", "child", "child body")
    assert t.get("1").body.count(ENGINE_MARK) == 1
    assert t.statuses["1"].count(ENGINE_MARK) == 1
    assert all(c.body.count(ENGINE_MARK) == 1 for c in t.comments("1"))
    assert t.get("2").body.endswith(ENGINE_MARK)  # the child
    assert t.asks[0][1].count(ENGINE_MARK) == 1
    t.comment("1", body="by keyword")
    assert t.comments("1")[-1].body.count(ENGINE_MARK) == 1


def test_the_engine_never_answers_its_own_question_on_a_fake_tracker(repo: Path) -> None:  # noqa: F811
    store, t = _open_on_run_issue(repo)
    stamped(t).comment("1", ENGINE_TEXT)  # as the owner's login, since the author is the same
    assert t.comments("1")[-1].author == "owner"
    assert not _recorded(store, t, t.comments("1")[-1].body)
    assert store.load().questions[0]["status"] == "open"
    assert _recorded(store, t, ENGINE_TEXT)  # without the marker the old reader took it as a reply


def test_github_writes_carry_the_marker_and_are_not_read_back(repo: Path) -> None:  # noqa: F811
    sent: list[str] = []

    def run(argv: Any, stdin: str | None = None) -> RunResult:
        if stdin is not None:
            sent.append(stdin)
        return RunResult(0, "https://github.com/o/r/issues/9", "")

    gh = stamped(GitHubTracker(run, repo="o/r"))
    gh.comment("1", ENGINE_TEXT)
    gh.set_body("1", ENGINE_TEXT)
    gh.create("t", ENGINE_TEXT)
    assert len(sent) == 3 and all(ENGINE_MARK in s for s in sent)
    store, t = _open_on_run_issue(repo)
    assert not any(_recorded(store, t, s) for s in sent)


def test_beads_writes_carry_the_marker_and_are_not_read_back(repo: Path) -> None:  # noqa: F811
    sent: list[str] = []

    def run(argv: Any, stdin: str | None = None) -> RunResult:
        if stdin is not None:
            sent.append(stdin)
        return RunResult(0, json.dumps({"id": "t-9"}), "")

    bd = stamped(BeadsTracker(run))
    bd.comment("t-1", ENGINE_TEXT)
    bd.decided("t-1", "t-1", ENGINE_TEXT)
    bd.set_body("t-1", ENGINE_TEXT)
    assert len(sent) == 3 and all(ENGINE_MARK in s for s in sent)
    store, t = _open_on_run_issue(repo)
    assert not any(_recorded(store, t, s) for s in sent)


def test_linear_writes_carry_the_marker_and_are_not_read_back(repo: Path) -> None:  # noqa: F811
    script = Scripted(ok(issue=node()), ok(commentCreate={"success": True}))
    lin = stamped(LinearTracker("ENG", env={"LINEAR_API_KEY": "k" * 12}, post=script))
    lin.comment("ENG-1", ENGINE_TEXT)
    body = script.variables(1)["input"]["body"]
    assert ENGINE_MARK in body
    store, t = _open_on_run_issue(repo)
    assert not _recorded(store, t, body)


def test_comments_an_older_engine_wrote_without_the_marker_are_still_skipped(repo: Path) -> None:  # noqa: F811
    store, t = _open_on_run_issue(repo)
    for old in ("## Question: Run it again?\n- **a:** Run it again.", "## Follow-up: x"):
        assert not _recorded(store, t, old)


# ---- a default retry that cannot change anything is not taken ----


def _stops_again(store: Any, t: FakeTracker, reason: str) -> dict[str, Any]:
    """The run goes on after a default retry, then parks again for another reason."""
    from factory_engine.questions import surfacer

    store.update(lambda r: setattr(r, "status", "park") or setattr(r, "reason", reason))
    rec = surfacer(store, t)(store.load())  # type: ignore[arg-type]
    return rec.questions[-1]


@pytest.mark.defaults
def test_a_default_retry_is_not_taken_twice_when_nothing_changed_between_the_stops(
    repo: Path,  # noqa: F811
) -> None:
    store, t = asked(repo, separate=False)  # stop-1 parked: taken by default, run going again
    first = store.load().questions[0]
    assert (first["by"], first["status"]) == ("default", "answered")
    second = _stops_again(store, t, "`release` -> loop guard: the third visit in a row")
    assert (second["id"], second["status"], second["answer"]) == ("stop-2", "open", None)
    assert second["posted"]  # listed for the owner: the issue stays open
    assert store.load().status == "park"  # it waits


@pytest.mark.defaults
def test_a_default_retry_is_taken_again_once_something_changed(repo: Path) -> None:  # noqa: F811
    store, t = asked(repo, separate=False)
    store.update(lambda r: r.plan.update(shipping={"base": "main"}, extra="a plan revision"))
    second = _stops_again(store, t, "`release` -> loop guard: the third visit in a row")
    assert (second["id"], second["by"]) == ("stop-2", "default")
    # one default per stop reason still holds: the same reason again waits for the owner
    third = _stops_again(store, t, "`release` -> loop guard: the third visit in a row")
    assert third["status"] == "open"
