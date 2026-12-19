"""Bombadil (Antithesis, property-based UI testing) as a code adapter (factory 2.5.0).

The engine installs one pinned release binary on demand into `~/.factory/cache/bombadil/<version>/`
(sha256 checked on every use; nothing else is trusted), runs `bombadil browser test` with the
vendored generic spec (`vendor/bombadil/spec.ts`, imports resolved by the binary: no npm), and
reads `bombadil trace <file> --json` back. Code decides from the trace: the exit code is only a
second witness (0 clean, 2 violations, 1 error; a failed `--reproduce` exits 0), so violations in
the trace count whatever the exit code was. Nothing here raises past `BombadilError`.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import signal
import subprocess
import sys
import tempfile
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

VERSION = "0.8.1"
URL = "https://github.com/antithesishq/bombadil/releases/download/v{version}/{asset}"
ASSETS = {  # (sys.platform, machine) -> (release asset, sha256 of the asset)
    ("darwin", "aarch64"): (
        "bombadil-aarch64-darwin",
        "9ecba2e924612e403701975580e1f61b4cae1e2c1521aaa3a4d65c2ffda78d89",
    ),
    ("linux", "aarch64"): (
        "bombadil-aarch64-linux",
        "9290b443aa2bb179187a936974c9314dc00319b87c140d6de0f2127d5e41051c",
    ),
    ("linux", "x86_64"): (
        "bombadil-x86_64-linux",
        "5a776ff47bf7408dda3878abd13b8e7757bdf05ec3a7249fcb95b9764181023f",
    ),
}
SPEC = Path(__file__).parent / "vendor" / "bombadil" / "spec.ts"
WIDTH = 1440  # px, the default viewport (Bombadil itself defaults to 1024)
MOBILE = 360  # px, the second pass: a 640 px element overflows a phone, not a desktop
GRACE = 120  # seconds a run may take beyond its own time limit (browser start, shutdown)


class BombadilError(Exception):
    """The tool could not be installed or run; the message is one line the owner can act on."""


def cache_dir() -> Path:
    return Path.home() / ".factory" / "cache" / "bombadil" / VERSION


def asset() -> tuple[str, str]:
    machine = {"arm64": "aarch64", "amd64": "x86_64"}.get(
        platform.machine().lower(), platform.machine().lower()
    )
    try:
        return ASSETS[(sys.platform, machine)]
    except KeyError:
        raise BombadilError(f"no Bombadil v{VERSION} binary for {sys.platform}/{machine}") from None


def sha256(file: Path) -> str:
    h = hashlib.sha256()
    with file.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _download(url: str, dest: Path) -> None:
    with urllib.request.urlopen(url, timeout=120) as r, dest.open("wb") as out:  # noqa: S310
        while chunk := r.read(1 << 20):
            out.write(chunk)


def ensure(cache: Path | None = None, fetch: Callable[[str, Path], None] = _download) -> Path:
    """The pinned binary: reused when the cached file matches the pinned sha256, else downloaded
    and verified before it gets its name (a mismatch is deleted and refused)."""
    name, want = asset()
    folder = cache or cache_dir()
    binary = folder / name
    if binary.is_file() and sha256(binary) == want:
        return binary
    folder.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=f"{name}.", suffix=".part")  # ours alone
    os.close(fd)
    part = Path(tmp)
    try:
        fetch(URL.format(version=VERSION, asset=name), part)
        if (got := sha256(part)) != want:
            raise BombadilError(f"{name}: sha256 {got[:12]} is not the pinned {want[:12]}")
        part.chmod(0o755)
        part.replace(binary)
    except (OSError, ValueError) as e:
        raise BombadilError(f"could not install Bombadil v{VERSION}: {e}") from e
    finally:
        part.unlink(missing_ok=True)
    return binary


def _tree(pid: int) -> list[int]:
    """`pid` and every process below it, found by parent pid: a browser Bombadil started in a
    process group of its own is in the list."""
    try:
        ps = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True,
                            timeout=10).stdout.split()  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return [pid]
    kids: dict[int, list[int]] = {}
    for child, parent in zip(ps[::2], ps[1::2], strict=False):
        kids.setdefault(int(parent), []).append(int(child))
    out, todo = [], [pid]
    while todo:
        out.append(n := todo.pop())
        todo += kids.get(n, [])
    return out


def _signal(tree: list[int], sig: signal.Signals) -> None:
    for pid in tree:
        try:
            os.kill(pid, sig)
        except OSError:
            pass
    try:
        os.killpg(tree[0], sig)
    except OSError:
        pass


def run_group(
    argv: list[str], timeout: float, capture_output: bool = False, text: bool = False, **kw: Any
) -> subprocess.CompletedProcess[str]:
    """`subprocess.run` that owns the command's whole tree: it runs in its own session, and when
    it does not stop in `timeout` it is interrupted (so Bombadil can close its browser), then
    every process below it is killed, wherever its process group is."""
    if capture_output:
        kw.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    proc = subprocess.Popen(argv, start_new_session=True, text=text, **kw)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        tree = _tree(proc.pid)
        _signal(tree, signal.SIGINT)
        try:
            proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        _signal(tree, signal.SIGKILL)
        proc.communicate()
        raise
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


class Bombadil:
    """One installed binary: `test` a URL, read the `trace` back."""

    def __init__(
        self, binary: Path, run: Callable[..., subprocess.CompletedProcess[str]] = run_group
    ) -> None:
        self.binary, self._run = binary, run

    def test(
        self, url: str, out: Path, seconds: int, spec: Path = SPEC, width: int = WIDTH
    ) -> tuple[int, str]:
        """(exit code, the tail of its output). 124 when it did not stop in time, 127 when it
        could not start."""
        argv = [str(self.binary), "browser", "test", url, str(spec), "--headless", "--time-limit",
                f"{seconds}s", "--width", str(width), "--output-path", str(out),
                "--output-path-overwrite"]  # fmt: skip
        try:
            p = self._run(argv, capture_output=True, text=True, timeout=seconds + GRACE)
        except subprocess.TimeoutExpired:
            return 124, "bombadil did not stop in time"
        except (OSError, subprocess.SubprocessError) as e:
            return 127, str(e)
        return p.returncode, (p.stdout + p.stderr).strip()[-400:]

    def trace(self, out: Path) -> list[dict[str, Any]] | None:
        """Every state of the trace, in order; None when there is no readable trace."""
        if not out.is_file():
            return None
        try:
            p = self._run([str(self.binary), "trace", str(out), "--json"], capture_output=True,
                          text=True, timeout=GRACE)  # fmt: skip
            if p.returncode != 0:
                return None
            states = [json.loads(ln) for ln in p.stdout.splitlines() if ln.strip()]
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
        return [s for s in states if isinstance(s, dict)]


def _leaf(node: Any) -> dict[str, Any]:
    """The innermost dict of a violation that carries the `condition` (the shape is nested
    `Always.violation.False`; anything else is searched for it)."""
    if isinstance(node, dict):
        if "condition" in node:
            return node
        for v in node.values():
            if found := _leaf(v):
                return found
    return {}


def _first_line(value: Any) -> str:
    """One line of a snapshot value. A list of strings (the exceptions seen) is shown as the first
    line of each, unquoted: JSON quoting would escape the quotes of a message that echoes input."""
    if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
        return " | ".join(_first_line(v) for v in value)[:300]
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
    return text.strip().splitlines()[0][:300] if text.strip() else ""


def terminal_error(states: list[dict[str, Any]]) -> str:
    """How the run ended when Bombadil wrote an error record (`{"error": {"kind", "message"}}`, no
    state) as its last line; '' when it did not."""
    for s in reversed(states):
        if isinstance(err := s.get("error"), dict):
            return f"{err.get('kind') or 'error'}: {err.get('message') or ''}".strip()
    return ""


def visited(states: list[dict[str, Any]]) -> set[str]:
    """The page paths (no origin, no query) the run was on."""
    return {urlsplit(str(((s.get("metadata") or {}).get("state") or {}).get("url") or "")).path
            or "/" for s in states if isinstance(s.get("metadata"), dict)}  # fmt: skip


def violations(states: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per violation per state: {property, path, condition, detail, index}. `path` is
    the page the state was on (origin and query dropped), `detail` the values the failing
    condition saw (the first line of each snapshot), `index` the state's position in the trace."""
    rows = []
    for s in states:
        meta = s.get("metadata") if isinstance(s.get("metadata"), dict) else {}
        where = urlsplit(str((meta.get("state") or {}).get("url") or ""))
        for v in meta.get("violations") or []:
            if not isinstance(v, dict):
                continue
            leaf = _leaf(v.get("violation"))
            detail = "; ".join(
                f"{x.get('name')} = {_first_line(x.get('value'))}"
                for x in leaf.get("snapshots") or []
                if isinstance(x, dict)
            )
            rows.append({"property": str(v.get("name") or "?"), "path": where.path or "/",
                         "condition": str(leaf.get("condition") or ""), "detail": detail,
                         "index": s.get("index")})  # fmt: skip
    return rows
