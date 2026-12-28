"""`factory end <run> --reason`: the engine and what it started stop, unmerged work stays, the run
leaves `status` and `questions`, and nothing takes it up again."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from factory_engine import cli, leftovers, repos
from factory_engine.cli_owner import _question_rows, cmd_status
from factory_engine.record import RunRecord
from factory_engine.runs import current_runs, list_runs
from factory_engine.store import GitRefStore

# a driver that starts a child in a session of its own, as the engine starts a builder
DRIVER = (
    "import subprocess, sys, time\n"
    "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],"
    " start_new_session=True)\n"
    "print(c.pid, flush=True)\ntime.sleep(60)"
)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    return tmp_path


@pytest.fixture
def driver() -> Iterator[tuple[subprocess.Popen[str], int]]:
    p = subprocess.Popen(
        [sys.executable, "-c", DRIVER], stdout=subprocess.PIPE, text=True, start_new_session=True
    )
    assert p.stdout
    child = int(p.stdout.readline())
    yield p, child
    subprocess.run(["kill", "-9", str(p.pid), str(child)], capture_output=True)
    p.wait()


def gone(pid: int) -> bool:
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return not out.stdout.strip() or out.stdout.strip().startswith("Z")


def run(repo: Path, run_id: str, lease: dict[str, Any]) -> None:
    question = {"id": "stop-1", "status": "open", "text": "?", "reason": "", "digest": "d",
                "step": "build", "options": [], "at": 1.0}  # fmt: skip
    GitRefStore(repo, run_id).init(
        RunRecord(
            run_id=run_id,
            flow="change",
            status="running",
            current="build",
            lease=lease,
            questions=[question] if run_id == "x" else [],
        )  # fmt: skip
    )


def test_end_stops_the_run_and_everything_it_started(
    repo: Path, driver: tuple[subprocess.Popen[str], int], capsys: pytest.CaptureFixture[str]
) -> None:
    proc, child = driver
    held = {**repos.lease(), "pid": proc.pid, "started": repos.process_start(proc.pid)}
    run(repo, "x", held)
    run(repo, "x/M1", {})
    work = repo / ".worktrees" / "x-M1" / "unmerged.txt"
    work.parent.mkdir(parents=True)
    work.write_text("keep me")

    assert cli.main(["end", "x/M1", "--reason", "dropped", "--repo", str(repo)]) == 0

    proc.wait(timeout=10)
    end = time.monotonic() + 10
    while not gone(child) and time.monotonic() < end:
        time.sleep(0.1)
    assert gone(child)
    assert work.read_text() == "keep me"
    assert current_runs(list_runs(repo)) == [] and _question_rows(repo) == []
    root = GitRefStore(repo, "x").load()
    assert root and root.status == "blocked" and root.reason == "ended: dropped" and not root.lease
    capsys.readouterr()
    cmd_status(repo, "x", False)
    assert "interrupted" not in capsys.readouterr().out
    for cmd in ("resume", "run"):
        assert cli.main([cmd, "x", "--repo", str(repo)]) == 1
        assert "ended: dropped" in capsys.readouterr().out


def test_a_reused_pid_of_an_old_lease_is_left_alone(
    repo: Path, driver: tuple[subprocess.Popen[str], int]
) -> None:
    proc, child = driver  # alive, but no engine: its command says nothing of the factory
    run(repo, "x", {"pid": proc.pid, "host": "h", "machine": repos.machine()})
    assert cli.main(["end", "x", "--reason", "dropped", "--repo", str(repo)]) == 0
    assert proc.poll() is None and not gone(child)


def test_a_run_another_machine_drives_is_not_ended(repo: Path) -> None:
    run(repo, "x", {**repos.lease(), "machine": "other"})
    assert cli.main(["end", "x", "--reason", "dropped", "--repo", str(repo)]) == 1
    assert current_runs(list_runs(repo))


def test_only_this_runs_own_worktrees_are_swept(repo: Path) -> None:
    run(repo, "x", {})
    run(repo, "x/M1", {})
    procs = {}
    for name in ("x-M1-T1", "x-r2-M1"):  # its own task, and another run named like it
        wt = repo / ".worktrees" / name
        wt.mkdir(parents=True)
        procs[name] = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"], cwd=wt,
            start_new_session=True, stdin=subprocess.DEVNULL,
            env={**os.environ, leftovers.MARK: "1"},
        )  # fmt: skip
    try:
        assert cli.main(["end", "x", "--reason", "dropped", "--repo", str(repo)]) == 0
        assert procs["x-M1-T1"].wait(timeout=10) is not None
        assert procs["x-r2-M1"].poll() is None
    finally:
        for p in procs.values():
            p.kill()
            p.wait()


def test_a_child_with_another_machines_lease_signals_nothing_here(
    repo: Path, driver: tuple[subprocess.Popen[str], int]
) -> None:
    proc, _ = driver
    run(repo, "x", {})
    GitRefStore(repo, "x/M1").init(
        RunRecord(run_id="x/M1", flow="milestone", status="blocked",
                  lease={**repos.lease(), "machine": "other", "pid": proc.pid})  # fmt: skip
    )
    assert cli.main(["end", "x", "--reason", "dropped", "--repo", str(repo)]) == 0
    assert proc.poll() is None
