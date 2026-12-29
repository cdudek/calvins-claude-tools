from __future__ import annotations

from types import SimpleNamespace

import pytest

from factory_engine.refs import PredicateError, evaluate, parse_predicate, ref_error, resolve

REC = SimpleNamespace(
    visits={"a": 3},
    restarts={"a": 1},  # one of them only took up a visit the engine was stopped in
    outcomes={"a": "bug"},
    data={"a": {"log": "boom", "output": {"verdict": "bug"}, "commits": []}},
    plan={"x": True, "y": False, "n": 3},
    issue={"title": "t"},
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("plan.x", True),
        ("plan.y", False),
        ("not plan.y", True),
        ("plan.x and plan.y", False),
        ("plan.y or plan.x and plan.x", True),  # and binds tighter than or
        ("(plan.y or plan.x) and not plan.y", True),
        ("not not plan.x", True),
        ("plan.missing", False),
        ("steps.a.commits", False),
        ("steps.a.output.verdict", True),
    ],
)
def test_predicate(text: str, expected: bool) -> None:
    assert evaluate(parse_predicate(text), REC) is expected


@pytest.mark.parametrize(
    "text", ["", "plan.x and", "(plan.x", "plan.x)", "and", "__import__('os')", "1 + 1"]
)
def test_bad_predicates_raise_and_nothing_is_executed(text: str) -> None:
    with pytest.raises(PredicateError):
        parse_predicate(text)


def test_resolve() -> None:
    assert resolve("steps.a.visits", REC) == 2
    assert resolve("steps.b.visits", REC) == 0
    assert resolve("steps.a.log", REC) == "boom"
    assert resolve("steps.a.outcome", REC) == "bug"
    assert resolve("steps.b.outcome", REC) is None
    assert resolve("plan.n", REC) == 3
    assert resolve("issue.title", REC) == "t"


def test_ref_error() -> None:
    schema = {"n": "int"}
    assert ref_error("plan.n", {"a"}, schema) is None
    assert ref_error("steps.a.log", {"a"}, schema) is None
    assert ref_error("steps.a.outcome", {"a"}, schema) is None
    assert ref_error("steps.a.output.verdict", {"a"}, schema) is None
    for bad in ["plan.z", "steps.q.log", "steps.a.nope", "steps.a.log.x", "issue", "plan"]:
        assert ref_error(bad, {"a"}, schema), bad
