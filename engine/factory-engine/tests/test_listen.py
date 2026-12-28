"""M2 Listen: plain-word replies, answers read from question issues, the poll, the watcher."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from factory_engine import repos
from factory_engine.executor import Executor
from factory_engine.fakes import ScriptedPorts
from factory_engine.questions import (
    after_answer,
    apply_answers,
    comment_answers,
    poll_answers,
    record_answer,
)
from factory_engine.replies import parse_reply
from factory_engine.store import MemoryStore
from factory_engine.trackers import FakeTracker, TrackerConfig, TrackerError
from factory_engine.trackers._cli import RunResult
from factory_engine.trackers.github import GitHubTracker
from factory_engine.trackers.port import Comment
from factory_engine.watch import PLIST, install_plist, sweep_answers
from tests.test_executor import custom
from tests.test_owner_questions import asked, repo  # noqa: F401

OPTIONS = [
    {"key": "a", "label": "Take it up again"},
    {"key": "b", "label": "Accept it as an open item and go on"},
    {"key": "c", "label": "Park the issue"},
]


# ---- 1. the parser ----


@pytest.mark.parametrize(
    ("reply", "key"),
    [
        ("a", "a"), ("B", "b"), ("b.", "b"), ("1", "a"), ("2", "b"), ("3", "c"), ("option 2", "b"),
        ("Option B", "b"), ("option c", "c"), ("accept the open item", "b"),
        ("PARK THE ISSUE please", "c"), ("take it up again", "a"), ("parked", "c"),
        ("4", None), ("d", None), ("yes", None), ("", None), ("open item or park", None),
        ("the issue", "c"), ("again and again", "a"),
    ],
)  # fmt: skip
def test_the_reply_parser_maps_letters_numbers_and_words_and_never_guesses(
    reply: str, key: str | None
) -> None:
    assert parse_reply(reply, OPTIONS) == key


# ---- 2. read from question issues and from the run issue ----


def test_a_plain_reply_on_the_question_issue_is_recorded_as_the_owner(repo: Path) -> None:  # noqa: F811
    store, t = asked(repo)
    t.comment("2", "b")  # question issue "2"
    done, refused = comment_answers(store, t, "1", "owner")
    assert (done, refused) == (["stop-1=b"], [])
    q = store.load().questions[0]  # type: ignore[union-attr]
    assert (q["status"], q["answer"], q["by"]) == ("answered", "b", "owner")
    assert t.get("2").closed  # mirrored: decided and closed


def test_a_plain_reply_on_the_run_issue_answers_an_old_comment_question(repo: Path) -> None:  # noqa: F811
    store, t = asked(repo, separate=False)  # the question is a comment on run issue "1"
    t.comment("1", "option 2")
    assert comment_answers(store, t, "1", "owner")[0] == ["stop-1=b"]


def test_replies_from_others_before_the_question_and_on_other_issues_do_not_count(
    repo: Path,  # noqa: F811
) -> None:
    store, t = asked(repo)
    other = FakeTracker(author="mallory")
    other._rows = t._rows  # same issues, another author
    other.comment("2", "a")
    t.comment("1", "a")  # a plain word on the run issue, which asks about nothing
    assert comment_answers(store, t, "1", "owner") == ([], [])
    store.update(lambda r: r.questions[0].update(postedAt="2999-01-01T00:00:00Z"))
    t.comment("2", "a")
    assert comment_answers(store, t, "1", "owner") == ([], [])  # older than the question


def test_an_unclear_reply_gets_one_reply_listing_the_options_and_is_never_guessed(
    repo: Path,  # noqa: F811
) -> None:
    store, t = asked(repo)
    t.comment("2", "hmm, maybe")
    for _ in range(3):  # read again at every poll: still one reply, and our reply is no answer
        assert comment_answers(store, t, "1", "owner") == ([], [])
    replies = [c.body for c in t.comments("2") if "could not tell" in c.body]
    assert len(replies) == 1 and "**a** (or `1`)" in replies[0] and "Keep it parked" in replies[0]
    assert store.load().questions[0]["status"] == "open"  # type: ignore[union-attr]
    t.comment("2", "a")  # then a clear one still works
    assert comment_answers(store, t, "1", "owner")[0] == ["stop-1=a"]


def test_the_legacy_answer_command_keeps_working_on_either_issue(repo: Path) -> None:  # noqa: F811
    store, t = asked(repo)
    q = store.load().questions[0]  # type: ignore[union-attr]
    t.comment("2", f"/answer stop-1=a --rev {q['digest']}")
    assert comment_answers(store, t, "1", "owner")[0] == ["stop-1=a"]


def test_a_reply_on_a_decided_question_gets_already_decided_once(repo: Path) -> None:  # noqa: F811
    store, t = asked(repo)
    q = store.load().questions[0]  # type: ignore[union-attr]
    record_answer(store, "stop-1", "a", q["digest"])
    after_answer(store, t)
    t.comment("2", "b")
    for _ in range(3):
        comment_answers(store, t, "1", "owner")
    assert [c.body for c in t.comments("2") if c.body.startswith("Already")] == [
        "Already decided: Take it up again (by owner)"
    ]


def test_the_status_comment_a_tracker_without_edits_posts_is_never_read_as_an_answer(
    repo: Path,  # noqa: F811
) -> None:
    store, t = asked(repo, separate=False)
    t.comment("1", "**Factory status** for run r\n- **State:** park: try again")  # as the owner
    assert comment_answers(store, t, "1", "owner") == ([], [])
    assert store.load().questions[0]["status"] == "open"  # type: ignore[union-attr]


# ---- 3. one call per repository ----


def test_the_default_comments_since_reads_each_issue_from_the_given_time() -> None:
    t = FakeTracker()
    t.create("a", "")
    t.comment("1", "x")
    assert [(i, c.body) for i, c in t.comments_since("2000-01-01T00:00:00Z", ["1"])] == [("1", "x")]
    assert t.comments_since("2999-01-01T00:00:00Z", ["1"]) == []


def test_github_reads_every_repo_comment_since_in_one_paginated_call() -> None:
    calls: list[list[str]] = []
    page = [
        {"issue_url": "https://api.github.com/repos/o/r/issues/14", "user": {"login": "me"},
         "created_at": "2026-12-19T10:00:05Z", "body": "b"},
        {"issue_url": "https://api.github.com/repos/o/r/issues/9", "user": {"login": "me"},
         "created_at": "2026-12-19T10:00:02Z", "body": "other issue"},
        {"issue_url": "https://api.github.com/repos/o/r/issues/14", "user": {"login": "me"},
         "created_at": "2026-12-19T09:00:00Z", "body": "edited old"},
    ]  # fmt: skip

    def run(argv: Any, stdin: str | None = None) -> RunResult:
        calls.append(list(argv))
        return RunResult(0, json.dumps([page, []]), "")

    got = GitHubTracker(run, repo="o/r").comments_since("2026-12-19T10:00:00Z", ["14"])
    assert calls == [["gh", "api", "--paginate", "--slurp",
                      "repos/o/r/issues/comments?since=2026-12-19T10:00:00Z&per_page=100"]]  # fmt: skip
    assert got == [("14", Comment("me", "2026-12-19T10:00:05Z", "b"))]


# ---- poll: answers recorded, applied, the poll time kept ----


def test_a_poll_records_and_applies_the_answer_and_keeps_the_poll_time(repo: Path) -> None:  # noqa: F811
    store, t = asked(repo)
    seen: list[str] = []
    real = t.comments_since
    t.comments_since = lambda since, ids=(): (seen.append(since), real(since, ids))[1]  # type: ignore[method-assign,assignment]
    assert poll_answers(store, t, "owner") is False  # nothing yet
    t.comment("2", "a")
    assert poll_answers(store, t, "owner") is True
    rec = store.load()
    assert rec is not None and rec.status == "running" and rec.issue["polled"] >= seen[0]
    assert poll_answers(store, t, "owner") is False  # the decided question is no longer watched
    assert len(seen) == 2  # and then there is nothing to ask the tracker about


def test_a_failing_tracker_changes_nothing_and_the_poll_is_asked_again(repo: Path) -> None:  # noqa: F811
    store, t = asked(repo)
    t.comment("2", "a")

    def down(since: str, ids: Any = ()) -> Any:
        raise TrackerError("down")

    real = t.comments_since
    t.comments_since = down  # type: ignore[method-assign]
    assert poll_answers(store, t, "owner") is False
    assert "polled" not in store.load().issue  # type: ignore[union-attr]
    t.comments_since = real  # type: ignore[method-assign]
    assert poll_answers(store, t, "owner") is True


# ---- 4. the executor listens at step boundaries, once a minute ----


def test_the_executor_polls_at_step_boundaries_at_most_once_a_minute() -> None:
    flow, defs = custom(
        {"s": {"outcomes": ["ok"]}},
        [{"id": f"s{i}", "uses": "s", "next": {"ok": f"s{i + 1}" if i < 3 else "done"}}
         for i in range(4)],
    )  # fmt: skip
    ticks = iter([0.0, 10.0, 70.0, 75.0, 80.0, 90.0, 140.0, 141.0, 142.0, 143.0] + [150.0] * 99)
    polls: list[int] = []
    ports = ScriptedPorts({f"s{i}": ["ok"] for i in range(4)}).ports
    ex = Executor(flow, defs, MemoryStore(), ports, clock=lambda: next(ticks),
                  listen=lambda: polls.append(1) or False)  # fmt: skip
    ex.start({})
    assert ex.run().status == "done"
    assert 1 <= len(polls) < 4  # not once per step: the clock moved less than a minute between most


def test_an_answer_heard_between_steps_parks_the_live_run_and_a_failing_poll_never_fails_it() -> (
    None
):
    flow, defs = custom(
        {"s": {"outcomes": ["ok"]}},
        [{"id": "a", "uses": "s", "next": {"ok": "b"}}, {"id": "b", "uses": "s", "next": {"ok": "done"}}],
    )  # fmt: skip
    store = MemoryStore()
    clock = iter(range(0, 10_000, 100))

    def hear() -> bool:
        store.update(lambda r: setattr(r, "status", "park") if r.current == "b" else None)
        return True

    ex = Executor(flow, defs, store, ScriptedPorts({"a": ["ok"], "b": ["ok"]}).ports,
                  clock=lambda: float(next(clock)), listen=hear)  # fmt: skip
    ex.start({})
    assert ex.run().status == "park"  # the answer changed the run from the next step

    def broken() -> bool:
        raise TrackerError("gh is down")

    ex2 = Executor(
        flow, defs, MemoryStore(), ScriptedPorts({"a": ["ok"], "b": ["ok"]}).ports, listen=broken
    )
    ex2.start({})
    assert ex2.run().status == "done"


# ---- 5. the watcher ----


class Proc:
    def __init__(self, alive: bool) -> None:
        self.alive = alive

    def poll(self) -> int | None:
        return None if self.alive else 0


def test_the_watcher_resumes_a_stopped_run_once_when_an_answer_lands(repo: Path) -> None:  # noqa: F811
    store, t = asked(repo)
    repos.add(repo)
    cfg = TrackerConfig(type="github", owner="owner")
    spawned: list[tuple[Path, str]] = []
    running: dict[tuple[str, str], Any] = {}

    def spawn(r: Path, issue: str) -> Proc:
        spawned.append((r, issue))
        return Proc(True)

    def sweep() -> list[tuple[Path, str]]:
        return sweep_answers(repos.read(), lambda r: (t, cfg), spawn, running)

    assert sweep() == [] and spawned == []  # no answer: nothing starts
    t.comment("2", "a")
    assert sweep() == [(repo.resolve(), "1")] and spawned == [(repo.resolve(), "1")]
    rec = store.load()
    assert rec is not None and rec.questions[0]["status"] == "answered"
    assert rec.status == "park"  # the resume applies it; the watcher only records
    assert sweep() == [] and len(spawned) == 1  # decided: not watched; and a live resume blocks
    t.create("second question", "")  # issue "3"
    store.update(lambda r: r.questions.append({**r.questions[0], "id": "stop-2", "status": "open",
                                               "posted": True, "issue": "3", "answer": None,
                                               "postedAt": "2000-01-01T00:00:00Z"}))  # fmt: skip
    t.comment("3", "a")
    assert sweep() == [] and len(spawned) == 1  # a resume of this run is still alive
    running[(str(repo.resolve()), "r")] = Proc(False)
    assert sweep() != [] and len(spawned) == 2  # once it ended, a new answer starts a new one


def test_the_watcher_goes_on_with_an_answer_the_ledger_could_not_take(repo: Path) -> None:  # noqa: F811
    from factory_engine.questions import note_answers

    store, t = asked(repo)
    t.comment("2", "a")
    cfg = TrackerConfig(type="github", owner="owner")
    sweep = lambda: sweep_answers([repo], lambda r: (t, cfg), lambda r, i: Proc(False), {})  # noqa: E731
    assert sweep() != []
    store.update(lambda r: r.questions[0].update(recorded=False))  # its resume stopped on that
    assert sweep() != []  # nothing is watched any more, and no new reply is needed
    note_answers(store)
    assert sweep() == []


def test_the_watcher_skips_running_runs_and_unregistered_or_ownerless_repos(repo: Path) -> None:  # noqa: F811
    store, t = asked(repo)
    t.comment("2", "a")
    spawned: list[Any] = []
    cfg = TrackerConfig(type="github", owner="owner")
    spawn = lambda r, i: spawned.append(i) or Proc(True)  # noqa: E731
    assert sweep_answers([], lambda r: (t, cfg), spawn, {}) == []
    assert sweep_answers([repo], lambda r: (t, TrackerConfig(type="github")), spawn, {}) == []
    store.update(lambda r: setattr(r, "status", "running"))  # a live run listens for itself
    assert sweep_answers([repo], lambda r: (t, cfg), spawn, {}) == [] and spawned == []


def test_the_launchd_template_and_install_write_the_absolute_factory_path(
    tmp_path: Path,
) -> None:
    tpl = Path(__file__).parents[3] / "plugins/factory/launchd/com.factory.watch-answers.plist"
    assert tpl.read_text() == PLIST  # one copy in the plugin, one the engine installs from
    out = install_plist(Path("/usr/local/bin/factory"), tmp_path)
    text = out.read_text()
    assert out == tmp_path / "Library/LaunchAgents/com.factory.watch-answers.plist"
    assert "/usr/local/bin/factory" in text and "watch" in text and "--answers" in text
    assert "<key>KeepAlive</key>" in text and "__" not in text


def test_the_watch_command_prints_the_launchctl_line_and_runs_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from factory_engine.cli import main

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr("shutil.which", lambda name: "/opt/bin/factory")
    assert main(["watch", "--answers", "--install"]) == 0
    out = capsys.readouterr().out
    assert "launchctl bootstrap gui/" in out and "com.factory.watch-answers.plist" in out
    assert (tmp_path / "Library/LaunchAgents/com.factory.watch-answers.plist").exists()


def test_apply_answers_after_a_poll_still_works_by_hand(repo: Path) -> None:  # noqa: F811
    store, t = asked(repo)
    t.comment("2", "1")
    assert poll_answers(store, t, "owner", apply=False) is True
    assert store.load().status == "park"  # type: ignore[union-attr]
    assert apply_answers(store).status == "running"


def test_a_resume_refuses_a_run_another_live_process_holds(repo: Path) -> None:  # noqa: F811
    import os
    import socket

    from factory_engine.cli_owner import cmd_resume

    store, t = asked(repo)
    me = {"pid": os.getppid(), "host": socket.gethostname()}  # a live process that is not us
    store.update(lambda r: (setattr(r, "status", "running"), r.lease.update(me)))
    assert cmd_resume(repo, "1", defs={}, tracker=t, cfg=TrackerConfig()) == 1
    assert store.load().lease == me  # type: ignore[union-attr]  # left alone
