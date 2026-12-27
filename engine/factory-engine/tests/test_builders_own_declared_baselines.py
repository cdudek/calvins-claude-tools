"""A builder may shrink a baseline the plan declares (a deletion milestone makes the repo's lint
say "run --write-baseline to shrink it"); an undeclared baseline file stays closed."""

from __future__ import annotations

import json
from pathlib import Path

from factory_engine.loader import SHIPPED
from factory_engine.stepkit import native
from factory_engine.stepkit.fake import FakeTasks

from .test_native import FakeAgent, _adopted, call, env

DECLARED = ".fitness/product-lint.json"
MS = [{"id": "M1", "tasks": [{"id": "T1", "files": ["src/a.ts"]}]}]


def test_the_builder_brief_carries_the_declared_baselines(tmp_path: Path) -> None:
    agent = FakeAgent()
    native.builder_fix(
        call("x", milestone=MS[0], kind="bug", log="stale lint"),
        env(
            agent,
            FakeTasks(),
            tmp_path,
            plan={"milestones": MS, "baselines": {DECLARED: "lower-is-better"}},
        ),
    )
    assert agent.calls[0].inputs["baselines"] == [DECLARED]


def test_an_engine_plan_without_the_key_reads_the_approved_plan_block(tmp_path: Path) -> None:
    block = {"milestones": MS, "baselines": {DECLARED: "lower-is-better"}}
    plan_md = f"```json factory\n{json.dumps(block)}\n```\n"
    e, approved, _ = _adopted(tmp_path, {"changes/x/plan.md": plan_md})
    e.plan = {"change": {"approved": approved, "planPath": "changes/x/plan.md"}, "milestones": MS}
    assert native._baselines(e) == [DECLARED]


def test_a_declared_baseline_is_not_closed_to_a_grant_but_an_undeclared_one_is() -> None:
    log = f"Stale product lint debt in {DECLARED}:1 and .fitness/other.json:1"
    files, _ = native.round_files(MS[0], MS, log, Path("/r"), MS, None, None, [DECLARED])
    assert DECLARED in files
    assert ".fitness/other.json" not in files


def test_without_a_declaration_the_baseline_stays_closed() -> None:
    files, _ = native.round_files(MS[0], MS, f"stale {DECLARED}:1", Path("/r"), MS)
    assert DECLARED not in files


def test_both_builder_prompts_name_the_declared_baseline_exception() -> None:
    for name in ("builder-fix", "build-tasks"):
        text = (SHIPPED / "steps" / name / "prompt.md").read_text()
        assert "`inputs.baselines`" in text and "write-baseline" in text
