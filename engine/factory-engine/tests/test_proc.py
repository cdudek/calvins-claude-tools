from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

from factory_engine.agents.proc import ChildResult, run_child
from factory_engine.config import parse_roles
from factory_engine.schema import SchemaError


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def child(
    tmp_path: Path, code: str, *, stdin: str = "", idle: float = 30, deadline: float = 30
) -> ChildResult:
    return run_child(
        [sys.executable, "-u", "-c", code], stdin=stdin, cwd=tmp_path, env=os.environ,
        log_path=tmp_path / "logs" / "c.log", grace=0.2, idle=idle, deadline=deadline,
    )  # fmt: skip


def test_stdin_stdout_log_and_exit_code(tmp_path: Path) -> None:
    r = child(tmp_path, "import sys; print(sys.stdin.read().upper()); sys.exit(3)", stdin="hi")
    assert r.code == 3 and r.stdout.strip() == "HI" and not r.ok
    assert "HI" in (tmp_path / "logs" / "c.log").read_text()


def test_missing_command_is_an_error_not_an_exception(tmp_path: Path) -> None:
    r = run_child(
        ["/no/such/cli"], stdin="", cwd=tmp_path, env={}, log_path=tmp_path / "l.log",
        idle=5, deadline=5,
    )  # fmt: skip
    assert r.error and not r.ok


def test_deadline_kills_the_whole_process_group(tmp_path: Path) -> None:
    pidfile = tmp_path / "pid"
    code = (
        "import subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
        "print('started', flush=True)\n"
        "time.sleep(60)\n"
    )
    t0 = time.monotonic()
    r = child(tmp_path, code, deadline=1.0)
    assert r.timeout == "deadline" and time.monotonic() - t0 < 10
    pid = int(pidfile.read_text())
    time.sleep(0.2)
    assert not alive(pid)


def test_idle_timeout_resets_on_output(tmp_path: Path) -> None:
    chatty = "import time\nfor i in range(6):\n    print(i, flush=True); time.sleep(0.4)\n"
    assert child(tmp_path, chatty, idle=1.0).ok  # 2.4 s in total, never 1 s of silence
    r = child(tmp_path, "import time; print('x', flush=True); time.sleep(30)", idle=1.0)
    assert r.timeout == "idle"


def test_a_grandchild_holding_the_pipe_is_swept_after_the_leader_exits(tmp_path: Path) -> None:
    pidfile = tmp_path / "pid2"
    code = (
        "import subprocess, sys\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
    )
    t0 = time.monotonic()
    r = child(tmp_path, code)
    assert r.code == 0 and time.monotonic() - t0 < 10
    time.sleep(0.2)
    assert not alive(int(pidfile.read_text()))


def test_roles_config() -> None:
    roles = parse_roles(
        {"tracker": {"type": "beans"},
         "roles": {"verifier": {"kind": "codex", "model": "m", "idleTimeout": 5}}}
    )  # fmt: skip
    assert roles["verifier"].kind == "codex" and roles["verifier"].idle_timeout == 5.0
    assert parse_roles({"tracker": {}}) == {} and parse_roles(None) == {}
    for bad in ({"roles": {"x": {"kind": "gpt"}}}, {"roles": {"x": {"nope": 1}}},
                {"roles": {"x": {"deadline": -1}}}, {"roles": []},
                {"roles": {"builder": {"kind": "codex"}}}):  # fmt: skip
        with pytest.raises(SchemaError):
            parse_roles(bad)
