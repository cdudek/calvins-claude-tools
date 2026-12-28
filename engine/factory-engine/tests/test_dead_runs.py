"""A run whose engine is gone (killed, the machine rebooted) reads as interrupted, with the command
that resumes it, and never as running. A live one, and one on another machine, stay running."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from factory_engine import repos
from factory_engine.cli_owner import _lease_held, cmd_status
from factory_engine.record import RunRecord
from factory_engine.runs import status_json
from factory_engine.store import GitRefStore
from factory_engine.top import run_rows

DEAD = 2**22 + 1


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    return tmp_path


def run(repo: Path, run_id: str, lease: dict[str, Any], **issue: str) -> None:
    GitRefStore(repo, run_id).init(
        RunRecord(run_id=run_id, flow="change", status="running", current="build",
                  lease=lease, issue=issue)  # fmt: skip
    )


def shown(repo: Path, capsys: pytest.CaptureFixture[str]) -> str:
    capsys.readouterr()
    cmd_status(repo, None, False)
    return capsys.readouterr().out


def test_a_dead_engine_reads_as_interrupted_with_the_resume_command(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run(repo, "x", {**repos.lease(), "pid": DEAD}, id="app-7")
    run(repo, "x/M1", {})  # a child's first visit holds no lease of its own: its root's counts
    said = shown(repo, capsys).splitlines()
    assert len(said) == 2
    assert all("interrupted" in ln and "factory resume app-7" in ln for ln in said)
    board = status_json(repo, [("x", GitRefStore(repo, "x").load())], 0)["board"]  # type: ignore[list-item]
    assert not board["running"] and board["needsYou"][0]["resume"] == "factory resume app-7"
    assert all("interrupted: factory resume app-7" == r["state"] for r in run_rows(repo, 0))
    assert GitRefStore(repo, "x").load().status == "running"  # type: ignore[union-attr]  # read only


def test_a_live_engine_and_another_machine_stay_running(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run(repo, "here", repos.lease())
    run(repo, "there", {**repos.lease(), "machine": "other", "pid": DEAD})
    assert "interrupted" not in shown(repo, capsys)


def test_a_reused_pid_is_not_the_engine(repo: Path) -> None:
    lease = repos.lease()
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:  # the pid is alive, but it started at another time than the engine that wrote the lease
        stale = {**lease, "pid": other.pid, "started": lease["started"] - 3600}
        assert not _lease_held(RunRecord(run_id="r", flow="c", status="running", lease=stale), repo)
    finally:
        other.kill()
        other.wait()


def test_a_lease_without_a_start_time_trusts_no_process_younger_than_the_log(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    old = {"pid": os.getpid(), "host": "h", "machine": repos.machine()}
    run(repo, "x", old)
    log = repo / ".factory" / "runs" / "x" / "events.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text('{"type": "span.open"}\n')
    assert "interrupted" not in shown(repo, capsys)
    os.utime(log, (1000, 1000))  # nothing written since long before this process started
    assert "interrupted" in shown(repo, capsys)


def test_a_run_that_ended_without_reaching_a_state_is_interrupted(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run(repo, "x", {})  # Ctrl-C: the resume cleared its lease on the way out
    log = repo / ".factory" / "runs" / "x" / "events.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text('{"type": "run.end", "outcome": "interrupted"}\n')
    assert "factory resume x" in shown(repo, capsys)


def test_resume_can_start_the_engine_on_its_own(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from factory_engine import cli, cli_owner

    run(repo, "x", {**repos.lease(), "pid": DEAD}, id="app-7")
    started: list[tuple[Path, str]] = []
    monkeypatch.setattr(cli_owner, "start_resume", lambda r, i: started.append((r, i)))
    assert cli.main(["resume", "app-7", "--repo", str(repo), "--detach"]) == 0
    assert started == [(repo.resolve(), "app-7")]
    assert "resume-app-7.log" in capsys.readouterr().out


def test_resume_judges_an_old_lease_as_status_does(repo: Path) -> None:
    run(repo, "x", {"pid": os.getpid(), "host": "h", "machine": repos.machine()})
    log = repo / ".factory" / "runs" / "x" / "events.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text('{"type": "span.open"}\n')
    rec = GitRefStore(repo, "x").load()
    assert rec and _lease_held(rec, repo)
    os.utime(log, (1000, 1000))
    assert not _lease_held(rec, repo)
