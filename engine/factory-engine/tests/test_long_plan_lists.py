"""A plan that declares thousands of moved tests: every prompt stays readable, the whole list stays
in a file the agent may read, and the inputs the gates and profiles use are never shortened."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from factory_engine.agents import compact
from factory_engine.agents.port import AgentRouter, plan
from factory_engine.config import Role
from factory_engine.guards.scenarios import guard
from factory_engine.tasks import milestone_scope
from tests.test_agent_port import Env, call

MOVED = 1082


def declared(n: int = MOVED, start: int = 0) -> dict[str, Any]:
    files = [f"test/area/module-{i:04}.test.ts" for i in range(start, start + n)]
    return {
        "allowTestEdits": files,
        "testChanges": [
            {"file": f, "deleteFile": True, "why": "req-1: moved to its module's own folder",
             "removed": [f"case {k} of {f}: the behaviour it pins, in one sentence" for k in range(4)]}
            for f in files
        ],
    }  # fmt: skip


def milestone(n: int = MOVED) -> dict[str, Any]:
    task = {"id": "T1", "covers": ["req-1"], "files": ["src/a.ts"], "check": "npm test"}
    return {"id": "M1", "covers": ["req-1"], "seams": ["the runner"],
            "tasks": [{**task, **(declared(n) if n else {})}]}  # fmt: skip


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def shown(prompt: str) -> dict[str, Any]:
    text = prompt.split("## Inputs\n```json\n", 1)[1].split("\n```", 1)[0]
    return dict(json.loads(text))


M = milestone()
INPUTS: dict[str, dict[str, Any]] = {
    "builder": {"milestone": M, "task": M["tasks"][0]},
    "builder-session": {"milestone": M, "tasks": M["tasks"]},
    "builder-fix": {"milestone": M, "task": "M1-gap1", "kind": "gap", "log": "x",
                    "owned": M["tasks"][0]["allowTestEdits"]},
    "verifier": {"milestone": M, "milestones": [M], "expected": {"requirements": []}},
    "security-claude": {"milestone": M, "milestones": [{"id": "M1", "rule": "r"}]},
    "security-codex": {"milestone": M},
    "standards-reviewer": {"milestone": M},
    "architecture-reviewer": {"milestone": M},
    "run-scorer": {"milestone": M},
    "ux-verifier": {"milestone": M},
    "hardener": {"milestone": M},
}  # fmt: skip


@pytest.mark.parametrize("name", INPUTS)
def test_every_step_that_gets_plan_data_gets_a_short_prompt(env: Env, name: str) -> None:
    role = "builder" if name.startswith("builder") else name
    kind = "codex" if name == "security-codex" else "claude"
    ctx = env.ctx({role: Role(kind=kind)})
    inputs = copy.deepcopy(INPUTS[name])
    assert len(compact.render(inputs)) > 3 * compact.PROMPT_INPUT_LIMIT
    p = plan(ctx, call(role, inputs=inputs), None, "Do the step.")
    assert len(p.stdin) < compact.PROMPT_INPUT_LIMIT
    assert inputs == INPUTS[name]  # the profile, the record and the gates read the whole plan
    if p.profile is not None:
        allow = p.profile["permissions"]["allow"]
        rule = "Read(/" + str((ctx.runs / compact.FOLDER).resolve()) + "/**)"
        assert rule in allow


def test_the_file_holds_every_entry_and_the_prompt_names_it(env: Env) -> None:
    env.extra["FAKE_REPLY"] = '<result>{"n": 1}</result>'
    ctx = env.ctx()
    AgentRouter(ctx).run(call("builder", inputs=INPUTS["builder"]))
    (c,) = env.calls()
    ins = shown(c["stdin"])
    short = ins["task"]["testChanges"]
    assert short == ins["milestone"]["tasks"][0]["testChanges"]  # one list, one file
    want = M["tasks"][0]["testChanges"]
    assert short["count"] == MOVED and short["examples"] == want[:3]
    file = Path(short["file"])
    assert [json.loads(ln) for ln in file.read_text().splitlines()] == want
    assert "one JSON entry per line" in ins["longLists"]
    assert ins["task"]["files"] == ["src/a.ts"] and ins["task"]["check"] == "npm test"
    # the guard every agent runs under lets it search the file
    ask = {"tool_name": "Bash", "tool_input": {"command": f"grep module-0007 {file}"},
           "cwd": str(env.repo)}  # fmt: skip
    assert guard(ask, {}, {}) is None


def test_a_plan_within_the_limit_gives_the_same_prompt(env: Env) -> None:
    ctx, m = env.ctx(), milestone(60)
    ins = {"milestone": m, "task": m["tasks"][0]}
    p = plan(ctx, call("builder", inputs=ins), None, "Do the step.")
    text = json.dumps(ins, indent=1, sort_keys=True, default=str)
    assert p.stdin.startswith(f"Do the step.\n\n## Inputs\n```json\n{text}\n```\n\n")
    assert p.lists == {}


def test_many_middling_lists_are_shortened_too(tmp_path: Path) -> None:
    ms = [{"id": f"M{i}", "tasks": [{"id": f"T{i}", **declared(30, i * 30)}]} for i in range(40)]
    out, files = compact.compact({"milestones": ms}, tmp_path)
    assert len(compact.render(out)) <= compact.PROMPT_INPUT_LIMIT and files


def test_one_long_entry_is_not_an_example(tmp_path: Path) -> None:
    big = {"file": "a.test.ts", "deleteFile": True, "removed": ["case"] * 40_000, "why": "w"}
    out, _ = compact.compact({"task": {"id": "T1", "testChanges": [big]}}, tmp_path)
    assert out["task"]["testChanges"]["examples"] == []
    assert len(compact.render(out)) < 2000


def test_only_plan_declarations_leave_the_prompt(tmp_path: Path) -> None:
    """A hidden test or a finding is work the agent must see, and never lands in a shared file."""
    ins = {"tests": [{"code": "x" * 60_000, "files": ["f"] * 9000}] * 2, "findings": ["y" * 9000] * 9,
           "task": "M1-gap1"}  # fmt: skip
    out, files = compact.compact(ins, tmp_path)
    assert out == ins and files == {}


def test_the_integrity_scope_still_holds_every_declaration() -> None:
    scope = milestone_scope({"milestones": [M]}, M, [], None)
    assert len(scope.test_changes) == len(scope.allow_test_edits) == MOVED
