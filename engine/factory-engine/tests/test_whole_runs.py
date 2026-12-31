"""A result says something only when its run was whole, its base was ready and it was made of the
commit it is filed under. And a process is stopped only while it is surely the noted one."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from factory_engine import gate_run, leftovers
from factory_engine.stepkit import app
from tests.test_gate_run import Fixture, git, suite

OLD = "echo 'FAILED t.py::old - boom'"


@pytest.fixture(autouse=True)
def _place(monkeypatch: pytest.MonkeyPatch) -> None:
    src = str(Path(gate_run.__file__).resolve().parents[1])
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([src, os.environ.get("PYTHONPATH", "")]))
    monkeypatch.setattr(gate_run, "LOOKS", (0.05, 0.2))


def candidate(tmp: Path, *cmds: str, setup: str = "true", **files: str) -> Fixture:
    f = Fixture(tmp, [suite(c, f"s{n}") for n, c in enumerate(cmds)], setup=setup, files=files)
    f.commit("b.txt")
    return f


# ---- a run that broke off or never started is no comparison ----


@pytest.mark.parametrize(
    "end",
    [
        "kill -9 $$",
        "exit 143",  # a shell around it only passes the number on
        "echo 'look: Unknown option --n'; for i in $(seq 60); do echo $i; done; exit 1",
        "echo 'npm error Missing script: \"look\"'; exit 1",
    ],
)
def test_the_same_old_failure_on_both_sides_counts_only_for_whole_runs(
    tmp_path: Path, end: str
) -> None:
    f = candidate(tmp_path, f"{OLD}; {end}")
    res = gate_run.settle(f.gate())
    assert res.code == 1 and "broke off" in res.lines[-1]


def test_an_old_failure_that_speaks_of_an_option_stays_an_old_failure(tmp_path: Path) -> None:
    f = candidate(tmp_path, "echo \"FAILED t.py::cli - says 'unknown option --n'\"; exit 1")
    assert gate_run.settle(f.gate()).lines == ["GATE tests PRE-EXISTING s0"]


# ---- a base whose setup failed or was cut off is no base ----


def test_a_failed_setup_of_the_base_compares_nothing_for_any_suite(tmp_path: Path) -> None:
    red = f"{OLD}; exit 1"
    f = candidate(tmp_path, red, red, setup="false")
    for _ in range(2):  # and looking again does not make it ready
        res = gate_run.settle(f.gate())
        assert res.code == 1 and len([x for x in res.lines if "setup `false` failed" in x]) == 2
    assert not [r for r in f.leg.records() if r.get("side") == "base"]


def test_a_base_whose_setup_was_cut_off_is_set_up_again(tmp_path: Path) -> None:
    f = candidate(tmp_path, f"{OLD}; exit 1", setup=f"echo x >> {tmp_path}/setups")
    base = gate_run.baseline_path(f.gate())
    git(f.repo, "worktree", "add", "-q", "--detach", str(base), f.target)  # nothing says it is
    assert gate_run.settle(f.gate()).code == 0
    assert (tmp_path / "setups").read_text() == "x\n"


def test_a_base_with_no_project_yet_has_nothing_to_set_up(tmp_path: Path) -> None:
    none = "test -e package.json || { echo 'ENOENT: open package.json'; exit 1; }"
    f = candidate(tmp_path, none, setup=none)
    assert gate_run.settle(f.gate()).lines == ["GATE tests PRE-EXISTING s0"]


def test_a_setup_retry_that_fails_too_starts_no_suite_again(tmp_path: Path) -> None:
    lacks = f"echo x >> {tmp_path}/ran; echo 'Cannot find module left-pad'; exit 1"
    f = candidate(tmp_path, lacks, setup="false")
    res = gate_run.settle(f.gate())
    assert res.environment and (tmp_path / "ran").read_text() == "x\n"
