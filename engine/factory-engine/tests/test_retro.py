"""The retro record: written by code when a run ends, read by `factory improve` and `weekly`."""

from __future__ import annotations

from factory_engine.events import EventLog
from factory_engine.executor import Executor
from factory_engine.fakes import ScriptedPorts
from factory_engine.loader import load_flow
from factory_engine.record import RunRecord
from factory_engine.retro import build
from factory_engine.schema import StepDef
from factory_engine.store import MemoryStore
from tests.conftest import M1
from tests.test_executor import plan

DONE = {"build": ["done"], "suites": ["passed"], "gate": ["passed"], "verify": ["passed"],
        "ship": ["local"]}  # fmt: skip


def run_flow(defs: dict[str, StepDef], script: dict[str, list[str]], clock: list[float]):  # type: ignore[no-untyped-def]
    flow = load_flow(M1 / "flows" / "milestone.yaml")
    store = MemoryStore()
    ex = Executor(flow, defs, store, ScriptedPorts(script).ports, EventLog(), run_id="r1",
                  clock=lambda: clock.pop(0) if len(clock) > 1 else clock[0])  # fmt: skip
    ex.start(plan())
    return ex.run(), store


def test_done_run_gets_a_retro(defs: dict[str, StepDef]) -> None:
    rec, store = run_flow(defs, DONE, [100.0])
    stored = store.load()
    assert stored is not None and stored.retro == rec.retro
    assert rec.retro["outcome"] == "done"
    assert rec.retro["failureMode"] == "none"
    assert rec.retro["fixRounds"] == 0 and rec.retro["parks"] == 0
    assert rec.retro["seconds"] >= 0 and rec.retro["visits"] == sum(rec.visits.values())


def test_blocked_run_is_labelled_by_its_stopping_step() -> None:
    rec = RunRecord(run_id="r", flow="f", status="blocked", reason="x", current="gate",
                    visits={"build": 1, "fix-1": 2}, started=10.0,
                    questions=[{"kind": "decision", "text": "Take a or b?", "status": "open"}])  # fmt: skip
    r = build(rec, 70.0)
    assert r["outcome"] == "blocked" and r["failureMode"] == "blocked:gate"
    assert r["seconds"] == 60.0 and r["fixRounds"] == 2 and r["parks"] == 1
    assert r["reason"] == "x"


def test_exhausted_step_is_the_failure_mode() -> None:
    rec = RunRecord(run_id="r", flow="f", status="blocked", current="gate",
                    outcomes={"build": "done", "verify": "exhausted"}, started=0.0)  # fmt: skip
    assert build(rec, 1.0)["failureMode"] == "exhausted:verify"
