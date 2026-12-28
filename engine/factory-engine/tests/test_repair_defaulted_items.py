"""A live run whose items an old engine accepted by default asks the owner about them again."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine.cli_owner import _question_rows
from factory_engine.questions import (
    ANSWERED,
    apply_answers,
    item_question,
    reopen_defaulted_items,
    surfacer,
)
from factory_engine.record import RunRecord
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker
from tests.test_owner_questions import repo  # noqa: F401


def item(n: int, step: str, **kw: Any) -> dict[str, Any]:
    return {"id": f"item-{n}", "step": step, "reason": f"security: major f{n}.ts:{n} breaks", **kw}


def old_run(repo: Path, items: list[dict[str, Any]]) -> tuple[GitRefStore, FakeTracker]:  # noqa: F811
    """What engine 2.9.3 left: one question and one open GitHub issue per item, all `default`."""
    t = FakeTracker(author="owner")
    t.create("run", "b")
    t.separate_questions = True
    store = GitRefStore(repo, "r")
    store.init(RunRecord(run_id="r", flow="change", status="running", issue={"id": "1"},
                         current="milestones", items=items))  # fmt: skip
    for i in items:
        q = item_question(i)
        q["issue"] = t.ask("1", q["text"], "old body")
        q.update(status=ANSWERED, answer=next(o["key"] for o in q["options"] if o["action"] == "accept"), by="default", applied=True, posted=True,
                 recorded=True)  # fmt: skip
        store.update(lambda r, q=q: r.questions.append(q))
    return store, t


def surface(store: GitRefStore, t: FakeTracker) -> RunRecord:
    return surfacer(store, t)(store.load())  # type: ignore[arg-type]


def test_defaulted_items_come_back_as_grouped_owner_questions(repo: Path) -> None:  # noqa: F811
    items = [item(n, "release/security") for n in range(1, 6)]
    items += [item(n, "release/final-verify") for n in (6, 7)] + [item(8, "release/standards")]
    store, t = old_run(repo, items)
    assert len(_question_rows(repo)) == 8  # listed as taken by default, one each
    assert reopen_defaulted_items(store) == 8
    rec = surface(store, t)
    asking = [q for q in rec.questions if q["status"] == "open"]
    assert [q["id"] for q in asking] == ["items-release-security", "items-release-final-verify",
                                         "item-8"]  # fmt: skip
    assert [len(q.get("members", [1])) for q in asking] == [5, 2, 1]
    assert [row["id"] for row in _question_rows(repo)] == [q["id"] for q in asking]
    assert all(q["posted"] and q["issue"] for q in asking)


def test_the_old_per_item_issues_are_closed_with_a_pointer_to_the_new_one(
    repo: Path,  # noqa: F811
) -> None:
    store, t = old_run(repo, [item(n, "release/security") for n in (1, 2, 3)] + [item(4, "ux")])
    old = {q["id"]: q["issue"] for q in store.load().questions}  # type: ignore[union-attr]
    reopen_defaulted_items(store)
    rec = surface(store, t)
    group = next(q for q in rec.questions if q["id"] == "items-release-security")
    single = next(q for q in rec.questions if q["status"] == "open" and q["id"] == "item-4")
    for n in (1, 2, 3):
        assert t.get(old[f"item-{n}"]).closed
        assert t.comments(old[f"item-{n}"])[-1].body == f"Replaced by #{group['issue']}"
    assert t.get(old["item-4"]).closed
    assert t.comments(old["item-4"])[-1].body == f"Replaced by #{single['issue']}"
    assert not t.get(group["issue"]).closed and not t.get(single["issue"]).closed
    surface(store, t)  # told once
    assert [c.body for c in t.comments(old["item-1"])].count(f"Replaced by #{group['issue']}") == 1


def test_reopening_needs_no_rewind_the_defaults_had_no_effect(repo: Path) -> None:  # noqa: F811
    store, t = old_run(repo, [item(n, "release/security") for n in (1, 2)])
    before = store.load()
    assert before is not None
    reopen_defaulted_items(store)
    rec = apply_answers(store)  # the replaced questions are not applied again
    assert (rec.status, rec.reason, rec.current, rec.recent) == (
        before.status, before.reason, before.current, before.recent)  # fmt: skip
    assert rec.items == before.items


def test_the_repair_is_done_once_and_leaves_owner_decisions_alone(repo: Path) -> None:  # noqa: F811
    store, t = old_run(repo, [item(n, "release/security") for n in (1, 2, 3)])
    store.update(lambda r: r.questions[2].update(by="owner"))  # the owner answered item-3
    assert reopen_defaulted_items(store) == 2
    assert reopen_defaulted_items(store) == 0
    rec = surface(store, t)
    group = next(q for q in rec.questions if q["status"] == "open")
    assert group["members"] == ["item-1", "item-2"]
    kept = next(q for q in rec.questions if q["id"] == "item-3")
    assert (kept["status"], kept["by"]) == ("answered", "owner")


@pytest.mark.parametrize("claim", [{}, {"resuming": "driving"}])
def test_resume_repairs_and_posts_at_once_without_touching_the_run(
    repo: Path,  # noqa: F811
    claim: dict[str, str],
) -> None:
    import os
    import socket

    from factory_engine.cli_owner import cmd_resume
    from factory_engine.trackers import TrackerConfig

    store, t = old_run(repo, [item(n, "release/security") for n in (1, 2, 3)])
    # a live process holds the run: `factory run`, or a resume that is past the answers
    me = {"pid": os.getppid(), "host": socket.gethostname(), **claim}
    store.update(lambda r: r.lease.update(me))
    assert cmd_resume(repo, "1", defs={}, tracker=t, cfg=TrackerConfig()) == 1  # not run here
    rec = store.load()
    assert rec is not None and rec.status == "running"
    (group,) = [q for q in rec.questions if q["status"] == "open"]
    assert group["id"] == "items-release-security" and group["posted"]
    assert t.get(group["issue"]).closed is False
    assert [row["id"] for row in _question_rows(repo)] == ["items-release-security"]
    assert cmd_resume(repo, "1", defs={}, tracker=t, cfg=TrackerConfig()) == 1
    assert len(t.asks) == 3 + 1  # the three old ones, and the group once


def test_a_finished_run_is_not_repaired(repo: Path) -> None:  # noqa: F811
    store, _ = old_run(repo, [item(n, "release/security") for n in (1, 2)])
    store.update(lambda r: setattr(r, "status", "done"))
    assert reopen_defaulted_items(store) == 0
