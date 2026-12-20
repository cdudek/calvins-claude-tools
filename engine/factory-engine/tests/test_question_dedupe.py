"""A review asks about its findings again at every visit: the owner sees one question per step."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_engine.questions import (
    apply_answers,
    dedupe_questions,
    record_answer,
    same_finding,
    surfacer,
)
from factory_engine.record import RunRecord
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker
from tests.test_owner_questions import repo  # noqa: F401


def item(n: int, step: str, text: str = "", **kw: Any) -> dict[str, Any]:
    return {"id": f"item-{n}", "step": step, "reason": f"security: major f{n}.ts:{n} {text or n}",
            **kw}  # fmt: skip


def run(repo: Path) -> tuple[GitRefStore, FakeTracker]:  # noqa: F811
    t = FakeTracker(author="owner")
    t.create("run", "b")
    t.separate_questions = True
    store = GitRefStore(repo, "r")
    store.init(RunRecord(run_id="r", flow="change", status="running", current="release",
                         reason="x", issue={"id": "1"}))  # fmt: skip
    return store, t


def surface(store: GitRefStore, t: FakeTracker) -> RunRecord:
    return surfacer(store, t)(store.load())  # type: ignore[arg-type]


def open_ids(rec: RunRecord) -> list[str]:
    return [q["id"] for q in rec.questions if q["status"] == "open" and q["kind"] == "item"]


def test_a_later_visit_replaces_the_open_questions_of_its_step(repo: Path) -> None:  # noqa: F811
    store, t = run(repo)
    store.update(
        lambda r: r.items.extend([item(1, "release/security"), item(2, "release/security")])
    )
    surface(store, t)
    store.update(
        lambda r: r.items.extend([item(3, "release/security"), item(4, "release/security")])
    )
    surface(store, t)
    store.update(lambda r: r.items.append(item(5, "release/security")))  # a lone one, later
    store.update(lambda r: r.items.append(item(6, "release/standards")))
    rec = surface(store, t)
    assert open_ids(rec) == ["item-5", "item-6"]  # one question per step
    old = [q for q in rec.questions if q["status"] == "superseded"]
    assert [q["replacedBy"] for q in old] == ["items-release-security-2", "item-5"]
    by = {i["id"]: i for i in rec.items}
    assert by["item-1"]["closed"].startswith("Replaced by") and "closed" not in by["item-5"]
    # the old issues close, pointing at the new one
    issue = {q["id"]: q["issue"] for q in rec.questions}
    closed = sorted(body for _, body in t.decisions if body.startswith("Replaced by"))
    assert closed == sorted(
        [f"Replaced by #{issue['items-release-security-2']}", f"Replaced by #{issue['item-5']}"]
    )
    for q in old:  # a replaced question is Not planned, not Done
        assert t.status_set[q["issue"]] == "not_planned"


def test_a_step_the_owner_split_is_not_folded_into_a_newer_group(repo: Path) -> None:  # noqa: F811
    store, t = run(repo)
    store.update(lambda r: r.items.extend([item(n, "release/security") for n in (1, 2, 3)]))
    (g,) = surface(store, t).questions
    key = next(o["key"] for o in g["options"] if o["action"] == "split")
    record_answer(store, g["id"], key, g["digest"])
    apply_answers(store)
    store.update(
        lambda r: r.items.extend([item(4, "release/security"), item(5, "release/security")])
    )
    rec = surface(store, t)
    assert open_ids(rec) == ["item-1", "item-2", "item-3", "items-release-security-2"]


def test_credential_and_approval_items_are_never_replaced(repo: Path) -> None:  # noqa: F811
    store, t = run(repo)
    both = [{"id": f"item-{n}", "step": "preflight", "kind": "credential", "reason": f"no {n}"}
            for n in (1, 2)]  # fmt: skip
    store.update(lambda r: r.items.extend(both))
    assert open_ids(surface(store, t)) == ["item-1", "item-2"]


def test_a_finding_carried_forward_is_the_same_finding() -> None:
    a = "ux: design-fidelity: finding-2: all 7 slider sections render 0 px tall"
    b = "ux: design-fidelity: carried from the previous visit: finding-2: all 7 slider sections"
    assert same_finding(a.replace("0 px tall", "0 px tall")) != same_finding(b)  # other text
    c = "design-fidelity: carried from the previous visit: finding-3: App.tsx skips AppFrame"
    d = "design-fidelity: finding-3: App.tsx skips AppFrame"
    assert same_finding(c) == same_finding(d)
    e = "accessibility: carried from the previous round (finding-1 there): 8 px overflow"
    assert same_finding(e) == "accessibility: 8 px overflow"


def test_an_identical_finding_in_one_batch_is_asked_once(repo: Path) -> None:  # noqa: F811
    store, t = run(repo)
    same = [
        {"id": "item-1", "step": "M13/ux", "reason": "ux: design-fidelity: finding-3: App skips it"},
        {"id": "item-2", "step": "M13/ux", "reason": "ux: other: finding-9: z"},
        {"id": "item-3", "step": "M13/ux",
         "reason": "ux: design-fidelity: carried from the previous visit: finding-3: App skips it"},
    ]  # fmt: skip
    store.update(lambda r: r.items.extend(same))
    rec = surface(store, t)
    (q,) = rec.questions
    assert q["members"] == ["item-1", "item-2"]
    assert next(i for i in rec.items if i["id"] == "item-3")["closed"] == "Same finding as item-1"
    assert len(surface(store, t).questions) == 1  # and it stays settled


def test_a_run_an_older_engine_left_is_repaired_on_resume(repo: Path) -> None:  # noqa: F811
    store, t = run(repo)
    for n in (1, 2, 3):  # what 2.10 did: one batch per visit
        store.update(lambda r, n=n: r.items.append(item(n, "release/final-verify")))
        store.update(lambda r, n=n: r.questions.append(
            {"id": f"item-{n}", "kind": "item", "step": "release/final-verify", "text": "q",
             "reason": "", "options": [], "status": "open", "answer": None, "applied": False,
             "posted": False, "at": float(n), "digest": "d", "never": False}))  # fmt: skip
    assert dedupe_questions(store) == 2 and dedupe_questions(store) == 0
    rec = store.load()
    assert rec is not None and open_ids(rec) == ["item-3"]
