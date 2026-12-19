"""A hand-back that fails only in a test another task committed is deferred to the milestone's
suites, not charged to the builder (nymphes M2: three preview tasks vs M1's empty-state test)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_engine import ledger
from factory_engine.stepkit import native, publish
from factory_engine.stepkit.fake import FakeShell, FakeTasks
from factory_engine.tasks import deferred

from .test_native import FakeAgent, call, env
from .test_tasks import SLUG, World

FAIL = "echo 'FAIL  src/b.test.ts > empty state'; echo 'not ok'; exit 1"
MS = {
    "id": "M1",
    "tasks": [
        {"id": "T1", "files": ["src/a.ts"]},
        {"id": "T2", "files": ["src/b.ts", "src/b.test.ts"]},
    ],
}


def test_a_failure_only_in_another_tasks_test_is_deferred_not_charged(tmp_path: Path) -> None:
    w = World(tmp_path, tests={"related": "true"}, milestones=[MS])
    w.t.target()
    w.build("T2", {"src/b.ts": "b2\n", "src/b.test.ts": "it('empty', () => {})\n"})
    assert w.t.finish("T2").ok
    w.t.plan["tests"] = {"related": FAIL}  # the next task's hand-back goes red in T2's test
    w.build("T1", {"src/a.ts": "a2\n"})
    out = w.t.finish("T1")
    assert out.ok and out.kind == "accepted", out.text
    recs = ledger.read(w.main, SLUG)
    assert [r for r in recs if r["t"] == "attempt"] == []
    (d,) = deferred(recs)
    assert d["T"] == "T1" and d["files"] == ["src/b.test.ts"]
    assert d["owners"] == {"src/b.test.ts": "T2"} and "another task" in d["why"]


def test_a_failure_in_the_tasks_own_test_or_an_old_test_is_still_refused(tmp_path: Path) -> None:
    own = "echo 'FAIL  src/a.test.ts'; exit 1"  # a test from before the change
    w = World(tmp_path, tests={"related": own}, milestones=[MS])
    w.t.target()
    w.build("T1", {"src/a.ts": "a2\n"})
    assert w.t.finish("T1").kind == "refused"
    (tmp_path / "x").mkdir()
    w = World(tmp_path / "x", tests={"related": "echo 'FAIL src/a.ts src/b.test.ts'; exit 1"},
              milestones=[MS])  # fmt: skip
    w.t.target()
    w.build("T2", {"src/b.ts": "b2\n", "src/b.test.ts": "it('x', () => {})\n"})
    assert w.t.finish("T2").kind == "refused"  # its own test, and its own source, fail


def test_a_repair_round_may_edit_the_deferred_test_and_the_pr_lists_it(tmp_path: Path) -> None:
    rec = {"t": "deferred", "M": "M1", "T": "T1", "files": ["src/b.test.ts"], "why": "w",
           "owners": {"src/b.test.ts": "T2"}, "blobs": {"src/b.test.ts": "old"}}  # fmt: skip
    tasks = FakeTasks(recs=[rec])
    shell = FakeShell({"git rev-parse": (0, "new")})
    res = native.builder_fix(
        call("x", milestone={"id": "M1", "tasks": []}, kind="suites", log="red"),
        env(FakeAgent(), tasks, tmp_path, shell=shell),
    )
    assert res.output is not None
    assert tasks.grants[0][0] == "gap" and "src/b.test.ts" in tasks.grants[0][1]
    lines = publish.flagged_lines(tasks.recs)
    assert len(lines) == 1 and "src/b.test.ts" in lines[0] and "T2's test" in lines[0]
    assert "T1" in lines[0] and "old test edited" in lines[0]


def test_an_unedited_deferred_test_is_not_listed(tmp_path: Path) -> None:
    rec: dict[str, Any] = {
        "t": "deferred",
        "M": "M1",
        "T": "T1",
        "files": ["f"],
        "blobs": {"f": "s"},
    }
    tasks = FakeTasks(recs=[rec])
    native.note_edited_tests(env(FakeAgent(), tasks, tmp_path, shell=FakeShell({"git rev-parse": (0, "s")})),
                             tasks, tmp_path, "M1-gap1")  # fmt: skip
    assert publish.flagged_lines(tasks.recs) == []
