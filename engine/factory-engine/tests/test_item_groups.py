"""Items opened by one step become ONE question for the owner, never one issue per finding."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine.questions import apply_answers, group_question, record_answer, surfacer
from factory_engine.record import RunRecord
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker
from tests.test_owner_questions import repo  # noqa: F401


def item(n: int, step: str, severity: str = "major", **kw: Any) -> dict[str, Any]:
    file = f"src/f{n}.ts"
    msg = f"Finding {n} breaks the thing. A second sentence."
    return {"id": f"item-{n}", "step": step, "reason": f"security: {severity} {file}:{n} {msg}",
            "finding": {"file": file, "line": n, "message": msg, "severity": severity}, **kw}  # fmt: skip


def run(repo: Path, items: list[dict[str, Any]]) -> tuple[GitRefStore, FakeTracker]:  # noqa: F811
    t = FakeTracker(author="owner")
    t.create("run", "b")
    t.separate_questions = True
    store = GitRefStore(repo, "r")
    store.init(RunRecord(run_id="r", flow="change", status="running", issue={"id": "1"}))
    store.update(lambda r: r.items.extend(items))
    return store, t


def surface(store: GitRefStore, t: FakeTracker) -> RunRecord:
    return surfacer(store, t)(store.load())  # type: ignore[arg-type]


def test_the_items_of_one_step_are_one_question_with_one_issue(repo: Path) -> None:  # noqa: F811
    items = [item(n, "release/security", "blocker" if n == 1 else "major") for n in range(1, 22)]
    store, t = run(repo, [*items, item(22, "release/standards")])
    rec = surface(store, t)
    group, single = rec.questions
    assert group["id"] == "items-release-security" and len(group["members"]) == 21
    assert group["status"] == "open" and group["never"] is True
    assert single["id"] == "item-22" and "members" not in single  # one item: as before
    assert len(t.asks) == 2  # 22 findings, 2 issues
    body = t.asks[0][1]
    assert "21 open items from release/security: 1 blocker, 20 major" in body
    above, _, below = body.partition("<details>")
    assert "src/f2.ts:2" in above and "src/f21.ts" not in above  # the top lines above the fold
    assert "src/f21.ts:21" in below  # the rest in the collapsible list


def key(q: dict[str, Any], action: str) -> str:
    return str(next(o["key"] for o in q["options"] if o["action"] == action))


def test_the_options_are_real_and_only_the_release_fix_is_recommended(
    repo: Path,  # noqa: F811
) -> None:
    store, t = run(repo, [item(n, "release/security") for n in (1, 2)])
    (q,) = surface(store, t).questions
    assert [o["action"] for o in q["options"]] == ["fix-round", "accept", "split", "block"]
    assert [o["key"] for o in q["options"]] == ["a", "b", "c", "d"]
    assert [o["recommended"] for o in q["options"]] == [True, False, False, False]
    plain = group_question("milestones", [item(n, "milestones") for n in (1, 2)], "items-m")
    assert [o["action"] for o in plain["options"]] == ["accept", "split", "block"]
    assert not any(o["recommended"] for o in plain["options"])  # no offer outside the release
    assert all(o["leads"] for o in q["options"]) and len(q["text"].split()) <= 15


def test_items_arriving_later_get_their_own_group_with_a_fresh_id(repo: Path) -> None:  # noqa: F811
    store, t = run(repo, [item(n, "release/security") for n in (1, 2)])
    surface(store, t)
    store.update(
        lambda r: r.items.extend([item(3, "release/security"), item(4, "release/security")])
    )
    qs = surface(store, t).questions
    assert [q["id"] for q in qs] == ["items-release-security", "items-release-security-2"]
    assert qs[1]["members"] == ["item-3", "item-4"]


def test_credential_items_stay_one_question_each(repo: Path) -> None:  # noqa: F811
    items = [{"id": f"item-{n}", "step": "preflight", "kind": "credential", "reason": "no token"}
             for n in (1, 2)]  # fmt: skip
    store, t = run(repo, items)
    assert [q["id"] for q in surface(store, t).questions] == ["item-1", "item-2"]


def test_accepting_the_group_changes_nothing_and_goes_on(repo: Path) -> None:  # noqa: F811
    store, t = run(repo, [item(n, "release/security") for n in (1, 2)])
    (q,) = surface(store, t).questions
    record_answer(store, q["id"], key(q, "accept"), q["digest"])
    rec = apply_answers(store)
    assert rec.status == "running" and len(rec.questions) == 1 and len(rec.items) == 2


def test_review_each_splits_the_group_into_one_question_per_item(repo: Path) -> None:  # noqa: F811
    store, t = run(repo, [item(n, "release/security") for n in (1, 2, 3)])
    (q,) = surface(store, t).questions
    record_answer(store, q["id"], key(q, "split"), q["digest"])
    rec = apply_answers(store)
    assert [x["id"] for x in rec.questions] == [q["id"], "item-1", "item-2", "item-3"]
    assert {x["status"] for x in rec.questions[1:]} == {"open"}
    rec = surface(store, t)  # posted, and not grouped again
    assert [x["id"] for x in rec.questions][1:] == ["item-1", "item-2", "item-3"]
    assert all(x["posted"] for x in rec.questions)
    assert rec.status == "running"


def test_blocking_the_group_blocks_the_run(repo: Path) -> None:  # noqa: F811
    store, t = run(repo, [item(n, "release/security") for n in (1, 2)])
    (q,) = surface(store, t).questions
    record_answer(store, q["id"], key(q, "block"), q["digest"])
    rec = apply_answers(store)
    assert rec.status == "blocked" and q["id"] in rec.reason


@pytest.mark.defaults
def test_a_group_is_never_decided_by_default(repo: Path) -> None:  # noqa: F811
    store, t = run(repo, [item(n, "release/security") for n in (1, 2)])
    (q,) = surface(store, t).questions
    assert (q["status"], q["answer"]) == ("open", None)
