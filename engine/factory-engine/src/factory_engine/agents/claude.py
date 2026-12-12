"""The `claude` agent kind: `claude -p --output-format stream-json --verbose --settings ...`."""

from __future__ import annotations

from pathlib import Path

from factory_engine.agents.parse import AgentRun, parse_claude_stream
from factory_engine.config import Role


def build_argv(role: Role, settings: Path, *, resume: str | None = None) -> list[str]:
    argv = [
        "claude", "-p", "--output-format", "stream-json", "--verbose",
        "--permission-mode", "default", "--settings", str(settings),
        # the owner's user settings (their hooks and command rewriters) stay out of a child
        "--setting-sources", "project,local",
    ]  # fmt: skip
    if role.model:
        argv += ["--model", role.model]
    if role.effort:
        argv += ["--effort", role.effort]
    if resume:
        argv += ["--resume", resume]
    return argv


def fast_ok(role: Role) -> bool:
    """Fast mode only works on Opus and Fable models."""
    return role.fast and any(m in (role.model or "").lower() for m in ("opus", "fable"))


def parse(stdout: str) -> AgentRun:
    return parse_claude_stream(stdout)
