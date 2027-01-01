"""The Node a repo pins (`.nvmrc`, `.node-version`, else package.json `engines.node`), put first on
a child's PATH from the versions installed on this machine (nvm, fnm, volta, asdf, mise).

Understood: `24`, `v24`, `24.22`, `24.22.3`, `24.x`, `^24`, `~24.1`. Anything else (`lts/*`,
`>=18`, `a || b`) changes nothing. A pinned version that is not installed changes nothing either,
and `missing` says so in one line.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
from collections.abc import Mapping
from pathlib import Path

_SPEC = re.compile(r"^([\^~])?v?(\d+)(?:\.(\d+|x|\*))?(?:\.(\d+|x|\*))?$")
# (the manager's root variable, its default under HOME, its versions folder, bin inside a version)
_MANAGERS = (
    ("NVM_DIR", ".nvm", "versions/node", "bin"),
    ("FNM_DIR", ".local/share/fnm", "node-versions", "installation/bin"),
    ("FNM_DIR", "Library/Application Support/fnm", "node-versions", "installation/bin"),
    ("VOLTA_HOME", ".volta", "tools/image/node", "bin"),
    ("ASDF_DATA_DIR", ".asdf", "installs/nodejs", "bin"),
    ("MISE_DATA_DIR", ".local/share/mise", "installs/node", "bin"),
)


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def pinned(cwd: Path) -> tuple[str, str] | None:
    """(spec, file name) of the pin that holds in `cwd`: looked up to the checkout's root."""
    dirs: list[Path] = []
    for d in (cwd.resolve(), *cwd.resolve().parents):
        dirs.append(d)
        if (d / ".git").exists():
            break
    else:
        dirs = dirs[:1]  # no checkout: a parent's file is not this folder's pin
    for d in dirs:
        for name in (".nvmrc", ".node-version"):
            lines = [ln.split("#")[0].strip() for ln in _read(d / name).splitlines()]
            if spec := next((ln for ln in lines if ln), ""):
                return spec, name
    for d in dirs:
        try:
            spec = json.loads(_read(d / "package.json"))["engines"]["node"]
        except (ValueError, KeyError, TypeError):
            continue
        if isinstance(spec, str) and spec.strip():
            return spec.strip(), "package.json engines"
    return None


def _version(text: str) -> tuple[int, int, int] | None:
    m = re.match(r"^v?(\d+)\.(\d+)\.(\d+)$", text.strip())
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


def _matches(spec: str, v: tuple[int, int, int]) -> bool:
    m = _SPEC.match(spec)
    if not m:
        return False
    want = [None if p in (None, "x", "*") else int(p) for p in m.groups()[1:]]
    if m[1]:  # ^24.1: that major from there on; ~24.1: that minor from there on
        fixed = 1 if m[1] == "^" else 2 if want[1] is not None else 1
        low = tuple(p or 0 for p in want)
        return v[:fixed] == low[:fixed] and v >= low
    return all(w is None or w == have for w, have in zip(want, v, strict=True))


def _bin(spec: str, env: Mapping[str, str]) -> Path | None:
    home = Path(env.get("HOME") or Path.home())
    found: list[tuple[tuple[int, int, int], Path]] = []
    for var, default, versions, inner in _MANAGERS:
        root = Path(env.get(var) or home / default)
        for d in (root / versions).glob("*"):
            v = _version(d.name)
            if v and _matches(spec, v) and (d / inner / "node").is_file():
                found.append((v, d / inner))
    return max(found)[1] if found else None


TURN = "FACTORY_HEAVY_TURN"  # tells a command that it runs inside this turn (`gate_run.inside`)
turn = threading.local()  # `.id`: the turn this thread holds; another thread's child is not in it


def node_env(env: Mapping[str, str], cwd: Path) -> dict[str, str]:
    """`env` with the pinned Node's bin first on PATH; unchanged without a usable pin. Every
    command the engine runs gets its environment here, so it also learns of the thread's turn."""
    out = dict(env) | ({TURN: turn.id} if getattr(turn, "id", "") else {})
    pin = pinned(cwd)
    if pin and (bin_dir := _bin(pin[0], env)):
        path = out.get("PATH", os.defpath).split(os.pathsep)
        if path[0] != str(bin_dir):
            out["PATH"] = os.pathsep.join([str(bin_dir), *(p for p in path if p != str(bin_dir))])
    return out


def missing(env: Mapping[str, str], cwd: Path) -> str:
    """One line when the pinned Node is neither installed nor the `node` on PATH, else ''."""
    pin = pinned(cwd)
    if not pin or not _SPEC.match(pin[0]) or _bin(pin[0], env):
        return ""
    if node := shutil.which("node", path=env.get("PATH")):
        try:
            said = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=10)
            if (v := _version(said.stdout)) and _matches(pin[0], v):
                return ""
        except (OSError, subprocess.SubprocessError):
            pass
    install = re.sub(r"(\.[x*])+$", "", pin[0].lstrip("^~v"))
    return (
        f"repo pins Node {pin[0]} ({pin[1]}); not installed; install with `nvm install {install}`"
    )
