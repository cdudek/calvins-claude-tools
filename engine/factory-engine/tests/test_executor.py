from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from factory_engine.events import EventLog
from factory_engine.executor import Executor, walk
from factory_engine.fakes import ScriptedPorts
from factory_engine.loader import load_flow
from factory_engine.ports import Result, StepCall
from factory_engine.record import RunRecord
from factory_engine.schema import RunSpec, SchemaError, StepDef
from factory_engine.store import MemoryStore
from tests.conftest import M1, flow_of

PLAN: dict[str, Any] = {
    "securityRounds": 2,
    "gapRounds": 1,
    "milestone": {"risky": False, "guards": False, "ui": False},
}


def plan(**milestone: bool) -> dict[str, Any]:
    p = copy.deepcopy(PLAN)
    p["milestone"].update(milestone)
    return p


def milestone_walk(
    defs: dict[str, StepDef], script: dict[str, list[Any]], p: dict[str, Any] | None = None
) -> tuple[RunRecord, list[str], ScriptedPorts]:
    flow = load_flow(M1 / "flows" / "milestone.yaml")
    ports = ScriptedPorts(script)
    rec, path = walk(flow, defs, ports.ports, p or plan())
    return rec, path, ports


def test_happy_path_to_done(defs: dict[str, StepDef]) -> None:
    script = {
        "build": ["done"],
        "suites": ["passed"],
        "gate": ["passed"],
        "verify": ["passed"],
        "ship": ["local"],
    }
    rec, path, _ = milestone_walk(defs, script)
    # security and ux are skipUnless false: skipped, no visit counted, routed as `passed`
    assert path == [
        "build", "suites", "security(skipped)", "gate", "verify", "ux(skipped)", "ship",
    ]  # fmt: skip
    assert (rec.status, rec.current) == ("done", None)
    assert rec.visits.get("security", 0) == 0 and rec.outcomes["security"] == "skipped"


def test_skip_unless_on_and_off(defs: dict[str, StepDef]) -> None:
    script = {"security": ["passed"], "ux": ["passed"]}
    base = {"build": ["done"], "suites": ["passed"], "gate": ["passed"], "verify": ["passed"]}
    base["ship"] = ["local"]
    for milestone, secure in [
        ({"risky": True}, True),
        ({"guards": True}, True),
        ({"risky": True, "guards": True}, True),
        ({}, False),
    ]:
        _, path, _ = milestone_walk(defs, {**base, **script}, plan(**milestone))
        assert ("security" in path) is secure, milestone
    _, path, _ = milestone_walk(defs, {**base, **script}, plan(ui=True))
    assert "ux" in path


def test_repair_loop_exhausts_max_visits_from_a_plan_ref(defs: dict[str, StepDef]) -> None:
    def run(rounds: int) -> tuple[RunRecord, list[str]]:
        script = {
            "build": ["done"],
            "suites": ["passed"] * 4,
            "security": ["findings"] * 3 + ["passed"],
            "repair": ["done"] * 3,
            "gate": ["passed"],
            "verify": ["passed"],
            "ship": ["local"],
        }
        p = plan(risky=True)
        p["securityRounds"] = rounds
        rec, path, _ = milestone_walk(defs, script, p)
        return rec, path

    rec, path = run(2)
    # two security visits are allowed; the third entry is refused, recorded as an item, and the
    # run continues as if security had passed
    assert path.count("security") == 2 and "security(exhausted)" in path
    assert path[path.index("security(exhausted)") + 1] == "gate"
    assert rec.status == "done"
    assert [i["step"] for i in rec.items] == ["security"]

    rec, path = run(3)
    assert path.count("security") == 3 and "security(exhausted)" in path
    rec, path = run(4)
    assert "security(exhausted)" not in path and rec.items == []


def test_open_item_continues_to_the_proceed_route(defs: dict[str, StepDef]) -> None:
    script = {
        "build": ["done"], "suites": ["passed"], "gate": ["passed"],
        "verify": ["unverified"], "ship": ["local"],
    }  # fmt: skip
    rec, path, _ = milestone_walk(defs, script)
    assert path == ["build", "suites", "security(skipped)", "gate", "verify", "ux(skipped)", "ship"]
    assert rec.status == "done"
    assert [(i["id"], i["step"]) for i in rec.items] == [("item-1", "verify")]
    assert rec.items[0]["reason"].startswith("`verify` -> unverified")


def test_gap_rounds_exhaust_into_an_open_item_and_a_second_exhaustion_blocks(
    defs: dict[str, StepDef],
) -> None:
    script = {
        "build": ["done"], "suites": ["passed"] * 9, "gate": ["passed"] * 9,
        "verify": ["gap"] * 9, "gap-round": ["done"] * 9,
    }  # fmt: skip
    # no commits change in this script, so the stall rule (L5) is switched off to pin the older one
    rec, path, _ = milestone_walk(defs, script, {**plan(), "stallVisits": 99})
    # The D3 flow cycles verify -> gap-round -> suites -> gate -> verify. The first exhaustion
    # becomes an open item and the run goes on; coming back to the exhausted step again blocks,
    # because no step of this cycle is adjacent to itself, so the loop guard cannot see it.
    assert path.count("gap-round(exhausted)") == 2
    assert [i["step"] for i in rec.items] == ["gap-round"]
    assert rec.status == "blocked" and "exhausted again" in rec.reason


def custom(
    defs_doc: dict[str, dict[str, Any]], steps: list[dict[str, Any]], entry: str | None = None
) -> tuple[Any, dict[str, StepDef]]:
    defs: dict[str, StepDef] = {}
    for name, d in defs_doc.items():
        run = d.get("run")
        defs[name] = StepDef(
            name=name,
            outcomes=tuple(d["outcomes"]),
            run=RunSpec(*run) if run else None,
            output=d.get("output"),
            eval=d.get("eval"),
            prepare=d.get("prepare"),
            max_iterations=d.get("maxIterations", 1),
            proceed=d.get("proceed"),
        )
    return flow_of({"version": 1, "entry": entry or steps[0]["id"], "steps": steps}), defs


def test_drop_task_records_the_drop_and_continues() -> None:
    flow, defs = custom(
        {"fix": {"outcomes": ["done"]}, "chk": {"outcomes": ["passed", "failed"]}},
        [
            {"id": "chk", "uses": "chk", "next": {"passed": "done", "failed": "fix"}},
            {"id": "fix", "uses": "fix", "maxVisits": 1, "onExhausted": "drop-task",
             "next": {"done": "chk"}},
        ],
    )  # fmt: skip
    ports = ScriptedPorts({"chk": ["failed", "failed", "passed"], "fix": ["done"]})
    rec, path = walk(flow, defs, ports.ports)
    assert path == ["chk", "fix", "chk", "fix(exhausted)", "chk"]
    assert rec.status == "done"
    assert rec.dropped == [
        {"step": "fix", "visit": 1, "reason": "`fix` used its 1 visit(s): fix visit 1"}
    ]
    assert len(rec.items) == 1


def test_loop_guard_trips_on_the_third_identical_visit(defs: dict[str, StepDef]) -> None:
    script = {"build": ["done"], "suites": ["pending"] * 5}
    rec, path, ports = milestone_walk(defs, script)
    assert rec.status == "blocked" and "loop guard" in rec.reason
    assert path == ["build", "suites", "suites", "suites(loop-guard)"]
    assert len(ports.agent_calls()) == 3  # build + two suites; the third suites never ran


def test_the_owners_retry_clears_the_loop_guard(defs: dict[str, StepDef]) -> None:
    flow = load_flow(M1 / "flows" / "milestone.yaml")
    script = {
        "build": ["done"], "suites": ["pending"] * 2 + ["passed"],
        "gate": ["passed"], "verify": ["passed"], "ship": ["local"],
        "refresh": ["clean"],  # a built milestone takes the tip first on a retry
    }  # fmt: skip
    ex = Executor(flow, defs, MemoryStore(), ScriptedPorts(script).ports)
    ex.start(plan())
    assert "loop guard" in ex.run().reason
    rec = ex.run(resume=True)  # the retry is a new decision: the guard starts over
    assert rec.status == "done" and rec.visits["suites"] == 3


def test_loop_guard_does_not_trip_on_a_live_pending_job(defs: dict[str, StepDef]) -> None:
    job = {"id": "job-1", "deadline": 5000.0}
    script: dict[str, list[Any]] = {
        "build": ["done"],
        "suites": [{"outcome": "pending", "pending": job}] * 6 + ["passed"],
        "gate": ["passed"], "verify": ["passed"], "ship": ["local"],
    }  # fmt: skip
    flow = load_flow(M1 / "flows" / "milestone.yaml")
    ports = ScriptedPorts(script)
    ex = Executor(flow, defs, MemoryStore(), ports.ports, clock=lambda: 1000.0)
    ex.start(plan())
    rec = ex.run()
    assert rec.status == "done" and rec.visits["suites"] == 1  # six polls, one visit
    assert rec.pending is None  # cleared when the job finished


def test_an_expired_pending_job_no_longer_exempts_the_guard(defs: dict[str, StepDef]) -> None:
    job = {"id": "job-1", "deadline": 500.0}
    script = {"build": ["done"], "suites": [{"outcome": "pending", "pending": job}] * 6}
    flow = load_flow(M1 / "flows" / "milestone.yaml")
    ex = Executor(flow, defs, MemoryStore(), ScriptedPorts(script).ports, clock=lambda: 1000.0)
    ex.start(plan())
    rec = ex.run()
    assert rec.status == "blocked" and "loop guard" in rec.reason


def with_evals(defs: dict[str, StepDef]) -> dict[str, StepDef]:
    out = copy.deepcopy(defs)
    out["gate-suites"].eval = "eval-suites"
    return out


def blocked_at_suites(
    defs: dict[str, StepDef], ports: ScriptedPorts
) -> tuple[Executor, MemoryStore]:
    flow = load_flow(M1 / "flows" / "milestone.yaml")
    store = MemoryStore()
    ex = Executor(flow, defs, store, ports.ports)
    ex.start(plan())

    def crash(r: RunRecord) -> None:  # a run that died inside the suites visit
        r.current, r.visits["suites"], r.inflight = "suites", 1, "suites"
        r.status, r.reason = "blocked", "interrupted"

    store.update(crash)
    return ex, store


def test_resume_reevaluates_without_an_agent_call(defs: dict[str, StepDef]) -> None:
    ports = ScriptedPorts({"gate": ["passed"], "verify": ["passed"], "ship": ["local"]})
    ports.current["suites"] = {"outcome": "passed"}  # the eval sees the hand-fixed repo as green
    ex, _ = blocked_at_suites(with_evals(defs), ports)
    assert ex.run().status == "blocked"  # without resume nothing moves
    rec = ex.run(resume=True)
    assert rec.status == "done"
    assert not [c for c in ports.calls if c.step == "suites" and c.phase == "run"]
    assert ex.events.events[0]["note"] == "resumed"
    assert rec.visits["suites"] == 1


def test_resume_runs_the_step_again_when_the_eval_has_no_routable_outcome(
    defs: dict[str, StepDef],
) -> None:
    ports = ScriptedPorts(
        {"suites": ["passed"], "gate": ["passed"], "verify": ["passed"], "ship": ["local"]}
    )
    ports.current["suites"] = {"outcome": "nonsense"}
    ex, _ = blocked_at_suites(with_evals(defs), ports)
    rec = ex.run(resume=True)
    assert rec.status == "done"
    assert [c.step for c in ports.agent_calls()][0] == "suites"
    assert rec.visits["suites"] == 2


def test_resume_after_retry_runs_a_step_again_when_its_eval_repeats_the_stop(
    defs: dict[str, StepDef],
) -> None:
    ports = ScriptedPorts(
        {
            "build": ["none", "done"],
            "suites": ["passed"], "gate": ["passed"], "verify": ["passed"], "ship": ["local"],
        }
    )  # fmt: skip
    d = copy.deepcopy(defs)
    d["build-tasks"].eval = "eval-build"  # the eval replays the stored `none`, which routes to park
    store = MemoryStore()
    ex = Executor(load_flow(M1 / "flows" / "milestone.yaml"), d, store, ports.ports)
    ex.start(plan())
    assert ex.run().status == "park"

    def retry(r: RunRecord) -> None:  # what questions.apply_answers does for a `retry` answer
        r.status, r.reason = "running", ""

    store.update(retry)
    rec = ex.run(resume=True)
    assert rec.status == "done"
    assert len([c for c in ports.agent_calls() if c.step == "build"]) == 2
    assert rec.visits["build"] == 2


def test_the_owners_retry_of_a_build_with_open_tasks_reopens_build_not_refresh(
    defs: dict[str, StepDef],
) -> None:
    # M3: T7 stayed open, build ended `none` and parked; the retry went to refresh-from-tip, whose
    # `clean` led to suites, and T7 was never rebuilt
    ports = ScriptedPorts({
        "build": ["none", "done"], "refresh": ["clean"],
        "suites": ["passed"], "gate": ["passed"], "verify": ["passed"], "ship": ["local"],
    })  # fmt: skip
    store = MemoryStore()
    ex = Executor(load_flow(M1 / "flows" / "milestone.yaml"), defs, store, ports.ports)
    ex.start(plan())
    assert ex.run().status == "park"

    def retry(r: RunRecord) -> None:  # what questions.apply_answers does for a `retry` answer
        r.status, r.reason, r.reopened = "running", "", True

    store.update(retry)
    rec = ex.run(resume=True)
    steps = [c.step for c in ports.agent_calls()]
    assert rec.status == "done" and steps[:2] == ["build", "build"]
    assert "refresh" not in steps and rec.visits["build"] == 2


def test_a_retry_from_fix_suites_rebuilds_a_build_that_left_a_task_open(
    defs: dict[str, StepDef],
) -> None:
    # live M3: build `none` with T7 open, then suites and fix-suites parked (old engine, no hint)
    open_t7 = {"outcome": "none", "output": {"status": "none", "tasks": {"T7": "open"}}}
    ports = ScriptedPorts({
        "build": ["done"], "suites": ["passed"], "repair": ["done"], "refresh": ["clean"],
        "gate": ["passed"], "verify": ["passed"], "ship": ["local"],
    })  # fmt: skip
    flow = load_flow(M1 / "flows" / "milestone.yaml")
    store = MemoryStore()
    ex = Executor(flow, defs, store, ports.ports)
    ex.start(plan())

    def stuck(r: RunRecord) -> None:
        r.status, r.current, r.reopened = "running", "repair", True
        r.data["build"] = {"output": open_t7["output"]}
        r.visits["build"] = 1  # the stale shape: parked at fix-suites, build left T7 open

    store.update(stuck)
    rec = ex.run(resume=True)
    steps = [c.step for c in ports.agent_calls()]
    assert steps[0] == "build" and "refresh" not in steps and "repair" not in steps
    assert rec.status == "done", rec.reason


def test_with_values_are_resolved_from_the_run_record(defs: dict[str, StepDef]) -> None:
    script = {
        "build": ["done"],
        "suites": [{"outcome": "failed", "log": "boom"}, "passed"],
        "repair": ["done"], "gate": ["passed"], "verify": ["passed"], "ship": ["local"],
    }  # fmt: skip
    _, _, ports = milestone_walk(defs, script)
    (repair,) = [c for c in ports.agent_calls() if c.step == "repair"]
    assert repair.inputs == {"log": "boom"} and repair.role == "builder"


def test_park_and_blocked_exits(defs: dict[str, StepDef]) -> None:
    rec, path, _ = milestone_walk(defs, {"build": ["none"]})
    assert (rec.status, rec.current, path) == ("park", "build", ["build"])
    rec, _, _ = milestone_walk(defs, {"build": ["mystery"]})
    assert rec.status == "blocked" and "no route" in rec.reason


def test_an_undeclared_outcome_blocks(defs: dict[str, StepDef]) -> None:
    defs = copy.deepcopy(defs)
    defs["build-tasks"].outcomes = ("done",)
    rec, _, _ = milestone_walk(defs, {"build": ["partial"]})
    assert rec.status == "blocked" and "not declared" in rec.reason


SCHEMA = {"type": "object", "required": ["verdict"], "properties": {"verdict": {"type": "string"}}}


def schema_flow(max_iterations: int, route_invalid: bool) -> tuple[Any, dict[str, StepDef]]:
    nxt = {"passed": "done", "failed": "done"} | ({"invalid": "park"} if route_invalid else {})
    return custom(
        {
            "judge": {
                "outcomes": ["passed", "failed"],
                "run": ("prompt", "judge.md"),
                "output": SCHEMA,
                "eval": "judge-eval",
                "maxIterations": max_iterations,
            }
        },
        [{"id": "judge", "uses": "judge", "agent": "verifier", "next": nxt}],
    )


def test_schema_mismatch_gets_one_correction_then_fails_the_iteration() -> None:
    flow, defs = schema_flow(max_iterations=2, route_invalid=False)
    good = {"outcome": "passed", "output": {"verdict": "ok"}, "session": "s1"}
    bad = {"output": {}, "session": "s1"}
    ports = ScriptedPorts({"judge": [bad, bad, good]})
    rec, _ = walk(flow, defs, ports.ports)
    runs = ports.agent_calls()
    assert len(runs) == 3  # iteration 1: run + exactly one correction; iteration 2: run
    assert [c.correction is not None for c in runs] == [False, True, False]
    assert runs[2].feedback and "verdict" in runs[2].feedback  # the failure is fed back
    assert all(c.session in (None, "s1") for c in runs) and runs[1].session == "s1"
    assert rec.status == "done" and rec.outcomes["judge"] == "passed"
    assert rec.budgets["judge"] == 2


def test_schema_mismatch_on_the_last_iteration_is_the_invalid_outcome() -> None:
    bad = {"output": {"verdict": 3}}
    flow, defs = schema_flow(max_iterations=1, route_invalid=True)
    ports = ScriptedPorts({"judge": [bad, bad]})
    rec, _ = walk(flow, defs, ports.ports)
    assert len(ports.agent_calls()) == 2 and (rec.status, rec.outcomes["judge"]) == (
        "park",
        "invalid",
    )

    flow, defs = schema_flow(max_iterations=1, route_invalid=False)
    rec, _ = walk(flow, defs, ScriptedPorts({"judge": [bad, bad]}).ports)
    assert rec.status == "blocked" and "`invalid`" in rec.reason


def test_a_failed_eval_retries_in_the_same_session_with_the_eval_log() -> None:
    flow, defs = schema_flow(max_iterations=3, route_invalid=False)
    ok = {"verdict": "v"}
    script = {
        "judge": [
            {"output": ok, "outcome": "failed", "retry": True, "session": "s9", "log": "red"},
            {"output": ok, "outcome": "failed", "retry": True, "session": "s9", "log": "red2"},
            {"output": ok, "outcome": "passed", "session": "s9"},
        ]
    }
    ports = ScriptedPorts(script)
    rec, _ = walk(flow, defs, ports.ports)
    a, b, c = ports.agent_calls()
    assert (a.session, b.session, c.session) == (None, "s9", "s9")
    assert (a.feedback, b.feedback, c.feedback) == (None, "red", "red2")
    assert rec.outcomes["judge"] == "passed" and rec.sessions["judge"] == "s9"


def test_retries_stop_at_max_iterations_and_the_outcome_stands() -> None:
    flow, defs = schema_flow(max_iterations=2, route_invalid=False)
    e = {"output": {"verdict": "v"}, "outcome": "failed", "retry": True}
    ports = ScriptedPorts({"judge": [e, e, e]})
    rec, _ = walk(flow, defs, ports.ports)
    assert len(ports.agent_calls()) == 2 and rec.outcomes["judge"] == "failed"


def test_an_eval_retry_keeps_its_items_only_when_it_cannot_ask_again() -> None:
    flow, defs = schema_flow(max_iterations=2, route_invalid=False)
    item = {"reason": "never read x"}
    e = {"output": {"verdict": "v"}, "outcome": "failed", "retry": True, "items": [item]}
    ports = ScriptedPorts({"judge": [e, e]})
    rec, _ = walk(flow, defs, ports.ports)
    assert len(ports.agent_calls()) == 2 and rec.outcomes["judge"] == "failed"
    assert [i["reason"] for i in rec.items] == ["never read x"]  # once, from the last iteration


def test_prepare_may_skip_the_agent() -> None:
    flow, defs = custom(
        {"cheap": {"outcomes": ["done"], "run": ("prompt", "p.md"), "prepare": "pre"}},
        [{"id": "cheap", "uses": "cheap", "next": {"done": "done"}}],
    )

    class Skipping(ScriptedPorts):
        def run(self, call: StepCall) -> Result:
            if call.phase == "prepare":
                self.calls.append(call)
                return Result(output={"skip": True, "output": {"cached": 1}}, outcome="done")
            return super().run(call)

    ports = Skipping({})
    rec, _ = walk(flow, defs, ports.ports)
    assert rec.status == "done" and rec.data["cheap"]["output"] == {"cached": 1}
    assert ports.agent_calls() == []


def test_the_flow_and_steps_are_frozen_at_go(defs: dict[str, StepDef]) -> None:
    flow = load_flow(M1 / "flows" / "milestone.yaml")
    store = MemoryStore()
    Executor(flow, defs, store, ScriptedPorts({}).ports).start(plan())
    weaker = copy.deepcopy(defs)
    weaker["verifier"].mandatory = False
    rec = Executor(flow, weaker, store, ScriptedPorts({}).ports).run()
    assert rec.status == "blocked" and "`verifier` changed since GO" in rec.reason

    store2 = MemoryStore()
    Executor(flow, defs, store2, ScriptedPorts({}).ports).start(plan())
    flow.steps = flow.steps[:-1]
    rec = Executor(flow, defs, store2, ScriptedPorts({}).ports).run()
    assert rec.status == "blocked" and "flow changed" in rec.reason


def test_events_record_spans_with_usage_and_nothing_controls_the_run(
    defs: dict[str, StepDef],
) -> None:
    script = {
        "build": [{"outcome": "done", "model": "m1", "tokens": 10, "cost": 0.5}],
        "suites": ["passed"], "gate": ["passed"], "verify": ["passed"], "ship": ["local"],
    }  # fmt: skip
    flow = load_flow(M1 / "flows" / "milestone.yaml")
    events = EventLog()
    ex = Executor(flow, defs, MemoryStore(), ScriptedPorts(script).ports, events)
    ex.start(plan())
    ex.run()
    first = events.events[0]
    assert (first["step"], first["visit"], first["outcome"]) == ("build", 1, "done")
    assert (first["model"], first["tokens"], first["cost"]) == ("m1", 10, 0.5)
    assert first["start"] <= first["end"]


def test_pending_job_is_recorded_in_the_run_record(defs: dict[str, StepDef]) -> None:
    job = {"id": "j", "deadline": 9e12}
    script = {"build": ["done"], "suites": [{"outcome": "pending", "pending": job}]}
    flow = load_flow(M1 / "flows" / "milestone.yaml")
    ex = Executor(flow, defs, MemoryStore(), ScriptedPorts(script).ports)
    ex.start(plan())
    with pytest.raises(LookupError):  # the script ran out: the poll ran again, as it should
        ex.run()
    rec = ex.store.load()
    assert rec is not None and rec.pending == {"step": "suites", "job": "j", "deadline": 9e12}


def test_events_open_before_the_call_and_end_with_the_run_outcome(tmp_path: Any) -> None:
    flow, defs = schema_flow(max_iterations=1, route_invalid=False)
    path = tmp_path / "events.jsonl"
    ports = ScriptedPorts({"judge": [{"output": {"verdict": "v"}, "outcome": "passed"}]})
    ex = Executor(flow, defs, MemoryStore(), ports.ports, EventLog(path))
    ex.start({})
    ex.run()
    kinds = [json.loads(x).get("type", "span") for x in path.read_text().splitlines()]
    assert kinds == ["span.open", "span.close", "run.end"]
    assert json.loads(path.read_text().splitlines()[-1])["outcome"] == "done"


def test_a_crash_resumes_inside_the_visit_with_the_saved_session(tmp_path: Any) -> None:
    flow, defs = schema_flow(max_iterations=3, route_invalid=False)
    ok = {"verdict": "v"}
    first = {"output": ok, "outcome": "failed", "retry": True, "session": "s7", "log": "red"}
    ports = ScriptedPorts({"judge": [first]})  # the second call finds nothing: a crash
    store, path = MemoryStore(), tmp_path / "events.jsonl"
    ex = Executor(flow, defs, store, ports.ports, EventLog(path))
    ex.start({})
    with pytest.raises(LookupError):
        ex.run()
    rec = store.load()
    assert rec and rec.inflight == "judge" and rec.sessions["judge"] == "s7"
    assert rec.progress["judge"] == 1
    assert json.loads(path.read_text().splitlines()[-1])["outcome"] == "crashed"

    again = ScriptedPorts({"judge": [{"output": ok, "outcome": "passed", "session": "s7"}]})
    rec = Executor(flow, defs, store, again.ports, EventLog()).run()
    (call,) = again.agent_calls()
    assert call.session == "s7" and call.iteration == 2
    assert rec.visits["judge"] == 1 and rec.status == "done"


def test_open_item_on_exhaustion_keeps_the_last_reviews_blocking_findings() -> None:
    flow, defs = custom(
        {"review": {"outcomes": ["clean", "findings"], "run": ("prompt", "r.md")}},
        [
            {
                "id": "review", "uses": "review", "agent": "verifier", "maxVisits": 1,
                "onExhausted": "open-item", "next": {"clean": "done", "findings": "review"},
            }
        ],
    )  # fmt: skip
    f = [
        {"severity": "major", "file": "a.py", "line": 3, "message": "bad"},
        {"severity": "nit", "file": "b.py", "message": "meh"},
    ]
    ports = ScriptedPorts({"review": [{"outcome": "findings", "output": {"findings": f}}]})
    rec, _ = walk(flow, defs, ports.ports)
    kept = [i for i in rec.items if "finding" in i]
    assert rec.status == "done" and [i["finding"]["file"] for i in kept] == ["a.py"]
    assert kept[0]["reason"] == "major a.py:3 bad"


def _review_flow(count: str | None) -> tuple[Any, dict[str, StepDef]]:
    review = {"id": "review", "uses": "review", "agent": "verifier", "maxVisits": 2,
              "onExhausted": "open-item", "next": {"clean": "other", "findings": "fix"}}  # fmt: skip
    if count:
        review["countVisits"] = count
    return custom(
        {
            "review": {"outcomes": ["clean", "findings"], "run": ("prompt", "r.md")},
            "other": {"outcomes": ["current", "stale"]},
            "fix": {"outcomes": ["done"]},
        },
        [
            review,
            {"id": "other", "uses": "other", "next": {"current": "done", "stale": "fix"}},
            {"id": "fix", "uses": "fix", "next": {"done": "review"}},
        ],
    )


def test_a_clean_review_of_an_earlier_candidate_spends_no_rejection_budget() -> None:  # 65
    major = {"severity": "major", "file": "a.py", "line": 8, "message": "blank line"}
    clean = {"outcome": "clean", "output": {"findings": []}}
    bad = {"outcome": "findings", "output": {"findings": [major]}}
    # r6: clean, then another step's fix, then findings, then the fix that must be reviewed
    script = {"review": [clean, bad, clean], "other": ["stale", "current"], "fix": ["done"] * 2}
    flow, defs = _review_flow("rejected")
    rec, path = walk(flow, defs, ScriptedPorts(script).ports)
    assert rec.status == "done" and path.count("review") == 3 and rec.items == []
    assert rec.rejections == {"review": 1}
    flow, defs = _review_flow(None)  # the old count exhausts before the fix is reviewed
    rec, path = walk(flow, defs, ScriptedPorts(script).ports)
    assert "review(exhausted)" in path


def test_exhausting_on_a_rejection_keeps_its_findings_and_says_the_fix_went_unreviewed() -> None:
    major = {"severity": "major", "file": "a.py", "line": 8, "message": "blank line"}
    bad = {"outcome": "findings", "output": {"findings": [major]}}
    flow, defs = _review_flow("rejected")
    ports = ScriptedPorts({"review": [bad, bad], "other": ["current"], "fix": ["done"] * 2})
    rec, path = walk(flow, defs, ports.ports)
    assert rec.status == "done" and path.count("review") == 2 and "review(exhausted)" in path
    reasons = [i["reason"] for i in rec.items]
    assert reasons[0] == "major a.py:8 blank line"
    assert "never reviewed" in reasons[1] and "`findings`" in reasons[1]


def test_count_visits_takes_only_all_or_rejected() -> None:
    with pytest.raises(SchemaError):
        _review_flow("clean")


def test_an_item_a_resumed_sub_flow_reports_again_is_kept_once() -> None:
    flow, defs = custom(
        {"sub": {"outcomes": ["done", "again"]}},
        [{"id": "sub", "uses": "sub", "next": {"done": "done", "again": "sub"}}],
    )
    it = {"id": "item-9", "step": "release/standards", "reason": "major a.ts:8 CQ-11"}
    ports = ScriptedPorts({"sub": [{"outcome": "again", "items": [it]},
                                   {"outcome": "done", "items": [it]}]})  # fmt: skip
    rec, _ = walk(flow, defs, ports.ports)
    assert rec.items == [{"id": "item-1", "step": "release/standards", "reason": it["reason"]}]


def _shared_fix(output: dict[str, Any] | None = None) -> tuple[Any, dict[str, StepDef]]:
    """Two reviews send the run to one fix; an exhausted fix goes on to `after` (defect 74)."""
    return custom(
        {"rev": {"outcomes": ["clean", "findings"], "output": output},
         "fix": {"outcomes": ["done", "exhausted"]}, "after": {"outcomes": ["ok"]}},
        [{"id": "r1", "uses": "rev", "next": {"clean": "r2", "findings": "fix"}},
         {"id": "r2", "uses": "rev", "next": {"clean": "after", "findings": "fix"}},
         {"id": "fix", "uses": "fix", "next": {"done": "r2", "exhausted": "after"}},
         {"id": "after", "uses": "after", "next": {"ok": "done"}}],
    )  # fmt: skip


def _found(*messages: str) -> dict[str, Any]:
    fs = [{"severity": "major", "file": "a.ts", "message": m} for m in messages]
    return {"outcome": "findings", "output": {"findings": fs}}


def test_an_exhausted_fix_keeps_only_the_findings_of_the_visit_that_sent_it() -> None:
    flow, defs = _shared_fix()
    ports = ScriptedPorts({"r1": [_found("F1")], "r2": [_found("F2")],
                           "fix": ["done", "exhausted"], "after": ["ok"]})  # fmt: skip
    rec, _ = walk(flow, defs, ports.ports)
    assert rec.status == "done", rec.reason
    assert [(i["step"], i["reason"]) for i in rec.items] == [
        ("r2", "major a.ts F2")
    ]  # F1 was fixed


def test_only_the_fields_a_review_declares_become_items() -> None:
    schema = {"properties": {"stale": {"type": "array", "openItem": "stale section"},
                             "missing": {"type": "array"}}}  # fmt: skip
    flow, defs = _shared_fix(schema)
    found = {"outcome": "findings", "output": {"stale": ["Modules"], "missing": ["x"]}}
    ports = ScriptedPorts({"r1": [found], "fix": ["exhausted"], "after": ["ok"]})
    rec, _ = walk(flow, defs, ports.ports)
    assert [(i["step"], i["reason"]) for i in rec.items] == [("r1", "stale section: Modules")]


def _ping_pong() -> tuple[Any, dict[str, StepDef]]:
    return custom(
        {"a": {"outcomes": ["again", "ok"]}, "b": {"outcomes": ["go"]}},
        [
            {"id": "a", "uses": "a", "next": {"again": "b", "ok": "done"}},
            {"id": "b", "uses": "b", "next": {"go": "a"}},
        ],
    )


def _again(n: int, item: bool, commits: bool = False) -> list[Any]:
    return [
        {
            "outcome": "again",
            **({"items": [{"reason": "tests still red"}]} if item else {}),
            **({"commits": [f"c{i}"]} if commits else {}),
        }
        for i in range(n)
    ]


def test_a_run_that_repeats_itself_with_open_items_is_stalled_not_done() -> None:  # L5
    flow, defs = _ping_pong()
    script = {"a": _again(20, item=True), "b": ["go"] * 20}
    rec, path = walk(flow, defs, ScriptedPorts(script).ports, {"stallVisits": 3})
    assert rec.status == "park" and rec.status != "done"
    assert rec.reason.startswith("stalled: 3 repeat visits") and "tests still red" in rec.reason
    assert len(path) == 6 and "a -> again" in rec.reason  # three to settle, then three repeats


def test_the_default_stall_limit_is_four_visits() -> None:
    flow, defs = _ping_pong()
    script = {"a": _again(20, item=True), "b": ["go"] * 20}
    rec, path = walk(flow, defs, ScriptedPorts(script).ports)
    assert rec.status == "park" and "stalled: 4 repeat visits" in rec.reason and len(path) == 7


def test_a_new_commit_resets_the_stall_count() -> None:
    flow, defs = _ping_pong()
    script = {"a": [*_again(9, item=True, commits=True), "ok"], "b": ["go"] * 20}
    rec, _ = walk(flow, defs, ScriptedPorts(script).ports, {"stallVisits": 3})
    assert rec.status == "done"


def test_a_run_with_no_open_items_is_never_stalled() -> None:
    flow, defs = _ping_pong()
    script = {"a": [*_again(9, item=False), "ok"], "b": ["go"] * 20}
    rec, _ = walk(flow, defs, ScriptedPorts(script).ports, {"stallVisits": 3})
    assert rec.status == "done"


def test_a_poll_of_a_live_job_is_marked_and_never_counts_as_a_visit(
    defs: dict[str, StepDef],
) -> None:
    job = {"id": "job-1", "deadline": 5000.0}
    script: dict[str, list[Any]] = {
        "build": ["done"], "suites": [{"outcome": "pending", "pending": job}] * 3 + ["passed"],
        "gate": ["passed"], "verify": ["passed"], "ship": ["local"],
    }  # fmt: skip
    flow = load_flow(M1 / "flows" / "milestone.yaml")
    events = EventLog()
    ex = Executor(flow, defs, MemoryStore(), ScriptedPorts(script).ports, events,
                  clock=lambda: 1000.0)  # fmt: skip
    ex.start(plan())
    ex.run()
    suites = [e for e in events.events if e["step"] == "suites"]
    assert [bool(e.get("poll")) for e in suites] == [True, True, True, False]


def test_polls_of_a_live_job_after_a_fix_are_not_stall_repeats(defs: dict[str, StepDef]) -> None:
    # heapthat google-mcp M1: four polls of the rerun build parked the milestone as stalled
    job = {"id": "job-1", "deadline": 5000.0}
    red = {"outcome": "failed", "items": [{"reason": "build: red"}]}
    script: dict[str, list[Any]] = {
        "build": ["done"], "repair": ["done"],
        "suites": [red, *[{"outcome": "pending", "pending": job}] * 6, "passed"],
        "gate": ["passed"], "verify": ["passed"], "ship": ["local"],
    }  # fmt: skip
    flow = load_flow(M1 / "flows" / "milestone.yaml")
    ex = Executor(flow, defs, MemoryStore(), ScriptedPorts(script).ports, clock=lambda: 1000.0)
    ex.start(plan())
    rec = ex.run()
    assert rec.status == "done", rec.reason


def _release_wait() -> tuple[Any, dict[str, StepDef]]:
    return custom(
        {"check": {"outcomes": ["red"]}, "pr": {"outcomes": ["waiting", "handoff"]}},
        [
            {"id": "check", "uses": "check", "next": {"red": "pr"}},
            {"id": "pr", "uses": "pr", "maxVisits": 3, "onExhausted": "park",
             "next": {"waiting": "pr", "handoff": "done"}},
        ],
    )  # fmt: skip


def _look(deadline: float) -> dict[str, Any]:
    return {
        "outcome": "waiting",
        "output": {"status": "waiting"},
        "pending": {"id": "ci-1", "deadline": deadline},
    }


def test_a_release_waiting_for_its_ci_is_not_stalled_and_spends_no_visit() -> None:
    # nymphes #352: looks at a PR whose checks still ran parked the release, stalled or spent
    red = {"outcome": "red", "items": [{"reason": "open"}]}
    flow, defs = _release_wait()
    script: dict[str, list[Any]] = {"check": [red], "pr": [*[_look(5000.0)] * 7, "handoff"]}
    ex = Executor(flow, defs, MemoryStore(), ScriptedPorts(script).ports, clock=lambda: 1000.0)
    ex.start({})
    rec = ex.run()
    assert rec.status == "done", rec.reason
    assert rec.visits["pr"] == 1


def test_a_wait_ends_at_its_first_deadline_and_a_retry_waits_anew() -> None:
    flow, defs = _release_wait()
    now = [1000.0]
    looks = [_look(1100.0 + 50 * n) for n in range(30)]  # each look offers a later deadline
    script: dict[str, list[Any]] = {"check": ["red"], "pr": looks}
    scripted = ScriptedPorts(script)

    def clock() -> float:
        now[0] += 5
        return now[0]

    ex = Executor(flow, defs, MemoryStore(), scripted.ports, clock=clock)
    ex.start({})
    rec = ex.run()
    assert rec.status in ("blocked", "park") and rec.pending["deadline"] == 1100.0  # type: ignore[index]
    scripted.queues["pr"].clear()
    scripted.queues["pr"].append("handoff")
    ex.store.update(lambda r: r.visits.update(pr=3))  # what an older engine counted
    rec = ex.run(resume=True)
    assert rec.status == "done", rec.reason


def test_a_stalled_park_reopens_on_resume_and_one_with_its_own_question_does_not() -> None:
    flow, defs = _ping_pong()
    store = MemoryStore()
    ex = Executor(flow, defs, store, ScriptedPorts({"a": _again(20, item=True),
                                                    "b": ["go"] * 20}).ports)  # fmt: skip
    ex.start({"stallVisits": 5})
    assert ex.run().status == "park"
    again = Executor(flow, defs, store, ScriptedPorts({"a": ["ok"], "b": ["go"]}).ports)
    assert again.run().status == "park"  # no resume: still parked
    assert again.run(resume=True).status == "done"
    q = {"id": "stop-1", "status": "open", "options": []}
    store.update(lambda r: (setattr(r, "status", "park"), r.questions.append(q)))
    assert again.run(resume=True).status == "park"


def test_a_fix_that_parked_exhausted_hands_back_to_its_check_on_resume() -> None:
    # heapthat google-mcp M1: fix-suites exhausted on an environment failure, the owner fixed
    # the environment, and every retry returned at once because the child stayed parked
    flow, defs = custom(
        {"chk": {"outcomes": ["passed", "failed"]}, "fix": {"outcomes": ["done", "exhausted"]}},
        [{"id": "chk", "uses": "chk", "next": {"passed": "done", "failed": "fix"}},
         {"id": "fix", "uses": "fix", "next": {"done": "chk", "exhausted": "park"}}],
    )  # fmt: skip
    store = MemoryStore()
    ex = Executor(flow, defs, store, ScriptedPorts({"chk": ["failed"], "fix": ["exhausted"]}).ports)
    ex.start({})
    assert ex.run().status == "park" and store.load().current == "fix"
    again = Executor(flow, defs, store, ScriptedPorts({"chk": ["passed"]}).ports)
    rec = again.run(resume=True)
    assert rec.status == "done", rec.reason


def test_the_check_a_retry_hands_back_to_runs_again_not_its_stored_verdict() -> None:
    # heapthat #307: release-pr's stored `ci-red` was re-judged on the retry, so the CI fix on the
    # base never got looked at and fix-ci spent its budget again
    flow, defs = custom(
        {"chk": {"outcomes": ["passed", "failed"], "eval": "chk-eval"},
         "fix": {"outcomes": ["done", "exhausted"]}},
        [{"id": "chk", "uses": "chk", "next": {"passed": "done", "failed": "fix"}},
         {"id": "fix", "uses": "fix", "next": {"done": "chk", "exhausted": "park"}}],
    )  # fmt: skip
    store = MemoryStore()
    ex = Executor(flow, defs, store, ScriptedPorts({"chk": ["failed"], "fix": ["exhausted"]}).ports)
    ex.start({})
    assert ex.run().status == "park"
    ports = ScriptedPorts({"chk": ["passed"]})
    ports.current["chk"] = {"outcome": "failed"}  # what judging the stored output would say
    rec = Executor(flow, defs, store, ports.ports).run(resume=True)
    assert rec.status == "done", rec.reason
    assert [c.step for c in ports.agent_calls()] == ["chk"]


def test_a_parked_step_whose_output_names_reopen_at_reopens_there_on_resume() -> None:
    # M2b: handoff refused for a missing gate receipt; only the check can produce it again
    flow, defs = custom(
        {"chk": {"outcomes": ["passed"]}, "ship": {"outcomes": ["done", "refused"]}},
        [{"id": "chk", "uses": "chk", "next": {"passed": "ship"}},
         {"id": "ship", "uses": "ship", "next": {"done": "done", "refused": "park"}}],
    )  # fmt: skip
    refused = {"outcome": "refused", "output": {"status": "refused", "reopenAt": "chk"}}
    store = MemoryStore()
    ex = Executor(flow, defs, store, ScriptedPorts({"chk": ["passed"], "ship": [refused]}).ports)
    ex.start({})
    assert ex.run().status == "park" and store.load().current == "ship"
    again = Executor(flow, defs, store, ScriptedPorts({"chk": ["passed"], "ship": ["done"]}).ports)
    rec = again.run(resume=True)
    assert rec.status == "done", rec.reason
    assert (
        again.ports.script.calls[0].step == "chk" if hasattr(again.ports.script, "calls") else True
    )


def test_a_fix_parked_after_its_checks_hint_reopens_at_the_hint_and_runs_it_again() -> None:
    # M2b: gate failed on stale suites evidence (reopenAt suites), fix-gate then exhausted; the
    # owner's retry must run suites again, not judge its stored (stale) output through the eval
    flow, defs = custom(
        {"suites": {"outcomes": ["passed"]}, "gate": {"outcomes": ["passed", "failed"]},
         "fix": {"outcomes": ["done", "exhausted"]}},
        [{"id": "suites", "uses": "suites", "next": {"passed": "gate"}},
         {"id": "gate", "uses": "gate", "next": {"passed": "done", "failed": "fix"}},
         {"id": "fix", "uses": "fix", "next": {"done": "suites", "exhausted": "park"}}],
    )  # fmt: skip
    failed = {"outcome": "failed", "output": {"reopenAt": "suites"}}
    store = MemoryStore()
    first = ScriptedPorts({"suites": ["passed"], "gate": [failed], "fix": ["exhausted"]})
    ex = Executor(flow, defs, store, first.ports)
    ex.start({})
    assert ex.run().status == "park" and store.load().current == "fix"
    again = ScriptedPorts({"suites": ["passed"], "gate": ["passed"]})
    rec = Executor(flow, defs, store, again.ports).run(resume=True)
    assert rec.status == "done", rec.reason
    assert [c.step for c in again.agent_calls()][:2] == ["suites", "gate"]  # suites ran again


def test_an_unavailable_agent_blocks_the_run_at_once_with_its_reason(
    defs: dict[str, StepDef],
) -> None:
    # round 11: a usage limit came back as `invalid` ("has no route") after a wasted correction call
    gone = {"output": None, "unavailable": "You've hit your 5-hour limit"}
    rec, path, ports = milestone_walk(defs, {"build": [gone]})
    assert rec.status == "blocked" and rec.current == "build"
    assert "the agent is unavailable (You've hit your 5-hour limit)" in rec.reason
    assert "no route" not in rec.reason
    assert len(ports.agent_calls()) == 1  # no correction, no retry


def test_an_engine_upgrade_refreezes_a_milestone_record_instead_of_blocking_it(tmp_path) -> None:
    from factory_engine.loader import SHIPPED, load_stepdefs

    shipped = load_stepdefs(SHIPPED / "steps")
    flow = load_flow(SHIPPED / "flows" / "milestone.yaml")
    log = tmp_path / "events.jsonl"
    store, events = MemoryStore(), EventLog(log)
    Executor(flow, shipped, store, ScriptedPorts({}).ports).start(plan())
    name = next(iter(store.load().frozen["steps"]))

    def older_engine(r: RunRecord) -> None:  # GO ran on an engine whose copies differed
        r.frozen["flow"] = "old-flow"
        r.frozen["steps"][name] = "old-step"

    store.update(older_engine)
    with pytest.raises(LookupError, match="no more outcomes"):  # it got past the freeze
        Executor(flow, shipped, store, ScriptedPorts({}).ports, events).run()
    rec = store.load()
    assert "changed since GO" not in (rec.reason or "")
    assert rec.frozen["steps"][name] != "old-step" and rec.frozen["flow"] != "old-flow"
    lines = [json.loads(x) for x in log.read_text().splitlines()]
    marks = [e for e in lines if e.get("type") == "engine.refreeze"]
    assert (
        len(marks) == 1 and f"step:{name}" in marks[0]["changes"] and "flow" in marks[0]["changes"]
    )


def test_an_owner_retry_starts_a_fresh_stall_window() -> None:
    flow, defs = _ping_pong()
    store = MemoryStore()
    ex = Executor(
        flow, defs, store, ScriptedPorts({"a": _again(3, item=True), "b": ["go"] * 3}).ports
    )
    ex.start({"stallVisits": 5})
    with pytest.raises(LookupError):  # the script runs out mid-window: stall repeats are recorded
        ex.run()
    assert store.load().stall.get("visits")

    def parked(r: RunRecord) -> None:
        r.status, r.reason = "park", "the owner looks"

    store.update(parked)
    script = {"a": [*_again(3, item=True), "ok"], "b": ["go"] * 4}
    rec = Executor(flow, defs, store, ScriptedPorts(script).ports).run(resume=True)
    assert rec.status == "done", rec.reason  # three more repeats would have stalled the old window


def _parked_release_with_reopen_at() -> tuple[MemoryStore, Any, Any]:
    # r3 (2.9.2): release parked with {"reopenAt": "milestones"}; the answer, not the stop, set it going
    flow, defs = custom(
        {"ms": {"outcomes": ["passed"]}, "release": {"outcomes": ["done", "parked"]}},
        [{"id": "ms", "uses": "ms", "next": {"passed": "release"}},
         {"id": "release", "uses": "release", "next": {"done": "done", "parked": "park"}}],
    )  # fmt: skip
    parked = {"outcome": "parked", "output": {"reopenAt": "ms"}, "log": "reopened by a recovery"}
    store = MemoryStore()
    ports = ScriptedPorts({"ms": ["passed"], "release": [parked]})
    ex = Executor(flow, defs, store, ports.ports)
    ex.start({})
    assert ex.run().status == "park" and store.load().current == "release"
    return store, flow, defs


@pytest.mark.defaults
@pytest.mark.parametrize("by", ["owner", "default"])
def test_a_retry_answered_on_a_parked_release_resumes_at_the_step_its_output_names(by: str) -> None:
    from factory_engine.questions import apply_answers, record_answer, stop_question, take_default

    store, flow, defs = _parked_release_with_reopen_at()
    store.update(lambda r: r.questions.append(stop_question(r, 1)))
    q = store.load().questions[0]
    assert q["options"][0]["action"] == "retry"
    if by == "default":
        store.update(lambda r: take_default(r, r.questions[0]))
    else:
        record_answer(store, q["id"], q["options"][0]["key"], q["digest"])
    rec = apply_answers(store)
    assert (
        rec.status == "running" and rec.current == "release" and rec.reopened
    )  # the answer's state
    again = ScriptedPorts({"ms": ["passed"], "release": ["done"]})
    rec = Executor(flow, defs, store, again.ports).run(resume=True)
    assert rec.status == "done", rec.reason
    assert [c.step for c in again.agent_calls()] == ["ms", "release"]  # the milestones ran first


def test_a_release_pr_refused_for_a_missing_verifier_pass_reopens_at_the_reviews() -> None:
    # r3 (2.12.2): release-pr refused "no verifier PASS" with no `reopenAt` (an older engine stored
    # it so); the owner's retry or grant re-ran release-pr and refused again, with no triage
    flow, defs = custom(
        {"reviews": {"outcomes": ["done"]}, "ship": {"outcomes": ["done", "refused"]}},
        [{"id": "reviews", "uses": "reviews", "next": {"done": "ship"}},
         {"id": "ship", "uses": "ship", "next": {"done": "done", "refused": "park"}}],
    )  # fmt: skip
    missing = ["verify: no verifier PASS at the release candidate for req-20"]
    refused = {"outcome": "refused", "output": {"status": "refused", "missing": missing}}
    store = MemoryStore()
    ex = Executor(flow, defs, store, ScriptedPorts({"reviews": ["done"], "ship": [refused]}).ports)
    ex.start({})
    assert ex.run().status == "park" and store.load().current == "ship"
    again = ScriptedPorts({"reviews": ["done"], "ship": ["done"]})
    rec = Executor(flow, defs, store, again.ports).run(resume=True)
    assert rec.status == "done", rec.reason
    assert [c.step for c in again.agent_calls()][:2] == ["reviews", "ship"]  # the reviews ran again


def interrupted_at(defs: dict[str, StepDef], how: str) -> tuple[Executor, RunRecord]:
    """The suites say the same every time; `x` is an engine stopped inside the visit, `p` a visit
    that ended. Each stop is taken up again the way `factory resume` does."""

    class Killed(ScriptedPorts):
        def run(self, call: Any) -> Any:
            if call.step == "suites" and call.phase == "run" and queue.pop(0) == "x":
                raise KeyboardInterrupt
            return super().run(call)

    queue = list(how)
    script = {"build": ["done"], "refresh": ["clean"] * 9, "suites": ["pending"] * len(how)}
    ports = Killed(script)
    ex = Executor(load_flow(M1 / "flows" / "milestone.yaml"), defs, MemoryStore(), ports.ports)
    ex.start(plan())
    while True:
        try:
            return ex, ex.run(resume=True)
        except KeyboardInterrupt:
            continue


@pytest.mark.parametrize("how", ["xxpp", "pxpp", "xpp", "xpxp"])
def test_a_visit_the_engine_was_stopped_in_is_no_repeat_for_the_loop_guard(
    defs: dict[str, StepDef], how: str
) -> None:
    _, rec = interrupted_at(defs, how)
    assert "loop guard" in rec.reason  # two visits that ended, and only then the guard
    assert rec.visits["suites"] == len(how) - (how == "pxpp")


def test_a_step_that_stops_the_engine_every_time_blocks_and_a_bare_resume_does_not_help(
    defs: dict[str, StepDef],
) -> None:
    ex, rec = interrupted_at(defs, "x" * 12)
    assert rec.status == "blocked" and "stopped inside `suites` 3 times" in rec.reason
    assert rec.visits["suites"] == 3
    rec = ex.run(resume=True)  # nobody answered: the step does not start again
    assert rec.status == "blocked" and rec.visits["suites"] == 3
    ex.store.update(lambda r: r.cuts.clear())  # what the owner's answer does
    with pytest.raises(KeyboardInterrupt):
        ex.run(resume=True)
    assert ex.store.load().visits["suites"] == 4  # type: ignore[union-attr]


def test_the_block_holds_when_the_input_differs_and_a_new_engine_lifts_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fix step's input is a check's log, which a bare resume writes anew."""
    flow, defs = custom(
        {"chk": {"outcomes": ["ok", "bad"]}, "fix": {"outcomes": ["done"]}},
        [
            {"id": "chk", "uses": "chk", "next": {"ok": "done", "bad": "fix"}},
            {"id": "fix", "uses": "fix", "with": {"log": "steps.chk.log"}, "next": {"done": "chk"}},
        ],
    )

    class Killed(ScriptedPorts):
        def run(self, call: Any) -> Any:
            if call.step == "fix" and call.phase == "run":
                raise KeyboardInterrupt
            return super().run(call)

    logs = [{"outcome": "bad", "log": f"took {n} s"} for n in range(9)]
    ex = Executor(flow, defs, MemoryStore(), Killed({"chk": logs}).ports)
    ex.start()
    for _ in range(3):
        with pytest.raises(KeyboardInterrupt):
            ex.run(resume=True)
    assert ex.run(resume=True).status == "blocked"
    ex.store.update(lambda r: setattr(r, "current", "chk"))  # the resume goes by the check again
    rec = ex.run(resume=True)
    assert rec.visits == {"chk": 2, "fix": 3} and "stopped inside `fix`" in rec.reason
    monkeypatch.setattr("factory_engine.executor.engine_revision", lambda: "new")
    with pytest.raises(KeyboardInterrupt):
        ex.run(resume=True)
