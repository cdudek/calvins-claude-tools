"""The repositories the factory has worked in, one absolute path per line in
`~/.cache/factory/repos.txt` (`FACTORY_REPOS` moves it, for tests), so a command that looks across
repositories (`factory questions --all`) knows where to look."""

from __future__ import annotations

import calendar
import os
import socket
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any


def registry() -> Path:
    return Path(os.environ.get("FACTORY_REPOS") or Path.home() / ".cache" / "factory" / "repos.txt")


def read() -> list[Path]:
    try:
        lines = registry().read_text().splitlines()
    except OSError:
        return []
    return [Path(ln.strip()) for ln in lines if ln.strip()]


def add(repo: Path) -> None:
    """Append `repo` once. A registry that cannot be written never stops a run."""
    path, line = registry(), str(repo.resolve())
    try:
        if line in {str(p) for p in read()}:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as f:
            f.write(line + "\n")
    except OSError:
        pass


def machine() -> str:
    """This computer's own id, made once beside the registry. The host name will not do: a Mac
    takes a new one from each network, and a dead run then looked alive somewhere else."""
    path = registry().with_name("machine-id")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x") as f:
            f.write(uuid.uuid4().hex)
    except OSError:  # there already, or not writable
        pass
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def process_start(pid: int) -> float | None:
    """When the process `pid` started, as `ps` says it (UTC, C locale), or None when it cannot."""
    try:
        said = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10,
            env={**os.environ, "LC_ALL": "C", "TZ": "UTC"},
        ).stdout.strip()  # fmt: skip
        return float(calendar.timegm(time.strptime(said, "%a %b %d %H:%M:%S %Y")))
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def same_start(pid: int, started: float) -> bool | None:
    """`pid` is the process that started then, not a later one of its number; None when `ps` cannot
    tell. Linux counts the start from the boot time, which moves when the clock is set."""
    now = process_start(pid)
    return None if now is None else abs(now - started) <= 2


def lease() -> dict[str, Any]:
    """What a run record says about the process driving it. The start time tells that process
    from a later one that was given its pid."""
    started = process_start(os.getpid())
    return {"pid": os.getpid(), "host": socket.gethostname(), "machine": machine(),
            # without a start time (no `ps` just now) the moment it was written tells as much
            **({"started": started} if started is not None else {"at": time.time()})}  # fmt: skip


def same_holder(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Two leases of one process, whatever phase of its work (`resuming`) each was written in."""
    return bool(a) and {**a, "resuming": 0} == {**b, "resuming": 0}


def lease_alive(held: dict[str, Any], last_write: float | None = None) -> bool:
    """Is the process a lease names still there? True when it cannot be told (another machine,
    no `ps`). A lease from before 2.25.7 has no start time: a process that started after the run's
    log was last written (`last_write`) cannot be the one that drove it. A lease from before
    2.19.1 names no machine: its pid is looked up here."""
    if (held.get("machine") or machine()) != machine():
        return True
    try:
        pid = int(held["pid"])
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, ValueError, KeyError):
        return True
    if "started" in held:
        return same_start(pid, float(held["started"])) is not False
    now, last_write = process_start(pid), held.get("at", last_write)
    return now is None or last_write is None or now <= last_write + 2
