"""The two ways to fill `Ports`: real children for a run, scripted fakes for tests and `walk`.

`dry_run` lists what a flow would start, one entry per flow step at visit 1, without starting
anything and without walking the flow (routing needs outcomes). Secrets never print: the run
token, and the value of any variable whose name says token, secret, key, password or credential.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterable
from typing import Any

from factory_engine.agents.port import AgentRouter, plan
from factory_engine.agents.scripts import CommandPort, argv_for
from factory_engine.context import VERIFIER, RunContext, token_hash
from factory_engine.fakes import ScriptedPorts
from factory_engine.holdouts import mount_path
from factory_engine.ports import Ports, StepCall
from factory_engine.schema import Flow, StepDef
from factory_engine.store import Store

REDACTED = "<redacted>"
_SECRET_NAME = re.compile(r"token|secret|key|passw|credential", re.I)
_ASSIGNED = re.compile(r"(?i)\b([A-Za-z_]*(?:token|secret|key|passw\w*|credential\w*))=(\S+)")
_BEARER = re.compile(r"(?i)(bearer\s+)\S+")


class PortSet:
    @staticmethod
    def real(ctx: RunContext) -> Ports:
        return Ports(
            agent=AgentRouter(ctx),
            script=CommandPort(ctx, "script"),
            shell=CommandPort(ctx, "shell"),
        )

    @staticmethod
    def scripted(script: dict[str, list[Any]]) -> Ports:
        return ScriptedPorts(script).ports


def bind_token(store: Store, ctx: RunContext) -> None:
    """Record the hash of this process's run token. The token itself is never stored: the record
    can be read from every worktree, and the guard only needs the hash to check an identity."""
    h = token_hash(ctx.token)
    store.update(lambda r: setattr(r, "token_hash", h))


def secret_values(ctx: RunContext) -> list[str]:
    values = [ctx.token] + [
        v for k, v in ctx.base_env.items() if _SECRET_NAME.search(k) and len(v) >= 4
    ]
    return sorted(set(values), key=len, reverse=True)


def redact(text: str, secrets: Iterable[str]) -> str:
    for s in secrets:
        text = text.replace(s, REDACTED)
    text = _ASSIGNED.sub(lambda m: f"{m.group(1)}={REDACTED}", text)
    return _BEARER.sub(lambda m: m.group(1) + REDACTED, text)


def dry_run(flow: Flow, defs: dict[str, StepDef], ctx: RunContext) -> list[str]:
    lines: list[str] = []
    secrets = secret_values(ctx)
    for step in flow.steps:
        sd = defs[step.uses]
        kind, name = (sd.run.kind, sd.run.target) if sd.run else ("script", sd.name)
        phases = [("prepare", sd.prepare, "script")] if sd.prepare else []
        phases.append(("run", name, kind))
        if sd.eval:
            phases.append(("eval", sd.eval, "script"))
        for phase, target, how in phases:
            call = StepCall(step.id, phase, target, 1, 1, dict(step.with_), role=step.agent)
            if how == "prompt":
                lines += _agent_lines(ctx, call, secrets)
                continue
            argv = argv_for(ctx, call, how)
            shown = shlex.join(argv) if isinstance(argv, list) else f"<{argv}>"
            lines.append(_line(call, how, "", shown, secrets))
    return lines


def _agent_lines(ctx: RunContext, call: StepCall, secrets: list[str]) -> list[str]:
    found = ctx.find(call.name)
    mount = mount_path(ctx.runs, call.step, 1) if call.role == VERIFIER and ctx.holdouts else None
    p = plan(ctx, call, mount, found.read_text() if found else "")
    env = f" env+=FACTORY_ROLE={VERIFIER} FACTORY_TOKEN={REDACTED}" if p.identity else ""
    note = "" if found else f" <prompt `{call.name}` not found>"
    out = [_line(call, p.kind, env, shlex.join(p.argv) + note, secrets)]
    if p.profile_path is not None:
        out.append(f"    settings: {p.profile_path}")
    return out


def _line(call: StepCall, kind: str, env: str, cmd: str, secrets: list[str]) -> str:
    role = f" [{call.role}]" if call.role else ""
    return redact(f"{call.step} {call.phase}{role} ({kind}){env}: {cmd}", secrets)
