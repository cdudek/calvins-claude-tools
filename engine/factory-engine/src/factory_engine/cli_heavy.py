"""`factory heavy [--wait SECONDS] -- <command>`: run one heavy command (a repo's full check) under
the machine-wide lock every suite of the engine takes, so two never run at the same time. Inside a
command that has the turn already it just runs.

A builder's shell call ends after some minutes, so the wait has a limit: exit 75 and `HEAVY BUSY`
say the command did not run. That fails nothing: code runs the repo's checks on the milestone before
it ships."""

from __future__ import annotations

import argparse
import math
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

from factory_engine import turn
from factory_engine.gate_run import Busy, heavy_lock, heavy_slot

BUSY = 75  # EX_TEMPFAIL
WAIT = 180.0


def _seconds(text: str) -> float:
    if not math.isfinite(n := float(text)) or n < 0:
        raise ValueError(text)
    return n


def add_parsers(sub: Any) -> None:
    p = sub.add_parser("heavy", help="run a command when no other heavy suite runs on this machine")
    p.add_argument("--wait", type=_seconds, default=WAIT, help="seconds to wait for the turn")
    p.add_argument("command", nargs="+", help="after `--`: the command, or one quoted shell line")


def run(args: argparse.Namespace) -> int:
    line = args.command[0] if len(args.command) == 1 else shlex.join(args.command)
    try:  # an agent whose sandbox closes the lock's folder still gets its check
        heavy_lock().parent.mkdir(parents=True, exist_ok=True)
        heavy_lock().open("a").close()
    except OSError as e:
        print(f"note: run without the machine's lock ({e})", file=sys.stderr)
        return subprocess.run(["bash", "-c", line]).returncode
    try:
        with heavy_slot(Path.cwd(), line[:80], within=args.wait):
            env = {**os.environ, **turn.env()}
            return subprocess.run(["bash", "-c", line], env=env).returncode
    except Busy as e:
        print(f"HEAVY BUSY: not run, {e} has the machine. Go on: code runs the repo's checks "
              "on the milestone before it ships", file=sys.stderr)  # fmt: skip
        return BUSY
