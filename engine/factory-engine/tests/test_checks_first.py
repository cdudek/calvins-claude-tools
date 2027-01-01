"""The project's own checks, as `verify` runs them, before any suite of a milestone. Only a failure
that is surely the code's stops there; it proves nothing, and `verify` runs its own as before."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from factory_engine.events import EventLog
from factory_engine.executor import Executor
from factory_engine.fakes import ScriptedPorts
from factory_engine.loader import SHIPPED, load_merged
from factory_engine.ports import Result, StepCall
from factory_engine.record import RunRecord
from factory_engine.stepkit import checks, gate, kit, told, verify
from factory_engine.store import MemoryStore
from tests.test_check_order import _place, counted, ran  # noqa: F401 - _place is a fixture
from tests.test_flows import DEFS, PLAN, VALID, tiered
from tests.test_flows import run as walk
from tests.test_gate_run import Fixture, git


def candidate(tmp: Path, *commands: str) -> Fixture:
    f = Fixture(tmp, [counted("suite", "true", tmp)])
    f.commit("b.txt")
    listed = [{"command": c} for c in commands]
    (f.repo / ".factory/factory.yaml").write_text(json.dumps({"checks": listed}))
    f.doc["inputs"]["setup"] = "true"
    return f


def look(f: Fixture) -> dict[str, Any]:
    """The step, run and eval, as the executor calls them."""
    out = verify.early_run(f.doc, f.kit)
    return verify.early_eval({**f.doc, "output": out["output"], "iteration": 1}, f.kit)


def review(f: Fixture) -> dict[str, Any]:
    """`verify` on the same commit."""
    exp = {"candidate": git(f.repo, "rev-parse", "HEAD"), "requirements": []}
    return verify.evaluate({"inputs": {**f.doc["inputs"], "expected": exp}}, f.kit)


# ---- red ----


def test_a_red_check_gives_the_outcome_and_the_words_of_verify(tmp_path: Path) -> None:
    f = candidate(tmp_path, "echo 'src/a.ts:1: wrong import'; exit 1", "echo two; exit 2")
    early, late = look(f), review(f)
    assert early == late and early["outcome"] == "bug"
    assert (
        early["log"].startswith(told.CHECKS_FAILED) and "src/a.ts:1: wrong import" in early["log"]
    )
    # what the step's log holds beside it does not reach the builder
    step_log = f"{verify.early_run(f.doc, f.kit)['log']}\n{early['log']}"
    assert told.order(step_log, [], "M1") == told.order(late["log"], [], "M1") == early["log"]


def test_red_goes_to_the_repair_of_verify_and_no_suite_starts() -> None:
    script = {"build": ["done"], "checks": ["bug"], "fix-checks": ["exhausted"]}
    rec, path = walk("milestone", script)
    assert rec.status == "park" and path[-3:] == ["risk", "checks", "fix-checks(exhausted)"]
    steps = load_merged(SHIPPED / "flows" / "milestone.yaml")[0].by_id()
    mine, theirs = steps["fix-checks"], steps["fix-bug"]
    assert mine.with_ == {**theirs.with_, "log": "steps.checks.log"}
    assert (mine.uses, mine.agent, mine.next) == (theirs.uses, theirs.agent, theirs.next)


def test_nothing_but_the_look_and_a_poll_leads_to_the_suites() -> None:
    steps = load_merged(SHIPPED / "flows" / "milestone.yaml")[0].steps
    assert {s.id for s in steps if "suites" in s.next.values()} == {"checks", "suites"}


# ---- green ----


def test_green_starts_the_suites_and_is_a_pass_for_nobody(tmp_path: Path) -> None:
    f = candidate(tmp_path, f"echo check >> {tmp_path}/ran")
    before = f.leg.records()
    assert look(f)["outcome"] == "clear" and ran(tmp_path) == ["check"]
    assert f.leg.records() == before
    out = gate.suites_run(f.doc, f.kit)
    assert gate.suites_eval(out, f.kit)["outcome"] == "passed" and ran(tmp_path) == ["suite"]
    review(f)  # it runs its own check, it does not read that one
    assert ran(tmp_path) == ["check"]
    assert [r["result"] for r in f.leg.records() if r.get("kind") == "checks"] == ["PASS"]


# ---- the machine is never the code ----


@pytest.mark.parametrize(
    "commands",
    [
        ["no-such-tool"],
        ["echo 'write: No space left on device'; exit 1"],
        ["echo 'timed out after 600 s'; exit 1"],
        ["exit 124"],  # what `timeout` says
        ["kill -9 $$"],
        ["echo 'src/a.ts:1: wrong'; exit 1", "no-such-tool"],  # the code failed beside it
    ],
)
def test_a_failure_the_machine_had_a_part_in_lets_the_suites_start(
    tmp_path: Path, commands: list[str]
) -> None:
    f = candidate(tmp_path, *commands)
    assert look(f)["outcome"] == "clear"


def test_a_check_cut_off_at_the_limit_of_a_command_lets_the_suites_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = candidate(tmp_path, "sleep 30; exit 1")
    monkeypatch.setattr(kit, "TIMEOUT", 1)
    assert look(f)["outcome"] == "clear"


def test_a_setup_that_fails_or_a_look_that_breaks_off_lets_the_suites_start(tmp_path: Path) -> None:
    f = candidate(tmp_path, "exit 1")
    f.doc["inputs"]["setup"] = "exit 1"
    assert look(f)["outcome"] == "clear"
    # killed, or a full disk: the step has no output, and its log is not the code's fault either
    got = verify.early_eval({**f.doc, "output": None, "iteration": 1}, f.kit)
    assert got["outcome"] == "clear" and not checks.environment(got["log"])


# ---- stopped in the middle ----


class Cut(ScriptedPorts):
    """The engine is stopped the first time `at` runs."""

    def __init__(self, script: dict[str, list[Any]], at: str) -> None:
        super().__init__(script)
        self.at = at

    def run(self, call: StepCall) -> Result:
        if call.step == self.at and call.phase == "run":
            self.at = ""
            raise KeyboardInterrupt
        return super().run(call)

    def visited(self) -> list[str]:
        return [c.step for c in self.calls if c.phase == "run"]


GREEN: dict[str, list[Any]] = {
    "build": ["done"], "risk": [tiered()], "checks": ["clear"], "suites": ["passed"],
    "gate": ["passed"], "verify": [{"outcome": "passed", "output": VALID["verifier"]}],
    "ship": ["local"],
}  # fmt: skip
STATIONS = ["build", "risk", "checks", "suites", "gate", "verify", "ship"]


@pytest.mark.parametrize("at", ["checks", "suites"])
def test_a_run_stopped_in_the_look_or_in_the_suites_goes_on_there(at: str) -> None:
    flow = load_merged(SHIPPED / "flows" / "milestone.yaml")[0]
    ports, store = Cut(GREEN, at), MemoryStore()
    ex = Executor(flow, DEFS, store, ports.ports, EventLog())
    ex.start({**PLAN})
    with pytest.raises(KeyboardInterrupt):
        ex.run()
    assert Executor(flow, DEFS, store, ports.ports, EventLog()).run().status == "done"
    assert ports.visited() == STATIONS  # each once: a stop in the suites brings no second look


@pytest.mark.parametrize("at", ["suites", "fix-suites"])
def test_a_run_of_the_flow_before_this_step_goes_on(at: str) -> None:
    flow = load_merged(SHIPPED / "flows" / "milestone.yaml")[0]
    old = replace(flow, steps=[
        replace(s, next={k: "suites" if v == "checks" else v for k, v in s.next.items()})
        for s in flow.steps if s.id not in ("checks", "fix-checks")
    ])  # fmt: skip
    script = {**GREEN, "suites": ["failed", "passed"], "fix-suites": ["done"]}
    ports, store = Cut(script, at), MemoryStore()
    ex = Executor(old, DEFS, store, ports.ports, EventLog())
    ex.start({**PLAN})
    with pytest.raises(KeyboardInterrupt):
        ex.run()
    assert Executor(flow, DEFS, store, ports.ports, EventLog()).run().status == "done"
    assert ports.visited() == [
        "build", "risk", "suites", "fix-suites", "checks", "suites", "gate", "verify", "ship"
    ]  # fmt: skip


def test_a_resume_at_a_red_look_looks_again(tmp_path: Path) -> None:
    """The owner may have mended it: `verify` runs its checks again there too."""
    f = candidate(tmp_path, "exit 1")
    out = verify.early_run(f.doc, f.kit)["output"]
    assert out["red"] and verify.early_eval({**f.doc, "output": out, "iteration": 0}, f.kit) == {}
    flow = load_merged(SHIPPED / "flows" / "milestone.yaml")[0]
    ports, store = Cut(GREEN, ""), MemoryStore()
    ex = Executor(flow, DEFS, store, ports.ports, EventLog())
    ex.start({**PLAN})

    def parked(r: RunRecord) -> None:
        r.status, r.reason, r.current = "park", "repeated cause: 3 failures", "checks"
        r.visits["checks"], r.outcomes["checks"] = 1, "bug"
        r.data["build"] = {"output": {"milestone": {"id": "M1"}}}
        r.data["checks"] = {"output": out, "log": out["red"]}
        r.data["risk"] = {"output": tiered()["output"]}

    store.update(parked)
    assert ex.run(resume=True).status == "done" and ports.visited()[0] == "checks"


def test_a_green_look_is_no_repeat_for_the_stall_guard_and_a_red_one_is() -> None:
    """Three stations again with an open item and no new commit never parked a run."""
    flow = load_merged(SHIPPED / "flows" / "milestone.yaml")[0]
    ex = Executor(flow, DEFS, MemoryStore(), ScriptedPorts({}).ports, EventLog())
    counted: list[str] = []
    ex._stall = lambda r, sid: counted.append(sid)  # type: ignore[method-assign]
    for look_says, want in (("clear", ["suites"]), ("bug", ["checks", "fix-checks"])):
        counted.clear()
        script = {"checks": [look_says], "suites": ["environment"], "fix-checks": ["exhausted"]}
        ex.store, ex.ports = MemoryStore(), ScriptedPorts(script).ports
        ex.start({**PLAN})
        ex.store.update(lambda r: setattr(r, "current", "checks"))
        ex.run()
        assert counted == want
