"""Repo readiness (L7): before any build, prove the toolchain in a fresh disposable checkout of
the approved commit. Three pieces, each named by the plan or the repo, never by a stack:

1. the plan's `setup` command;
2. one test: the repo's first configured check (`scripts/ci-local --cheap` by default), else the
   first task's `check`;
3. starting the app, when the plan (`start`, `health`) or `.factory/factory.yaml` names a start
   command and a health URL.

The test runs before the app: a dev server may rewrite tracked files (`next dev` appends its agent
rules to AGENTS.md), and a check that refuses a dirty tree would then fail the approved commit.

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
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from factory_engine.light import detect_setup
from factory_engine.scrub import scrub_env
from factory_engine.stepkit import app, checks
from factory_engine.stepkit.adr import _BLOCK
from factory_engine.stepkit.kit import Kit

HEALTH_TIMEOUT = 60.0


@dataclass
class Readiness:
    failures: list[str] = field(default_factory=list)  # one line per failing piece
    notes: list[str] = field(default_factory=list)  # what ran, what was skipped and why

    @property
    def ok(self) -> bool:
        return not self.failures


def _state(kit: Kit, wt: Path) -> str:
    return kit.shell.run(["git", "status", "--porcelain", "--ignored"], wt)[1]


def _start_app(start: str, health: str, wt: Path, timeout: float) -> str:
    """Start the app, wait for the health URL, stop it. Returns a failure line or ''."""
    with tempfile.TemporaryDirectory() as tmp:
        got = app.launch(wt, start, health, timeout, Path(tmp) / "app.log")
        if isinstance(got, app.App):
            app.stop(got.pid)
        return got if isinstance(got, str) else ""


def first_check(root: Path, milestones: list[dict[str, Any]]) -> str:
    """The cheapest proof the repo names: its first configured check, else the first task's."""
    if configured := checks.configured(root):
        return str(configured[0]["command"])
    for m in milestones:
        for t in m.get("tasks") or []:
            # `none: ...` is the light stub's placeholder: the builder names the check later
            if isinstance(t, dict) and t.get("check") and not str(t["check"]).startswith("none"):
                return str(t["check"])
    return ""


def effective_setup(setup: str, root: Path) -> str:
    """The plan's setup, else the repo profile's, else the install command its lockfile implies."""
    return setup or str(app.repo_config(root).get("setup") or "") or detect_setup(root) or ""


def missing_config(
    root: Path, setup: str, start: str, health: str, milestones: list[dict[str, Any]]
) -> list[str]:
    """One line per thing the run needs and cannot find or detect, saying what to set in
    `.factory/factory.yaml`. Checked before any agent runs: a build with no dependencies, no
    check or no app to start would only fail later, and louder."""
    out = []
    if not effective_setup(setup, root):
        out.append(
            "setup: no install command in the plan or .factory/factory.yaml and no lockfile "
            'found; set `setup:` (`setup: "true"` when there is nothing to install)'
        )
    if not first_check(root, milestones) and not checks.opt_out(root):
        out.append(
            "check: no check command in .factory/factory.yaml, no scripts/ci-local and no task "
            "check; set `checks: [{command: ...}]` (`checks: []` with a `checks_reason` opts out)"
        )
    if any(m.get("ui") for m in milestones) and not start.strip().lower().startswith("none:"):
        got_start, got_health = app.named(start, health, root)
        for name, value in (("start", got_start), ("health", got_health)):
            if not value:
                out.append(
                    f"{name}: a UI milestone needs the app running and no {name} is named in the "
                    f"plan or .factory/factory.yaml; set `{name}:` (the plan's `start: none: "
                    "<reason>` says the repo has no app)"
                )
    return out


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
    start, health = app.named(start, health, kit.cwd)
    test = first_check(kit.cwd, milestones or [])
    if not (setup or (start and health) or test):
        res.notes.append("readiness: nothing to prove (no setup, start or check named)")
        return res
    wt = Path(tempfile.mkdtemp(prefix="factory-ready-"))
    added, why = kit.shell.run(["git", "worktree", "add", "--detach", str(wt), approved], kit.cwd)
    if added != 0:
        shutil.rmtree(wt, ignore_errors=True)  # ours: mkdtemp made it
        res.failures.append(f"checkout: no fresh worktree of {approved[:12]}: {app.tail(why)}")
        return res
    try:
        before = _state(kit, wt)
        if setup:
            rc, text = kit.shell.run(["bash", "-c", setup], wt)
            if rc != 0:
                res.failures.append(app.failure("setup", setup, rc, text))
                return res
            res.notes.append(f"setup ok: `{setup}`")
            if _state(kit, wt) == before:  # the plan's own guard skipped it: nothing to install
                res.notes.append(
                    "no toolchain in the repo yet (setup changed nothing): "
                    "app start and test skipped"
                )
                return res
        if test:  # before the app: what the app writes is not the approved commit
            rc, text = kit.shell.run(["bash", "-c", test], wt)
            if rc != 0:
                res.failures.append(app.failure("test", test, rc, text))
            else:
                res.notes.append(f"test ok: `{test}`")
        else:
            res.notes.append("test skipped: no check configured")
        if start and health:
            if line := _start_app(start, health, wt, health_timeout):
                res.failures.append(line)
            else:
                res.notes.append(f"app ok: `{start}` answered {health}")
        else:
            res.notes.append("app start skipped: no start command and health URL named")
    finally:
        kit.shell.run(["git", "worktree", "remove", "--force", str(wt)], kit.cwd)
        shutil.rmtree(wt, ignore_errors=True)
    return res


# ---- readiness proved early: the plan runs it beside the design step ----


def _marker(kit: Kit, slug: str) -> Path | None:
    """Where the early result is kept: inside the repo's git dir, so no checkout sees it."""
    rc, out = kit.shell.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            kit.cwd)  # fmt: skip
    return Path(out.strip()) / f"factory-ready-{slug}.json" if rc == 0 and out.strip() else None


def remember(kit: Kit, slug: str, base: str, setup: str, start: str, health: str,
             res: Readiness) -> None:  # fmt: skip
    """Keep a passing readiness of commit `base` (the plan runs it while the design step writes
    documents). A failing one is never kept: preflight runs it again and says why."""
    if (file := _marker(kit, slug)) and res.ok:
        file.write_text(json.dumps({"base": base, "setup": setup, "start": start, "health": health,
                                    "notes": res.notes}))  # fmt: skip


def reuse(
    kit: Kit, change: dict[str, Any], setup: str, start: str, health: str
) -> Readiness | None:
    """The early result when it still holds: same setup, start and health, and the approved commit
    differs from the one proved only by files that are not code (the design's documents)."""
    file = _marker(kit, str(change.get("slug") or ""))
    try:
        kept = json.loads(file.read_text()) if file and file.is_file() else {}
    except ValueError:
        return None
    if not kept or (kept.get("setup"), kept.get("start"), kept.get("health")) != (
        setup,
        start,
        health,
    ):
        return None
    rc, out = kit.shell.run(["git", "diff", "--name-only", str(kept.get("base")),
                             str(change.get("approved"))], kit.cwd)  # fmt: skip
    if rc != 0 or any(checks.is_code(p) for p in out.split()):
        return None
    return Readiness(
        notes=[*kept.get("notes", []), f"proved on {str(kept['base'])[:12]} while the design ran"]
    )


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
        line = f"preflight: `{cmd}` exit {rc}: {app.tail(text)}"
        if "build" in needed:
            res.failures.append(line)
        else:
            reason = f"`{cmd}` fails; it holds back {', '.join(needed)}"
            res.items.append({"kind": "credential", "reason": reason, "neededBy": needed})
    return res
