"""A `parallel` group step: members run at the same time, each recorded as a step of its own."""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from factory_engine.events import EventLog
from factory_engine.executor import Executor, walk
from factory_engine.fakes import ScriptedPorts
from factory_engine.ports import Result, StepCall
from factory_engine.schema import SchemaError, StepDef
from factory_engine.store import MemoryStore
from factory_engine.validator import validate_flow
from tests.conftest import flow_of
from tests.test_executor import custom

OUT = {"outcomes": ["ok", "found"]}
DEFS: dict[str, dict[str, Any]] = {n: OUT for n in ("a", "b", "c")} | {
    "fin": {"outcomes": ["done"]}
}


def group_flow(
    a: dict[str, Any] | None = None,
    b: dict[str, Any] | None = None,
    c: dict[str, Any] | None = None,
) -> tuple[Any, dict[str, StepDef]]:
    """grp runs a, b (and c when given), then fin. A member's own `ok` route is ignored."""
    names = ["a", "b"] + (["c"] if c is not None else [])
    steps: list[dict[str, Any]] = [
        {"id": "grp", "parallel": names, "next": {"done": "fin"}},
        {"id": "a", "uses": "a", "next": {"ok": "fin", "found": "park"}, **(a or {})},
        {"id": "b", "uses": "b", "next": {"ok": "fin", "found": "open-item"}, **(b or {})},
        {"id": "fin", "uses": "fin", "next": {"done": "done"}},
    ]
    if c is not None:
        steps.insert(3, {"id": "c", "uses": "c", "next": {"ok": "fin", "found": "park"}, **c})
    return custom(DEFS, steps, entry="grp")


class BarrierPorts(ScriptedPorts):
    """Every member waits for the others inside its agent call: only concurrent calls pass."""

    def __init__(self, script: dict[str, list[Any]], parties: int) -> None:
        super().__init__(script)
        self.barrier = threading.Barrier(parties, timeout=5)
        self.threads: set[int] = set()

    def run(self, call: StepCall) -> Result:
        if call.phase == "run" and call.step in ("a", "b"):
            self.threads.add(threading.get_ident())
            self.barrier.wait()
        return super().run(call)


def test_members_run_at_the_same_time() -> None:
    flow, defs = group_flow()
    ports = BarrierPorts({"a": ["ok"], "b": ["ok"], "fin": ["done"]}, parties=2)
    rec, _ = walk(flow, defs, ports.ports)
    assert rec.status == "done", rec.reason  # a sequential run breaks the barrier and crashes
    assert len(ports.threads) == 2


def test_every_member_is_recorded_and_the_group_routes_to_done() -> None:
    flow, defs = group_flow()
    ports = ScriptedPorts({"a": ["ok"], "b": [{"outcome": "ok", "log": "b said"}], "fin": ["done"]})
    rec, path = walk(flow, defs, ports.ports)
    assert path == ["a", "b", "fin"]  # one span per member, in listed order, none for the group
    assert rec.status == "done" and rec.inflight is None and rec.progress == {}
    assert rec.visits == {"a": 1, "b": 1, "fin": 1} and rec.outcomes["b"] == "ok"
    assert rec.data["b"]["log"] == "b said"  # the member's own `ok` route (fin) was not taken twice


def test_a_member_that_parks_stops_the_run_at_the_group_after_all_were_recorded() -> None:
    flow, defs = group_flow()
    ports = ScriptedPorts({"a": ["found"], "b": ["ok"]})
    rec, path = walk(flow, defs, ports.ports)
    assert (rec.status, rec.current) == ("park", "grp")
    assert path == ["a", "b"] and rec.outcomes == {"a": "found", "b": "ok"}


def test_a_member_that_opens_an_item_adds_it_and_the_group_continues() -> None:
    flow, defs = group_flow()
    ports = ScriptedPorts(
        {"a": ["ok"], "b": [{"outcome": "found", "log": "stale"}], "fin": ["done"]}
    )
    rec, path = walk(flow, defs, ports.ports)
    assert rec.status == "done" and path == ["a", "b", "fin"]
    assert [(i["step"], i["reason"]) for i in rec.items] == [("b", "`b` -> found: stale")]


def test_the_first_stop_in_listed_order_wins() -> None:
    flow, defs = group_flow(c={})
    ports = ScriptedPorts({"a": ["found"], "b": ["ok"], "c": ["found"]})
    rec, _ = walk(flow, defs, ports.ports)
    assert rec.status == "park" and rec.reason.startswith("`a` -> found")


def test_members_are_skipped_and_exhausted_by_the_normal_rules() -> None:
    flow, defs = custom(
        DEFS,
        [
            {"id": "grp", "parallel": ["a", "b"], "next": {"done": "again"}},
            {"id": "again", "uses": "fin", "maxVisits": 1, "onExhausted": "fin",
             "next": {"done": "grp"}},
            {"id": "a", "uses": "a", "skipUnless": "plan.on", "next": {"ok": "fin"}},
            {"id": "b", "uses": "b", "maxVisits": 1, "onExhausted": "open-item",
             "next": {"ok": "fin", "found": "open-item"}},
            {"id": "fin", "uses": "fin", "next": {"done": "done"}},
        ],
        entry="grp",
    )  # fmt: skip
    ports = ScriptedPorts({"b": ["ok"], "again": ["done"], "fin": ["done"]})
    rec, path = walk(flow, defs, ports.ports)
    assert rec.status == "done", rec.reason
    assert path[:5] == ["a(skipped)", "b", "again", "a(skipped)", "b(exhausted)"]
    assert rec.visits.get("a", 0) == 0 and rec.visits["b"] == 1  # a skip counts no visit
    assert rec.outcomes["a"] == "skipped" and rec.visits["b"] == 1  # b ran once, then spent
    assert [i["step"] for i in rec.items] == ["b"]  # the exhaustion opened an item and went on


class CrashPorts(ScriptedPorts):
    def __init__(self, script: dict[str, list[Any]], crash_on: str) -> None:
        super().__init__(script)
        self.crash_on = crash_on

    def run(self, call: StepCall) -> Result:
        if call.phase == "run" and call.step == self.crash_on:
            self.crash_on = ""
            raise RuntimeError("the process died")
        return super().run(call)


def test_a_crash_mid_group_resumes_the_begun_members_without_a_second_visit() -> None:
    flow, defs = group_flow(c={"skipUnless": "plan.on"})
    store = MemoryStore()
    events = EventLog()
    script = {"a": ["ok", "ok"], "b": ["ok"], "fin": ["done"]}
    crashing = CrashPorts(script, crash_on="b")
    ex = Executor(flow, defs, store, crashing.ports, events)
    ex.start()
    with pytest.raises(RuntimeError):
        ex.run()
    mid = store.load()
    assert mid is not None and mid.inflight == "grp" and mid.visits == {"a": 1, "b": 1}
    assert set(mid.progress) == {"a", "b"}  # begun, not recorded; `c` was skipped and recorded

    resumed = Executor(flow, defs, store, crashing.ports, events)
    rec = resumed.run()
    assert rec.status == "done", rec.reason
    assert rec.visits == {"a": 1, "b": 1, "fin": 1}  # no second visit for a begun member
    assert [e["step"] for e in events.events].count("c") == 1  # a recorded skip is not repeated
    assert rec.inflight is None and rec.progress == {}


class Killed(CrashPorts):
    """`b` dies once `a` has its verdict on record: the engine stops with one review finished."""

    def __init__(self, a: Any, store: MemoryStore) -> None:
        super().__init__({"a": [a, "ok"], "b": ["ok"], "fin": ["done"]}, crash_on="b")
        self.store, self.head = store, "c1"
        self.ports.candidate = lambda uses: self.head

    def run(self, call: StepCall) -> Result:
        if call.step == "b" and call.phase == "run" and self.crash_on:
            for _ in range(50):  # `a` is on record before the engine dies, not on its way out
                if (rec := self.store.load()) and rec.finished:
                    break
                time.sleep(0.01)
        return super().run(call)

    def paid(self) -> list[str]:
        return [c.step for c in self.calls if c.phase == "run" and c.step != "fin"]


def killed(a: Any = "ok") -> tuple[Executor, Killed]:
    flow, defs = group_flow()
    defs["a"].eval = "e"  # as every review has one: it accepts the report or refuses it
    store = MemoryStore()
    ports = Killed(a, store)
    ex = Executor(flow, defs, store, ports.ports, EventLog())
    ex.start()
    with pytest.raises(RuntimeError):
        ex.run()
    assert ports.paid() == ["a"]
    ports.calls.clear()
    return ex, ports


def test_a_review_that_had_finished_before_the_stop_is_not_paid_again() -> None:
    said = {"outcome": "ok", "log": "a said", "tokens": 7, "items": [{"reason": "x"}]}
    ex, ports = killed(said)
    rec = ex.run(resume=True)
    assert rec.status == "done", rec.reason
    assert ports.paid() == ["b"]
    assert rec.data["a"]["log"].startswith("a said") and [i["step"] for i in rec.items] == ["a"]
    assert rec.visits == {"a": 1, "b": 1, "fin": 1} and rec.finished == {}
    assert [e.get("tokens") for e in ex.events.events if e["step"] == "a"] == [7]  # counted once


def test_a_finished_review_of_another_candidate_input_or_engine_runs_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def moved(ex: Executor, ports: Killed) -> None:
        ports.head = "c2"

    def unknown(ex: Executor, ports: Killed) -> None:
        ports.head = ""

    def asked(ex: Executor, ports: Killed) -> None:
        ex.steps["a"].with_["tag"] = "new"
        ex.store.update(lambda r: r.frozen.update(flow=None))
        monkeypatch.setattr(ex, "_frozen_changed", lambda rec: "")

    def engine(ex: Executor, ports: Killed) -> None:
        monkeypatch.setattr("factory_engine.executor.engine_revision", lambda: "next")

    for change in (moved, unknown, asked, engine):
        ex, ports = killed()
        change(ex, ports)
        assert ex.run(resume=True).status == "done"
        assert sorted(ports.paid()) == ["a", "b"], change.__name__


def test_only_a_verdict_that_goes_on_is_kept() -> None:
    refused = {"outcome": "ok", "retry": True}  # a report the eval refuses on its last try
    for a in ({"unavailable": "usage limit"}, "found", refused):
        ex, ports = killed(a)
        assert ex.run(resume=True).status == "done"
        assert sorted(ports.paid()) == ["a", "b"], a


def test_a_candidate_that_moved_under_the_review_is_no_verdict_to_keep() -> None:
    flow, defs = group_flow()
    store = MemoryStore()
    ports = Killed("ok", store)
    heads = iter(["c1", "c2"])
    ports.ports.candidate = lambda uses: next(heads, "c1") if uses == "a" else ""
    ex = Executor(flow, defs, store, ports.ports)
    ex.start()
    with pytest.raises(RuntimeError):
        ex.run()
    rec = store.load()
    assert rec is not None and rec.finished == {}


def test_a_finished_review_does_not_hide_a_group_that_keeps_stopping_the_engine() -> None:
    ex, ports = killed()
    for _ in range(2):
        ports.crash_on = "b"
        with pytest.raises(RuntimeError):
            ex.run(resume=True)
    rec = ex.run(resume=True)
    assert rec.status == "blocked" and "stopped inside `grp` 3 times" in rec.reason


def test_a_group_that_stops_the_engine_every_time_blocks_until_the_count_is_cleared() -> None:
    flow, defs = group_flow(c={"skipUnless": "plan.on"})
    ports = CrashPorts({"a": ["ok"] * 9, "b": ["ok"], "fin": ["done"]}, crash_on="b")
    ex = Executor(flow, defs, MemoryStore(), ports.ports)
    ex.start()
    for _ in range(3):
        ports.crash_on = "b"
        with pytest.raises(RuntimeError):
            ex.run(resume=True)
    for _ in range(2):  # a bare resume does not start it again
        rec = ex.run(resume=True)
        assert rec.status == "blocked" and "stopped inside `grp` 3 times" in rec.reason
    ports.crash_on = ""
    ex.store.update(lambda r: r.cuts.clear())  # what the owner's answer does
    assert ex.run(resume=True).status == "done"


def test_the_loop_guard_and_the_stall_rule_see_the_group_not_its_members() -> None:
    flow, defs = custom(
        DEFS,
        [
            {"id": "grp", "parallel": ["a", "b"], "next": {"done": "grp"}},
            {"id": "a", "uses": "a", "next": {"ok": "fin"}},
            {"id": "b", "uses": "b", "next": {"ok": "fin"}},
            {"id": "fin", "uses": "fin", "next": {"done": "done"}},
        ],
        entry="grp",
    )  # fmt: skip
    ports = ScriptedPorts({"a": ["ok"] * 5, "b": ["ok"] * 5})
    rec, path = walk(flow, defs, ports.ports)
    # interleaved a, b, a, b: a per-member guard would never see three in a row; the group's does
    assert rec.status == "blocked" and "loop guard: `grp`" in rec.reason
    assert path == ["a", "b", "a", "b", "grp(loop-guard)"]


def test_every_member_app_is_stopped_once_the_whole_group_has_ended() -> None:
    flow, defs = group_flow()
    ports = ScriptedPorts({"a": ["ok"], "b": ["ok"], "fin": ["done"]})
    log: list[str] = []
    ports.ports.cleanup = lambda ins: log.append(f"stop {ins['tag']}")
    plain = ports.run
    ports.run = lambda call: (
        (  # type: ignore[method-assign]
            log.append(f"ran {call.step}") if call.phase == "run" else None
        )
        or plain(call)
    )
    for step in flow.steps:
        if step.uses:
            step.with_["tag"] = step.id
            defs[step.uses].inputs = {}
    rec, _ = walk(flow, defs, ports.ports)
    assert rec.status == "done"
    # a and b share one state file for the app: neither may stop it while the other still runs
    assert sorted(log[:2]) == ["ran a", "ran b"]
    assert log[2:] == ["stop a", "stop b", "ran fin", "stop fin"]


# ---- shape and validation ----


def test_a_group_takes_only_members_and_one_done_route() -> None:
    base = {"id": "g", "parallel": ["a"], "next": {"done": "done"}}
    flow_of({"version": 1, "entry": "g", "steps": [base]})
    for bad in (
        {**base, "uses": "a"},
        {**base, "with": {}},
        {**base, "next": {"ok": "done"}},
        {**base, "next": {"done": "done", "park": "park"}},
        {**base, "parallel": []},
        {**base, "parallel": "a"},
    ):
        with pytest.raises(SchemaError):
            flow_of({"version": 1, "entry": "g", "steps": [bad]})


def rules(steps: list[dict[str, Any]]) -> set[str]:
    flow, defs = custom(DEFS, steps, entry=steps[0]["id"])
    return {p.rule for p in validate_flow(flow, defs, {"on": "bool"})}


def test_the_validator_checks_the_members_of_a_group() -> None:
    a = {"id": "a", "uses": "a", "next": {"ok": "done", "found": "park"}}
    b = {"id": "b", "uses": "b", "next": {"ok": "done", "found": "park"}}
    g = {"id": "g", "parallel": ["a", "b"], "next": {"done": "done"}}
    assert rules([g, a, b]) == set()
    assert "unknown-member" in rules([{**g, "parallel": ["a", "zz"]}, a, b])
    assert "nested-group" in rules([{**g, "parallel": ["a", "h"]}, a, {**g, "id": "h"}, b])
    assert "shared-member" in rules([g, {**g, "id": "h", "parallel": ["b"]}, a, b])
    assert "shared-member" in rules([{**g, "parallel": ["a", "a"]}, a, b])
    assert "member-target" in rules([g, {**a, "id": "x", "uses": "a", "next": {"ok": "a",
                                                                               "found": "park"}}, a, b])  # fmt: skip
    assert "bad-group-route" in rules([{**g, "next": {"done": "open-item"}}, a, b])
    assert "unrouted-outcome" in rules([g, {**a, "next": {"ok": "done"}}, b])  # members keep theirs
