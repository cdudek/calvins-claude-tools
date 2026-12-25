"""A milestone's fix step before it charges a builder: a moved gate base is measured again, and
integrity lines only the owner may approve ask the owner and record the approval."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from factory_engine import questions
from factory_engine.integrity import Result as Integrity
from factory_engine.integrity import Scope, Violation, check
from factory_engine.record import RunRecord
from factory_engine.stepkit import native
from factory_engine.stepkit.fake import FakeTasks
from factory_engine.store import MemoryStore
from factory_engine.tasks import Out
from tests.test_merge_cut import World, git
from tests.test_native import MS, FakeAgent, call, env

BASE = Violation("owner", "baseline changed: .fitness/baseline.json", ".fitness/baseline.json")
SCRIPTS = Violation("owner", "protected path changed: the scripts of package.json", "package.json")
PATHS = [".fitness/baseline.json", "package.json"]
OWNER_LOG = (
    "GATE integrity FAIL see the lines below\n"
    "INTEGRITY FAIL baseline changed: .fitness/baseline.json\n"
    "INTEGRITY FAIL protected path changed: the scripts of package.json\n"
    "GATE tests OK unit"
)


def fix(tasks: FakeTasks, tmp: Path, log: str, kind: str = "suites", **kw: Any) -> Any:
    agent = kw.pop("agent", FakeAgent())
    kw.setdefault("parent_record", lambda: None)
    res = native.builder_fix(
        call("x", milestone=MS, kind=kind, log=log), env(agent, tasks, tmp, **kw)
    )
    return res, agent


def parent_with(answer: str | None, paths: list[str] = PATHS) -> RunRecord:
    item = {"id": "item-1", "step": "M1/fix-suites", "kind": "owner-approval",
            "milestone": "M1", "paths": paths, "reason": "M1 changes files only you may approve"}  # fmt: skip
    rec = RunRecord(
        run_id="r", flow="change", items=[item], questions=[questions.item_question(item)]
    )
    if answer:
        rec.questions[0]["status"], rec.questions[0]["answer"] = "answered", answer
    return rec


def test_a_moved_gate_base_is_measured_again_without_a_builder(tmp_path: Path) -> None:
    tasks = FakeTasks()
    tasks.moved = True
    res, agent = fix(tasks, tmp_path, "GATE tests FAIL unit")
    assert res.output is not None and res.output["status"] == "done"
    assert "base moved" in res.log and agent.calls == [] and tasks.cmds() == []  # nothing charged


def test_the_recorded_target_is_stale_until_the_gate_repins_it(tmp_path: Path) -> None:
    w = World(tmp_path)
    cut = git(w.repo, "rev-parse", w.cut())
    t = w.tasks(cut)
    t.save({**t.state(), "target": git(w.repo, "rev-parse", "origin/main")})
    assert t.target_moved()
    t.save({**t.state(), "target": cut})
    assert not t.target_moved()


def test_owner_only_integrity_stops_and_opens_one_item_with_the_exact_paths(tmp_path: Path) -> None:
    tasks = FakeTasks()
    tasks.integrity = Integrity([SCRIPTS, BASE])
    res, agent = fix(tasks, tmp_path, OWNER_LOG)
    assert res.output is not None and res.output["status"] == "exhausted"
    assert agent.calls == [] and tasks.cmds() == [] and tasks.grants == []
    [item] = res.items
    assert item["kind"] == "owner-approval" and item["milestone"] == "M1" and item["paths"] == PATHS
    assert ".fitness/baseline.json (baseline changed)" in item["reason"]
    assert "package.json (protected path changed (scripts))" in item["reason"]


def test_an_accepted_answer_for_exactly_those_paths_is_recorded_as_an_owner_grant(
    tmp_path: Path,
) -> None:
    tasks = FakeTasks()
    tasks.integrity = Integrity([BASE, SCRIPTS])
    res, agent = fix(tasks, tmp_path, OWNER_LOG, parent_record=lambda: parent_with("a"))
    assert res.output is not None and res.output["status"] == "done"
    assert tasks.grants == [("owner", PATHS, "owner approved: item-1", None)]
    assert agent.calls == [] and res.items == []
    for other in (parent_with("b"), parent_with("a", [*PATHS, "more.json"]), parent_with(None)):
        held = FakeTasks()  # a block answer, other paths or no answer: the grant is not written
        held.integrity = Integrity([BASE, SCRIPTS])
        again, _ = fix(held, tmp_path, OWNER_LOG, parent_record=lambda o=other: o)  # noqa: B023
        assert again.output is not None and again.output["status"] == "exhausted"
        assert held.grants == [] and len(again.items) == 1


def test_the_owner_grant_makes_integrity_pass_those_paths(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / ".fitness").mkdir()
    (tmp_path / ".fitness/baseline.json").write_text("{}\n")
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"a": "1"}}))
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    git(tmp_path, "checkout", "-qb", "work")
    (tmp_path / ".fitness/baseline.json").write_text('{"a": 1}\n')
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"a": "2"}}))
    git(tmp_path, "commit", "-qam", "work")
    held = check(tmp_path, "main", Scope(files=["package.json"]))
    assert sorted(v.path for v in held.owner) == PATHS and not [
        v for v in held.violations if v.kind == "fix"
    ]
    approved = check(tmp_path, "main", Scope(files=["package.json"], owner_ok=PATHS))
    assert approved.ok, approved.text


def test_owner_lines_mixed_with_fixable_ones_still_go_to_a_builder_with_a_note(
    tmp_path: Path,
) -> None:
    tasks = FakeTasks()
    tasks.integrity = Integrity([BASE, Violation("fix", "outside milestone M1: src/z.ts")])
    res, agent = fix(tasks, tmp_path, OWNER_LOG + "\nINTEGRITY FAIL outside milestone M1: src/z.ts")
    assert res.output is not None and res.output["status"] == "done"
    sent = agent.calls[0].inputs["log"]
    assert "Only the owner may approve these" in sent and ".fitness/baseline.json" in sent
    assert tasks.grants[0][0] == "gap" and res.items == []
    other = FakeTasks()  # owner-only integrity next to a failing suite is a builder's round too
    other.integrity = Integrity([BASE])
    _, builder = fix(other, tmp_path, OWNER_LOG + "\nGATE tests FAIL unit: red")
    assert len(builder.calls) == 1


def test_an_owner_approval_item_has_its_own_question_and_accepting_it_reopens_the_run() -> None:
    item = parent_with(None).items[0]
    q = questions.item_question({"id": "item-1", "step": "M1/build", **item})
    assert q["text"] == "Approve the protected changes in M1?"
    assert [(o["key"], o["action"]) for o in q["options"]] == [("a", "accept"), ("b", "block")]
    assert (
        q["options"][0]["label"] == "Approve exactly these" and not q["options"][0]["recommended"]
    )
    store = MemoryStore()
    rec = parent_with("a")
    rec.status, rec.reason = "park", "M1: owner approval"
    store.init(rec)
    assert questions.apply_answers(store).status == "running"
    plain = RunRecord(run_id="r", flow="change", status="park")  # an ordinary item: no change
    plain.items = [{"id": "item-1", "step": "review", "reason": "x"}]
    plain.questions = [questions.item_question(plain.items[0])]
    plain.questions[0].update(status="answered", answer="a")
    other = MemoryStore()
    other.init(plain)
    assert questions.apply_answers(other).status == "park"


# ---- a task the gate holds for protected paths: the owner is asked, and the answer is a grant ----

HELD = (
    "T1 integrity: owner decision needed\n"
    "INTEGRITY FAIL protected path changed: the scripts of package.json\n"
    'OWNER PATHS [{"path": "package.json", "why": '
    '"protected path changed: the scripts of package.json"}]'
)
ONE = {"id": "M1", "tasks": [{"id": "T1"}]}


def build(tmp: Path, **kw: Any) -> tuple[Any, FakeTasks]:
    tasks = FakeTasks({"runnable": Out(True, "T1"), "finish": Out(False, HELD, "owner")})
    res = native.build_tasks(call("x", milestone=ONE), env(FakeAgent(), tasks, tmp, **kw))
    return res, tasks


def test_a_task_held_for_protected_paths_opens_an_owner_approval_item(tmp_path: Path) -> None:
    res, tasks = build(tmp_path, parent_record=lambda: None)
    [item] = res.items
    assert item["kind"] == "owner-approval" and item["milestone"] == "M1"
    assert item["task"] == "T1" and item["paths"] == ["package.json"]
    assert (
        "task T1" in item["reason"]
        and "package.json (protected path changed (scripts))" in item["reason"]
    )
    q = questions.item_question({"id": "item-1", "step": "M1/build", **item})
    assert q["text"] == "Approve the protected changes in M1?" and q["never"]
    assert tasks.grants == []


def test_the_owners_approval_of_a_held_task_is_granted_before_its_next_pass(tmp_path: Path) -> None:
    item = {"id": "item-1", "step": "M1/build", "kind": "owner-approval", "milestone": "M1",
            "task": "T1", "paths": ["package.json"], "reason": "r"}  # fmt: skip
    rec = RunRecord(
        run_id="r", flow="change", items=[item], questions=[questions.item_question(item)]
    )
    rec.questions[0].update(status="answered", answer="a")
    _, tasks = build(tmp_path, parent_record=lambda: rec)
    assert tasks.grants == [("owner", ["package.json"], "owner approved: item-1", "T1")]
    rec.questions[0]["answer"] = "b"  # a block answer grants nothing
    _, again = build(tmp_path, parent_record=lambda: rec)
    assert again.grants == []


def test_approving_a_held_task_sends_the_run_back_to_its_milestones_step() -> None:
    item = {"id": "item-1", "step": "M1/build", "kind": "owner-approval", "milestone": "M1",
            "task": "T1", "paths": ["package.json"], "reason": "r"}  # fmt: skip
    rec = RunRecord(run_id="r", flow="change", status="park", current="release", items=[item],
                    data={"milestones": {"output": {}}})  # fmt: skip
    rec.questions = [questions.item_question(item)]
    rec.questions[0].update(status="answered", answer="a")
    store = MemoryStore()
    store.init(rec)
    after = questions.apply_answers(store)
    assert after.status == "running" and after.current == "milestones"
    assert after.data["milestones"]["unavailable"] == "reopened"


# ---- the park itself offers the approval ----


def test_the_park_question_approves_the_paths_and_the_next_check_records_the_grant(
    tmp_path: Path,
) -> None:
    rec = parent_with(None)
    rec.items[0]["reason"] = "M1 changes files only you may approve: package.json"
    rec.status, rec.current = "park", "release"
    rec.reason = f"`release` -> parked: {rec.items[0]['reason']}. No builder can fix this."
    q = questions.stop_question(rec, 1)
    [pick] = [o for o in q["options"] if o["action"] == questions.APPROVE_PATHS]
    assert pick["label"] == f"Approve {', '.join(PATHS)} for M1"
    assert not any(o["recommended"] for o in q["options"])  # never taken by default
    q.update(status="answered", answer=pick["key"])
    rec.questions.append(q)
    store = MemoryStore()
    store.init(rec)
    after = questions.apply_answers(store)
    assert after.status == "running" and not after.reopened
    tasks = FakeTasks()
    tasks.integrity = Integrity([BASE, SCRIPTS])
    res, _ = fix(tasks, tmp_path, OWNER_LOG, parent_record=lambda: after)
    assert res.output is not None and res.output["status"] == "done"
    assert tasks.grants == [("owner", PATHS, "owner approved: item-1", None)]
    after.status = "park"  # answered: the next stop does not ask for it again
    again = questions.stop_question(after, 2)
    assert questions.APPROVE_PATHS not in [o["action"] for o in again["options"]]
