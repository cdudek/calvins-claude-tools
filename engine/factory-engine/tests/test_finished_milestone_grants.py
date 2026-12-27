"""A fix round blocked on a file a finished milestone owns gets that file (seen on a real run: a
second header sat in a card an earlier milestone built, the round could not touch it, and the
run parked; the round before it had put screen rules in the global stylesheet instead)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from factory_engine.ports import Result, StepCall
from factory_engine.stepkit import native
from factory_engine.stepkit.fake import FakeTasks
from factory_engine.tasks import Out, milestone_scope

from .test_native import FakeAgent, call, env
from .test_tasks import World

LATER = [
    {"id": "M1", "tasks": [{"id": "T1", "files": ["src/ui/Card.tsx", "src/shared.ts"]}]},
    {"id": "M2", "tasks": [{"id": "T2", "files": ["src/Screen.tsx"]}]},
    {"id": "M3", "tasks": [{"id": "T3", "files": ["src/Panel.tsx", "src/shared.ts"]}]},
]
M1_MERGED = [{"t": "merged", "M": "M1"}]


class AsksOnce(FakeAgent):
    """Blocked on `notes` until its brief carries `granted`."""

    def __init__(self, notes: str) -> None:
        super().__init__()
        self.notes = notes

    def run(self, call: StepCall) -> Result:
        res = replace(super().run(call), session="s1")
        blocked = {"status": "blocked", "commits": [], "notes": self.notes}
        return res if "granted" in call.inputs else Result(output=blocked, session="s1")


def blocked_round(
    tmp_path: Path, notes: str, recs: list[dict[str, Any]]
) -> tuple[AsksOnce, FakeTasks]:
    tasks, agent = FakeTasks(recs=recs), AsksOnce(notes)
    native.builder_fix(
        call("x", milestone=LATER[1], kind="bug", log="two headers"),
        env(agent, tasks, tmp_path, plan={"milestones": LATER}),
    )
    return agent, tasks


def test_a_blocked_fix_gets_the_finished_milestones_file_it_cites(tmp_path: Path) -> None:
    agent, tasks = blocked_round(tmp_path, "hardcoded in src/ui/Card.tsx:156 (and :181)", M1_MERGED)
    assert [c.inputs.get("granted") for c in agent.calls] == [None, ["src/ui/Card.tsx"]]
    assert agent.calls[1].inputs["owned"] == ["src/Screen.tsx", "src/ui/Card.tsx"]
    # a resumed session is sent only its feedback, never the new inputs
    assert "src/ui/Card.tsx" in str(agent.calls[1].feedback)
    assert [g[1] for g in tasks.grants] == [["src/Screen.tsx"], ["src/ui/Card.tsx"]]


@pytest.mark.parametrize(
    ("notes", "recs"),
    [
        ("hardcoded in src/ui/Card.tsx:156", []),  # its milestone is not merged
        ("hardcoded in src/ui/Card.tsx:156", [*M1_MERGED, {"t": "reopen", "M": "M1"}]),
        ("the cause is src/Panel.tsx:3", M1_MERGED),  # a milestone that may run beside this one
        ("the cause is src/shared.ts:3", M1_MERGED),  # one still to come owns it too
        ("the cause is src/nobody.ts:3", M1_MERGED),
        ("see src/ui/Card.tsx", M1_MERGED),  # a mention, not a cited line
    ],
)
def test_a_blocked_fix_gets_no_other_file(
    tmp_path: Path, notes: str, recs: list[dict[str, Any]]
) -> None:
    agent, tasks = blocked_round(tmp_path, notes, recs)
    assert len(agent.calls) == 1 and len(tasks.grants) == 1


def test_a_protected_file_of_a_finished_milestone_is_never_granted(tmp_path: Path) -> None:
    e = env(
        FakeAgent(), FakeTasks(), tmp_path, plan={"milestones": LATER, "protected": ["src/ui/**"]}
    )
    said = {"status": "blocked", "notes": "src/ui/Card.tsx:156"}
    assert native.free_files(e, said, [], M1_MERGED, "M2") == []


def test_a_task_gets_the_finished_milestones_files_it_needs_and_a_second_pass(
    tmp_path: Path,
) -> None:  # a guard test caught real slips in earlier screens and its task could never pass
    tasks = FakeTasks(recs=[*M1_MERGED])
    rounds = ["T2", "T2", ""]
    tasks.replies["runnable"] = lambda *a: Out(True, rounds.pop(0))
    tasks.replies["start"] = lambda t: Out(True, t, "started", tmp_path / t)
    tasks.replies["finish"] = [Out(False, "tests fail", "refused"), Out(True, "ok", "accepted")]
    needs = ["src/ui/Card.tsx", "src/Panel.tsx", "src/Screen.tsx"]
    agent = FakeAgent({"builder": {"status": "built", "needs": needs}})
    res = native.build_tasks(
        call("x", milestone=LATER[1]), env(agent, tasks, tmp_path, plan={"milestones": LATER})
    )
    # not the later milestone's file, not its own
    assert [g[:2] + g[3:] for g in tasks.grants] == [("widen", ["src/ui/Card.tsx"], "T2")]
    assert "granted for the next pass: src/ui/Card.tsx" in agent.calls[1].inputs["refused"]
    assert res.log.count("round ") == 2


def test_a_stored_output_file_asked_for_in_needs_names_the_request_that_opens_it(
    tmp_path: Path,
) -> None:
    """Run components-and-layouts M4: T8 asked twice for the stored HTML its approved redesign
    changed, was told nothing, and its milestone parked with the task open."""
    tasks = FakeTasks()
    tasks.replies["finish"] = [Out(False, "tests fail", "refused"), Out(True, "ok", "accepted")]
    path = "tests/ui/ssr/page-header.html"
    agent = FakeAgent({"builder": {"status": "built", "needs": [path]}})
    native.build_tasks(
        call("x", milestone=LATER[1]), env(agent, tasks, tmp_path, plan={"milestones": LATER})
    )
    assert tasks.grants == []  # the quote opens it, never the builder's word alone
    refused = agent.calls[1].inputs["refused"]
    assert path in refused and ".factory-test-edit.json" in refused


def test_a_granted_file_is_in_the_tasks_scope_and_the_milestones(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.t.grant("widen", ["lib/finished.ts"], "asked for", "T1")
    recs = w.t.records()
    st = {"target": "HEAD"}
    assert "lib/finished.ts" in w.t.scope("T1", st, []).files
    assert "lib/finished.ts" not in w.t.scope("T2", st, []).files
    assert "lib/finished.ts" in milestone_scope(w.t.plan, w.t.m, recs, None).files


def test_a_tasks_refusals_never_spend_the_milestones_repair_budget(tmp_path: Path) -> None:
    w = World(tmp_path)
    for _ in range(4):
        w.t.attempt("builder", "refused", "T1")
    first = w.t.attempt("builder", "the milestone's own bug")
    assert first.n == 1 and not first.spent


@pytest.mark.parametrize(
    ("path", "ok"),
    [
        ("src/ui/layouts/Box.css", True),
        ("docs/ux/sitemap.json", True),  # a new page needed its entry; no task listed the file
        ("src/other/Box.css", True),
        ("src/loose.ts", False),
        ("src/ui/Card.test.tsx", False),
        ("src/ui/../../.github/ci.yml", False),
        (".config/checks/rules/kit.mjs", False),
        ("scripts/ci-local", False),
        ("package.json", False),
    ],
)
def test_a_source_or_docs_file_no_task_owns_is_granted(
    tmp_path: Path, path: str, ok: bool
) -> None:
    e = env(FakeAgent(), FakeTasks(), tmp_path, plan={"milestones": LATER})
    said = {"status": "built", "needs": [path]}
    assert native.free_files(e, said, [], M1_MERGED, "M2") == [path] * ok


def test_a_file_of_a_milestone_that_waits_for_this_one_is_granted(tmp_path: Path) -> None:
    """Run backend-and-data: a fix in M2 needed a query only M10 lists, and M10 waits for M2."""
    chain = [
        {"id": "M2", "tasks": [{"id": "T2", "files": ["src/a.ts"]}, {"id": "T9", "files": ["src/z.ts"]}]},
        {"id": "M3", "tasks": [{"id": "T3", "files": ["src/b.ts"], "needs": ["T2"]}]},
        {"id": "M4", "tasks": [{"id": "T4", "files": ["src/query.ts"], "needs": ["T3"]}]},
        {"id": "M5", "tasks": [{"id": "T5", "files": ["src/side.ts"]}]},
    ]  # fmt: skip
    e = env(FakeAgent(), FakeTasks(), tmp_path, plan={"milestones": chain})
    said = {"needs": ["src/b.ts", "src/query.ts", "src/side.ts", "src/z.ts"]}
    # not the file of a milestone nothing orders after this one, nor a sibling task's
    assert native.free_files(e, said, ["src/a.ts"], [], "M2") == ["src/b.ts", "src/query.ts"]
