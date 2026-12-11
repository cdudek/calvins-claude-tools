"""Builds 1.x scenarios from real git fixtures, and runs the 2.0 flow over the same state.

The fixtures come from the 1.x test helpers (`milestone_repo`, `ok`, `pw`, `report`, `gated`, ...
in test_task_step.py), so the repo states are made by the real 1.x commands. `one_x_next` asks the
real `task-step.py done` what to do; `two_x_station` walks the real milestone flow over the same
repo and reports the station it stops at.

The 2.0 side is a shadow: the deterministic steps run for real (the gate, the ship policy) through
the step modules; a step that needs an agent answers from the 1.x ledger (what was built, which
requirements have a verifier row at this code) or, when there is no such evidence, is the station
the flow stops at. Steps that act (integrate, refresh, drop, release) are stations: never run.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from factory_engine.events import EventLog
from factory_engine.executor import Executor
from factory_engine.legacy import Legacy
from factory_engine.loader import SHIPPED, load_merged, load_stepdefs
from factory_engine.ports import PendingJob, Ports, Result, StepCall
from factory_engine.stepkit import gate, receipts, simple
from factory_engine.stepkit.kit import Kit
from factory_engine.store import MemoryStore

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "plugins" / "factory" / "skills" / "run" / "scripts"
AVAILABLE = (SCRIPTS / "task-step.py").is_file() and (SCRIPTS / "test_task_step.py").is_file()


def load_1x() -> Any:
    """The 1.x test helpers, with the environment their conftest.py sets (no waits, no lead)."""
    os.environ.setdefault("FACTORY_WAIT_POLL", "0")
    os.environ.setdefault("FACTORY_HOME", "/nonexistent-factory-home")
    os.environ.setdefault(
        "FACTORY_HEAVY_LOCK", os.path.join(tempfile.mkdtemp(prefix="factory-heavy-"), "heavy.lock")
    )
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    return importlib.import_module("test_task_step")


class Scenario:
    def __init__(self, T: Any, repo: Path, sha: str, plan: dict[str, Any]) -> None:
        self.T, self.repo, self.sha, self.plan = T, repo, sha, plan

    def ok(self, cmd: str, *args: str) -> tuple[int, str]:
        return self.T.ok(self.repo, self.sha, cmd, *args)

    def pw(self, cmd: str, *args: str) -> tuple[int, str]:
        return self.T.pw(self.repo, self.sha, cmd, *args)

    def recs(self) -> list[dict[str, Any]]:
        return list(self.T.ledger_recs(self.repo))

    def build(self, task: str, path: str) -> None:
        wt = self.repo / ".worktrees" / f"{self.T.SLUG}-M1-{task}"
        self.ok("start", task)
        self.T.build(wt, path)
        assert self.ok("finish", task)[0] == 0

    def report(self, rows: list[tuple[str, str]], name: str = "report.md") -> str:
        rev = self.T.git(self.repo, "rev-parse", "HEAD")
        body = "\n".join(
            f"{r} | e | o | {x} | cmd {rev}" + (" | gap" if x == "FAIL" else "") for r, x in rows
        )
        verdict = "FAIL" if any(x == "FAIL" for _, x in rows) else "PASS"
        (self.repo / name).write_text(f"{body}\nTested revision: {rev}\nVERDICT: {verdict}\n")
        return name


def scenario(
    T: Any,
    tmp: Path,
    plan: dict[str, Any] | None = None,
    integration: bool = False,
    extra: dict[str, str] | None = None,
) -> Scenario:
    plan = json.loads(json.dumps(plan or T.PLAN))
    if integration:
        plan["integration"] = "integration/x"
    repo, sha = T.milestone_repo(tmp, plan, extra)
    if integration:
        T.git(repo, "push", "-q", "origin", "main:refs/heads/integration/x")
    sc = Scenario(T, repo, sha, plan)
    assert sc.ok("target")[0] == 0
    return sc


# ---- what 1.x says ----


def one_x_next(sc: Scenario) -> tuple[str, str]:
    """(kind, output): the station `done` names. `kind` is the task-step command of its NEXT line
    (`gate`, `release-merge`, `drop`...), `build` for a runnable task, `PARKED` or `SHIPPED`."""
    code, out = sc.pw("done")
    if "DONE PARKED" in out or "DONE SHIPPED" in out:  # a parked run may still print a FIX line
        return ("PARKED" if "DONE PARKED" in out else "SHIPPED"), out
    nxt = next((ln for ln in out.splitlines() if ln.startswith("NEXT:")), "")
    if m := re.search(r"task-step\.py (\S+)", nxt):
        return m.group(1), out
    if m := re.match(r"NEXT: \w+ (build|repair)\b", nxt):
        return m.group(1), out
    for word in ("PARKED", "SHIPPED"):
        if f"DONE {word}" in out:
            return word, out
    return "?", out


def run_1x(sc: Scenario, next_line: str) -> tuple[int, str]:
    """Do what a NEXT line says, the way the coordinator would."""
    cmd = re.sub(r"^NEXT: \w+ ", "", next_line).replace(
        "python3 .factory/task-step.py", f"{sys.executable} {SCRIPTS / 'task-step.py'}"
    )
    p = subprocess.run(cmd, shell=True, cwd=sc.repo, capture_output=True, text=True)
    return p.returncode, p.stdout


# ---- what 2.0 does ----


class Stop(Exception):
    """The flow reached a step that needs an agent or acts: that step is the next station."""

    def __init__(self, step: str) -> None:
        super().__init__(step)
        self.step = step


class Shadow:
    """All four ports at once. See the module docstring."""

    def __init__(self, sc: Scenario, milestone: dict[str, Any], verify_gaps: int = 0) -> None:
        self.sc, self.m = sc, milestone
        self.gaps = verify_gaps
        self.legacy = Legacy(
            repo=sc.repo, plan_path=sc.T.P, approved=sc.sha, scripts=SCRIPTS, slug=sc.T.SLUG,
            env=dict(os.environ),
        )  # fmt: skip
        self.kit = Kit(legacy=self.legacy, cwd=sc.repo)
        self.verifies = 0
        self.outcome: dict[str, str] = {}
        self.ports = Ports(agent=self, script=self, shell=self, native=self)

    def run(self, call: StepCall) -> Result:
        sid = call.step
        if call.phase == "eval":
            if sid in self.outcome:
                return Result(outcome=self.outcome[sid])
            return self.real(call)
        if call.phase == "prepare":
            return Result(output={}, log="prepared")
        if call.name.startswith(("gate-suites/", "gate-receipt/", "ship-policy/")):
            return self.real(call)
        self.outcome[sid] = self.evidence(call)
        out = {
            "verdict": "PASS",
            "testedRevision": "x",
            "holdoutDigest": "none",
            "requirements": [],
        }
        return Result(output=out, log=f"shadow: {self.outcome[sid]}")

    def real(self, call: StepCall) -> Result:
        doc = {"inputs": call.inputs, "output": call.output}
        fns = {
            "gate-suites/run.py": gate.suites_run, "gate-suites/eval.py": gate.suites_eval,
            "gate-receipt/run.py": gate.receipt_run, "gate-receipt/eval.py": gate.receipt_eval,
            "ship-policy/run.py": simple.ship_policy_run, "ship-policy/eval.py": simple.ship_policy_eval,
        }  # fmt: skip
        out = fns[call.name](doc, self.kit)
        pend = out.get("pending")
        return Result(
            output=out.get("output"), outcome=out.get("outcome"), log=str(out.get("log", "")),
            pending=PendingJob(pend["id"], pend["deadline"]) if pend else None,
        )  # fmt: skip

    def evidence(self, call: StepCall) -> str:
        sid, recs, m = call.step, self.sc.recs(), self.m
        outs = [receipts.outcome(recs, m["id"], t["id"]) for t in m["tasks"]]
        code = self.legacy.code_sha("HEAD", self.sc.repo) or ""
        if (
            sid == "build"
            and all(o in receipts.SETTLED for o in outs)
            and any(o in receipts.KEPT for o in outs)
        ):
            return "partial" if "dropped" in outs else "done"
        if sid == "verify":
            self.verifies += 1
            if self.gaps:
                if self.verifies <= self.gaps:
                    return "gap"
            elif all(
                receipts.verified(recs, r, code, None) for r in receipts.kept_requirements(recs, m)
            ):
                return "passed"
        if sid == "fix-gap":
            return "done"
        if sid == "integrate" and self.moved():
            return "moved"
        raise Stop(sid)

    def moved(self) -> bool:
        tip = self.sc.T.git(self.sc.repo, "rev-parse", "--verify", "--quiet",
                            f"refs/factory/{self.sc.T.SLUG}/integration")  # fmt: skip
        if not tip:
            return False
        r = subprocess.run(
            ["git", "-C", str(self.sc.repo), "merge-base", "--is-ancestor", tip, "HEAD"]
        )
        return r.returncode != 0


def two_x_station(sc: Scenario, **kw: Any) -> str:
    """The station the 2.0 milestone flow stops at on this repo, `release:harden` when the milestone
    flow itself finishes (the change flow goes on to the release flow)."""
    m = next(x for x in sc.plan["milestones"] if x["id"] == "M1")
    plan = {
        "legacy": {"planPath": sc.T.P, "approved": sc.sha, "scripts": str(SCRIPTS), "slug": sc.T.SLUG},
        "securityRounds": 2, "gapRounds": sc.plan.get("gapRounds", 3), "uxCommands": [],
        "milestone": {"ui": False, **m}, "milestones": sc.plan["milestones"],
        "requirements": sc.plan["requirements"],
        "shipping": {"integration": sc.plan.get("integration"), "spend": "none", "base": "main"},
    }  # fmt: skip
    flow = load_merged(SHIPPED / "flows" / "milestone.yaml")[0]
    shadow = Shadow(sc, plan["milestone"], **kw)
    ex = Executor(flow, load_stepdefs(SHIPPED / "steps"), MemoryStore(), shadow.ports, EventLog())
    ex.start(plan)
    try:
        rec = ex.run()
    except Stop as stop:
        return stop.step
    return "release:harden" if rec.status == "done" else f"{rec.status}:{rec.reason}"
