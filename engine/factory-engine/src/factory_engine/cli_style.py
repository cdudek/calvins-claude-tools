"""`factory style --port <n> --name <screen>-<state> [--out <dir>] [--cwd .]`: style snapshot."""

from __future__ import annotations

import os
from pathlib import Path

from factory_engine.stepkit import style


def add_parsers(sub) -> None:  # type: ignore[no-untyped-def]
    s = sub.add_parser("style", help="write <name>.style.json: computed styles mapped to tokens")
    s.add_argument("--port", type=int, required=True)
    s.add_argument("--name", required=True, help="<screen>-<state>")
    s.add_argument("--out", help="default: $FACTORY_EVIDENCE_DIR, else ./evidence")
    s.add_argument("--cwd", default=".")


def run(port: int, name: str, out: str | None, cwd: Path) -> int:
    dest = Path(out or os.environ.get("FACTORY_EVIDENCE_DIR") or "evidence")
    try:
        print(style.snapshot(cwd.resolve(), port, name, dest))
    except (RuntimeError, ValueError) as e:
        print(f"STYLE FAIL: {e}")
        return 1
    return 0
