"""`factory style --name <screen>-<state> [--out <dir>] [--cwd .]`: style snapshot.

In a sandbox the driver cannot start from here, so the builder pipes it:
`factory style --script | agent-browser eval --stdin | factory style --name <n> --out <dir>`.
With a TTY on stdin the driver is spawned here instead (the fallback).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from factory_engine.stepkit import style


def add_parsers(sub) -> None:  # type: ignore[no-untyped-def]
    s = sub.add_parser("style", help="write <name>.style.json: computed styles mapped to tokens")
    s.add_argument("--port", type=int, default=0, help="identifies the app; unused when piped")
    s.add_argument("--script", action="store_true", help="print the JS for `agent-browser eval`")
    s.add_argument("--name", help="<screen>-<state>")
    s.add_argument("--out", help="default: $FACTORY_EVIDENCE_DIR, else ./evidence")
    s.add_argument("--cwd", default=".")


def run(port: int, name: str | None, out: str | None, cwd: Path, script: bool = False) -> int:
    if script:
        print(style.SCRIPT)
        return 0
    if not name:
        print("STYLE FAIL: --name <screen>-<state> is required")
        return 1
    dest = Path(out or os.environ.get("FACTORY_EVIDENCE_DIR") or "evidence")
    try:
        raw = None if sys.stdin.isatty() else sys.stdin.read()
        print(style.snapshot(cwd.resolve(), port, name, dest, raw=raw))
    except (RuntimeError, ValueError) as e:
        print(f"STYLE FAIL: {e}")
        return 1
    return 0
