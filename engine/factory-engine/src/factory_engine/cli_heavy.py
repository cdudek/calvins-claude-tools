"""`factory heavy [--wait SECONDS] -- <command>`: run one heavy command (a repo's full check) under
the machine-wide lock every suite of the engine takes, so two never run at the same time.

A builder's shell call ends after some minutes, so the wait has a limit: exit 75 and `HEAVY BUSY`
say the command did not run. That is no failure: code runs the same checks on the commit."""

from __future__ import annotations

import argparse
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

from factory_engine.gate_run import Busy, heavy_slot

BUSY = 75  # EX_TEMPFAIL
WAIT = 180.0


def add_parsers(sub: Any) -> None:
    p = sub.add_parser("heavy", help="run a command when no other heavy suite runs on this machine")
    p.add_argument("--wait", type=float, default=WAIT, help="seconds to wait for the turn")
    p.add_argument("command", nargs="+", help="after `--`: the command, or one quoted shell line")


def run(args: argparse.Namespace) -> int:
    line = args.command[0] if len(args.command) == 1 else shlex.join(args.command)
    try:
        with heavy_slot(Path.cwd(), line[:80], within=args.wait):
            return subprocess.run(["bash", "-c", line]).returncode
    except Busy as e:
        print(f"HEAVY BUSY: not run, {e} has the machine. No failure: go on, code runs the repo's "
              "checks on your commit", file=sys.stderr)  # fmt: skip
        return BUSY
