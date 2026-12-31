"""A result says something only when its run was whole, its base was ready and it was made of the
commit it is filed under. And a process is stopped only while it is surely the noted one."""

from __future__ import annotations

import fcntl
import json
import os
import shutil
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


# ---- a result belongs to the commit that ran ----


@pytest.mark.parametrize("whose", ["x-M1", "my-own"])
def test_what_stands_beside_the_commit_decides_nothing_in_the_engines_checkout(
    tmp_path: Path, whose: str
) -> None:
    f = candidate(tmp_path, "! grep -q bad a.txt && ! test -e new.txt && test -e made.txt",
                  **{"a.txt": "x"})  # fmt: skip
    wt = f.repo / ".worktrees" / whose
    git(f.repo, "worktree", "add", "-q", "-b", "m1", str(wt))
    (wt / ".factory/state").mkdir(parents=True)
    state = json.loads((f.repo / ".factory/state/M1.json").read_text())
    state["setup"] = {"milestone": ["?? made.txt"]}  # the setup's own file is no stray one
    (wt / ".factory/state/M1.json").write_text(json.dumps(state))
    for name in ("a.txt", "new.txt", "made.txt", "changes/x/log.md"):
        (wt / name).write_text("bad\n")
    f.kit.cwd = wt
    res = gate_run.settle(f.gate())
    assert (wt / "changes/x/log.md").exists() and (wt / "made.txt").exists()
    if whose == "x-M1":
        assert res.code == 0
    else:  # a person's worktree lies there too: nothing in it is touched
        assert res.code == 1 and (wt / "a.txt").read_text() == (wt / "new.txt").read_text() == "bad\n"


def test_a_suite_that_waits_for_its_turn_never_cleans_a_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run was stopped, its suite still queues, and somebody repairs by hand meanwhile."""
    f = candidate(tmp_path, "true", "true", **{"a.txt": "x"})
    wt = f.repo / ".worktrees/x-M1"
    git(f.repo, "worktree", "add", "-q", "-b", "m1", str(wt))
    (wt / ".factory/state").mkdir(parents=True)
    shutil.copy(f.repo / ".factory/state/M1.json", wt / ".factory/state/M1.json")
    f.kit.cwd = wt
    lock = tmp_path / "turn.lock"
    monkeypatch.setenv("FACTORY_HEAVY_LOCK", str(lock))
    with lock.open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert gate_run.evaluate(f.gate()).pending
        (wt / "a.txt").write_text("by hand\n")
        (wt / "new.txt").write_text("by hand\n")
        # a second suite starts while the first one still queues in the same checkout
        jobs = f.gate().jobs_dir.glob("*/job.json")
        second = next(j for j in jobs if json.loads(j.read_text())["timing"]["name"] == "s1")
        second.unlink()
        assert gate_run.evaluate(f.gate()).pending
    f.wait_jobs()
    assert (wt / "a.txt").read_text() == (wt / "new.txt").read_text() == "by hand\n"


def test_a_checkout_that_moves_while_a_job_starts_gives_no_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = candidate(tmp_path, "test -e good.txt")
    bad = git(f.repo, "rev-parse", "HEAD")
    f.commit("good.txt")
    good = git(f.repo, "rev-parse", "HEAD")
    git(f.repo, "checkout", "-q", "--detach", bad)
    real, moves = gate_run.job_state, [good]

    def look(jobdir: Path) -> Any:  # asked after the key is made, and before the job starts
        if moves:
            git(f.repo, "checkout", "-q", "--detach", moves.pop())
        return real(jobdir)

    monkeypatch.setattr(gate_run, "job_state", look)
    gate_run.evaluate(f.gate())
    monkeypatch.setattr(gate_run, "job_state", real)
    f.wait_jobs()
    git(f.repo, "checkout", "-q", "--detach", bad)
    assert gate_run.settle(f.gate()).code == 1


# ---- no signal by an old number alone ----


@pytest.fixture
def other() -> Any:
    p = subprocess.Popen(["sleep", "60"], start_new_session=True)
    yield p
    p.kill()
    p.wait()


OTHER_DAY = "Thu Jan  1 00:00:00 2026"


def test_a_suite_left_behind_is_stopped_only_while_it_is_the_noted_one(
    tmp_path: Path, other: Any
) -> None:
    for note in (str(other.pid), f"{other.pid} {OTHER_DAY}", f"{other.pid} ", "", "x y"):
        (tmp_path / "pgid").write_text(note)
        gate_run.reap(tmp_path)
    assert other.poll() is None
    (tmp_path / "pgid").write_text(f"{other.pid} {leftovers.started(other.pid)}")
    gate_run.reap(tmp_path)
    assert other.wait(10) < 0


def test_an_app_left_behind_is_stopped_only_while_it_is_the_noted_one(
    tmp_path: Path, other: Any
) -> None:
    ins = {"change": {"slug": "x"}, "milestone": {"id": "M1"}}
    file = tmp_path / "changes/x/evidence/M1/app.json"
    file.parent.mkdir(parents=True)
    for more in ({}, {"started": OTHER_DAY}):
        file.write_text(json.dumps({"pid": other.pid, **more}))
        app.end(ins, tmp_path)
        assert other.poll() is None and not file.exists()
    file.write_text(json.dumps({"pid": other.pid, "started": leftovers.started(other.pid)}))
    app.end(ins, tmp_path)
    assert other.poll() is not None
