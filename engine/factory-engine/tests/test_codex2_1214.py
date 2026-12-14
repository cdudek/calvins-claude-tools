"""Fixes of the second independent review of the proof-integrity work (codex review 2)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_engine import risk
from factory_engine.context import call_name
from factory_engine.stepkit import native
from factory_engine.stepkit.fake import FakeTasks
from factory_engine.tasks import Out
from tests.test_light_path import UI, ProbingAgent
from tests.test_native import call, env


def _agent(answers: list[dict[str, Any]], ctx_holder: list[Any]) -> Any:
    it = iter(answers)

    class Agent(ProbingAgent):
        def run(self, c: Any) -> Any:
            ctx_holder[0].log_path(c).parent.mkdir(parents=True, exist_ok=True)
            ctx_holder[0].log_path(c).write_text("x")  # the log the child process would open
            return type(super().run(c))(output=next(it))

    return Agent()


def _evidence(result: str) -> dict[str, Any]:
    return {"status": "built", "evidence": [
        {"req": "req-1", "command": "curl /a", "observed": "200", "result": result}]}  # fmt: skip


def _build(tmp: Path, finishes: list[Out], answers: list[dict[str, Any]]) -> FakeTasks:
    holder: list[Any] = [None]
    tasks = FakeTasks()
    tasks.replies["session_tasks"] = [Out(True, "T1 T2 T3"), Out(True, "T1 T2 T3"), Out(True, "")]
    it = iter(finishes)
    tasks.replies["finish_session"] = lambda order: next(it)
    e = env(_agent(answers, holder), tasks, tmp)
    holder[0] = e.ctx
    native.build_tasks(call("x", milestone=risk.collapse(UI)), e)
    return tasks


def test_a_refused_dirty_tree_records_no_evidence(tmp_path: Path) -> None:
    """The proof ran against uncommitted work that the retry may discard: HEAD never held it."""
    dirty = Out(False, "refused: uncommitted or untracked changes: x", "refused", dirty=True)
    tasks = _build(tmp_path, [dirty, Out(True, "OK", "accepted")],
                   [_evidence("PASS"), _evidence("INCONCLUSIVE")])  # fmt: skip
    assert [r["result"] for r in tasks.recs if r.get("t") == "evidence"] == ["INCONCLUSIVE"]


def test_each_builder_invocation_has_its_own_log_id(tmp_path: Path) -> None:
    clean = Out(False, "refused: AGENTS.md", "refused")
    tasks = _build(tmp_path, [clean, Out(True, "OK", "accepted")],
                   [_evidence("PASS"), _evidence("INCONCLUSIVE")])  # fmt: skip
    logs = [r["log"] for r in tasks.recs if r.get("t") == "evidence"]
    assert len(logs) == 2 and logs[0] != logs[1]


def test_call_name_numbers_a_retry_only() -> None:
    c = call("x", attempt=1)
    assert call_name(c) == "s-v1-i1" and call_name(call("x", attempt=2)) == "s-v1-i1-a2"
