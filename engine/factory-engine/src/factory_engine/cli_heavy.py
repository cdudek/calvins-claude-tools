"""`factory heavy [--wait SECONDS] [--turn MINUTES] -- <command>`: run one heavy command (a repo's
full check) under the machine-wide lock every suite of the engine takes, so two never run at the
same time. `factory heavy --list` shows who has the turn and who waits, in order.

The turn has a longest time, counted from its start: then the command and its process group are
stopped (exit 124). Inside a turn the command just runs. The command holds the lock too, so when
only this process is killed nobody starts beside it; whoever is next stops it once its time is over.

A builder's shell call ends after some minutes, so the wait has a limit: exit 75 and `HEAVY BUSY`
say the command did not run. That fails nothing: code runs the repo's checks on the milestone before
it ships."""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from factory_engine import gate_run, repos
from factory_engine.gate_run import Busy, heavy_lock, heavy_slot
from factory_engine.node_pin import TURN, turn

BUSY = 75  # EX_TEMPFAIL
LIMIT = 124  # as `timeout` says it
WAIT, LONGEST = 180.0, 30.0  # seconds to wait for the turn, minutes the turn may take


def _seconds(text: str) -> float:
    if not math.isfinite(n := float(text)) or n < 0:
        raise ValueError(text)
    return n


def add_parsers(sub: Any) -> None:
    p = sub.add_parser("heavy", help="run a command when no other heavy suite runs on this machine")
    p.add_argument("--wait", type=_seconds, default=WAIT, help="seconds to wait for the turn")
    p.add_argument("--turn", type=_seconds, default=LONGEST, help="minutes the turn may take")
    p.add_argument("--list", action="store_true", help="who has the turn and who waits, in order")
    p.add_argument("command", nargs="*", help="after `--`: the command, or one quoted shell line")


def show() -> int:
    held = [r for _, r in gate_run._rows("holders") if gate_run.alive(r["pid"])]
    for head, r in [*(("turn", r) for r in held), *enumerate(gate_run.in_line(), 1)]:
        kind = "" if "build" not in r else ", build" if r["build"] else ", single job"
        end = time.strftime(", until %H:%M", time.localtime(r["until"])) if r.get("until") else ""
        since = f"{(time.time() - r['since']) / 60:.0f} min"
        print(f"{head}: {r['suite']} in {r['repo']} (pid {r['pid']}), {since}{kind}{end}")
    if not held:
        print("turn: free")
    return 0


def _in_turn(line: str, minutes: float, lock: Any, mine: Path) -> int:
    """Run `line` with the lock in its first shell: what that one starts does not inherit it, so a
    server left behind on purpose does not keep the turn."""
    fd, row = lock.fileno(), json.loads(mine.read_text())
    asked: list[int] = []  # the command has a group of its own, which ends with this process
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        if signal.getsignal(sig) != signal.SIG_IGN:  # `nohup` stays what it is
            signal.signal(sig, lambda n, _: asked.append(n))
    # it waits until it is noted: nobody could stop it if this process was killed before that
    noted, note = os.pipe()
    shell = f'read -r _ <&{noted} || exit; bash -c "$1" {fd}>&- {noted}<&-; exit $?'
    p = subprocess.Popen(
        ["bash", "-c", shell, "heavy", line],
        env={**os.environ, TURN: turn.id}, pass_fds=(fd, noted), start_new_session=True,
    )  # fmt: skip
    end = time.monotonic() + minutes * 60
    row |= {"wrapper": [row["pid"], row["started"]], "pid": p.pid}
    with contextlib.suppress(OSError):  # a full disk: the limit below holds without the note
        gate_run._write("holders", mine.stem, {**row, "started": repos.process_start(p.pid)})
    os.write(note, b"\n")
    os.close(note)
    os.close(noted)
    while p.returncode is None and not asked and time.monotonic() < end:
        with contextlib.suppress(subprocess.TimeoutExpired):
            p.wait(timeout=0.2)
    if p.returncode is not None:
        return p.returncode
    gate_run.stop_group(p.pid)
    if asked:
        return 128 + asked[0]
    print(f"HEAVY LIMIT: stopped after {minutes:g} minutes. Split the command or ask for more: "
          "factory heavy --turn MINUTES", file=sys.stderr)  # fmt: skip
    return LIMIT


def run(args: argparse.Namespace) -> int:
    if args.list:
        return show()
    if not args.command:
        print("factory heavy: no command after `--`", file=sys.stderr)
        return 2
    line = args.command[0] if len(args.command) == 1 else shlex.join(args.command)
    try:  # an agent whose sandbox closes the lock's folder still gets its check
        heavy_lock().parent.mkdir(parents=True, exist_ok=True)
        heavy_lock().open("a").close()
    except OSError as e:
        print(f"note: run without the machine's lock ({e})", file=sys.stderr)
        return subprocess.run(["bash", "-c", line]).returncode
    how = {"single": not os.environ.get(gate_run.WAITS), "limit": args.turn * 60}  # a run's builder
    try:
        with heavy_slot(Path.cwd(), line[:80], within=args.wait, **how) as held:
            if held is None:  # inside a turn already
                return subprocess.run(["bash", "-c", line]).returncode
            return _in_turn(line, args.turn, *held)
    except Busy as e:
        print(f"HEAVY BUSY: not run, {e} has the machine. Go on: code runs the repo's checks "
              "on the milestone before it ships", file=sys.stderr)  # fmt: skip
        return BUSY
