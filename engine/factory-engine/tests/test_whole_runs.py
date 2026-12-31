"""An old failure excuses a new one only when both runs were whole and of the right commits."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from factory_engine import gate_run
from tests.test_gate_run import Fixture, git, suite

OLD = "echo 'FAILED t.py::old - boom'"


@pytest.fixture(autouse=True)
def _place(monkeypatch: pytest.MonkeyPatch) -> None:
    src = str(Path(gate_run.__file__).resolve().parents[1])
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([src, os.environ.get("PYTHONPATH", "")]))
    monkeypatch.setattr(gate_run, "LOOKS", (0.05, 0.2))


def candidate(
    tmp: Path, *cmds: str, setup: str = "true", timeout: int | None = None
) -> Fixture:
    limit = {"timeout": timeout} if timeout else {}
    suites = [{**suite(c, f"s{n}"), **limit} for n, c in enumerate(cmds)]
    f = Fixture(tmp, suites, setup=setup)
    f.commit("b.txt")
    return f


# ---- a run that broke off or never started is no comparison ----


@pytest.mark.parametrize("end", ["kill -9 $$", "exit 143", "sleep 30"])
def test_the_same_old_failure_on_both_sides_counts_only_for_whole_runs(
    tmp_path: Path, end: str
) -> None:
    f = candidate(tmp_path, f"{OLD}; {end}", timeout=2 if end.startswith("sleep") else None)
    res = gate_run.settle(f.gate())
    assert res.code == 1 and ("broke off" in res.lines[-1] or "timed out" in res.lines[-1])


def test_words_in_the_output_of_a_whole_run_change_nothing(tmp_path: Path) -> None:
    f = candidate(tmp_path, f"echo 'Unknown option rendered correctly in help'; {OLD}; exit 1")
    assert gate_run.settle(f.gate()).lines == ["GATE tests PRE-EXISTING s0"]


def test_results_of_an_older_engine_do_not_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = candidate(tmp_path, f"echo x >> {tmp_path}/ran; {OLD}; exit 1")
    with monkeypatch.context() as older:
        older.setattr(gate_run, "RESULTS", 1)
        assert gate_run.settle(f.gate()).code == 0
    assert gate_run.settle(f.gate()).code == 0
    assert (tmp_path / "ran").read_text() == "x\n" * 4  # both sides, twice


def test_a_base_that_differs_only_in_the_changes_folder_is_another_base(tmp_path: Path) -> None:
    """Its code SHA is the same: only the commit and the whole tree tell the two apart."""
    f = candidate(tmp_path, "true")
    git(f.repo, "checkout", "-q", "--detach", f.target)
    f.commit("changes/x/good.md")
    other, red = git(f.repo, "rev-parse", "HEAD"), f"test -e changes/x/good.md || {{ {OLD}; exit 1; }}"
    g = f.gate()
    path, _ = gate_run.ensure_baseline(g, f.target)
    assert gate_run.checkpoint(g, "s0", red, "base", path, f.target) is None
    f.wait_jobs()
    assert gate_run.checkpoint(g, "s0", red, "base", path, f.target)["result"] == "FAIL"
    path, _ = gate_run.ensure_baseline(g, other)
    assert gate_run.checkpoint(g, "s0", red, "base", path, other) is None  # not the kept FAIL
    f.wait_jobs()
    assert gate_run.checkpoint(g, "s0", red, "base", path, other)["result"] == "PASS"
