"""An old failure excuses a new one only when both runs were whole and the base was ready."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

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


NPM = "test -e package.json || { echo 'ENOENT: open package.json'; exit 1; }"


@pytest.fixture
def npm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "bin").mkdir()
    tool = tmp_path / "bin/npm"
    tool.write_text(f"#!/bin/sh\n{NPM}\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tool.parent}:{os.environ['PATH']}")


@pytest.mark.parametrize("setup", ["npm ci", "npm ci --x 'a b' && touch made"])
def test_a_base_with_no_project_yet_has_nothing_to_set_up(
    tmp_path: Path, npm: None, setup: str
) -> None:
    f = candidate(tmp_path, NPM, setup=setup)
    assert gate_run.settle(f.gate()).lines == ["GATE tests PRE-EXISTING s0"]


@pytest.mark.parametrize("setup", [
    "npm ci; exit 42", "npm ci || exit 42", "npm ci & exit 42", "npm ci\nexit 42",
    "npm ci $(npm ci; exit 42)", "npm ci `exit 42`", "npm exec -- sh setup.sh", "npm cinema", "sh setup.sh", f"{NPM}", "npm ci 'open",
])  # fmt: skip
def test_a_setup_that_may_have_failed_for_another_reason_too_is_no_base(
    tmp_path: Path, npm: None, setup: str
) -> None:
    f = candidate(tmp_path, NPM, setup=setup)
    (f.repo / "setup.sh").write_text("npm ci\necho fatal; exit 42\n")
    res = gate_run.settle(f.gate())
    assert res.code == 1 and "failed in the baseline worktree" in res.lines[0]


def test_a_setup_retry_that_is_cut_off_leaves_no_ready_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = candidate(tmp_path, "true", setup=f"echo x >> {tmp_path}/setups")
    g = f.gate()
    assert gate_run.ensure_baseline(g, f.target)[1] is None
    assert gate_run.ensure_baseline(g, f.target)[1] is None  # kept
    assert (tmp_path / "setups").read_text() == "x\n"

    def cut(*a: object) -> bool:
        raise KeyboardInterrupt

    with monkeypatch.context() as mp:
        mp.setattr(gate_run, "run_setup", cut)
        with pytest.raises(KeyboardInterrupt):
            gate_run.retry_setup(g, "s0", "base", "c", f.target)
    assert gate_run.ensure_baseline(g, f.target)[1] is None
    assert (tmp_path / "setups").read_text() == "x\nx\n"


def test_the_base_is_looked_at_again_when_the_turn_has_come(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Somebody puts another commit there while this waits for the turn."""
    f = candidate(tmp_path, "true")
    g, path, real = f.gate(), gate_run.baseline_path(f.gate()), gate_run.heavy_slot

    def slot(*a: Any, **k: Any) -> Any:
        if not path.exists():
            git(f.repo, "worktree", "add", "-q", "--detach", str(path), "HEAD")
        return real(*a, **k)

    monkeypatch.setattr(gate_run, "heavy_slot", slot)
    assert gate_run.ensure_baseline(g, f.target) == (path, None)
    assert git(path, "rev-parse", "HEAD") == f.target


def test_a_base_that_moves_in_its_setup_or_later_is_never_compared_with(tmp_path: Path) -> None:
    f = candidate(tmp_path, "true", setup="git checkout -q --detach main")
    git(f.repo, "checkout", "-q", "-b", "work")
    git(f.repo, "branch", "-f", "main", "work")
    g = f.gate()
    assert "moved to another commit" in str(gate_run.ensure_baseline(g, f.target)[1])
    (tmp_path / "2").mkdir()
    f = candidate(tmp_path / "2", "true")
    g = f.gate()
    path, _ = gate_run.ensure_baseline(g, f.target)
    git(path, "checkout", "-q", "--detach", git(f.repo, "rev-parse", "HEAD"))
    assert gate_run.checkpoint(g, "s0", "true", "base", path, f.target) is None
    assert not g.live  # nothing was started on it either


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
    git(path, "checkout", "-q", "--detach", other)
    assert gate_run.checkpoint(g, "s0", red, "base", path, f.target) is None
    path, _ = gate_run.ensure_baseline(g, other)
    assert gate_run.checkpoint(g, "s0", red, "base", path, other) is None  # not the kept FAIL
    f.wait_jobs()
    assert gate_run.checkpoint(g, "s0", red, "base", path, other)["result"] == "PASS"
