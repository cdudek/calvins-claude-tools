"""The release gate runs the repo's whole e2e suite on the release candidate. A milestone gate
does not, and a plan that already runs e2e is not asked twice."""

from __future__ import annotations

import json
from pathlib import Path

from factory_engine import gate_run, repo_commands
from factory_engine.loader import load_merged
from factory_engine.stepkit import gate
from tests.test_gate_run import FLAKY_RED, Fixture, suite
from tests.test_gate_run import lock as lock  # noqa: F401  (autouse: a private heavy lock)


def release(f: Fixture) -> None:
    f.doc["inputs"]["release"] = True


def with_e2e(f: Fixture, command: str) -> None:
    (f.repo / ".factory" / "factory.yaml").write_text(json.dumps({"e2e": command}))


def test_the_release_runs_the_e2e_suite_and_a_new_failure_fails_the_gate(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [suite("true")])
    with_e2e(f, FLAKY_RED)
    f.commit("NEWBAD")  # the candidate breaks a spec the base passes
    release(f)
    res = f.drive()
    assert res.code == 1 and res.failed == ["tests"]
    assert any("new failing tests: t.py::test_new" in ln for ln in res.lines)
    assert any(ln.startswith("GATE tests FAIL e2e") for ln in res.lines)


def test_a_milestone_gate_does_not_run_e2e(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [suite("true")])
    with_e2e(f, FLAKY_RED)
    f.commit("NEWBAD")
    res = f.drive()  # no `release` input
    assert res.code == 0 and not any("e2e" in ln for ln in res.lines)


def test_a_plan_suite_that_already_runs_e2e_is_not_run_twice(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [suite("true", "e2e")])
    with_e2e(f, FLAKY_RED)
    f.commit("NEWBAD")
    release(f)
    res = f.drive()
    assert res.code == 0 and res.lines.count("GATE tests OK e2e") == 1


def test_the_release_flow_asks_its_suites_step_for_e2e() -> None:
    root = Path(gate.__file__).parents[1] / "flows"
    step = load_merged(root / "release.yaml")[0].by_id()["suites"]
    assert step.with_["release"] is True
    assert gate_run.Gate.__dataclass_fields__["release"].default is False


def test_e2e_command_prefers_factory_yaml_then_checks_then_package_scripts(tmp_path: Path) -> None:
    repo = tmp_path
    (repo / "package.json").write_text(
        json.dumps({"scripts": {"e2e:smoke": "pw --grep @smoke", "test:e2e": "pw", "e2e": "pw"}})
    )
    (repo / "pnpm-lock.yaml").write_text("")
    assert repo_commands.e2e_command(repo) == "pnpm run e2e"  # never the smoke subset
    (repo / ".factory").mkdir()
    (repo / ".factory" / "factory.yaml").write_text(
        "checks:\n  - command: pnpm run e2e:smoke\n  - command: npx playwright test\n"
    )
    assert repo_commands.e2e_command(repo) == "npx playwright test"
    (repo / ".factory" / "factory.yaml").write_text("e2e: make e2e\nchecks: []\n")
    assert repo_commands.e2e_command(repo) == "make e2e"
    (repo / ".factory" / "factory.yaml").unlink()
    (repo / "package.json").write_text(json.dumps({"scripts": {"test": "vitest"}}))
    assert repo_commands.e2e_command(repo) is None
