"""Every shipped flow, walked with scripted outcomes, including each [A1] route.

The agent, script and native steps are all the scripted fake; steps with an output schema get a
valid output so only the outcome decides the route."""

from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import Any, cast

import pytest

from factory_engine.executor import walk
from factory_engine.fakes import ScriptedPorts
from factory_engine.loader import SHIPPED, load_merged, load_stepdefs
from factory_engine.ports import Result, StepCall
from factory_engine.record import RunRecord
from factory_engine.stepkit import simple

DEFS = load_stepdefs(SHIPPED / "steps")
VALID: dict[str, dict[str, Any]] = {
    "verifier": {
        "testedRevision": "abc1234",
        "holdoutDigest": "none",
        "requirements": [],
    },  # fmt: skip
    "ux-verifier": {"checks": []},
    "hardener": {"ran": True},
    "standards-review": {"findings": [], "report": "r"},
    "architecture-check": {"stale": [], "missing": [], "report": "r"},
    "run-scorer": {"scores": []},
}
VALID["final-verify"] = VALID["verifier"]
VALID["hidden-tests"] = {"status": "passed"}
PLAN: dict[str, Any] = {
    "cadence": "full", "full": True,  # today's sequence; the lean ones are tested below
    "securityRounds": 2, "securityVisits": 3, "gapRounds": 2, "uxCommands": [], "hardenerCommands": [],
    "milestone": {"id": "M1", "risky": False, "guards": False, "ui": False}, "risky": False,
    "milestones": [{"id": "M1"}],
    "change": {}, "requirements": ["req-1"], "shipping": {"integration": "integ"},
}  # fmt: skip


def tiered(tier: str = "normal", **run: bool) -> dict[str, Any]:
    """The scripted output of the `risk` step: what risk-tier would say at this tier."""
    stations = {
        "security": False,
        "standards": True,
        "architecture-check": True,
        "harden": True,
        "score": True,
        "ux": True,
        **run,
    }
    return {"outcome": "tiered", "output": {"tier": tier, "why": [], "run": stations, "skips": {}}}


class TriagePorts(ScriptedPorts):
    """The scripted fake, except `triage` is a code-only step: it runs for real, so the walk
    tests exercise the real fix-round rule instead of a scripted verdict."""

    def run(self, call: StepCall) -> Result:
        if call.step != "triage" or call.phase == "prepare":
            return super().run(call)
        self.calls.append(call)
        doc = {"inputs": call.inputs, "output": call.output}
        if call.phase == "run":
            return Result(output=simple.triage_run(doc, cast(Any, None))["output"])
        got = simple.triage_eval(doc, cast(Any, None))
        return Result(outcome=got["outcome"], log=got["log"], items=got["items"])


def run(name: str, outcomes: dict[str, list[Any]], **plan: Any) -> tuple[RunRecord, list[str]]:
    flow = load_merged(SHIPPED / "flows" / f"{name}.yaml")[0]
    uses = {s.id: s.uses for s in flow.steps}
    script: dict[str, list[Any]] = {"risk": [tiered()]}
    if "checks" in uses:
        script["checks"] = ["clear"] * 20  # the early look finds nothing, unless a test says so
    for sid, entries in outcomes.items():
        out = VALID.get(uses[sid])
        script[sid] = [
            ({"outcome": e, "output": out} if out is not None and isinstance(e, str) else e)
            for e in entries
        ]
    if "hidden-tests" in uses and "hidden-tests" not in outcomes:
        # a passing suites run is followed by the code-run hidden tests, which pass
        script["hidden-tests"] = [{"outcome": "passed", "output": VALID["hidden-tests"]}] * sum(
            (e if isinstance(e, str) else e.get("outcome")) == "passed"
            for e in outcomes.get("suites", [])
        )
    if (
        "ui-check" in uses and "ui-check" not in outcomes
    ):  # the UI measurements hold: every hidden pass
        got = script.get("hidden-tests", [])
        n = sum(
            (e if isinstance(e, str) else e.get("outcome")) in ("passed", "writer-error", "none")
            for e in got
        )
        script["ui-check"] = [{"outcome": "clean", "output": {"status": "clean"}}] * n
    if (
        "visual" in uses
        and "visual" not in outcomes
        and ({**PLAN, **plan}.get("milestone") or {}).get("ui")
    ):
        script["visual"] = [{"outcome": "clean", "output": {"status": "clean"}}] * 10
    ports = (TriagePorts if "triage" in uses and "triage" not in outcomes else ScriptedPorts)(
        script
    ).ports
    return walk(flow, DEFS, ports, {**PLAN, **plan})


def test_milestone_happy_path_integrates_with_every_station_in_order() -> None:
    rec, path = run(
        "milestone",
        {"build": ["done"], "suites": ["passed"], "gate": ["passed"], "verify": ["passed"],
         "ship": ["integrate"], "integrate": ["merged"]},
    )  # fmt: skip
    assert rec.status == "done"
    assert path == ["premise(skipped)", "build", "risk", "checks", "suites", "gate", "verify", "ux(skipped)", "visual(skipped)", "ship", "integrate"]  # fmt: skip


def test_a_risky_milestone_runs_no_security_review_the_release_does() -> None:
    risky = {"id": "M1", "risky": True, "guards": True, "ui": False}
    flow = load_merged(SHIPPED / "flows" / "milestone.yaml")[0]
    assert not {"security", "fix-security"} & {s.id for s in flow.steps}
    rec, path = run(
        "milestone",
        {"build": ["done"], "suites": ["passed"], "gate": ["passed"], "verify": ["passed"],
         "ship": ["local"]},
        milestone=risky,
    )  # fmt: skip
    assert rec.status == "done"
    assert path[1:6] == ["build", "risk", "checks", "suites", "gate"]


MAJOR = {"severity": "major", "file": "src/http.py", "line": 9, "message": "nosniff missing"}
FOUND = {"outcome": "findings", "output": {"sha": "a", "reviews": [], "findings": [MAJOR]}}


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
    assert "fix-ux" not in " ".join(path) and path[-3:] == ["ux", "visual", "ship"]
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


STALE_PR = {"outcome": "stale", "output": {"pr": "161"}, "log": "PR 161 is DIRTY against main"}
MILESTONE_UP = {"build": ["done"], "ship": ["handoff"] * 5}


def test_a_milestone_pr_that_conflicts_with_the_base_is_merged_fixed_and_checked_again() -> None:
    out = {**MILESTONE_UP, "suites": ["passed"] * 2, "gate": ["passed"] * 2,
           "verify": ["passed"] * 2, "handoff": [STALE_PR, "handoff"],
           "sync": ["conflict"], "fix-sync": ["done"]}  # fmt: skip
    rec, path = run("milestone", out)
    assert rec.status == "done", rec.reason
    at = path.index("handoff")
    assert path[at : at + 4] == ["handoff", "sync", "fix-sync", "checks"]
    assert path[-1] == "handoff"  # the PR is looked at again after the fix


def test_a_milestone_pr_behind_the_base_gets_a_clean_merge_then_the_same_checks() -> None:
    out = {**MILESTONE_UP, "suites": ["passed"] * 2, "gate": ["passed"] * 2,
           "verify": ["passed"] * 2, "handoff": [STALE_PR, "handoff"], "sync": ["merged"]}  # fmt: skip
    rec, path = run("milestone", out)
    assert rec.status == "done" and "fix-sync" not in path
    assert path[path.index("sync") + 1] == "checks"


def test_a_milestone_pr_whose_conflict_nobody_settles_parks_naming_the_pr_and_files() -> None:
    conflict = {"outcome": "conflict", "output": {"conflicted": ["app.py", "lib.py"]},
                "log": "PR 161: merging main conflicts in app.py, lib.py: resolve it"}  # fmt: skip
    out = {**MILESTONE_UP, "suites": ["passed"] * 4, "gate": ["passed"] * 4,
           "verify": ["passed"] * 4, "handoff": [STALE_PR] * 4, "sync": [conflict] * 4,
           "fix-sync": ["done"] * 3}  # fmt: skip
    rec, path = run("milestone", out)
    assert rec.status == "park"
    assert "PR 161" in rec.reason and "app.py, lib.py" in rec.reason, rec.reason


def test_a_red_check_on_a_milestone_pr_is_a_fix_round_not_a_park() -> None:
    out = {**MILESTONE_UP, "suites": ["passed"] * 2, "gate": ["passed"] * 2,
           "verify": ["passed"] * 2, "handoff": ["ci-red", "handoff"], "fix-ci": ["done"]}  # fmt: skip
    rec, path = run("milestone", out)
    assert rec.status == "done", rec.reason
    assert path[path.index("fix-ci") + 1] == "checks"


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
        "checks",
        "suites",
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


def test_a_milestone_with_an_open_task_stops_at_the_build_before_any_check() -> None:
    half = {"outcome": "partial", "output": {"status": "partial", "reopenAt": "build"},
            "log": "T2 is still open: T2 refused: x"}  # fmt: skip
    rec, path = run("milestone", {"build": [half]})
    assert (rec.status, rec.current, path[-1]) == ("park", "build", "build")
    assert "T2 is still open" in rec.reason


def test_gap_rounds_run_out_then_the_requirement_is_dropped_and_the_rest_ships() -> None:  # A1-5
    drop = {"outcome": "dropped",
            "items": [{"kind": "requirement", "req": "req-2", "reason": "req-2 fails verification"}]}  # fmt: skip
    rec, path = run(
        "milestone",
        {"build": ["done"], "suites": ["passed"] * 4, "gate": ["passed"] * 4,
         "verify": ["gap", "gap", "gap", "passed"], "fix-gap": ["done", "done"],
         "drop-failed": [drop], "ship": ["local"]},
        gapRounds=2,
    )  # fmt: skip
    assert rec.status == "done", rec.reason
    drop_at = path.index("drop-failed")
    assert path.count("fix-gap") == 2 and path[drop_at - 1] == "fix-gap(exhausted)"
    assert path[drop_at:] == ["drop-failed", "checks", "suites", "gate", "verify",
                              "ux(skipped)", "visual(skipped)", "ship"]  # fmt: skip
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


def test_an_exhausted_bug_fix_parks_and_keeps_every_task() -> None:
    rec, path = run(
        "milestone",
        {"build": ["done"], "suites": ["passed"], "gate": ["passed"],
         "verify": ["bug"], "fix-bug": ["exhausted"]},
    )  # fmt: skip
    assert rec.status == "park" and "drop-failed" not in path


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
    assert path == ["risk", "harden", "suites", "hidden-tests", "ui-check", "security(skipped)", "final-verify", "standards",
                    "architecture-check", "gate", "triage", "score", "delta", "ship", "sync", "release-pr"]  # fmt: skip


def hidden(*outcomes: str) -> list[dict[str, Any]]:
    return [{"outcome": o, "output": {"status": o}, "log": f"hidden {o}"} for o in outcomes]


def test_a_failing_hidden_test_gets_one_fix_turn_then_the_suites_and_the_tests_again() -> None:
    out = {**SHIPPED_OK, "suites": ["passed"] * 2, "hidden-tests": hidden("failed", "passed"),
           "fix-hidden": ["done"]}  # fmt: skip
    rec, path = run("release", {"harden": ["clean"], **out})
    assert rec.status == "done", rec.reason
    assert path[:9] == ["risk", "harden", "suites", "hidden-tests", "fix-hidden", "suites",
                        "hidden-tests", "ui-check", "security(skipped)"]  # fmt: skip
    assert "final-verify" in path and "release-pr" in path


def test_a_hidden_test_still_failing_after_the_fix_turn_parks_and_names_the_step() -> None:
    out = {**SHIPPED_OK, "suites": ["passed"] * 2, "hidden-tests": hidden("failed", "unfixed"),
           "fix-hidden": ["done"]}  # fmt: skip
    rec, path = run("release", {"harden": ["clean"], **out})
    assert rec.status == "park" and "hidden-tests" in rec.reason
    assert "reviews" not in path and "release-pr" not in path
    out["fix-hidden"] = ["exhausted"]  # a spent budget parks too
    rec, _ = run("release", {"harden": ["clean"], **{**out, "hidden-tests": hidden("failed")}})
    assert rec.status == "park"


def test_a_writer_error_or_no_hidden_test_goes_on_to_the_reviews() -> None:
    for outcome in ("writer-error", "none"):
        out = {**SHIPPED_OK, "hidden-tests": hidden(outcome)}
        rec, path = run("release", {"harden": ["clean"], **out})
        assert rec.status == "done", rec.reason
        assert "fix-hidden" not in path and path[path.index("hidden-tests") + 1] != "park"


def test_the_light_release_needs_no_agent_final_check_wiring() -> None:
    flow = load_merged(SHIPPED / "flows" / "release.yaml")[0]
    steps = flow.by_id()
    assert steps["hidden-tests"].uses == "hidden-tests" and steps["hidden-tests"].agent is None
    assert steps["fix-hidden"].with_["kind"] == "hidden"
    assert steps["fix-hidden"].with_["log"] == "steps.hidden-tests.output.feedback"
    assert steps["final-verify"].with_["hidden"] == "steps.hidden-tests.output"
    assert steps["release-pr"].with_["hiddenFlagged"] == "steps.hidden-tests.output.flagged"


def test_survivors_go_back_once_then_mutation_testing_runs_again() -> None:
    rec, path = run(
        "release",
        {"harden": ["survivors", "survivors"], "fix-survivors": ["done"], **SHIPPED_OK},
    )
    assert rec.status == "done"
    assert path[1:6] == ["harden", "fix-survivors", "harden", "fix-survivors(exhausted)", "suites"]
    assert path.count("fix-survivors") == 1  # round 2 is recorded and never blocks


MAJOR_STD = {
    "severity": "major",
    "file": "a.ts",
    "line": 8,
    "message": "CQ-11",
    "reproCommand": "pnpm lint a.ts",
    "reproduced": True,
}
STD_FOUND = {"outcome": "findings", "output": {"findings": [MAJOR_STD], "report": "r"}}
FIX_ALL = [
    "fix-all",
    "fix-architecture(skipped)",
    "suites",
    "security(skipped)",
    "standards(skipped)",
    "architecture-check(skipped)",
    "final-verify",
    "gate",
    "triage",
]  # one round, then the reviews group: only final-verify runs again unless triage named one
RISKY = {"id": "M1", "risky": True, "guards": False, "ui": False}


def test_every_review_runs_once_then_one_fix_round_fixes_them_all_together() -> None:  # (a)
    out = {**SHIPPED_OK, "harden": ["clean"], "suites": ["passed"] * 2, "gate": ["passed"] * 2,
           "final-verify": ["passed"] * 2, "security": [FOUND, "passed"],
           "standards": [STD_FOUND, "clean"], "architecture-check": ["current"] * 2,
           "fix-all": ["done"]}  # fmt: skip
    rec, path = run("release", out, risky=True)
    assert rec.status == "done", rec.reason
    assert path.count("fix-all") == 1 and path.count("security") == 2
    at = path.index("fix-all")
    # both reviews (and the architecture check) ran before the single fix, and the chain runs again
    assert path[at - 6 : at] == [
        "security",
        "final-verify",
        "standards",
        "architecture-check",
        "gate",
        "triage",
    ]
    # pass 2 re-runs what failed (security, standards) and final-verify; the architecture check
    # passed, so it keeps its verdict
    # (the group records what it skips first, then what ran)
    assert path[at : at + 12] == [
        "fix-all", "fix-architecture(skipped)", "suites", "hidden-tests", "ui-check",
        "architecture-check(skipped)", "security", "final-verify", "standards", "gate", "triage",
        "score",
    ]  # fmt: skip
    assert rec.items == []


def test_the_one_fix_round_is_handed_the_triage_log_and_the_review_outcomes() -> None:
    flow = load_merged(SHIPPED / "flows" / "release.yaml")[0]
    wired = {s.id: s.with_ for s in flow.steps}
    assert (
        wired["fix-all"]["log"] == "steps.triage.output.log"
        and wired["fix-all"]["kind"] == "review"
    )
    assert wired["triage"]["rounds"] == "steps.fix-all.visits"
    assert wired["triage"]["architectureRounds"] == "steps.fix-architecture-only.visits"
    assert wired["fix-architecture-only"] == wired["fix-architecture"]
    assert wired["triage"]["verify"] == "steps.final-verify.outcome"
    assert wired["standards"]["refuted"] == "steps.fix-all.output.refuted"
    assert {"fix-security", "fix-bug", "fix-gap", "fix-standards"}.isdisjoint(wired)


def test_a_failing_requirement_gets_a_second_round_then_the_release_parks() -> None:  # (b)
    out = {**SHIPPED_OK, "harden": ["clean"], "suites": ["passed"] * 3, "gate": ["passed"] * 3,
           "final-verify": ["bug"] * 3, "standards": ["clean"] * 3,
           "architecture-check": ["current"] * 3, "fix-all": ["done"] * 2}  # fmt: skip
    rec, path = run("release", out)
    assert rec.status == "park", rec.reason
    assert path.count("fix-all") == 2 and path.count("final-verify") == 3
    assert path[-1] == "triage" and "final-verify" in rec.reason
    assert not {"score", "ship"} & set(path)


def test_a_requirement_that_the_first_round_fixed_needs_no_second_one() -> None:
    out = {**SHIPPED_OK, "harden": ["clean"], "suites": ["passed"] * 2, "gate": ["passed"] * 2,
           "final-verify": ["gap", "passed"], "standards": ["clean"] * 2,
           "architecture-check": ["current"] * 2, "fix-all": ["done"]}  # fmt: skip
    rec, path = run("release", out)
    assert rec.status == "done" and path.count("fix-all") == 1 and rec.items == []


def test_a_standards_finding_that_the_round_left_stays_an_open_item_and_the_run_ends_done() -> (
    None
):  # (c)
    minor = {"severity": "minor", "file": "a.ts", "message": "naming"}
    found = {"outcome": "findings",
             "output": {"findings": [MAJOR_STD, minor], "report": "r"}}  # fmt: skip
    out = {**SHIPPED_OK, "harden": ["clean"], "suites": ["passed"] * 2, "gate": ["passed"] * 2,
           "final-verify": ["passed"] * 2, "standards": [found, found],
           "architecture-check": ["current"] * 2, "fix-all": ["done"]}  # fmt: skip
    rec, path = run("release", out)
    assert rec.status == "done", rec.reason
    assert path.count("fix-all") == 1 and path[-6:-4] == ["triage", "score"]
    assert [(i["step"], i["reason"], i["finding"]) for i in rec.items] == [
        ("triage", "standards: major a.ts:8 CQ-11", MAJOR_STD)
    ]


ARCH = {"outcome": "stale", "log": "ARCHITECTURE.md does not mention: dependency redis (Gemfile)",
        "output": {"stale": [], "missing": ["dependency redis (Gemfile)"], "report": "r"}}  # fmt: skip


def test_an_architecture_document_that_lacks_a_new_item_runs_the_architecture_fix_alone() -> None:
    finding = ARCH  # (d), D12: the builder, never a fresh agent, gets the list
    out = {**SHIPPED_OK, "harden": ["clean"], "suites": ["passed"] * 2, "gate": ["passed"] * 2,
           "final-verify": ["passed"] * 2, "standards": ["clean"] * 2,
           "architecture-check": [finding, "current"],
           "fix-architecture-only": ["done"]}  # fmt: skip
    rec, path = run("release", out)
    assert rec.status == "done", rec.reason
    at = path.index("fix-all(skipped)")  # no code finding: fix-all never runs
    assert path[at - 3 : at] == ["architecture-check", "gate", "triage"]
    assert path[at : at + 13] == ["fix-all(skipped)", "fix-architecture-only", "suites",
                                  "hidden-tests", "ui-check", "security(skipped)", "standards(skipped)", "final-verify",
                                  "architecture-check", "gate", "triage", "score", "delta"]  # fmt: skip
    assert rec.items == []


def test_standards_findings_in_agent_files_also_run_the_architecture_fix() -> None:
    arch_std = {"outcome": "architecture",
                "output": {"findings": [MAJOR_STD], "report": "r"}}  # fmt: skip
    out = {**SHIPPED_OK, "harden": ["clean"], "suites": ["passed"] * 2, "gate": ["passed"] * 2,
           "final-verify": ["passed"] * 2, "standards": [arch_std, "clean"],
           "architecture-check": ["current"] * 2, "fix-architecture-only": ["done"]}  # fmt: skip
    rec, path = run("release", out)
    assert rec.status == "done" and path.count("fix-architecture-only") == 1
    assert "fix-all" not in path


def test_the_architecture_check_gets_one_builder_fix_turn_then_parks() -> None:  # D12
    out = {**SHIPPED_OK, "harden": ["clean"], "suites": ["passed"] * 3, "gate": ["passed"] * 3,
           "final-verify": ["passed"] * 3, "standards": ["clean"] * 3,
           "architecture-check": [ARCH, ARCH], "fix-architecture-only": ["done"]}  # fmt: skip
    rec, path = run("release", out)
    assert rec.status == "park" and path.count("architecture-check") == 2
    assert "fix-all" not in path and path.count("fix-architecture-only") == 1
    assert "redis" in rec.reason


def _native_arch_fix(tmp: Path) -> dict[str, Any]:
    """The scripted entry of the real native architecture fix when the builder changed nothing:
    its own output, log and items (defect 74: the flow sees what the native step returns)."""
    from factory_engine.context import RunContext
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


def test_an_architecture_fix_that_changes_nothing_parks_the_run(tmp_path: Path) -> None:
    out = {**SHIPPED_OK, "harden": ["clean"], "suites": ["passed"] * 2, "gate": ["passed"] * 2,
           "final-verify": ["passed"] * 2, "standards": ["clean"] * 2,
           "architecture-check": [ARCH, ARCH],
           "fix-architecture-only": [_native_arch_fix(tmp_path)]}  # fmt: skip
    rec, path = run("release", out)
    assert rec.status == "park", rec.reason
    # nothing changed: straight back to triage, which fixes no more and parks
    assert path[path.index("fix-architecture-only(exhausted)") + 1] == "triage"


def test_a_spent_fix_all_goes_to_the_triage_which_fixes_no_more() -> None:  # (e)
    major = {
        "severity": "major",
        "file": "src/app/page.test.tsx",
        "line": 14,
        "message": "TEST-2",
        "reproCommand": "pnpm test page.test.tsx",
        "reproduced": True,
    }
    found = {"outcome": "findings",
             "output": {"findings": [major], "report": "r"}}  # fmt: skip
    out = {**SHIPPED_OK, "harden": ["clean"], "standards": [found], "fix-all": ["exhausted"]}
    rec, path = run("release", out)
    assert rec.status == "done", rec.reason
    at = path.index("fix-all(exhausted)")
    assert path[at : at + 4] == [
        "fix-all(exhausted)",
        "fix-architecture-only(skipped)",
        "triage",
        "score",
    ]  # nothing to re-verify, nothing architectural to fix
    assert path.count("fix-all(exhausted)") == 1 and "suites" not in path[at:]
    assert [(i["step"], i["reason"], i["finding"]) for i in rec.items] == [
        ("triage", "standards: major src/app/page.test.tsx:14 TEST-2", major)
    ]


def test_a_code_only_round_runs_fix_all_and_never_the_architecture_only_fix() -> None:
    out = {**SHIPPED_OK, "harden": ["clean"], "suites": ["passed"] * 2, "gate": ["passed"] * 2,
           "final-verify": ["passed"] * 2, "standards": [STD_FOUND, "clean"],
           "architecture-check": ["current"] * 2, "fix-all": ["done"]}  # fmt: skip
    rec, path = run("release", out)
    assert rec.status == "done", rec.reason
    at = path.index("fix-all")
    assert path[at : at + 3] == ["fix-all", "fix-architecture(skipped)", "suites"]
    assert "fix-architecture-only" not in path and rec.items == []


def test_a_round_with_code_and_architecture_findings_fixes_code_first_then_architecture() -> None:
    out = {**SHIPPED_OK, "harden": ["clean"], "suites": ["passed"] * 2, "gate": ["passed"] * 2,
           "final-verify": ["passed"] * 2, "standards": [STD_FOUND, "clean"],
           "architecture-check": [ARCH, "current"], "fix-all": ["done"],
           "fix-architecture": ["done"]}  # fmt: skip
    rec, path = run("release", out)
    assert rec.status == "done", rec.reason
    at = path.index("fix-all")
    assert path[at : at + 3] == ["fix-all", "fix-architecture", "suites"]
    assert "fix-architecture-only" not in path and rec.items == []


def test_a_spent_code_fix_still_runs_the_architecture_fix_and_one_round_is_all() -> None:
    out = {**SHIPPED_OK, "harden": ["clean"], "suites": ["passed"] * 2, "gate": ["passed"] * 2,
           "final-verify": ["passed"] * 2, "standards": [STD_FOUND, STD_FOUND],
           "architecture-check": [ARCH, "current"], "fix-all": ["exhausted"],
           "fix-architecture-only": ["done"]}  # fmt: skip
    rec, path = run("release", out)
    assert rec.status == "done", rec.reason
    at = path.index("fix-all(exhausted)")
    assert path[at : at + 3] == ["fix-all(exhausted)", "fix-architecture-only", "suites"]
    assert path.count("fix-all(exhausted)") == 1 and path.count("fix-architecture-only") == 1
    assert [i["reason"] for i in rec.items] == ["standards: major a.ts:8 CQ-11"]


def test_a_spent_fix_all_with_a_failing_requirement_parks_at_once() -> None:
    out = {**SHIPPED_OK, "harden": ["clean"], "final-verify": ["bug"], "fix-all": ["exhausted"]}
    rec, path = run("release", out)
    assert rec.status == "park", rec.reason
    assert path[-3:] == ["fix-all(exhausted)", "fix-architecture-only(skipped)", "triage"]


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


AGAIN = ["suites", "hidden-tests", "ui-check", "security(skipped)", "standards(skipped)", "architecture-check(skipped)",
         "final-verify", "gate", "triage", "score", "delta", "ship", "sync"]  # fmt: skip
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
    assert path.count("hidden-tests") == 1  # no code came in: the tests are not run again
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


def test_an_unproven_requirement_parks_the_release_before_the_stations() -> None:  # defect 71
    left = {"id": "req-4", "result": "UNVERIFIED", "observed": "no run"}
    why = {"outcome": "unproven", "output": {**VALID["verifier"], "requirements": [left]},
           "log": "final verify: req-4 UNVERIFIED at abc123456789: no run"}  # fmt: skip
    rec, path = run("release", {**SHIPPED_OK, "harden": ["clean"], "final-verify": [why]})
    assert rec.status == "park" and "req-4" in rec.reason, rec.reason
    # triage parks it: only there does a fix round the owner granted start; nothing after it ran
    assert rec.current == "triage" and path[-3:] == ["architecture-check", "gate", "triage"]
    assert not {"fix-all", "score", "delta", "release-pr"} & set(path)


def test_an_unverified_final_verify_is_checked_once_more_then_named_never_clean() -> None:
    env = {"outcome": "unverified", "output": VALID["verifier"],
           "log": "check environment: pnpm: command not found"}  # fmt: skip
    rec, path = run(
        "release",
        {
            **SHIPPED_OK,
            "harden": ["clean"],
            "final-verify": [env, env],
            "gate": ["passed"] * 2,
            "suites": ["passed"] * 2,
            "standards": ["clean"] * 2,
            "architecture-check": ["current"] * 2,
        },
    )
    assert rec.status == "done", rec.reason
    assert path.count("final-verify") == 2 and "triage" in path  # one re-check
    assert any(i["step"] == "triage" and "unverified" in i["reason"] for i in rec.items)


def test_a_gap_after_two_fix_rounds_parks_and_a_refusal_parks() -> None:
    rec, _ = run(
        "release",
        {
            "harden": ["clean"],
            **{
                **SHIPPED_OK,
                "suites": ["passed"] * 3,
                "gate": ["passed"] * 3,
                "standards": ["clean"] * 3,
                "architecture-check": ["current"] * 3,
            },
            "final-verify": ["gap"] * 3,
            "fix-all": ["done"] * 2,
        },
    )
    assert rec.status == "park"
    rec, _ = run("release", {"harden": ["clean"], **SHIPPED_OK, "release-pr": ["refused"]})
    assert rec.status == "park"


def test_the_release_runs_security_when_a_released_milestone_is_risky_not_only_the_last() -> None:
    # `plan.risky` is any released milestone; the last one (`plan.milestone`) is not risky here
    _, path = run(
        "release", {"harden": ["clean"], **SHIPPED_OK, "security": ["passed"]}, risky=True
    )
    assert path[1:7] == ["harden", "suites", "hidden-tests", "ui-check", "security", "final-verify"]
    _, path = run("release", {"harden": ["clean"], **SHIPPED_OK}, risky=False)
    assert path[1:7] == [
        "harden",
        "suites",
        "hidden-tests",
        "ui-check",
        "security(skipped)",
        "final-verify",
    ]


# ---- change and bench ----


def test_change_runs_preflight_milestones_then_the_release() -> None:
    ok = {"preflight": ["passed"]}
    rec, path = run("change", {**ok, "milestones": ["done"], "release": ["done"]})
    assert rec.status == "done" and path == [
        "preflight",
        "holdouts(skipped)",
        "milestones",
        "release",
    ]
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
    assert not [i for i in ("verify", "ux") if "divergence" in wired[i]]
    assert "divergence" not in DEFS["verifier"].inputs


def test_a_review_that_already_ran_its_rounds_is_not_run_again_after_a_base_merge() -> None:
    found = {"outcome": "findings",
             "output": {"findings": [MAJOR_STD], "report": "r"}}  # fmt: skip
    many = {k: v * 4 for k, v in TWICE.items()}
    out = {**many, "harden": ["clean"], "standards": [found, found], "fix-all": ["done"] * 2,
           "sync": ["merged", "current"], "release-pr": ["handoff"]}  # fmt: skip
    rec, path = run("release", out)
    assert rec.status == "done", rec.reason
    # standards ran on the first pass and once more after the fix; the merge does not run it a third
    # time (the last triage listed nothing to recheck), so there is no exhaustion and no cycle
    assert path.count("standards") == 2 and "standards(exhausted)" not in path
    assert path.count("fix-all") == 1
    reasons = [i["reason"] for i in rec.items]
    assert len(reasons) == len(set(reasons)) == 1


def test_a_risky_release_re_reviews_security_only_when_it_failed_and_not_after_a_merge() -> None:
    many = {k: v * 3 for k, v in TWICE.items()}
    out = {**many, "harden": ["clean"], "security": [FOUND, "passed", "passed"],
           "fix-all": ["done"], "sync": ["merged", "current"], "release-pr": ["handoff"]}  # fmt: skip
    rec, path = run("release", out, risky=True, securityRounds=2)
    assert rec.status == "done", rec.reason
    assert path.count("security") == 2 and path.count("security(skipped)") == 1


def test_the_second_pass_runs_again_only_the_review_that_failed_and_the_final_verify() -> None:
    risky = {"id": "M1", "risky": True, "guards": False, "ui": False}
    out = {**SHIPPED_OK, "harden": ["clean"], "suites": ["passed"] * 2, "gate": ["passed"] * 2,
           "final-verify": ["passed"] * 2, "security": ["passed"],
           "standards": [STD_FOUND, "clean"], "architecture-check": ["current"],
           "fix-all": ["done"]}  # fmt: skip
    rec, path = run("release", out, milestone=risky)
    assert rec.status == "done", rec.reason
    second = path[path.index("fix-all") :]
    assert second[:11] == ["fix-all", "fix-architecture(skipped)", "suites", "hidden-tests", "ui-check",
                           "security(skipped)", "architecture-check(skipped)", "final-verify",
                           "standards", "gate", "triage"]  # fmt: skip


def test_the_low_tier_runs_neither_harden_nor_score() -> None:
    off = {"standards": False, "architecture-check": False, "harden": False, "score": False}
    rec, path = run("release", {**SHIPPED_OK, "risk": [tiered("low", **off)]})
    assert rec.status == "done", rec.reason
    assert path[:4] == ["risk", "harden(skipped)", "suites", "hidden-tests"]
    assert {"standards(skipped)", "architecture-check(skipped)", "score(skipped)"} <= set(path)
    assert "final-verify" in path  # mandatory at every tier


def test_an_exhausted_sync_parks_without_claiming_unreviewed_work() -> None:
    many = {k: v * 4 for k, v in TWICE.items()}
    rec, _ = run("release", {**many, "harden": ["clean"], "sync": ["merged"] * 3})
    assert rec.status == "park" and "never reviewed" not in rec.reason


def test_the_release_is_handed_what_it_needs_and_the_standards_review_no_milestones() -> None:
    release = load_merged(SHIPPED / "flows" / "release.yaml")[0]
    standards = next(s for s in release.steps if s.id == "standards")
    assert "milestones" not in standards.with_
    pr = next(s for s in release.steps if s.id == "release-pr")
    assert pr.with_["plannedTier"] == "plan.plannedTier"


def test_the_release_runs_its_four_reviews_as_one_group_after_the_suites() -> None:
    flow = load_merged(SHIPPED / "flows" / "release.yaml")[0]
    steps = flow.by_id()
    assert steps["reviews"].parallel == [
        "security", "final-verify", "standards", "architecture-check",
    ]  # fmt: skip
    assert steps["reviews"].next == {"done": "gate"}
    assert steps["suites"].next["passed"] == "hidden-tests"  # code runs the hidden tests first
    assert steps["hidden-tests"].next["passed"] == "ui-check"
    assert steps["gate"].next["passed"] == "triage"
    routed = {t for s in flow.steps if s.id != "reviews" for t in s.next.values()}
    assert not {"security", "final-verify", "standards", "architecture-check"} & routed


def test_a_retry_on_a_parked_milestone_takes_the_moved_tip_before_any_check() -> None:
    from factory_engine.events import EventLog
    from factory_engine.executor import Executor
    from factory_engine.store import MemoryStore

    flow = load_merged(SHIPPED / "flows" / "milestone.yaml")[0]
    script: dict[str, list[Any]] = {
        "risk": [tiered()], "build": ["done"], "checks": ["clear"] * 2,
        "suites": ["failed"], "fix-suites": ["exhausted"],
    }  # fmt: skip
    ports = ScriptedPorts(script)
    store = MemoryStore()
    ex = Executor(flow, DEFS, store, ports.ports, EventLog())
    ex.start({**PLAN})
    assert ex.run().status == "park"
    assert "refresh" not in store.load().visits  # type: ignore[union-attr]

    def retry(r: RunRecord) -> None:  # what questions.apply_answers does for a `retry` answer
        r.status, r.reason, r.reopened = "running", "", True

    store.update(retry)
    more = {"refresh": ["clean"], "suites": ["passed"], "gate": ["passed"], "ship": ["local"],
            "verify": [{"outcome": "passed", "output": VALID["verifier"]}]}  # fmt: skip
    for sid, entries in more.items():
        ports.queues.setdefault(sid, deque()).extend(entries)
    rec = ex.run(resume=True)
    assert rec.status == "done" and rec.visits["refresh"] == 1
    assert rec.visits["suites"] == 2  # the check ran again, after the refresh


def test_a_blocked_milestone_resumed_takes_the_moved_tip_before_any_check_and_marks_the_retry() -> (
    None
):
    from factory_engine.events import EventLog
    from factory_engine.executor import Executor
    from factory_engine.store import MemoryStore

    flow = load_merged(SHIPPED / "flows" / "milestone.yaml")[0]
    script: dict[str, list[Any]] = {
        "risk": [tiered()], "build": ["done"], "checks": ["clear"] * 2,
        "suites": ["failed"], "fix-suites": ["exhausted"],
    }  # fmt: skip
    ports = ScriptedPorts(script)
    store = MemoryStore()
    ex = Executor(flow, DEFS, store, ports.ports, EventLog())
    ex.start({**PLAN})
    assert ex.run().status == "park"

    def blocked(r: RunRecord) -> None:  # a child record: BLOCKED, never `reopened` (the parent is)
        r.status, r.reason = "blocked", "parked"

    store.update(blocked)
    more = {"refresh": ["clean"], "suites": ["passed"], "gate": ["passed"], "ship": ["local"],
            "verify": [{"outcome": "passed", "output": VALID["verifier"]}]}  # fmt: skip
    for sid, entries in more.items():
        ports.queues.setdefault(sid, deque()).extend(entries)
    rec = ex.run(resume=True)
    assert rec.status == "done" and rec.visits["refresh"] == 1
    assert rec.visits["suites"] == 2  # the check ran again, after the refresh
