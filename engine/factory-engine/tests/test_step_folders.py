"""The step folders: D4's layout, the frozen code digest (A1-8), and the shims run for real."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from factory_engine.agents.scripts import CommandPort
from factory_engine.config import Role
from factory_engine.context import RunContext
from factory_engine.loader import SHIPPED, load_stepdefs
from factory_engine.ports import StepCall
from factory_engine.stepkit.native import NATIVE

STEPS = SHIPPED / "steps"
DEFS = load_stepdefs(STEPS)
# the 17 steps of the plan, plus what the flows need beside them
REQUIRED = {
    "build-tasks", "builder-fix", "gate-suites", "security-review", "gate-receipt", "verifier",
    "ux-verifier", "ship-policy", "integrate", "refresh-from-tip", "delta-apply", "hardener",
    "standards-review", "run-scorer", "final-verify", "release-pr", "preflight",
    "architecture-check", "architecture-script", "architecture-fix", "plan",
    "project-checks",
}  # fmt: skip


def test_every_step_of_the_plan_is_a_folder_with_a_step_yaml() -> None:
    assert REQUIRED <= {p.parent.name for p in STEPS.glob("*/step.yaml")}
    assert not list(STEPS.glob("*.yaml"))  # no flat stubs left in the shipped steps


@pytest.mark.parametrize("name", sorted(REQUIRED | {"drop-failed", "smoke"}))
def test_a_step_has_its_prompt_or_script_and_an_eval(name: str) -> None:
    sd = DEFS[name]
    assert sd.eval and (STEPS / sd.eval).is_file(), name
    assert sd.run is not None and sd.outcomes
    if sd.run.kind in ("prompt", "script"):
        assert (STEPS / sd.run.target).resolve().is_file(), (name, sd.run.target)
    if sd.run.kind == "native":
        assert sd.run.target in NATIVE
    if sd.prepare:
        assert (STEPS / sd.prepare).is_file()
    assert sd.code_digest


def test_agent_steps_carry_a_typed_output_schema() -> None:
    for name in ("verifier", "final-verify", "ux-verifier", "hardener", "standards-review",
                 "run-scorer", "architecture-check", "plan"):  # fmt: skip
        assert DEFS[name].output and DEFS[name].output["required"], name  # type: ignore[index]


def test_prompts_ask_for_the_result_envelope_and_carry_no_private_names() -> None:
    for p in STEPS.glob("*/prompt.md"):
        text = p.read_text()
        assert "<result>" in text or "`<result>" in text, p
        assert "/Users/" not in text


def test_mandatory_steps_are_marked() -> None:
    for name in ("gate-suites", "gate-receipt", "security-review", "verifier", "integrate",
                 "release-pr", "final-verify"):  # fmt: skip
        assert DEFS[name].mandatory, name


def test_a_changed_step_file_changes_the_frozen_digest(tmp_path: Path) -> None:
    copy = tmp_path / "steps"
    shutil.copytree(STEPS, copy, ignore=shutil.ignore_patterns("__pycache__"))
    before = load_stepdefs(copy)["gate-suites"].code_digest
    (copy / "gate-suites" / "run.py").write_text("# tampered\n")
    assert load_stepdefs(copy)["gate-suites"].code_digest != before


def _port(tmp: Path) -> CommandPort:
    ctx = RunContext(repo=tmp, run_id="r", step_dirs=(STEPS,))
    return CommandPort(ctx, "script")


def test_a_script_shim_runs_in_a_child_with_a_scrubbed_environment(tmp_path: Path) -> None:
    port = _port(tmp_path)
    res = port.run(StepCall("ping", "run", DEFS["smoke"].run.target, 1, 1, {}))  # type: ignore[union-attr]
    assert res.output == {"status": "ok"}
    ev = port.run(StepCall("ping", "eval", DEFS["smoke"].eval, 1, 1, {}, output=res.output))  # type: ignore[arg-type]
    assert ev.outcome == "ok"


def test_the_ship_policy_shim_decides_from_its_inputs(tmp_path: Path) -> None:
    port = _port(tmp_path)
    ins = {"shipping": {"hold": True}, "milestone": {"id": "M1"}, "milestones": []}
    sd = DEFS["ship-policy"]
    res = port.run(StepCall("ship", "run", sd.run.target, 1, 1, ins))  # type: ignore[union-attr]
    ev = port.run(StepCall("ship", "eval", sd.eval or "", 1, 1, ins, output=res.output))
    assert ev.outcome == "hold"


def test_a_prepare_skip_survives_the_script_port(tmp_path: Path) -> None:
    # r30: the lean verifier's prepare said skip, the port dropped the key, the agent ran anyway
    port = _port(tmp_path)
    ins = {"cadence": "lean", "run": {"verify": False}, "milestone": {"id": "M1"}, "change": {}}
    prep = port.run(StepCall("verify", "prepare", DEFS["verifier"].prepare or "", 1, 0, ins))
    assert prep.output and prep.output.get("skip") is True
    assert prep.output.get("output") == {} and "lean cadence" in prep.log


def test_a_silent_script_is_not_killed_by_the_idle_timeout(tmp_path: Path) -> None:
    (tmp_path / "slow.py").write_text('import time\ntime.sleep(0.5)\nprint(\'{"status": "ok"}\')\n')
    role = Role(idle_timeout=0.2, deadline=5)
    ctx = RunContext(repo=tmp_path, run_id="r", step_dirs=(tmp_path,), roles={"slow": role})
    res = CommandPort(ctx, "script").run(
        StepCall("slow.py", "run", "slow.py", 1, 1, {}, role="slow")
    )
    assert res.output == {"status": "ok"}


def test_dry_run_lists_every_shipped_flow_including_native_and_agent_steps(tmp_path: Path) -> None:
    from factory_engine.loader import load_merged
    from factory_engine.portset import dry_run

    ctx = RunContext(repo=tmp_path, run_id="r", step_dirs=(STEPS,), worktree=tmp_path)
    for name in ("milestone", "release", "change", "bench", "plan"):
        flow = load_merged(SHIPPED / "flows" / f"{name}.yaml")[0]
        lines = dry_run(flow, DEFS, ctx)
        assert len(lines) >= len(flow.steps)
    text = "\n".join(dry_run(load_merged(SHIPPED / "flows" / "milestone.yaml")[0], DEFS, ctx))
    assert "(native)" in text and "claude" in text and "--settings" in text
    assert "FACTORY_ROLE=verifier" in text


def test_the_bench_flow_runs_for_real_through_the_cli_and_touches_nothing(tmp_path: Path) -> None:
    import subprocess

    from factory_engine.cli import main

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    before = sorted(p.name for p in tmp_path.iterdir())
    assert main(["run", "bench", "--repo", str(tmp_path), "--run-id", "b1"]) == 0
    after = sorted(p.name for p in tmp_path.iterdir())
    assert after == sorted([*before, ".factory"])  # only the run's own folder
    ref = subprocess.run(
        ["git", "-C", str(tmp_path), "rev-parse", "refs/factory/b1/run"], capture_output=True
    )
    assert ref.returncode == 0


def test_every_prompt_references_only_declared_inputs() -> None:
    import re

    derived = {
        "candidate",
        "reviewer",
        "expected",
        "builderEvidence",
        "app",
        "appError",
        "recheck",
        "granted",
        "checks",
        "baselines",
        "uncovered",
        "evidenceDir",
        "proof",
        "items",
        "missed",
        "boards",
        "testRemovals",
    }  # added by a step's prepare or native code
    for folder in sorted(STEPS.glob("*/prompt.md")):
        owners = [
            d
            for d in DEFS.values()
            if d.run and (STEPS / d.run.target).resolve() == folder.resolve()
        ]
        owners += [DEFS[folder.parent.name]] if folder.parent.name in DEFS else []
        declared = derived.union(*(set(d.inputs) for d in owners))
        used = set(re.findall(r"inputs\.([A-Za-z]+)", folder.read_text()))
        assert used <= declared, (folder.parent.name, used - declared)


def test_the_prompt_ends_with_the_steps_output_schema() -> None:
    from factory_engine.agents.port import compose_prompt

    call = StepCall(
        "s", "run", "p.md", 1, 1, {}, schema={"type": "object", "required": ["findings"]}
    )
    text = compose_prompt("base", call, resumed=False, mount=None)
    assert "## Output contract" in text and '"required": [' in text and "findings" in text
    plain = compose_prompt(
        "base", StepCall("s", "run", "p.md", 1, 1, {}), resumed=False, mount=None
    )
    assert "## Output contract" not in plain and "<result>" in plain
