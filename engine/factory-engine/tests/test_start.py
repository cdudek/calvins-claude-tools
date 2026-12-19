"""M5: approving a plan starts the run; a ready label starts it; copied build output cannot park a
task. Popen and launchd are mocked: nothing here starts a process."""
# ruff: noqa: F811

from __future__ import annotations

import argparse
import os
import socket
from pathlib import Path
from typing import Any

import pytest

from factory_engine import cli_go, start
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker
from tests.test_go import SLUG, defs, git, repo  # noqa: F401


class Spawn:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, argv: list[str], **kw: Any) -> object:
        self.calls.append((argv, kw))
        return object()


def go_and_start(repo: Path, defs: Any, spawn: Spawn) -> tuple[int, list[str]]:  # noqa: F811
    lines: list[str] = []
    code = cli_go.go(
        repo, f"changes/{SLUG}", tracker=FakeTracker(), defs=defs, out=lines.append,
        start=lambda r, i: start.start_run(r, i, spawn=spawn),
    )  # fmt: skip
    return code, lines


def test_approval_starts_the_run_detached_with_a_log(
    repo: Path,
    defs: Any,
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    monkeypatch.setattr(start, "preflight_problem", lambda r, rec: "")
    spawn = Spawn()
    code, lines = go_and_start(repo, defs, spawn)
    argv, kw = spawn.calls[0]
    log = repo / ".factory" / "logs" / "run-1.log"
    assert code == 0 and argv[-4:] == ["run", "1", "--repo", str(repo)]
    assert kw["start_new_session"] is True and log.is_file()
    assert lines[-1] == f"started 1, log {log}; answer questions with /factory:answer"
    assert not any(ln.startswith("factory run") for ln in lines)


def test_a_failing_preflight_stops_go_with_the_reason_and_starts_nothing(
    repo: Path,
    defs: Any,  # noqa: F811
) -> None:
    spawn = Spawn()
    code, lines = go_and_start(repo, defs, spawn)  # the sample repo names no checks
    assert code == 1 and not spawn.calls and "not started, preflight fails" in lines[-1]


def test_a_second_start_of_a_running_run_is_refused_by_its_lease(
    repo: Path,
    defs: Any,
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    monkeypatch.setattr(start, "preflight_problem", lambda r, rec: "")
    spawn = Spawn()
    go_and_start(repo, defs, spawn)

    def hold(r: Any) -> None:
        r.status, r.lease = "running", {"pid": os.getpid(), "host": socket.gethostname()}

    GitRefStore(repo, SLUG).update(hold)
    state, line, proc = start.start_run(repo, "1", spawn=spawn)
    assert state == start.RUNNING and proc is None and "already running" in line
    assert len(spawn.calls) == 1


def test_go_takes_no_start() -> None:
    p = argparse.ArgumentParser()
    cli_go.add_parsers(p.add_subparsers(dest="cmd"))
    assert p.parse_args(["go", "changes/x", "--no-start"]).no_start is True
    assert p.parse_args(["go", "changes/x"]).no_start is False
