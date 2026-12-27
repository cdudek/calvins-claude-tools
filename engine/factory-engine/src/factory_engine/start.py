"""Starting a run without the owner at a terminal: a dry preflight, then `factory run <issue>`
detached with its output in `.factory/logs/run-<issue>.log`. Used by `factory go` (approval starts
the run) and by `factory watch --all` (a `factory:ready` label starts it)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

from factory_engine.record import RunRecord
from factory_engine.runs import find_run
from factory_engine.stepkit import checks
from factory_engine.stepkit.kit import Kit
from factory_engine.stepkit.readiness import (
    missing_config,
    plan_block,
    plan_problem,
    run_preflight,
)

STARTED, RUNNING, REFUSED = "started", "running", "refused"


def preflight_problem(repo: Path, rec: RunRecord) -> str:
    """Why the run's own preflight would fail, or "". Reads and runs the plan's `preflight`
    commands; builds nothing and writes no state."""
    change = dict(rec.plan.get("change") or {})
    kit = Kit(None, repo)  # type: ignore[arg-type]  # the shell and cwd are all these read
    block = plan_block(kit, change)
    if why := plan_problem(kit, change, str(block.get("base") or "main")):
        return why
    if why := checks.missing(repo):
        return why
    setup, start, health = (str(rec.plan.get(k) or block.get(k) or "") for k in
                            ("setup", "start", "health"))  # fmt: skip
    if lines := missing_config(repo, setup, start, health, list(rec.plan.get("milestones") or [])):
        return "; ".join(lines)
    return "; ".join(run_preflight(list(block.get("preflight") or []), repo).failures)


def start_run(repo: Path, issue: str, *, spawn: Any = subprocess.Popen) -> tuple[str, str, Any]:
    """(STARTED | RUNNING | REFUSED, one line, the process or None). A run that holds its lease is
    never started twice: `factory run` refuses it too, this just says so without a process."""
    from factory_engine.cli_owner import _lease_held  # cli_owner imports cli_go, which imports us

    try:
        run_id, rec = find_run(repo, issue)
    except LookupError as e:
        return REFUSED, str(e), None
    if why := str(rec.issue.get("ended") or ""):
        return REFUSED, f"{run_id} is ended ({why}): not started", None
    if rec.status in ("done", "blocked", "park"):
        return REFUSED, f"{run_id} is {rec.status}: not started", None
    if _lease_held(rec, repo):
        return RUNNING, f"{run_id} is already running (pid {rec.lease.get('pid')})", None
    if why := preflight_problem(repo, rec):
        return REFUSED, f"not started, preflight fails: {why}", None
    logs = repo / ".factory" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    log = logs / f"run-{issue}.log"
    with log.open("ab") as f:
        proc = spawn(
            [sys.executable, "-m", "factory_engine.cli", "run", issue, "--repo", str(repo)],
            stdout=f, stderr=subprocess.STDOUT, start_new_session=True,
        )  # fmt: skip
    return STARTED, f"started {issue}, log {log}; answer questions with /factory:answer", proc
