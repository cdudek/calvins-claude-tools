"""`factory fuzz --ui` (factory 2.5.0): Bombadil drives the PRODUCTION build of a release like a
user, headless, once per start URL, and code turns its trace into findings. Never per PR, never a
merge gate: it runs on a ref the owner names (weekly, or per release).

- Start URLs: `ui.fuzz.paths` of `.factory/factory.yaml`, else the pages the latest runs recorded
  (`<name>.ui.json` states through `uicheck.mobile_states`, minus the paths `mobile.json` found
  absent), else `/`.
- The app: `ui.fuzz.start` / `ui.fuzz.build`, else `build` + `start` of package.json when both
  exist (a production server, never the dev server: its hydration warnings are noise), else the
  plan's `start` and `health`. Dependencies are installed when the checkout has no node_modules.
- Verdict: findings come from the trace even when the exit code was 0. Exit 1, a run that did not
  stop, or a missing trace is `invalid` (never `clean`); exit 2 without a violation in the trace
  is `invalid` too.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from factory_engine.stepkit import app, sandcastle, uicheck, uimeasure, uireplay
from factory_engine.stepkit.bombadil import Bombadil, violations

MAX_URLS = 8
MIN_SECONDS = 10
BUILD_TIMEOUT = 900
INSTALL = {"pnpm": "pnpm install --frozen-lockfile", "yarn": "yarn install --frozen-lockfile",
           "bun": "bun install --frozen-lockfile", "npm": "npm ci"}  # fmt: skip
HEALTH = "http://127.0.0.1:$PORT/"


class UiFuzzError(Exception):
    """The app could not be made ready; the message is one line."""


@dataclass
class UiResult:
    status: str  # clean | findings | invalid
    findings: list[dict[str, Any]] = field(default_factory=list)
    urls: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def settings(repo: Path) -> dict[str, Any]:
    ui = app.repo_config(repo).get("ui")
    got = ui.get("fuzz") if isinstance(ui, dict) else None
    return got if isinstance(got, dict) else {}


def start_paths(repo: Path, cfg: dict[str, Any], home: Path | None = None) -> list[str]:
    """Where each run starts, `/` first; at most MAX_URLS."""
    named = [p for p in cfg.get("paths") or [] if isinstance(p, str) and p.startswith("/")]
    found: set[str] = set()
    if not named:
        base = (home or Path.home()) / ".factory" / "scenarios" / repo.name
        folders = [*repo.glob("changes/*/evidence/shots/*"), *base.glob("*-ui-base")]
        newest = sorted((f for f in folders if f.is_dir()), key=lambda f: f.stat().st_mtime)
        for folder in newest[-5:]:
            gone = {p for p, m in uireplay.load(folder).items() if m.get("absent")}
            found |= set(uicheck.mobile_states(uimeasure.load(folder))) - gone
    return ["/", *sorted((set(named) | found) - {"/"})][:MAX_URLS]


def package_manager(wt: Path) -> str:
    for lock, pm in (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lockb", "bun"),
                     ("bun.lock", "bun")):  # fmt: skip
        if (wt / lock).is_file():
            return pm
    return "npm"


def commands(repo: Path, wt: Path, cfg: dict[str, Any]) -> tuple[list[str], str, str]:
    """(setup commands, start, health) for the production build of checkout `wt`."""
    start, health = app.named("", "", repo)
    health = health or HEALTH
    try:
        scripts = json.loads((wt / "package.json").read_text()).get("scripts") or {}
    except (OSError, ValueError, AttributeError):
        scripts = {}
    pm = package_manager(wt)
    setup = [INSTALL[pm]] * bool(scripts and not (wt / "node_modules").is_dir())
    if cfg.get("start"):
        return [*setup, *[str(cfg["build"])] * bool(cfg.get("build"))], str(cfg["start"]), health
    if "build" in scripts and "start" in scripts:
        return [*setup, f"{pm} run build"], f"{pm} run start", health
    if not start:
        raise UiFuzzError("no app to fuzz: the repo has no package.json build and start, and "
                          "`.factory/factory.yaml` has no `start`")  # fmt: skip
    return [*setup, *[str(cfg["build"])] * bool(cfg.get("build"))], start, health


def _sh(cmd: str, cwd: Path, log: Path) -> str:
    """'' when the command succeeded, else one failure line."""
    log.parent.mkdir(parents=True, exist_ok=True)
    try:
        with log.open("a") as out:
            p = subprocess.run(["bash", "-c", cmd], cwd=cwd, stdout=out, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL, timeout=BUILD_TIMEOUT)  # fmt: skip
    except (OSError, subprocess.SubprocessError) as e:
        return f"`{cmd}`: {e}"
    return "" if p.returncode == 0 else app.failure("setup", cmd, p.returncode, log.read_text())


@contextmanager
def serve(repo: Path, wt: Path, cfg: dict[str, Any], log: Path) -> Iterator[str]:
    """The production app of checkout `wt`, up; yields its origin. Always stopped."""
    setup, start, health = commands(repo, wt, cfg)
    for cmd in setup:
        if why := _sh(cmd, wt, log):
            raise UiFuzzError(why)
    got = app.launch(wt, start, health, app.HEALTH_TIMEOUT, log)
    if isinstance(got, str):
        raise UiFuzzError(got)
    try:
        yield uireplay.origin(got.url)
    finally:
        app.stop(got.pid)


def run(
    repo: Path, wt: Path, minutes: int, out: Path, bomb: Bombadil,
    served: Callable[..., Any] | None = None,
) -> UiResult:  # fmt: skip
    """Fuzz every start URL of checkout `wt` for its share of `minutes`; traces go to `out`."""
    cfg = settings(repo)
    paths = start_paths(repo, cfg)
    seconds = max(MIN_SECONDS, minutes * 60 // len(paths))
    out.mkdir(parents=True, exist_ok=True)
    res = UiResult("clean")
    try:
        with (served or serve)(repo, wt, cfg, out / "app.log") as origin:
            for n, path in enumerate(paths):
                res.urls.append(path)
                one(bomb, origin + path, path, out / f"run-{n}.bin", seconds, res)
    except UiFuzzError as e:
        res.notes.append(str(e))
    res.status = "findings" if res.findings else "invalid" if res.notes else "clean"
    return res


def one(bomb: Bombadil, url: str, path: str, trace: Path, seconds: int, res: UiResult) -> None:
    """Run one URL into `res`: its findings, or the reason the run counts for nothing."""
    code, text = bomb.test(url, trace, seconds)
    states = bomb.trace(trace)
    if states is None:
        res.notes.append(f"{path}: no readable trace (exit {code}): {_tail(text)}")
        return
    rows = violations(states)
    res.findings += sandcastle.from_trace(rows, trace.name)
    if code not in (0, 2):
        res.notes.append(f"{path}: exit {code}, the run is not trusted: {_tail(text)}")
    elif code == 2 and not rows:
        res.notes.append(f"{path}: exit 2 but no violation in the trace")


def _tail(text: str) -> str:
    return re.sub(r"\s+", " ", text)[-160:] or "no output"
