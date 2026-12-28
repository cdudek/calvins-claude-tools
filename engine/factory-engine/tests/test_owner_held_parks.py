"""A task held for the owner's approval is asked about and parks the milestone at once, also when
other tasks of the milestone were accepted: no later step can pass with a task still open."""

from __future__ import annotations

import json
from pathlib import Path

from factory_engine.loader import SHIPPED, load_flow
from factory_engine.stepkit import native
from factory_engine.stepkit.fake import FakeTasks
from factory_engine.tasks import OWNER_PATHS, Out
from tests.test_native import FakeAgent, call, env


def test_one_held_task_parks_the_milestone_whatever_else_was_accepted(tmp_path: Path) -> None:
    tasks = FakeTasks()
    rounds = ["T1 T2", ""]
    tasks.replies["runnable"] = lambda *a: Out(True, rounds.pop(0))
    held = json.dumps([{"path": "package.json", "why": "protected path changed"}])

    def finish(t: str) -> Out:
        if t == "T2":
            text = f"T2 integrity: owner decision needed\nINTEGRITY FAIL x\n{OWNER_PATHS}{held}"
            return Out(False, text, "owner")
        tasks.recs.append({"t": "accepted", "M": "M1", "T": t})
        return Out(True, f"{t} done", "accepted")

    tasks.replies["finish"] = finish
    ms = {"id": "M1", "tasks": [{"id": "T1"}, {"id": "T2"}]}
    res = native.build_tasks(call("x", milestone=ms), env(FakeAgent(), tasks, tmp_path))

    assert res.output is not None and res.output["tasks"] == {"T1": "accepted", "T2": "open"}
    assert [(i["kind"], i["paths"]) for i in res.items] == [("owner-approval", ["package.json"])]
    build = next(s for s in load_flow(SHIPPED / "flows/milestone.yaml").steps if s.id == "build")
    assert build.next[res.output["status"]] == "park"
    assert res.output["reopenAt"] == "build"  # the approved retry builds the held task first
