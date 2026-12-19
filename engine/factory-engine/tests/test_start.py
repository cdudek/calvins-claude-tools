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


def test_the_ready_sweep_starts_a_ready_issue_detached_once_and_never_blocks(
    repo: Path, defs: Any
) -> None:
    from factory_engine.cli_owner import sweep_ready

    t = FakeTracker()
    cli_go.go(repo, f"changes/{SLUG}", tracker=t, defs=defs, out=lambda s: None)
    calls: list[str] = []

    class Alive:
        def poll(self) -> None:
            return None

    def fake(r: Path, issue: str) -> tuple[str, str, Any]:
        calls.append(issue)
        return start.STARTED, "started", Alive()

    running: dict[tuple[str, str], Any] = {}
    got = sweep_ready([repo], running, {}, tracker_of=lambda r: t, start=fake)
    assert got == [(repo, "1")] and calls == ["1"]
    assert sweep_ready([repo], running, {}, tracker_of=lambda r: t, start=fake) == []
    assert calls == ["1"]  # its process is alive: not started twice


def test_the_ready_sweep_reports_a_refusal_once(
    repo: Path, defs: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    from factory_engine.cli_owner import sweep_ready

    t = FakeTracker()
    cli_go.go(repo, f"changes/{SLUG}", tracker=t, defs=defs, out=lambda s: None)
    refuse = lambda r, i: (start.REFUSED, "not started, preflight fails: x", None)  # noqa: E731
    told: dict[tuple[str, str], str] = {}
    for _ in range(2):
        assert sweep_ready([repo], {}, told, tracker_of=lambda r: t, start=refuse) == []
    assert capsys.readouterr().out.count("preflight fails") == 1


def test_the_launchd_job_runs_the_one_long_command() -> None:
    from factory_engine.watch import PLIST

    args = [ln.strip() for ln in PLIST.splitlines()]
    i = args.index("<string>watch</string>")
    assert args[i : i + 4] == [
        "<string>watch</string>", "<string>--all</string>",
        "<string>--follow</string>", "<string>--answers</string>",
    ]  # fmt: skip


def test_watch_all_runs_the_ready_pass_each_round_next_to_the_answers() -> None:
    from factory_engine.watch import watch_answers

    seen: list[str] = []
    watch_answers(
        lambda r: (None, None),  # type: ignore[arg-type, return-value]
        registry=lambda: [], rounds=2, sleep=lambda s: None,
        also=lambda: seen.append("round") or [],
    )  # fmt: skip
    assert seen == ["round", "round"]


def test_copied_build_output_never_shows_as_the_tasks_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    from factory_engine import tasks

    git(tmp_path, "init", "-q")
    (tmp_path / "a.txt").write_text("a")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "base")  # no .gitignore
    real = subprocess.run

    def fake_run(argv: list[str], **kw: Any) -> Any:
        if argv[0] != "wt":
            return real(argv, **kw)
        (tmp_path / "node_modules").mkdir()
        (tmp_path / "node_modules" / "x").write_text("x")  # what copy-ignored leaves behind
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(tasks.shutil, "which", lambda n: "/bin/wt")
    monkeypatch.setattr(tasks.subprocess, "run", fake_run)
    t = tasks.Tasks.__new__(tasks.Tasks)
    t.cow_ignored(tmp_path)
    t.cow_ignored(tmp_path)  # idempotent
    assert t.left_by_setup(tmp_path) == []
    exclude = (tmp_path / ".git" / "info" / "exclude").read_text().splitlines()
    assert exclude.count("/node_modules") == 1
    (tmp_path / "work.py").write_text("w")  # the task's own work still shows
    assert t.left_by_setup(tmp_path) == ["?? work.py"]
