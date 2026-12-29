"""Script and shell steps: JSON on stdin, JSON on stdout, run in the worktree, scrubbed env.

A script step runs `python3 <file>`, a shell step `bash -c <command>`. The same ports answer the
prepare and eval phases of any step. The stdin document is `{step, phase, visit, iteration,
role, inputs, output, feedback}`. The stdout JSON object is the step's `output`, unless it holds
`output`, `outcome`, `retry`, `log` or `commits`: then it is a result, field for field.
"""

from __future__ import annotations

import json
import sys
from typing import Any

from factory_engine.agents.proc import run_child
from factory_engine.context import RunContext, token_hash
from factory_engine.gate_run import WAITS
from factory_engine.ports import PendingJob, Result, StepCall
from factory_engine.scrub import scrubbed

_CONTROL = {"output", "outcome", "retry", "log", "commits", "pending", "items"}


def parse_stdout(stdout: str) -> Result | None:
    try:
        obj = json.loads(stdout)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    if not _CONTROL & set(obj):
        return Result(output=obj)
    if obj.get("skip") is True:  # a prepare skip: the executor reads `skip` and `output` from it
        oc = obj.get("outcome")
        return Result(output=obj, outcome=oc if isinstance(oc, str) else None,
                      log=str(obj.get("log", "")))  # fmt: skip
    out = obj.get("output")
    pend = obj.get("pending")
    job = (
        PendingJob(str(pend["id"]), float(pend["deadline"]))
        if isinstance(pend, dict) and "id" in pend and "deadline" in pend
        else None
    )
    items = obj.get("items")
    return Result(
        items=[i for i in items if isinstance(i, dict)] if isinstance(items, list) else [],
        pending=job,
        output=out if isinstance(out, dict) else None,
        outcome=obj["outcome"] if isinstance(obj.get("outcome"), str) else None,
        retry=bool(obj.get("retry")),
        log=str(obj.get("log", "")),
        commits=[c for c in obj.get("commits", []) if isinstance(c, str)],
    )


def argv_for(ctx: RunContext, call: StepCall, kind: str) -> list[str] | str:
    """The command line, or a one-line error when a script file cannot be found."""
    if kind == "shell" and call.phase == "run":
        return ["bash", "-c", call.name]
    path = ctx.find(call.name) or (ctx.cwd / call.name if (ctx.cwd / call.name).is_file() else None)
    return (
        [sys.executable, str(path)]
        if path
        else f"script `{call.name}` not found in the step folders"
    )


class CommandPort:
    def __init__(self, ctx: RunContext, kind: str) -> None:
        self.ctx, self.kind = ctx, kind

    def holdouts_env(self) -> dict[str, str]:
        """A code step digests the folder a verifier is given, not the default store. Code only:
        no agent child ever gets this path."""
        return {"FACTORY_HOLDOUTS": str(self.ctx.holdouts)} if self.ctx.holdouts else {}

    def run(self, call: StepCall) -> Result:
        argv = argv_for(self.ctx, call, self.kind)
        if isinstance(argv, str):
            return Result(log=argv)
        doc: dict[str, Any] = {
            "step": call.step, "phase": call.phase, "visit": call.visit,
            "iteration": call.iteration, "role": call.role, "inputs": call.inputs,
            "output": call.output, "feedback": call.feedback, "run": self.ctx.run_id,
            "driver": token_hash(self.ctx.token)[:12],
        }  # fmt: skip
        role = self.ctx.role(call.role)
        log = self.ctx.log_path(call)
        waits = log.with_suffix(".waits")
        with scrubbed(self.ctx.base_env, self.ctx.cwd) as env:
            res = run_child(
                argv, stdin=json.dumps(doc), cwd=self.ctx.cwd,
                env=self.ctx.child_env(env, call) | self.holdouts_env() | {WAITS: str(waits)},
                log_path=log, waits=waits,
                idle=role.deadline,  # a script prints once, at the end: only its deadline applies
                deadline=role.deadline,
            )  # fmt: skip
        if res.timeout or res.error or res.code is None:
            return Result(log=res.error or f"killed after the {res.timeout} timeout")
        parsed = parse_stdout(res.stdout)
        tail = (res.stderr or res.stdout)[-2000:]
        if parsed is None:
            return Result(log=f"exit {res.code}, stdout is not a JSON object\n{tail}")
        if res.code != 0 and parsed.outcome is None:  # a failed script names no result
            return Result(log=f"exit {res.code}\n{tail}")
        parsed.log = parsed.log or tail
        return parsed
