"""The `codex` agent kind: `codex exec --json`, sandboxed. Never a bypass flag."""

from __future__ import annotations

from pathlib import Path

from factory_engine.agents.parse import AgentRun, parse_codex_stream
from factory_engine.config import Role
from factory_engine.node_pin import pinned

SANDBOXES = ("workspace-write", "read-only")


def build_argv(role: Role, cwd: Path, *, sandbox: str, resume: str | None = None) -> list[str]:
    if sandbox not in SANDBOXES:
        raise ValueError(f"codex sandbox must be one of {SANDBOXES}, not {sandbox!r}")
    if resume:  # `codex exec resume` takes neither --sandbox nor -C: the same policy is set by -c
        argv = ["codex", "exec", "resume", resume, "--json", "-c", f'sandbox_mode="{sandbox}"']
    else:
        argv = ["codex", "exec", "--json", "--sandbox", sandbox, "-C", str(cwd)]
    if role.model:
        argv += ["-m", role.model]
    if role.effort:
        argv += ["-c", f'model_reasoning_effort="{role.effort}"']
    if pinned(cwd):  # its login shell would put the machine's default Node back first
        argv += ["-c", "allow_login_shell=false"]
    return [*argv, "-"]  # the prompt comes on stdin


def parse(stdout: str) -> AgentRun:
    return parse_codex_stream(stdout)
