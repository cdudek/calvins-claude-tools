"""Every shipped flow, walked with scripted outcomes, including each [A1] route.

The agent, script and native steps are all the scripted fake; steps with an output schema get a
valid output so only the outcome decides the route."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine.events import EventLog
from factory_engine.executor import Executor, walk
from factory_engine.fakes import ScriptedPorts
from factory_engine.loader import SHIPPED, load_merged, load_stepdefs
from factory_engine.record import RunRecord
from factory_engine.store import MemoryStore

DEFS = load_stepdefs(SHIPPED / "steps")
VALID: dict[str, dict[str, Any]] = {
    "verifier": {
        "testedRevision": "abc1234",
        "holdoutDigest": "none",
        "requirements": [],
    },  # fmt: skip
    "ux-verifier": {"checks": []},
    "hardener": {"ran": True},
    "standards-review": {"findings": [], "rules": [], "report": "r"},
    "rules": {"tasks": []},
    "architecture-check": {"stale": [], "missing": [], "report": "r"},
    "run-scorer": {"scores": []},
}
VALID["final-verify"] = VALID["verifier"]
PLAN: dict[str, Any] = {
    "cadence": "full", "full": True,  # today's sequence; the lean ones are tested below
    "securityRounds": 2, "securityVisits": 3, "gapRounds": 2, "uxCommands": [], "hardenerCommands": [],
    "milestone": {"id": "M1", "risky": False, "guards": False, "ui": False},
    "milestones": [{"id": "M1"}],
    "change": {}, "requirements": ["req-1"], "shipping": {"integration": "integ"},
}  # fmt: skip


def tiered(tier: str = "normal", **run: bool) -> dict[str, Any]:
    """The scripted output of the `risk` step: what risk-tier would say at this tier."""
    stations = {"security": False, "standards": True, "architecture-check": True, **run}
    return {"outcome": "tiered", "output": {"tier": tier, "why": [], "run": stations, "skips": {}}}


def run(name: str, outcomes: dict[str, list[Any]], **plan: Any) -> tuple[RunRecord, list[str]]:
    flow = load_merged(SHIPPED / "flows" / f"{name}.yaml")[0]
    uses = {s.id: s.uses for s in flow.steps}
    script: dict[str, list[Any]] = {"risk": [tiered()]}
    for sid, entries in outcomes.items():
        out = VALID.get(uses[sid])
        script[sid] = [
            ({"outcome": e, "output": out} if out is not None and isinstance(e, str) else e)
            for e in entries
        ]
    ports = ScriptedPorts(script).ports
    return walk(flow, DEFS, ports, {**PLAN, **plan})


def test_milestone_happy_path_integrates_with_every_station_in_order() -> None:
    rec, path = run(
        "milestone",
        {"build": ["done"], "suites": ["passed"], "gate": ["passed"], "verify": ["passed"],
         "ship": ["integrate"], "integrate": ["merged"]},
    )  # fmt: skip
    assert rec.status == "done"
    assert path == ["premise(skipped)", "build", "risk", "suites", "security(skipped)", "gate", "verify", "ux(skipped)",
                    "ship", "integrate"]  # fmt: skip


def test_security_runs_before_the_gate_on_a_risky_milestone_and_findings_go_back() -> None:
    risky = {"id": "M1", "risky": True, "guards": False, "ui": False}
    rec, path = run(
        "milestone",
        {"build": ["done"], "suites": ["passed", "passed"], "security": ["findings", "passed"],
         "fix-security": ["done"], "gate": ["passed"], "verify": ["passed"], "ship": ["local"]},
        milestone=risky,
    )  # fmt: skip
    assert rec.status == "done"
    assert path[1:9] == [
        "build",
        "risk",
        "suites",
        "security",
        "fix-security",
        "suites",
        "security",
        "gate",
    ]


def test_guards_alone_also_require_security() -> None:
    m = {"id": "M1", "risky": False, "guards": True, "ui": False}
    _, path = run(
        "milestone",
        {"build": ["done"], "suites": ["passed"], "security": ["passed"], "gate": ["passed"],
         "verify": ["passed"], "ship": ["local"]},
        milestone=m,
    )  # fmt: skip
    assert "security" in path and "security(skipped)" not in path


MAJOR = {"severity": "major", "file": "src/http.py", "line": 9, "message": "nosniff missing"}
FOUND = {"outcome": "findings", "output": {"sha": "a", "reviews": [], "findings": [MAJOR]}}


def test_security_rounds_run_out_then_the_findings_stay_open_and_the_milestone_goes_on() -> None:
    risky = {"id": "M1", "risky": True, "guards": False, "ui": False}
    rec, path = run(
        "milestone",
        {"build": ["done"], "suites": ["passed"] * 4, "security": [FOUND] * 3,
         "fix-security": ["done"] * 3, "gate": ["passed"], "verify": ["passed"],
         "ship": ["local"]},
        milestone=risky, securityRounds=2, securityVisits=3,
    )  # fmt: skip  # three reviews that fail, three fixes, then the gate
    assert rec.status == "done", rec.reason
    assert path.count("security") == 3 and "security(exhausted)" in path
    assert path[path.index("security(exhausted)") + 1] == "gate"  # 1.x: a cap never stops the run
    assert {i["step"] for i in rec.items} == {"security"}
    assert any("nosniff missing" in i["reason"] for i in rec.items)  # the finding, not only a note


@pytest.mark.parametrize("flow", ["milestone", "release"])
def test_a_spent_security_fix_budget_leaves_open_items_and_reaches_the_gate(flow: str) -> None:
    """The confirming review fails again and charges the last attempt: the fix step is exhausted,
    the findings stay open items, the run goes on (f9 parked here)."""
    risky = {"id": "M1", "risky": True, "guards": False, "ui": False}
    ids = {s.id for s in load_merged(SHIPPED / "flows" / f"{flow}.yaml")[0].steps}
    script = {"build": ["done"], "suites": ["passed"] * 3, "security": [FOUND] * 3,
              "fix-security": ["done", "done", "exhausted"], "gate": ["passed"],
              "verify": ["passed"], "ship": ["local"], "harden": ["skipped"],
              "final-verify": ["passed"], "standards": ["clean"],
              "architecture-check": ["current"], "score": ["scored"], "delta": ["applied"]}  # fmt: skip
    rec, path = run(flow, {k: v for k, v in script.items() if k in ids}, milestone=risky)
    assert rec.status == "done", rec.reason
    assert "fix-security(exhausted)" in path, " ".join(path)
    assert path[path.index("fix-security(exhausted)") + 1] == "gate"
    assert any("nosniff missing" in i["reason"] for i in rec.items)


UI = {"id": "M1", "risky": False, "guards": False, "ui": True}
UX_FAIL = {"check": "a11y", "verdict": "FAIL", "evidence": "no focus ring", "file": "src/b.tsx"}


def test_a_ux_fix_that_cannot_fix_leaves_open_items_and_the_milestone_ships() -> None:
    rec, path = run(
        "milestone",
        {"build": ["done"], "suites": ["passed"], "gate": ["passed"], "verify": ["passed"],
         "ux": [{"outcome": "findings", "output": {"checks": [UX_FAIL]}}],
         "fix-ux": ["exhausted"], "ship": ["local"]},
        milestone=UI,
    )  # fmt: skip
    assert rec.status == "done", rec.reason
    assert path[-2:] == ["fix-ux(exhausted)", "ship"]
    assert [i["reason"] for i in rec.items] == ["ux: a11y (src/b.tsx): no focus ring"]


def test_a_ux_check_that_could_not_run_is_an_item_and_never_a_fix() -> None:
    blocked = {"check": "fidelity", "verdict": "BLOCKED", "evidence": "listen EPERM 4317"}
    rec, path = run(
        "milestone",
        {"build": ["done"], "suites": ["passed"], "gate": ["passed"], "verify": ["passed"],
         "ux": [{"outcome": "environment", "output": {"checks": [blocked]}}],
         "ship": ["local"]},
        milestone=UI,
    )  # fmt: skip
    assert rec.status == "done", rec.reason
    assert "fix-ux" not in " ".join(path) and path[-2:] == ["ux", "ship"]
    assert [i["step"] for i in rec.items] == ["ux"]


@pytest.mark.parametrize(
    ("route", "last", "tail"),
    [("hold", "ship", []), ("local", "ship", []), ("handoff", "handoff", ["handoff"])],
)
def test_ship_policy_decides_before_integrate_is_reachable(
    route: str, last: str, tail: list[str]
) -> None:
    out = {"build": ["done"], "suites": ["passed"], "gate": ["passed"], "verify": ["passed"],
           "ship": [route], "handoff": ["handoff"]}  # fmt: skip
    rec, path = run("milestone", out)
    assert rec.status == "done" and "integrate" not in path and path[-1] == last


def test_a_moved_tip_is_refreshed_then_every_receipt_is_taken_again() -> None:  # A1-4
    rec, path = run(
        "milestone",
        {"build": ["done"], "suites": ["passed", "passed"], "gate": ["passed", "passed"],
         "verify": ["passed", "passed"], "ship": ["integrate", "integrate"],
         "integrate": ["moved", "merged"], "refresh": ["clean"]},
    )  # fmt: skip
    assert rec.status == "done"
    first = path.index("integrate")
    assert path[first + 1 : first + 6] == [
        "refresh",
        "suites",
        "security(skipped)",
        "gate",
        "verify",
    ]
    assert path.count("integrate") == 2 and path.count("gate") == 2 and path.count("verify") == 2


def test_a_refresh_conflict_goes_to_a_builder_then_through_the_suites() -> None:
    rec, path = run(
        "milestone",
        {"build": ["done"], "suites": ["passed", "passed"], "gate": ["passed", "passed"],
         "verify": ["passed", "passed"], "ship": ["integrate"] * 2,
         "integrate": ["moved", "merged"], "refresh": ["conflict"], "fix-conflict": ["done"]},
    )  # fmt: skip
    assert rec.status == "done" and "fix-conflict" in path


def test_integrate_refusing_parks_the_milestone() -> None:
    rec, _ = run(
        "milestone",
        {"build": ["done"], "suites": ["passed"], "gate": ["passed"], "verify": ["passed"],
         "ship": ["integrate"], "integrate": ["refused"]},
    )  # fmt: skip
    assert rec.status == "park"


def test_gap_rounds_run_out_then_the_requirement_is_dropped_and_the_rest_ships() -> None:  # A1-5
    drop = {"outcome": "dropped",
            "items": [{"kind": "requirement", "req": "req-2", "reason": "req-2 fails verification"}]}  # fmt: skip
    rec, path = run(
        "milestone",
        {"build": ["partial"], "suites": ["passed"] * 4, "gate": ["passed"] * 4,
         "verify": ["gap", "gap", "gap", "passed"], "fix-gap": ["done", "done"],
         "drop-failed": [drop], "ship": ["local"]},
        gapRounds=2,
    )  # fmt: skip
    assert rec.status == "done", rec.reason
    drop_at = path.index("drop-failed")
    assert path.count("fix-gap") == 2 and path[drop_at - 1] == "fix-gap(exhausted)"
    assert path[drop_at:] == ["drop-failed", "suites", "security(skipped)", "gate", "verify",
                              "ux(skipped)", "ship"]  # fmt: skip
    assert path.count("verify") == 4  # the last one is for what is left, never the dropped one
    assert [i["req"] for i in rec.items if i.get("req")] == ["req-2"]
    assert not any(e == "fix-gap" for e in path[drop_at:])


def test_a_dropped_requirement_with_nothing_else_left_parks_the_milestone() -> None:
    rec, path = run(
        "milestone",
        {"build": ["done"], "suites": ["passed"] * 2, "gate": ["passed"] * 2, "verify": ["gap"] * 2,
         "fix-gap": ["done"], "drop-failed": ["none"]},
        gapRounds=1,
    )  # fmt: skip
    assert rec.status == "park" and path[-1] == "drop-failed"


def test_an_exhausted_bug_fix_drops_instead_of_cycling() -> None:
    rec, path = run(
        "milestone",
        {"build": ["done"], "suites": ["passed"] * 2, "gate": ["passed"] * 2,
         "verify": ["bug", "passed"], "fix-bug": ["exhausted"], "drop-failed": ["dropped"],
         "ship": ["local"]},
    )  # fmt: skip
    assert rec.status == "done" and path.count("verify") == 2


def test_a_failing_suite_that_a_builder_cannot_fix_parks() -> None:
    rec, _ = run(
        "milestone", {"build": ["done"], "suites": ["failed"], "fix-suites": ["exhausted"]}
    )
    assert rec.status == "park"


def test_unverified_opens_an_item_and_integrate_then_refuses_without_the_receipt() -> None:
    rec, path = run(
        "milestone",
        {"build": ["done"], "suites": ["passed"], "gate": ["passed"], "verify": ["unverified"],
         "ship": ["integrate"], "integrate": ["refused"]},
    )  # fmt: skip
    assert rec.status == "park" and any(i["step"] == "verify" for i in rec.items)
    assert "ux(skipped)" in path


def test_an_unproven_milestone_parks_before_the_ux_verifier() -> None:  # defect 71
    ui = {"id": "M1", "risky": False, "guards": False, "ui": True}
    why = {"outcome": "unproven", "output": VALID["verifier"],
           "log": "verify: req-4 UNVERIFIED at abc123456789: no run"}  # fmt: skip
    rec, path = run(
        "milestone",
        {"build": ["done"], "suites": ["passed"], "gate": ["passed"], "verify": [why]},
        milestone=ui,
    )  # fmt: skip
    assert rec.status == "park" and "req-4" in rec.reason
    assert path[-1] == "verify" and "ux" not in path


def test_a_live_pending_suite_job_is_polled_without_tripping_the_loop_guard() -> None:  # A1-10
    pend = {"outcome": "pending", "pending": {"id": "job", "deadline": 4e12}}
    rec, path = run(
        "milestone",
        {"build": ["done"], "suites": [pend] * 5 + ["passed"], "gate": ["passed"],
         "verify": ["passed"], "ship": ["local"]},
    )  # fmt: skip
    assert rec.status == "done" and path.count("suites") == 1  # five polls and one run


def test_ui_milestones_run_the_ux_verifier_and_findings_go_back_through_the_suites() -> None:
    ui = {"id": "M1", "risky": False, "guards": False, "ui": True}
    rec, path = run(
        "milestone",
        {"build": ["done"], "suites": ["passed"] * 2, "gate": ["passed"] * 2, "verify": ["passed"] * 2,
         "ux": ["findings", "passed"], "fix-ux": ["done"], "ship": ["local"]},
        milestone=ui,
    )  # fmt: skip
    assert rec.status == "done" and path.count("ux") == 2 and "fix-ux" in path


def test_nothing_built_parks() -> None:
    rec, path = run("milestone", {"build": ["none"]})
    assert rec.status == "park" and path == ["premise(skipped)", "build"]


# ---- release: the stations once, in the 1.x order (A1-2) ----

SHIPPED_OK = {"suites": ["passed"], "gate": ["passed"], "final-verify": ["passed"],
              "standards": ["clean"], "architecture-check": ["current"], "score": ["scored"], "delta": ["applied"],
              "ship": ["integrate"], "sync": ["current"], "release-pr": ["handoff"]}  # fmt: skip


def test_release_runs_every_station_once_in_the_1x_order() -> None:
    rec, path = run("release", {"harden": ["clean"], **SHIPPED_OK})
    assert rec.status == "done"
    assert path == ["risk", "harden", "suites", "security(skipped)", "gate", "final-verify", "standards",
                    "architecture-check", "score", "delta", "ship", "sync", "release-pr"]  # fmt: skip


def test_survivors_go_back_once_then_mutation_testing_runs_again() -> None:
    rec, path = run(
        "release",
        {"harden": ["survivors", "survivors"], "fix-survivors": ["done"], **SHIPPED_OK},
    )
    assert rec.status == "done"
    assert path[1:6] == ["harden", "fix-survivors", "harden", "fix-survivors(exhausted)", "suites"]
    assert path.count("fix-survivors") == 1  # round 2 is recorded and never blocks


def test_standards_findings_need_fresh_evidence_before_the_second_report() -> None:
    out = {**SHIPPED_OK, "harden": ["clean"], "suites": ["passed"] * 2, "gate": ["passed"] * 2,
           "final-verify": ["passed"] * 2, "standards": ["findings", "clean"],
           "fix-standards": ["done"]}  # fmt: skip
    rec, path = run("release", out)
    assert rec.status == "done"
    at = path.index("fix-standards")
    assert path[at : at + 6] == ["fix-standards", "suites", "security(skipped)", "gate",
                                 "final-verify", "standards"]  # fmt: skip


ARCH = {"outcome": "stale", "output": {"stale": ["Modules"], "missing": [], "report": "r"}}
ADR = {"outcome": "adr-missing", "output": {"stale": [], "missing": ["a queue"], "report": "r"}}


@pytest.mark.parametrize("finding", [ARCH, ADR])
def test_a_stale_architecture_or_a_missing_adr_goes_to_the_architecture_fix_then_the_suites(
    finding: dict[str, Any],
) -> None:  # D12
    out = {**SHIPPED_OK, "harden": ["clean"], "suites": ["passed"] * 2, "gate": ["passed"] * 2,
           "final-verify": ["passed"] * 2, "standards": ["clean"] * 2,
           "architecture-check": [finding, "current"], "fix-architecture": ["done"],
           "score": ["scored"], "delta": ["applied"]}  # fmt: skip
    rec, path = run("release", out)
    assert rec.status == "done", rec.reason
    at = path.index("fix-architecture")
    assert path[at - 2 : at] == ["standards", "architecture-check"]
    assert path[at : at + 8] == ["fix-architecture", "suites", "security(skipped)", "gate",
                                 "final-verify", "standards", "architecture-check", "score"]  # fmt: skip


def test_the_architecture_check_is_budgeted_at_two_visits_then_an_open_item() -> None:  # D12
    out = {**SHIPPED_OK, "harden": ["clean"], "suites": ["passed"] * 3, "gate": ["passed"] * 3,
           "final-verify": ["passed"] * 3, "standards": ["clean"] * 3,
           "architecture-check": [ARCH, ARCH], "fix-architecture": ["done"] * 2}  # fmt: skip
    rec, path = run("release", out)
    assert rec.status == "done" and path.count("architecture-check") == 2
    assert path.count("fix-architecture") == 2
    assert any(i["step"] == "architecture-check" for i in rec.items)  # the open item
    assert path.index("score") > path.index("fix-architecture")


def _native_arch_fix(tmp: Path) -> dict[str, Any]:
    """The scripted entry of the real native architecture fix when the builder changed nothing:
    its own output, log and items (defect 74: the flow sees what the native step returns)."""
    from factory_engine.context import RunContext
    from factory_engine.ports import Result, StepCall
    from factory_engine.stepkit import native
    from factory_engine.stepkit.fake import FakeShell, FakeTasks

    class Idle:
        def run(self, call: StepCall) -> Result:
            return Result(output={})

    env = native.NativeEnv(
        ctx=RunContext(repo=tmp, run_id="r", worktree=tmp), agent=Idle(), plan={},
        shell=FakeShell({"git status": (0, "")}), make_tasks=lambda cwd, plan, ms, m: FakeTasks(),
    )  # fmt: skip
    ins = {"milestone": PLAN["milestone"], "findings": ARCH["output"]}
    call = StepCall("fix-architecture", "run", "architecture_fix", 1, 1, ins)
    res = native.architecture_fix(call, env)
    assert res.output is not None
    return {"outcome": res.output["status"], "output": res.output, "log": res.log,
            "items": res.items}  # fmt: skip


def test_an_architecture_fix_that_changes_nothing_goes_on_to_the_score(tmp_path: Path) -> None:
    out = {**SHIPPED_OK, "harden": ["clean"], "architecture-check": [ARCH],
           "fix-architecture": [_native_arch_fix(tmp_path)]}  # fmt: skip
    rec, path = run("release", out)
    at = path.index("fix-architecture(exhausted)")
    assert rec.status == "done" and path[at + 1] == "score"  # no suites: nothing was committed
    # one item per unresolved finding, never the native fix's summary beside it (defect 74)
    assert [(i["step"], i["reason"]) for i in rec.items] == [
        ("architecture-check", "stale section: Modules")
    ]


def test_the_findings_that_sent_a_fix_survive_a_resume(tmp_path: Path) -> None:  # defect 74
    flow = load_merged(SHIPPED / "flows" / "release.yaml")[0]
    uses = {s.id: s.uses for s in flow.steps}
    out = {**SHIPPED_OK, "harden": ["clean"], "architecture-check": [ARCH]}
    script = {k: [{"outcome": e, "output": VALID[uses[k]]} if isinstance(e, str) and uses[k] in VALID
                  else e for e in v] for k, v in out.items()}  # fmt: skip
    script["risk"] = [tiered()]
    store = MemoryStore()
    ex = Executor(flow, DEFS, store, ScriptedPorts(script).ports, EventLog())
    ex.start(dict(PLAN))
    with pytest.raises(LookupError):  # the process dies as the fix starts
        ex.run()
    first = store.load()
    assert first is not None and first.current == "fix-architecture"
    again = MemoryStore()
    again.init(RunRecord.from_json(first.to_json()))
    rest = {"risk": [tiered()], "fix-architecture": [_native_arch_fix(tmp_path)], "score": ["scored"],
            "delta": ["applied"], "ship": ["integrate"], "sync": ["current"],
            "release-pr": ["handoff"]}  # fmt: skip
    rest = {k: [{"outcome": e, "output": VALID[uses[k]]} if isinstance(e, str) and uses[k] in VALID
                else e for e in v] for k, v in rest.items()}  # fmt: skip
    rec = Executor(flow, DEFS, again, ScriptedPorts(rest).ports, EventLog()).run(resume=True)
    assert rec.status == "done", rec.reason
    assert [(i["step"], i["reason"]) for i in rec.items] == [
        ("architecture-check", "stale section: Modules")
    ]


def test_a_standards_fix_that_exhausts_keeps_the_blocking_findings_as_open_items() -> None:
    # defect 74: the integrity check refused the fix round; the findings must not vanish
    major = {"severity": "major", "file": "src/app/page.test.tsx", "line": 14, "message": "TEST-2"}
    minor = {"severity": "minor", "file": "a.ts", "message": "naming"}
    found = {
        "outcome": "findings",
        "output": {"findings": [major, minor], "rules": [], "report": "r"},
    }
    out = {**SHIPPED_OK, "harden": ["clean"], "standards": [found],
           "fix-standards": ["exhausted"]}  # fmt: skip
    rec, path = run("release", out)
    assert rec.status == "done", rec.reason
    at = path.index("fix-standards(exhausted)")
    assert path[at + 1] == "architecture-check"  # the flow continues as before
    assert [(i["step"], i["reason"], i["finding"]) for i in rec.items] == [
        ("standards", "major src/app/page.test.tsx:14 TEST-2", major)
    ]


def test_a_standards_fix_after_an_architecture_fix_is_still_reviewed() -> None:  # defect 65
    major = {"severity": "major", "file": "a.ts", "line": 8, "message": "CQ-11"}
    found = {"outcome": "findings", "output": {"findings": [major], "rules": [], "report": "r"}}
    out = {**SHIPPED_OK, "harden": ["clean"], "suites": ["passed"] * 3, "gate": ["passed"] * 3,
           "final-verify": ["passed"] * 3, "standards": ["clean", found, "clean"],
           "architecture-check": [ARCH, "current"], "fix-architecture": ["done"],
           "fix-standards": ["done"]}  # fmt: skip
    rec, path = run("release", out)
    assert rec.status == "done", rec.reason
    assert path.count("standards") == 3 and "standards(exhausted)" not in path
    assert path.index("score") > len(path) - 1 - path[::-1].index("standards")
    assert rec.items == []


def test_a_standards_fix_still_reaches_the_architecture_check() -> None:  # D12
    out = {
        **SHIPPED_OK,
        "harden": ["clean"],
        "standards": ["findings"],
        "fix-standards": ["exhausted"],
    }
    rec, path = run("release", out)
    assert rec.status == "done"
    at = path.index("fix-standards(exhausted)")
    assert path[at + 1] == "architecture-check"


def test_release_ship_hold_pushes_nothing_and_ci_red_goes_back_through_the_suites() -> None:
    rec, path = run("release", {"harden": ["clean"], **{**SHIPPED_OK, "ship": ["hold"]}})
    assert rec.status == "done" and "release-pr" not in path
    out = {**SHIPPED_OK, "harden": ["clean"], "suites": ["passed"] * 2, "gate": ["passed"] * 2,
           "final-verify": ["passed"] * 2, "standards": ["clean"] * 2, "architecture-check": ["current"] * 2,
           "score": ["scored"] * 2,
           "delta": ["applied"] * 2, "ship": ["integrate"] * 2, "sync": ["current"] * 2,
           "release-pr": ["waiting", "ci-red", "handoff"], "fix-ci": ["done"]}  # fmt: skip
    rec, path = run("release", out)
    assert rec.status == "done" and path.count("release-pr") == 3 and "fix-ci" in path


AGAIN = ["suites", "security(skipped)", "gate", "final-verify", "standards", "architecture-check",
         "score", "delta", "ship", "sync"]  # fmt: skip
TWICE = {k: v * 2 for k, v in SHIPPED_OK.items() if k not in ("sync", "release-pr")}


def test_a_moved_base_is_merged_then_the_candidate_is_verified_again() -> None:  # defect 63
    out = {**TWICE, "harden": ["clean"], "sync": ["merged", "current"], "release-pr": ["handoff"]}
    rec, path = run("release", out)
    assert rec.status == "done", rec.reason
    at = path.index("sync")
    assert path[at + 1 :] == [*AGAIN, "release-pr"]
    assert rec.rejections["sync"] == 1  # `current` spent nothing


def test_a_merge_that_left_the_code_alone_regates_and_publishes_without_a_review_round() -> None:
    out = {**SHIPPED_OK, "harden": ["clean"], "sync": ["same-code"], "regate": ["passed"]}
    rec, path = run("release", out)
    assert rec.status == "done", rec.reason
    at = path.index("sync")
    assert path[at + 1 :] == ["regate", "release-pr"]
    assert path.count("final-verify") == 1 and path.count("suites") == 1
    # a regate that fails goes back through the whole round, as a code merge does
    out = {**TWICE, "harden": ["clean"], "sync": ["same-code", "current"], "regate": ["failed"],
           "release-pr": ["handoff"]}  # fmt: skip
    rec, path = run("release", out)
    assert rec.status == "done", rec.reason
    assert path[path.index("regate") + 1 :] == [*AGAIN, "release-pr"]


def test_a_base_conflict_goes_to_a_builder_then_through_the_suites() -> None:  # defect 63
    out = {**TWICE, "harden": ["clean"], "sync": ["conflict", "current"], "fix-sync": ["done"],
           "release-pr": ["handoff"]}  # fmt: skip
    rec, path = run("release", out)
    assert rec.status == "done", rec.reason
    at = path.index("fix-sync")
    assert path[at - 1] == "sync" and path[at + 1 :] == [*AGAIN, "release-pr"]
    rec, _ = run("release", {**SHIPPED_OK, "harden": ["clean"], "sync": ["conflict"],
                             "fix-sync": ["exhausted"]})  # fmt: skip
    assert rec.status == "park"


def test_a_pr_that_went_stale_after_the_sync_syncs_again_and_a_restless_base_parks() -> None:
    out = {**TWICE, "harden": ["clean"], "sync": ["current", "merged", "current"],
           "release-pr": ["stale", "handoff"]}  # fmt: skip
    rec, path = run("release", out)
    assert rec.status == "done", rec.reason
    assert path[path.index("release-pr") + 1] == "sync"
    many = {k: v * 3 for k, v in TWICE.items()}
    rec, path = run("release", {**many, "harden": ["clean"], "sync": ["merged"] * 3})
    assert rec.status == "park" and "sync(exhausted)" in path


def test_an_unproven_requirement_parks_the_release_at_the_final_verify() -> None:  # defect 71
    why = {"outcome": "unproven", "output": VALID["verifier"],
           "log": "final verify: req-4 UNVERIFIED at abc123456789: no run"}  # fmt: skip
    rec, path = run("release", {**SHIPPED_OK, "harden": ["clean"], "final-verify": [why]})
    assert rec.status == "park" and "req-4" in rec.reason, rec.reason
    assert path[-1] == "final-verify"
    assert not {"standards", "delta", "release-pr"} & set(path)


def test_an_environment_unverified_final_verify_stays_an_open_item() -> None:
    env = {"outcome": "unverified", "output": VALID["verifier"],
           "log": "check environment: pnpm: command not found"}  # fmt: skip
    rec, path = run("release", {**SHIPPED_OK, "harden": ["clean"], "final-verify": [env]})
    assert rec.status == "done", rec.reason
    assert path[path.index("final-verify") + 1] == "standards"
    assert any(i["step"] == "final-verify" for i in rec.items)


def test_release_gap_after_the_budget_parks_and_refusal_parks() -> None:
    rec, _ = run(
        "release",
        {
            "harden": ["clean"],
            **{**SHIPPED_OK, "suites": ["passed"] * 3, "gate": ["passed"] * 3},
            "final-verify": ["gap"] * 3,
            "fix-gap": ["done"] * 2,
        },
        gapRounds=2,
    )
    assert rec.status == "park"
    rec, _ = run("release", {"harden": ["clean"], **SHIPPED_OK, "release-pr": ["refused"]})
    assert rec.status == "park"


def test_risky_release_runs_security_before_the_gate() -> None:
    risky = {"id": "M1", "risky": True, "guards": False, "ui": False}
    _, path = run(
        "release", {"harden": ["clean"], **SHIPPED_OK, "security": ["passed"]}, milestone=risky
    )
    assert path[1:5] == ["harden", "suites", "security", "gate"]


# ---- change and bench ----


def test_change_runs_preflight_rules_milestones_then_the_release() -> None:
    ok = {"preflight": ["passed"], "rules": ["ready"]}
    rec, path = run("change", {**ok, "milestones": ["done"], "release": ["done"]})
    assert rec.status == "done" and path == ["preflight", "rules", "milestones", "release"]
    rec, path = run("change", {**ok, "milestones": ["partial"], "release": ["done"]})
    assert rec.status == "done"  # a parked milestone does not stop the others or the release
    rec, _ = run("change", {**ok, "milestones": ["none"]})
    assert rec.status == "park"
    rec, _ = run("change", {"preflight": ["failed"]})
    assert rec.status == "blocked"


def test_bench_touches_nothing() -> None:
    rec, path = run("bench", {"ping": ["ok"], "pong": ["ok"]})
    assert rec.status == "done" and path == ["ping", "pong"]


def test_a_moved_base_runs_the_premise_check_and_only_evidence_blocks() -> None:

    ok = {"outcome": "holds", "output": {"verdict": "holds", "evidence": [], "divergence": ["x"]}}
    rec, path = run("milestone", {"premise": [ok], "build": ["none"]}, baseMoved=True)
    assert path[:2] == ["premise", "build"] and rec.data["premise"]["output"]["divergence"] == ["x"]
    blocked = {
        "outcome": "blocked",
        "output": {"verdict": "fixed", "evidence": [], "divergence": []},
    }
    rec, path = run("milestone", {"premise": [blocked]}, baseMoved=True)
    assert rec.status == "park" and path == ["premise"]


def test_the_divergence_reaches_the_builder_and_never_the_verifier() -> None:
    flow = load_merged(SHIPPED / "flows" / "milestone.yaml")[0]
    wired = {s.id: s.with_ for s in flow.steps}
    assert "divergence" in wired["build"]
    assert not [i for i in ("verify", "ux", "security") if "divergence" in wired[i]]
    assert "divergence" not in DEFS["verifier"].inputs


def test_an_exhausted_review_after_a_base_merge_is_no_cycle_and_its_items_stay_single() -> None:
    major = {"severity": "major", "file": "a.ts", "line": 8, "message": "CQ-11"}
    found = {"outcome": "findings", "output": {"findings": [major], "rules": [], "report": "r"}}
    many = {k: v * 4 for k, v in TWICE.items()}
    out = {**many, "harden": ["clean"], "standards": [found, found], "fix-standards": ["done"] * 2,
           "sync": ["merged", "current"], "release-pr": ["handoff"]}  # fmt: skip
    rec, path = run("release", out)
    assert rec.status == "done", rec.reason
    assert path.count("standards(exhausted)") == 2
    reasons = [i["reason"] for i in rec.items]
    assert len(reasons) == len(set(reasons)) == 2 and "never reviewed" in reasons[1]


def test_a_risky_release_passes_security_again_after_a_base_merge() -> None:
    risky = {"id": "M1", "risky": True, "guards": False, "ui": False}
    many = {k: v * 3 for k, v in TWICE.items()}
    out = {**many, "harden": ["clean"], "security": ["findings", "passed", "passed"],
           "fix-security": ["done"], "sync": ["merged", "current"], "release-pr": ["handoff"]}  # fmt: skip
    rec, path = run("release", out, milestone=risky, securityRounds=2)
    assert rec.status == "done", rec.reason
    assert path.count("security") == 3


def test_an_exhausted_sync_parks_without_claiming_unreviewed_work() -> None:
    many = {k: v * 4 for k, v in TWICE.items()}
    rec, _ = run("release", {**many, "harden": ["clean"], "sync": ["merged"] * 3})
    assert rec.status == "park" and "never reviewed" not in rec.reason


def test_rules_that_stay_refused_after_the_retry_park_the_run_before_any_milestone() -> None:
    rec, path = run("change", {"preflight": ["passed"], "rules": ["refused"]})
    assert rec.status == "park" and path == ["preflight", "rules"]


def test_the_milestone_run_and_the_release_are_handed_the_rules_step_output() -> None:
    flow = load_merged(SHIPPED / "flows" / "change.yaml")[0]
    for sid in ("milestones", "release"):
        step = next(s for s in flow.steps if s.id == sid)
        assert step.with_["rules"] == "steps.rules.output"
    release = load_merged(SHIPPED / "flows" / "release.yaml")[0]
    standards = next(s for s in release.steps if s.id == "standards")
    assert standards.with_["milestones"] == "plan.milestones"


def test_one_security_round_gets_a_confirming_review() -> None:
    risky = {"id": "M1", "risky": True, "guards": False, "ui": False}
    rec, path = run(
        "milestone",
        {"build": ["done"], "suites": ["passed"] * 3, "security": ["findings", "passed"],
         "fix-security": ["done"], "gate": ["passed"], "verify": ["passed"], "ship": ["integrate"],
         "integrate": ["merged"]},
        milestone=risky, securityRounds=1, securityVisits=2,
    )  # fmt: skip
    assert rec.status == "done" and path.count("security") == 2
