"""The suite that failed last runs first and the others wait for it. Each rule has a test for the way
it could turn a red check green."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from factory_engine import gate_run
from factory_engine.stepkit import gate
from tests.test_gate_run import Fixture, git, suite


@pytest.fixture(autouse=True)
def _place(monkeypatch: pytest.MonkeyPatch) -> None:
    src = str(Path(gate_run.__file__).resolve().parents[1])
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([src, os.environ.get("PYTHONPATH", "")]))
    monkeypatch.setattr(gate_run, "LOOKS", (0.05, 0.2))


def counted(name: str, rest: str, tmp: Path) -> dict[str, str]:
    return suite(f"echo {name} >> {tmp}/ran; {rest}", name)


def ran(tmp: Path) -> list[str]:
    file = tmp / "ran"
    text = file.read_text().split() if file.exists() else []
    file.unlink(missing_ok=True)
    return text


def test_the_suite_that_failed_last_runs_first_and_the_step_passes_only_when_all_have(
    tmp_path: Path,
) -> None:
    red = "if [ -e BAD ]; then echo 'FAILED t.py::b - boom'; exit 1; fi"
    f = Fixture(tmp_path, [counted("a", "true", tmp_path), counted("b", red, tmp_path),
                           counted("c", "true", tmp_path)])  # fmt: skip
    f.commit("BAD")
    assert gate_run.settle(f.gate()).code == 1
    assert sorted(ran(tmp_path)) == ["a", "b", "b", "c"]  # all of them; b on the base too

    f.commit("no-repair")
    out = gate.suites_run(f.doc, f.kit)
    assert ran(tmp_path) == ["b"] and gate.suites_eval(out, f.kit)["outcome"] == "failed"
    assert "GATE tests NOT RUN a: what failed last comes first" in out["log"]
    assert "GATE tests OK" not in out["log"]

    git(f.repo, "rm", "-q", "BAD")
    git(f.repo, "commit", "-qm", "repair")
    waiting = gate_run.evaluate(f.gate())
    assert waiting.code == 3 and sum("NOT RUN" in x for x in waiting.lines) == 2
    assert gate_run.settle(f.gate()).code == 0
    names = ran(tmp_path)
    assert names[0] == "b" and sorted(names) == ["a", "b", "c"]


def test_a_round_that_ran_every_suite_says_what_each_came_to(tmp_path: Path) -> None:
    red = "[ ! -e BAD ] || {{ echo 'FAILED t.py::{0} - boom'; exit 1; }}"
    f = Fixture(tmp_path, [suite(red.format(n), n) for n in ("a", "b")] + [suite("true", "c")])
    f.commit("BAD")
    lines = [x[:17] for x in gate_run.settle(f.gate()).lines if x.startswith("GATE")]
    assert sorted(lines) == ["GATE tests FAIL a", "GATE tests FAIL b", "GATE tests OK c"]


def test_a_result_counts_only_for_the_same_files_base_and_definition(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [counted("a", "true", tmp_path)])
    f.commit("b.txt")
    assert gate_run.settle(f.gate()).code == 0 and ran(tmp_path) == ["a"]
    assert gate_run.settle(f.gate()).code == 0 and ran(tmp_path) == []
    # files outside the code count too, the change's own requirement as well
    for name in ("specs/s.md", "changes/x/delta.md"):
        (f.repo / name).parent.mkdir(parents=True, exist_ok=True)
        f.commit(name)
        assert gate_run.settle(f.gate()).code == 0 and ran(tmp_path) == ["a"], name
    git(f.repo, "update-ref", "refs/factory/x/cut", "HEAD~1")  # a newer base, which HEAD holds
    assert gate_run.settle(f.gate()).code == 0 and ran(tmp_path) == ["a"]
    g = f.gate()
    g.plan["tests"]["suites"][0]["cmd"] += "; true"
    assert gate_run.settle(g).code == 0 and ran(tmp_path) == ["a"]


@pytest.mark.parametrize("when", ["before it starts", "while it runs"])
def test_a_result_of_another_commit_is_never_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    """Red and green differ only in the change's own folder: the code SHA is the same."""
    f = Fixture(tmp_path, [suite("test -e changes/x/good.md", "a")])
    f.commit("b.txt")
    red = git(f.repo, "rev-parse", "HEAD")
    f.commit("changes/x/good.md")
    green = git(f.repo, "rev-parse", "HEAD")
    to = lambda sha: git(f.repo, "checkout", "-q", "--detach", sha)  # noqa: E731
    to(red)
    if when == "before it starts":
        launch = gate_run.launch_job

        def moved(*a: Any, **k: Any) -> bool:
            to(green)
            monkeypatch.setattr(gate_run, "launch_job", launch)
            return launch(*a, **k)

        monkeypatch.setattr(gate_run, "launch_job", moved)
        gate_run.evaluate(f.gate())
        f.wait_jobs()
    else:  # a worker that did not notice: its result still names the tree that ran
        gate_run.evaluate(f.gate())
        f.wait_jobs()
        (file,) = f.gate().jobs_dir.glob("*/result.json")
        tree = git(f.repo, "rev-parse", f"{green}^{{tree}}")
        file.write_text(json.dumps({"rc": 0, "timedOut": False, "tree": tree}))
    to(red)
    assert gate_run.settle(f.gate()).code == 1
