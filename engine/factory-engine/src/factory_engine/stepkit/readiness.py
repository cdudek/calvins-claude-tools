"""Repo readiness (L7): before any build, prove the toolchain in a fresh disposable checkout of
the approved commit. Three pieces, each named by the plan or the repo, never by a stack:

1. the plan's `setup` command;
2. starting the app, when the plan (`start`, `health`) or `.factory/factory.yaml` names a start
   command and a health URL;
3. one test: the repo's first configured check (`scripts/ci-local --cheap` by default), else the
   first task's `check`.

Each failing piece is one line naming the missing tool or command and the tail of its output. A
repo with no toolchain yet (the plan's setup is a no-op: a first milestone that creates it from
nothing, see the plan's `if [ -f ... ]` guard) skips pieces 2 and 3 and says so. The checkout is
created here and only a checkout created here is removed.

The preflight step also lives here: the approved plan must be usable (`plan_problem`) and its
`preflight` commands must pass (`run_preflight`) before the readiness pieces run.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from factory_engine.scrub import scrub_env
from factory_engine.stepkit import checks
from factory_engine.stepkit.adr import _BLOCK
from factory_engine.stepkit.kit import Kit

HEALTH_TIMEOUT = 60.0
_MISSING = re.compile(r"(\S+): (?:command )?not found")


@dataclass
class Readiness:
    failures: list[str] = field(default_factory=list)  # one line per failing piece
    notes: list[str] = field(default_factory=list)  # what ran, what was skipped and why

    @property
    def ok(self) -> bool:
        return not self.failures


def _tail(text: str, n: int = 6) -> str:
    return " | ".join(ln.strip() for ln in text.strip().splitlines()[-n:]) or "no output"


def _line(piece: str, cmd: str, rc: int, text: str) -> str:
    miss = _MISSING.findall(text)
    what = f" (missing tool: {miss[-1]})" if rc == 127 and miss else ""
    return f"{piece}: `{cmd}` exit {rc}{what}: {_tail(text)}"


def _repo_config(root: Path) -> dict[str, Any]:
    file = root / ".factory" / "factory.yaml"
    raw = yaml.safe_load(file.read_text()) if file.is_file() else None
    return raw if isinstance(raw, dict) else {}


def _state(kit: Kit, wt: Path) -> str:
    return kit.shell.run(["git", "status", "--porcelain", "--ignored"], wt)[1]


def _start_app(start: str, health: str, wt: Path, timeout: float) -> str:
    """Start the app, wait for the health URL, stop it. Returns a failure line or ''."""
    with tempfile.TemporaryFile("w+") as out:
        proc = subprocess.Popen(
            ["bash", "-c", start], cwd=wt, stdout=out, stderr=subprocess.STDOUT,
            start_new_session=True,
        )  # fmt: skip
        try:
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                if (rc := proc.poll()) is not None:
                    out.seek(0)
                    return _line("start", start, rc, out.read())
                try:
                    with urllib.request.urlopen(health, timeout=2) as r:  # noqa: S310
                        if r.status < 500:
                            return ""
                except OSError:
                    time.sleep(0.2)
            out.seek(0)
            return (
                f"start: `{start}` did not answer {health} in {timeout:.0f} s: {_tail(out.read())}"
            )
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(10)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)


def first_check(root: Path, milestones: list[dict[str, Any]]) -> str:
    """The cheapest proof the repo names: its first configured check, else the first task's."""
    if configured := checks.configured(root):
        return str(configured[0]["command"])
    for m in milestones:
        for t in m.get("tasks") or []:
            if isinstance(t, dict) and t.get("check"):
                return str(t["check"])
    return ""


def check_readiness(
    kit: Kit,
    approved: str,
    setup: str = "",
    start: str = "",
    health: str = "",
    milestones: list[dict[str, Any]] | None = None,
    health_timeout: float = HEALTH_TIMEOUT,
) -> Readiness:
    res = Readiness()
    cfg = _repo_config(kit.cwd)
    start = start or str(cfg.get("start") or "")
    health = health or str(cfg.get("health") or "")
    test = first_check(kit.cwd, milestones or [])
    if not (setup or (start and health) or test):
        res.notes.append("readiness: nothing to prove (no setup, start or check named)")
        return res
    wt = Path(tempfile.mkdtemp(prefix="factory-ready-"))
    added, why = kit.shell.run(["git", "worktree", "add", "--detach", str(wt), approved], kit.cwd)
    if added != 0:
        shutil.rmtree(wt, ignore_errors=True)  # ours: mkdtemp made it
        res.failures.append(f"checkout: no fresh worktree of {approved[:12]}: {_tail(why)}")
        return res
    try:
        before = _state(kit, wt)
        if setup:
            rc, text = kit.shell.run(["bash", "-c", setup], wt)
            if rc != 0:
                res.failures.append(_line("setup", setup, rc, text))
                return res
            res.notes.append(f"setup ok: `{setup}`")
            if _state(kit, wt) == before:  # the plan's own guard skipped it: nothing to install
                res.notes.append(
                    "no toolchain in the repo yet (setup changed nothing): "
                    "app start and test skipped"
                )
                return res
        if start and health:
            if line := _start_app(start, health, wt, health_timeout):
                res.failures.append(line)
            else:
                res.notes.append(f"app ok: `{start}` answered {health}")
        else:
            res.notes.append("app start skipped: no start command and health URL named")
        if test:
            rc, text = kit.shell.run(["bash", "-c", test], wt)
            if rc != 0:
                res.failures.append(_line("test", test, rc, text))
            else:
                res.notes.append(f"test ok: `{test}`")
        else:
            res.notes.append("test skipped: no check configured")
    finally:
        kit.shell.run(["git", "worktree", "remove", "--force", str(wt)], kit.cwd)
        shutil.rmtree(wt, ignore_errors=True)
    return res


# ---- the approved plan and its preflight commands ----


def plan_block(kit: Kit, change: dict[str, Any]) -> dict[str, Any]:
    """The json block of the plan at the approved commit; {} when it cannot be read."""
    rc, text = kit.shell.run(
        ["git", "show", f"{change.get('approved')}:{change.get('planPath')}"], kit.cwd
    )
    m = _BLOCK.search(text) if rc == 0 else None
    try:
        block = json.loads(m.group(1)) if m else {}
    except ValueError:
        return {}
    return block if isinstance(block, dict) else {}


def plan_problem(kit: Kit, change: dict[str, Any], base: str) -> str:
    """Why the approved plan cannot be used, or ''. The plan must exist at the approved commit and
    that commit must be reachable from this checkout, the base or the plan branch
    (`plan/<slug>`, which `factory plan` creates and which is not merged yet). Branch names carry
    no other meaning: a plan on any branch the run can see is the owner's approved plan."""
    approved, path, slug = (str(change.get(k) or "") for k in ("approved", "planPath", "slug"))
    if kit.shell.run(
        ["git", "rev-parse", "--verify", "--quiet", f"{approved}^{{commit}}"], kit.cwd
    )[0]:
        return f"approved {approved[:12]} is not a commit in this repo"
    if kit.shell.run(["git", "cat-file", "-e", f"{approved}:{path}"], kit.cwd)[0]:
        return f"{path} does not exist at approved {approved[:12]}"
    for ref in ("HEAD", base, f"origin/{base}", f"plan/{slug}"):
        if kit.shell.run(["git", "merge-base", "--is-ancestor", approved, ref], kit.cwd)[0] == 0:
            return ""
    return (
        f"approved {approved[:12]} is on no branch this run can reach: not on HEAD, {base} or "
        f"plan/{slug}"
    )


@dataclass
class Preflight:
    failures: list[str] = field(default_factory=list)  # entries the build needs: the run stops
    items: list[dict[str, Any]] = field(default_factory=list)  # entries only later work needs
    passed: int = 0


def run_preflight(entries: list[Any], cwd: Path) -> Preflight:
    """Run the plan's `preflight` entries from the repo root, production credentials scrubbed. An
    entry is a command, or {cmd, neededBy}: a failure holds back what `neededBy` names (default
    `build`, which stops the run); one that only later tasks, verify or release need becomes a
    `credential` item and the rest of the run goes on."""
    res = Preflight()
    for e in entries:
        cmd, needed = (
            (e, ["build"]) if isinstance(e, str) else (e["cmd"], e.get("neededBy") or ["build"])
        )
        try:
            p = subprocess.run(
                ["/bin/sh", "-c", cmd], cwd=cwd, env=scrub_env(os.environ, cwd),
                capture_output=True, text=True, timeout=300,
            )  # fmt: skip
            rc, text = p.returncode, p.stdout + p.stderr
        except (OSError, subprocess.SubprocessError) as err:
            rc, text = 127, str(err)
        if rc == 0:
            res.passed += 1
            continue
        line = f"preflight: `{cmd}` exit {rc}: {_tail(text)}"
        if "build" in needed:
            res.failures.append(line)
        else:
            reason = f"`{cmd}` fails; it holds back {', '.join(needed)}"
            res.items.append({"kind": "credential", "reason": reason, "neededBy": needed})
    return res
