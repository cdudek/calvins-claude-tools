"""A push, a pull request, its merge and a question are each one operation in the ledger (`Kit.outward`,
`questions._ask_once`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine import ledger, questions
from factory_engine.change import Change
from factory_engine.record import RunRecord
from factory_engine.stepkit.kit import Kit
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker
from tests.test_one_visit_one_bill import git

SLUG = "chg"


def kit(repo: Path, driver: str) -> Kit:
    return Kit(change=Change(repo, "p", "a", SLUG), cwd=repo, driver=driver)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    return tmp_path


def test_a_stopped_push_has_a_start_and_the_same_id_when_it_is_made_again(repo: Path) -> None:
    def stop() -> tuple[int, str]:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        kit(repo, "one").outward("push", "release/x", "abc", do=stop)
    assert kit(repo, "two").outward("push", "release/x", "abc", do=lambda: (0, "ok")) == (0, "ok")
    kit(repo, "two").outward("push", "release/x", "def", do=lambda: (1, "refused"))
    rows = ledger.read(repo, SLUG)
    assert [(r["state"], r.get("rc")) for r in rows] == [
        ("begun", None), ("begun", None), ("ended", 0), ("begun", None), ("ended", 1)]  # fmt: skip
    assert len({r["op"] for r in rows[:3]}) == 1 and rows[3]["op"] != rows[0]["op"]


def test_a_process_that_lost_the_run_writes_no_end(repo: Path) -> None:
    def slept() -> tuple[int, str]:
        kit(repo, "two").outward("push", "release/x", "abc", do=lambda: (0, ""))
        return 0, ""

    with pytest.raises(ledger.Superseded):
        kit(repo, "one").outward("push", "release/x", "abc", do=slept)


def test_what_a_command_printed_never_reaches_the_ledger(repo: Path) -> None:
    said = "remote: hook used key sk-private\nhttps://github.test/o/r/pull/12"
    assert kit(repo, "one").outward("open PR", "b", do=lambda: (0, said)) == (0, said)
    rows = ledger.read(repo, SLUG)
    assert "sk-private" not in str(rows) and rows[-1]["pr"] == "12"


@pytest.mark.parametrize("cut", ["the question's end", "the run's own note"])
def test_a_question_is_asked_once_and_its_row_names_the_issue(
    repo: Path, cut: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, store = FakeTracker(), GitRefStore(repo, SLUG)
    t.separate_questions = True
    run = t.create("run", "")
    item = {"id": "item-1", "step": "release/triage", "reason": "a finding"}
    store.init(RunRecord(run_id=SLUG, flow="change", status="park", issue={"id": run},
                         items=[item], questions=[questions.item_question(item)]))  # fmt: skip
    add = ledger.add

    def stop(*a: Any, **k: Any) -> Any:
        if cut == "the run's own note" or a[2].get("state") == "ended":
            raise KeyboardInterrupt
        return add(*a, **k)

    with monkeypatch.context() as m, pytest.raises(KeyboardInterrupt):
        if cut == "the run's own note":
            m.setattr(questions, "_mark", stop)
        else:
            m.setattr(ledger, "add", stop)
        questions.post_open(store, t)
    rec = questions.post_open(store, t)
    assert rec and len(t.asks) == 1
    [q], rows = rec.questions, [r for r in ledger.read(repo, SLUG) if r["t"] == "out"]
    assert [r["state"] for r in rows] == ["begun", "ended"] and rows[1]["issue"] == q["issue"]


def test_a_new_question_under_an_old_id_is_asked(repo: Path) -> None:
    t, store = FakeTracker(), GitRefStore(repo, SLUG)
    t.separate_questions = True
    run = t.create("run", "")
    item = {"id": "item-1", "step": "release/triage", "reason": "a finding"}
    store.init(RunRecord(run_id=SLUG, flow="change", status="park", issue={"id": run},
                         items=[item], questions=[questions.item_question(item)]))  # fmt: skip
    questions.post_open(store, t)
    t.close(str(store.load().questions[0]["issue"]), "decided")  # type: ignore[union-attr]
    store.update(lambda r: r.questions.__setitem__(0, questions.item_question(item)))
    questions.post_open(store, t)
    assert len(t.asks) == 2


def test_an_unreadable_ledger_leaves_the_question_for_the_next_time(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, store = FakeTracker(), GitRefStore(repo, SLUG)
    run = t.create("run", "")
    item = {"id": "item-1", "step": "release/triage", "reason": "a finding"}
    store.init(RunRecord(run_id=SLUG, flow="change", status="park", issue={"id": run},
                         items=[item], questions=[questions.item_question(item)]))  # fmt: skip

    def broken(*a: Any) -> Any:
        raise OSError("cannot read the ledger")

    with monkeypatch.context() as m:
        m.setattr(ledger, "read", broken)
        rec = questions.post_open(store, t)
    assert rec and not rec.questions[0]["posted"] and t.asks == []
