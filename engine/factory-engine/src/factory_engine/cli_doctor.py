"""`factory doctor --port <n> [--cwd <dir>]`: is the app on this port this checkout's current build?

Prints `DOCTOR OK <short-sha>` and exits 0, or `STALE BUILD: <why>` / `DOCTOR FAIL: <why>` and
exits 1. Stdlib only; the listener's cwd comes from lsof (macOS, Linux), else /proc on Linux.
"""

from __future__ import annotations

import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

from factory_engine.stepkit import app


def _lsof(*args: str) -> list[str]:
    try:
        p = subprocess.run(["lsof", *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [ln for ln in p.stdout.splitlines() if ln]


def listener_cwd(port: int) -> Path | None:
    """The cwd of the process listening on `port`, or None when nothing listens (or unreadable)."""
    pids = [ln[1:] for ln in _lsof("-a", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fp") if ln[0] == "p"]
    for pid in pids:
        cwd = [ln[1:] for ln in _lsof("-a", "-p", pid, "-d", "cwd", "-Fn") if ln[0] == "n"]
        if cwd:
            return Path(cwd[0]).resolve()
        try:
            return Path(f"/proc/{pid}/cwd").resolve(strict=True)
        except OSError:
            continue
    return None


def app_dirt(root: Path, port: int) -> set[str]:
    """The tracked files the engine's own start of the app on `port` rewrote (`dirt` in the app's
    state file): a dev server touching AGENTS.md is not an uncommitted change of the builder's."""
    out: set[str] = set()
    for f in root.glob("changes/*/evidence/*/app.json"):
        try:
            state = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(state, dict) and state.get("port") == port:
            out |= {str(p) for p in state.get("dirt") or []}
    return out


def health_url(port: int, cwd: Path) -> str:
    cfg = app.repo_config(cwd).get("health")
    return str(cfg).replace("$PORT", str(port)) if cfg else f"http://127.0.0.1:{port}/"


def check(port: int, cwd: Path, *, dirty: bool = True) -> str:
    """Empty when the app on `port` answers below 500 and runs from inside `cwd`'s checkout (and,
    with `dirty`, tracked source is committed); else `STALE BUILD: ...` or `DOCTOR FAIL: ...`."""
    root = cwd.resolve()
    url = health_url(port, root)
    try:
        with urllib.request.urlopen(url, timeout=5) as r:  # noqa: S310
            status = r.status
    except urllib.error.HTTPError as e:
        status = e.code
    except OSError as e:
        return f"DOCTOR FAIL: {url} does not answer: {e}"
    if status >= 500:
        return f"DOCTOR FAIL: {url} answered {status}"
    # The port answered, so a missing listener means it is hidden: the builder's OS sandbox hides
    # every process from lsof (w85). Then only the commit and the clean tree are checked; the
    # engine's own launch check runs outside the sandbox and still sees the checkout.
    where = listener_cwd(port)
    if where is not None and where != root and root not in where.parents:
        return f"STALE BUILD: port {port} is served from {where}, not this checkout {root}"
    if dirty and (files := sorted(app.tracked_dirty(root) - app_dirt(root, port))):
        return f"STALE BUILD: uncommitted changes in {', '.join(files[:5])}"
    return ""


def add_parsers(sub) -> None:  # type: ignore[no-untyped-def]
    d = sub.add_parser("doctor", help="is the app on --port this checkout's current build?")
    d.add_argument("--port", type=int, required=True)
    d.add_argument("--cwd", default=".", help="the checkout (default: the current directory)")


def run(port: int, cwd: Path) -> int:
    if bad := check(port, cwd):
        print(bad)
        return 1
    print(f"DOCTOR OK {app._git(cwd.resolve(), 'rev-parse', '--short=12', 'HEAD').strip()}")
    return 0
