"""Run one child: own process group, idle timeout, total deadline, one log file.

The child is started in a new session, so it and everything it spawned form one process group
that is killed as a group (SIGTERM, then SIGKILL after a grace period), also when the leader
exited and a grandchild is still holding the pipes.
"""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from factory_engine.node_pin import missing

POLL = 0.05


@dataclass
class ChildResult:
    code: int | None
    stdout: str
    stderr: str
    timeout: str | None = None  # "idle" or "deadline" when the engine killed it
    error: str | None = None  # the command could not be started

    @property
    def ok(self) -> bool:
        return self.code == 0 and self.timeout is None and self.error is None


def _signal(pgid: int, sig: int) -> bool:
    """Signal the group; False when it is gone (macOS answers EPERM for a reaped leader)."""
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def kill_group(pgid: int, grace: float = 2.0) -> None:
    if not _signal(pgid, signal.SIGTERM):
        return
    end = time.monotonic() + grace
    while time.monotonic() < end:
        if not _signal(pgid, 0):
            return
        time.sleep(POLL)
    _signal(pgid, signal.SIGKILL)


def _waiting(file: Path) -> bool:
    try:
        os.kill(int(file.read_text()), 0)
        return True
    except (OSError, ValueError):
        return False


def run_child(
    argv: Sequence[str],
    *,
    stdin: str,
    cwd: Path,
    env: Mapping[str, str],
    log_path: Path,
    idle: float,
    deadline: float,
    grace: float = 2.0,
    waits: Path | None = None,
) -> ChildResult:
    """`waits`: while this file names a live process, the child queues for the machine and its
    time does not run (`gate_run.heavy_slot`)."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w") as log:
        log.write(f"$ {' '.join(argv)}\n")
        if note := missing(env, cwd):
            log.write(f"[engine] {note}\n")
        log.flush()
        try:
            proc = subprocess.Popen(
                list(argv),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=cwd,
                env=dict(env),
                text=True,
                start_new_session=True,
            )
        except OSError as e:
            log.write(f"cannot start: {e}\n")
            return ChildResult(None, "", "", error=f"cannot start `{argv[0]}`: {e}")
        return _supervise(proc, stdin, log, idle, deadline, grace, waits)


def _supervise(
    proc: subprocess.Popen[str], stdin: str, log: IO[str], idle: float, deadline: float,
    grace: float, waits: Path | None = None,
) -> ChildResult:  # fmt: skip
    pgid = proc.pid
    last = [time.monotonic()]
    lock = threading.Lock()
    out: dict[str, list[str]] = {"stdout": [], "stderr": []}

    def pump(name: str, stream: IO[str]) -> None:
        for line in stream:
            last[0] = time.monotonic()
            out[name].append(line)
            with lock:
                log.write(line if name == "stdout" else f"[stderr] {line}")
                log.flush()

    def feed() -> None:
        assert proc.stdin is not None
        try:
            proc.stdin.write(stdin)
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass

    assert proc.stdout is not None and proc.stderr is not None
    threads = [
        threading.Thread(target=pump, args=("stdout", proc.stdout), daemon=True),
        threading.Thread(target=pump, args=("stderr", proc.stderr), daemon=True),
        threading.Thread(target=feed, daemon=True),
    ]
    for t in threads:
        t.start()
    start, timeout = time.monotonic(), None
    seen = start
    try:
        while proc.poll() is None:
            now = time.monotonic()
            if waits and _waiting(waits):
                start, last[0] = start + now - seen, now
            seen = now
            if now - start > deadline:
                timeout = "deadline"
            elif now - last[0] > idle:
                timeout = "idle"
            if timeout:
                with lock:
                    log.write(f"[engine] killed: {timeout} timeout\n")
                kill_group(pgid, grace)
                break
            time.sleep(POLL)
        proc.wait()
        for t in threads[:2]:
            t.join(1.0)  # a grandchild may still hold the pipes: the group kill below ends it
    finally:
        kill_group(pgid, grace=0.0)
        for t in threads:
            t.join(1.0)
    if proc.returncode:
        with lock:
            log.write(f"[engine] exit {proc.returncode}\n")
    return ChildResult(proc.returncode, "".join(out["stdout"]), "".join(out["stderr"]), timeout)
