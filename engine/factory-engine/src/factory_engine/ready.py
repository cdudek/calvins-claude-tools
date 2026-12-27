"""One readiness function, run before anything is written: `factory go` runs it before the run
record and the tracker issues exist, and `factory check --ready` runs it before the owner approves.
A problem the planning stage can see should cost nothing, not a paid builder.

It collects every problem and stops at none: the plan and its `preflight` commands, the repo's
config, the base against its remote, the node version, free disk, the tracker, and then (in a cold
worktree of the approved commit) setup, every configured check and the app start.
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from factory_engine.basetip import is_sha
from factory_engine.config import min_free_gib
from factory_engine.stepkit import checks
from factory_engine.stepkit.kit import Kit, RealShell
from factory_engine.stepkit.readiness import (
    Readiness,
    check_readiness,
    effective_setup,
    missing_config,
    plan_problem,
    run_preflight,
)
from factory_engine.trackers import Tracker, TrackerError

GIB = 1024**3


def _free(path: Path) -> int:
    return shutil.disk_usage(path).free


def base_problem(kit: Kit, base: str) -> str:
    """Local `<base>` behind `origin/<base>`, after a fetch; "" when level, ahead, or no remote.
    A base that is a commit has no branch to be behind."""
    if is_sha(base):
        return ""
    run = kit.shell.run
    if run(["git", "remote", "get-url", "origin"], kit.cwd)[0] != 0:
        return ""
    if run(["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{base}"], kit.cwd)[0] != 0:
        return ""
    rc, text = run(["git", "fetch", "--quiet", "origin", base], kit.cwd)
    if rc != 0:
        return f"base: cannot fetch origin/{base}: {text.strip()[-200:]}"
    rc, text = run(["git", "rev-list", "--count", f"{base}..origin/{base}"], kit.cwd)
    behind = int(text.strip()) if rc == 0 and text.strip().isdigit() else 0
    if not behind:
        return ""
    here = run(["git", "branch", "--show-current"], kit.cwd)[1].strip()
    fix = (
        f"git merge --ff-only origin/{base}" if here == base else f"git fetch origin {base}:{base}"
    )
    return (
        f"base: {base} is {behind} commit{'s' * (behind != 1)} behind origin/{base}; "
        f"fast-forward it first: {fix}"
    )


def _wanted_node(root: Path) -> tuple[str, str]:
    """(the version text, the file it came from) of the node version the repo names, or ("", "")."""
    for name in (".nvmrc", ".node-version"):
        f = root / name
        if f.is_file() and (text := f.read_text().strip()):
            return text.splitlines()[0].strip(), name
    pkg = root / "package.json"
    try:
        engines = json.loads(pkg.read_text()).get("engines") if pkg.is_file() else None
        want = engines.get("node") if isinstance(engines, dict) else None
    except ValueError:
        want = None
    return (str(want).strip(), "package.json engines.node") if want else ("", "")


def node_problem(kit: Kit) -> str:
    """The `node` on the PATH the run will use against the repo's named major version, or ""."""
    want, source = _wanted_node(kit.cwd)
    m = re.search(r"\d+", want)
    if not m:  # `lts/*`, `node` and the like name no version to compare
        return ""
    major = int(m.group())
    rc, text = kit.shell.run(["node", "--version"], kit.cwd)
    got = re.search(r"\d+", text) if rc == 0 else None
    if not got:
        return f"node: {source} wants {want} and no `node` runs on the PATH; put node {major} on it"
    have = int(got.group())
    ok = have >= major if want.lstrip().startswith(">=") else have == major
    if ok:
        return ""
    return (
        f"node: {source} wants {want} and the PATH has {text.strip()}; put node {major} first on "
        f"PATH (nvm use {major}, or fnm use) and run this again"
    )


def disk_problem(repo: Path, free_bytes: Callable[[Path], int]) -> str:
    need = min_free_gib(repo)
    free = free_bytes(repo) / GIB
    if free >= need:
        return ""
    return (
        f"disk: {free:.1f} GiB free where the repo lives, {need:g} GiB needed; free some space "
        "(`minFreeGiB` in .factory/factory.yaml sets the floor)"
    )


def run(
    repo: Path,
    plan: dict[str, Any],
    block: dict[str, Any],
    tracker: Tracker | None = None,
    free_bytes: Callable[[Path], int] | None = None,
    kit: Kit | None = None,
) -> Readiness:
    """Every problem with this plan on this machine, `failures` empty when GO may write."""
    free_bytes = free_bytes or _free  # looked up per call, so tests can stand in for the disk
    kit = kit or Kit(None, repo, RealShell())  # type: ignore[arg-type]  # no change port is read
    res = Readiness()
    change = dict(plan.get("change") or {})
    base = str(block.get("base") or "main")
    reachable = not (why := plan_problem(kit, change, base))
    if why:
        res.failures.append(f"plan: {why}")
    if why := checks.missing(repo):
        res.failures.append(why)
    setup, start, health = (str(plan.get(k) or block.get(k) or "") for k in
                            ("setup", "start", "health"))  # fmt: skip
    milestones = list(plan.get("milestones") or [])
    res.failures += missing_config(repo, setup, start, health, milestones)
    res.failures += run_preflight(list(block.get("preflight") or []), repo).failures
    for found in (base_problem(kit, base), node_problem(kit), disk_problem(repo, free_bytes)):
        if found:
            res.failures.append(found)
    if tracker is not None:
        try:
            tracker.probe()
        except TrackerError as e:
            res.failures.append(f"tracker: {e}")
    if reachable:
        cold = check_readiness(
            kit, str(change.get("approved") or ""), effective_setup(setup, repo), start, health,
            milestones, known_red=checks.known_red(repo, block),
        )  # fmt: skip
        res.failures += cold.failures
        res.notes += cold.notes
    return res
