"""A fix round blocked on a file a finished milestone owns gets that file (seen on a real run: a
second header sat in a card an earlier milestone built, the round could not touch it, and the
run parked; the round before it had put screen rules in the global stylesheet instead)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine.ports import Result, StepCall
from factory_engine.stepkit import native
from factory_engine.stepkit.fake import FakeTasks

from .test_native import FakeAgent, call, env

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
        res = super().run(call)
        blocked = {"status": "blocked", "commits": [], "notes": self.notes}
        return res if "granted" in call.inputs else Result(output=blocked)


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
    assert [g[1] for g in tasks.grants] == [["src/Screen.tsx"], ["src/ui/Card.tsx"]]


@pytest.mark.parametrize(
    ("notes", "recs"),
    [
        ("hardcoded in src/ui/Card.tsx:156", []),  # its milestone is not merged
        ("hardcoded in src/ui/Card.tsx:156", [*M1_MERGED, {"t": "reopen", "M": "M1"}]),
        ("the cause is src/Panel.tsx:3", M1_MERGED),  # a milestone still to come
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
    assert native.finished_files(e, said, [], M1_MERGED) == []
