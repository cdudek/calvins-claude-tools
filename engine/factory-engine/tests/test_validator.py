from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import pytest

from factory_engine.loader import SHIPPED, load_stepdefs
from factory_engine.schema import InputSpec, StepDef
from factory_engine.validator import validate_file, validate_flow
from tests.conftest import flow_of, step_of

Doc = dict[str, Any]


@pytest.mark.parametrize("name", ["milestone", "release", "change", "bench"])
def test_every_shipped_flow_validates_clean(name: str) -> None:
    real = load_stepdefs(SHIPPED / "steps")
    assert validate_file(SHIPPED / "flows" / f"{name}.yaml", real) == []


def _dup(d: Doc) -> None:
    d["steps"].append(dict(step_of(d, "build")))


def _no_done(d: Doc) -> None:
    step_of(d, "ship")["next"] = {k: "park" for k in step_of(d, "ship")["next"]}
    step_of(d, "integrate")["next"] = {"merged": "park", "moved": "refresh"}


def _orphan(d: Doc) -> None:
    d["steps"].append(
        {"id": "orphan", "uses": "integrate", "next": {"merged": "done", "moved": "done"}}
    )


MUTATIONS: dict[str, Callable[[Doc], None]] = {
    "bad-version": lambda d: d.update(version=2),
    "duplicate-id": _dup,
    "missing-entry": lambda d: d.update(entry="nope"),
    "unknown-step-def": lambda d: step_of(d, "build").update(uses="ghost"),
    "unknown-target": lambda d: step_of(d, "build")["next"].update(none="nowhere"),
    "unreachable": _orphan,
    "no-done": _no_done,
    "unrouted-outcome": lambda d: step_of(d, "suites")["next"].pop("pending"),
    "unknown-outcome": lambda d: step_of(d, "build")["next"].update(bogus="park"),
    "missing-on-exhausted": lambda d: step_of(d, "security").pop("onExhausted"),
    "bad-max-visits": lambda d: step_of(d, "ux").update(maxVisits=0),
    "bad-ref": lambda d: step_of(d, "security").update(maxVisits="plan.nope"),
    "bad-predicate": lambda d: step_of(d, "ux").update(skipUnless="plan.milestone.ui and"),
    "unknown-input": lambda d: step_of(d, "build").update(**{"with": {"bogus": 1}}),
    "no-proceed": lambda d: step_of(d, "security")["next"].update(passed="open-item"),
}


@pytest.mark.parametrize("rule", sorted(MUTATIONS))
def test_each_rule_has_a_failing_fixture(
    rule: str, milestone_doc: Doc, defs: dict[str, StepDef]
) -> None:
    MUTATIONS[rule](milestone_doc)
    problems = validate_flow(flow_of(milestone_doc), defs)
    assert rule in {p.rule for p in problems}, [str(p) for p in problems]


def test_max_visits_ref_must_be_an_integer_key(
    milestone_doc: Doc, defs: dict[str, StepDef]
) -> None:
    step_of(milestone_doc, "security")["maxVisits"] = "plan.milestone.risky"
    problems = validate_flow(flow_of(milestone_doc), defs)
    assert [p.rule for p in problems] == ["bad-max-visits"]


def test_bad_refs_in_with_and_skip_unless(milestone_doc: Doc, defs: dict[str, StepDef]) -> None:
    step_of(milestone_doc, "repair")["with"] = {"log": "steps.ghost.log"}
    step_of(milestone_doc, "ux")["skipUnless"] = "plan.milestone.ui or steps.suites.bogus"
    problems = validate_flow(flow_of(milestone_doc), defs)
    assert {(p.id, p.rule) for p in problems} == {("repair", "bad-ref"), ("ux", "bad-ref")}


def test_missing_required_input(milestone_doc: Doc, defs: dict[str, StepDef]) -> None:
    defs["builder-fix"].inputs["log"] = InputSpec(required=True)
    problems = validate_flow(flow_of(milestone_doc), defs)
    assert [(p.id, p.rule) for p in problems] == [("gap-round", "missing-input")]


def test_bad_proceed(milestone_doc: Doc, defs: dict[str, StepDef]) -> None:
    defs["ux-verifier"].proceed = "ghost"
    assert "bad-proceed" in {p.rule for p in validate_flow(flow_of(milestone_doc), defs)}


def test_problem_format(milestone_doc: Doc, defs: dict[str, StepDef]) -> None:
    milestone_doc["steps"][0]["uses"] = "ghost"
    (p,) = validate_flow(flow_of(milestone_doc), defs)
    assert re.fullmatch(r"test\.yaml \[build\]: unknown-step-def: .+", str(p))


def test_override_may_replace_a_step_but_not_remove_a_mandatory_one(
    write,  # type: ignore[no-untyped-def]
) -> None:
    defs = load_stepdefs(SHIPPED / "steps")
    ok = write(
        "ok.yaml",
        "version: 1\nentry: ''\nextends: milestone\nsteps:\n"
        "  - { id: ux, uses: ux-verifier, agent: ux-verifier, maxVisits: 5,\n"
        "      onExhausted: open-item,\n"
        "      skipUnless: plan.milestone.ui, with: { milestone: plan.milestone },\n"
        "      next: { passed: visual, findings: fix-ux, environment: open-item,\n"
        "              invalid: open-item } }\n",
    )
    assert validate_file(ok, defs) == []
    bad = write(
        "bad.yaml",
        "version: 1\nentry: ''\nextends: milestone\nremove: [verify]\nsteps:\n"
        "  - { id: gate, uses: gate-receipt, next: { passed: ship, failed: fix-gate } }\n",
    )
    rules = {(p.id, p.rule) for p in validate_file(bad, defs)}
    assert ("verify", "mandatory-removed") in rules
    swapped = write(
        "swap.yaml",
        "version: 1\nentry: ''\nextends: milestone\nsteps:\n"
        "  - { id: verify, uses: ux-verifier, next: { passed: ship, findings: repair } }\n",
    )
    assert ("verify", "mandatory-removed") in {(p.id, p.rule) for p in validate_file(swapped, defs)}


def test_bare_on_is_a_schema_problem(write, defs: dict[str, StepDef]) -> None:  # type: ignore[no-untyped-def]
    p = write(
        "on.yaml", "version: 1\nentry: a\nsteps:\n  - id: a\n    uses: build-tasks\n    on: {}\n"
    )
    (problem,) = validate_file(p, defs)
    assert (problem.rule, problem.id) == ("schema", "a")
