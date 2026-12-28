"""Contracts between parts, checked statically over everything shipped: every flow routes every
outcome its steps can return, and no step's code returns an outcome its step.yaml never declared."""

from __future__ import annotations

import ast
import importlib
import inspect
import re
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml

from factory_engine.loader import SHIPPED, load_stepdefs, parse_flow
from factory_engine.ports import Result, StepCall
from factory_engine.stepkit import native
from factory_engine.stepkit.fake import FakeChange, FakeShell, FakeTasks
from factory_engine.stepkit.kit import Kit
from factory_engine.validator import validate_file, validate_flow
from tests.test_native import FakeAgent, call, env

DEFS = load_stepdefs(SHIPPED / "steps")
FLOWS = sorted((SHIPPED / "flows").glob("*.yaml"))
SHIM = re.compile(r'main\("(\w+)", "(\w+)"\)')
EXECUTOR_OUTCOMES = {"pending"}  # a detached job still running: the executor polls it


@pytest.mark.parametrize("flow", FLOWS, ids=lambda p: p.stem)
def test_every_shipped_flow_validates_clean(flow: Path) -> None:
    assert validate_file(flow, DEFS) == []


def _outcome_literals(fn: Any) -> set[str]:
    """The string constants a function puts in `outcome=` or `{"outcome": ...}`."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(inspect.getsource(fn).lstrip())):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "status_eval":
            # status_eval(doc, ("passed", "failed"), "failed"): the statuses a script may answer
            allowed, default = node.args[1], node.args[2]
            found |= {e.value for e in getattr(allowed, "elts", []) if isinstance(e, ast.Constant)}
            found |= {default.value} if isinstance(default, ast.Constant) else set()
            continue
        if isinstance(node, ast.keyword) and node.arg == "outcome":
            value = node.value
        elif isinstance(node, ast.Dict):
            value = next(
                (v for k, v in zip(node.keys, node.values, strict=True)
                 if isinstance(k, ast.Constant) and k.value == "outcome"), None,
            )  # fmt: skip
        else:
            continue
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            found.add(value.value)
    return found


def _step_functions() -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    for name in DEFS:
        for phase in ("run.py", "eval.py"):
            shim = SHIPPED / "steps" / name / phase
            if m := shim.exists() and SHIM.search(shim.read_text()):
                mod = importlib.import_module(f"factory_engine.stepkit.{m.group(1)}")
                out.append((name, getattr(mod, m.group(2))))
        sd = DEFS[name]
        if sd.run and sd.run.kind == "native":
            native = importlib.import_module("factory_engine.stepkit.native")
            out.append((name, native.NATIVE[sd.run.target]))
    return out


@pytest.mark.parametrize(("step", "fn"), _step_functions(), ids=lambda x: getattr(x, "__name__", x))
def test_code_returns_only_declared_outcomes(step: str, fn: Any) -> None:
    allowed = {*DEFS[step].outcomes, *EXECUTOR_OUTCOMES}
    assert _outcome_literals(fn) <= allowed, f"`{step}` code returns an outcome it never declares"


def _sample(schema: dict[str, Any]) -> Any:
    """The smallest value that satisfies `schema`: required keys only."""
    kind = schema.get("type")
    kind = next((k for k in kind if k != "null"), "null") if isinstance(kind, list) else kind
    if "enum" in schema:
        return schema["enum"][0]
    if kind == "object" or "properties" in schema:
        props = schema.get("properties", {})
        return {k: _sample(props.get(k, {})) for k in schema.get("required", [])}
    return {"array": [], "string": "x", "integer": 1, "boolean": True}.get(kind or "", "x")


def _schemas() -> list[tuple[str, dict[str, Any]]]:
    return [(n, sd.output) for n, sd in DEFS.items() if sd.output is not None]


@pytest.mark.parametrize(("step", "schema"), _schemas(), ids=[n for n, _ in _schemas()])
def test_every_required_output_key_is_declared(step: str, schema: dict[str, Any]) -> None:
    """The agent is shown `properties`: a key that is required but never described is a trap."""
    missing = set(schema.get("required", [])) - set(schema.get("properties", {}))
    assert not missing, f"`{step}` requires {sorted(missing)} but never declares them"


def _evals() -> list[tuple[str, Any]]:
    out = []
    for name, sd in DEFS.items():
        shim = SHIPPED / "steps" / name / "eval.py"
        if sd.output is not None and sd.eval and (m := SHIM.search(shim.read_text())):
            mod = importlib.import_module(f"factory_engine.stepkit.{m.group(1)}")
            out.append((name, getattr(mod, m.group(2))))
    return out


@pytest.mark.parametrize(("step", "fn"), _evals(), ids=[n for n, _ in _evals()])
def test_eval_accepts_a_minimal_valid_output(step: str, fn: Any, tmp_path: Path) -> None:
    """What the agent is told to return (the schema) is what the step code can read."""
    sd = DEFS[step]
    assert sd.output is not None
    inputs = {"change": {"slug": "x"}, "milestone": {"id": "M1"}}
    doc = {"inputs": inputs, "output": _sample(sd.output)}
    got = fn(doc, Kit(change=FakeChange(), cwd=tmp_path, shell=FakeShell()))
    assert got.get("outcome") in sd.outcomes, f"`{step}` eval answered {got.get('outcome')!r}"


@pytest.mark.parametrize("answer", [{"scenarios": [{"text": "a hidden check"}]}, None])
def test_holdout_write_returns_what_its_step_declares(
    answer: dict[str, Any] | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """fi5: the declared output required `scenarios`, the code returns `{written}`. Both the
    written and the refused result must pass the schema the executor checks."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    class Writer(FakeAgent):
        def run(self, call: StepCall) -> Result:
            return Result(output=answer)

    res = native.holdout_write(
        call("holdout_write", issue="i", change={"slug": "x"}), env(Writer(), FakeTasks(), tmp_path)
    )
    assert res.outcome in DEFS["holdout-write"].outcomes
    jsonschema.validate(res.output, DEFS["holdout-write"].output)


def _change_flow() -> dict[str, Any]:
    return yaml.safe_load((SHIPPED / "flows" / "change.yaml").read_text())  # type: ignore[no-any-return]


def _rules(doc: dict[str, Any]) -> set[tuple[str, str]]:
    return {(p.id, p.rule) for p in validate_flow(parse_flow(doc, "change.yaml"), DEFS)}


def test_a_step_that_checks_its_output_needs_a_route_for_invalid() -> None:
    doc = _change_flow()
    next(s for s in doc["steps"] if s["id"] == "holdouts")["next"].pop("invalid")
    assert ("holdouts", "unrouted-outcome") in _rules(doc)


def test_a_reference_to_an_output_field_the_step_never_declares_is_refused() -> None:
    doc = _change_flow()
    release = next(s for s in doc["steps"] if s["id"] == "release")
    release["with"]["holdoutNote"] = "steps.holdouts.output.scenarios_typo"
    assert ("release", "bad-ref") in _rules(doc)


@pytest.mark.parametrize("outcome", DEFS["final-verify"].outcomes)
@pytest.mark.parametrize("ledger", [True, False], ids=["ledger", "no-ledger"])
def test_triage_answers_every_final_verify_outcome(
    outcome: str, ledger: bool, tmp_path: Path
) -> None:
    """w17/w18: an `unverified` read as clean, and a `bug` crashed triage (no change input). Every
    outcome final-verify declares goes in, with and without a ledger, and triage answers with one
    it declares; an inconclusive final check is never `clean`."""
    from factory_engine.stepkit import simple

    kit = Kit(change=FakeChange() if ledger else None, cwd=tmp_path, shell=FakeShell())  # type: ignore[arg-type]
    for visits in (1, 2):
        doc = {
            "inputs": {
                "milestone": {"id": "M1"},
                "verify": outcome,
                "verifyVisits": visits,
                "verifyLog": "why it failed\nmore",
            }
        }
        out = simple.triage_run(doc, kit)["output"]
        got = simple.triage_eval({**doc, "output": out}, kit)["outcome"]
        assert got in DEFS["review-triage"].outcomes, f"{outcome!r} -> {got!r}"
        if outcome == "unverified":
            assert got == ("recheck" if visits == 1 else "done")
            assert visits == 1 or "why it failed" in out["unverified"][0]
