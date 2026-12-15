"""Keep a long run awake: a laptop that sleeps mid-run freezes the agents and the engine (a 15 min
gap in the E3 run w181). On macOS `caffeinate -i -w <pid>` holds an idle-sleep assertion for as
long as this process lives and ends by itself when it exits; elsewhere, or without caffeinate,
nothing happens."""

from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from typing import Any


def wanted(cmd: str, then_go: bool = False) -> bool:
    """`factory run` and `factory plan --then-go` are the long ones."""
    return cmd == "run" or (cmd == "plan" and then_go)


def hold(
    platform: str = sys.platform,
    which: Callable[[str], str | None] = shutil.which,
    popen: Callable[..., Any] = subprocess.Popen,
) -> Any:
    """Start the assertion; the child process, or None when there is nothing to start."""
    exe = which("caffeinate") if platform == "darwin" else None
    if not exe:
        return None
    try:
        child = popen([exe, "-i", "-w", str(os.getpid())], stdin=subprocess.DEVNULL,
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
    except OSError:
        return None
    atexit.register(child.terminate)
    return child
