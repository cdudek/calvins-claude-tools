"""Everything a real port needs to know about one run that `StepCall` does not carry."""

from __future__ import annotations

import hashlib
import os
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from factory_engine.config import BUILDER_ROLES, DEFAULT_ROLES, Role
from factory_engine.ports import StepCall

ROLE_VAR, TOKEN_VAR = "FACTORY_ROLE", "FACTORY_TOKEN"
VERIFIER = "verifier"
PRIVATE_LOG_ROLES = frozenset({VERIFIER, "planner", "holdout-writer"})
FACTORY_NAME, FACTORY_EMAIL = "factory", "factory@localhost"  # who commits


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass
class RunContext:
    """`worktree` is one checkout for the whole run: per-task worktrees arrive with the build
    step in M4. `step_dirs` are searched in order for prompt and script files."""

    repo: Path
    run_id: str
    roles: dict[str, Role] = field(default_factory=dict)
    worktree: Path | None = None
    step_dirs: tuple[Path, ...] = ()
    holdouts: Path | None = None  # this change's folder in the holdout store; None: no holdouts
    record_ref: str | None = None  # where the guard finds the token hash (a git ref)
    off: frozenset[str] = frozenset()  # stations switched off: child flows apply them too
    token: str = field(default_factory=lambda: secrets.token_hex(16), repr=False)
    base_env: Mapping[str, str] = field(default_factory=lambda: dict(os.environ), repr=False)

    @property
    def cwd(self) -> Path:
        return self.worktree or self.repo

    @property
    def runs(self) -> Path:
        return self.repo / ".factory" / "runs" / self.run_id

    @property
    def sockets(self) -> Path:
        """The browser driver's socket folder for this run: one writable place (the OS sandbox
        refuses its default under the home folder, EPERM on the lock), short because a unix
        socket path is capped near 100 bytes."""
        return Path("/tmp") / f"fab-{hashlib.sha1(self.run_id.encode()).hexdigest()[:8]}"

    def role(self, name: str | None) -> Role:
        return self.roles.get(name or "") or DEFAULT_ROLES.get(name or "", Role())

    def find(self, name: str) -> Path | None:
        for d in self.step_dirs:
            if (d / name).is_file():
                return d / name
        return None

    def log_path(self, call: StepCall) -> Path:
        """One file per call. The logs of the verifier, the planner and the hidden-test writer may
        quote holdouts: they go where builder profiles are denied and the guard refuses everyone
        but the verifier."""
        folder = "private-logs" if call.role in PRIVATE_LOG_ROLES else "logs"
        return self.runs / folder / f"{call_name(call)}-{call.phase}.log"

    def child_env(self, scrubbed: Mapping[str, str], call: StepCall) -> dict[str, str]:
        """The identity variables are removed from every child and set again for the verifier
        only: a parent environment that happens to carry them never reaches a builder."""
        env = {k: v for k, v in scrubbed.items() if k not in (ROLE_VAR, TOKEN_VAR)}
        for who in ("AUTHOR", "COMMITTER"):  # metrics tells a human commit by this identity
            env[f"GIT_{who}_NAME"], env[f"GIT_{who}_EMAIL"] = FACTORY_NAME, FACTORY_EMAIL
        env["PYTHONDONTWRITEBYTECODE"] = "1"  # a __pycache__ left in a checkout makes it dirty
        # parallel runs never share one browser: a driver session per step call
        session = f"factory-{self.run_id}-{call_name(call)}"
        env["AGENT_BROWSER_SESSION"] = re.sub(r"[^A-Za-z0-9_-]", "-", session)
        self.sockets.mkdir(mode=0o700, exist_ok=True)
        env["AGENT_BROWSER_SOCKET_DIR"] = str(self.sockets)
        if call.role in BUILDER_ROLES:
            # The builder's Bash runs inside the OS sandbox unless the command is exactly one
            # `agent-browser ...` (`excludedCommands` matches a whole command line: a `&&`, a pipe
            # or a `sleep` in it puts the daemon in the sandbox). Chrome's own sandbox cannot start
            # inside another one ("Daemon process exited during startup"); the OS sandbox still
            # confines the browser, so the builder's browser runs without its own.
            args = [a for a in env.get("AGENT_BROWSER_ARGS", "").split(",") if a]
            env["AGENT_BROWSER_ARGS"] = ",".join([*args, *({"--no-sandbox"} - set(args))])
        if call.role == VERIFIER and call.phase == "run":
            env[ROLE_VAR], env[TOKEN_VAR] = VERIFIER, self.token
        return env


def call_name(call: StepCall) -> str:
    """step-v<visit>-i<iteration>, plus the task id when a step runs several tasks at once, so
    parallel builder visits never share a log or a profile file."""
    ins = call.inputs if isinstance(call.inputs, Mapping) else {}
    task = ins.get("task")
    tid = task.get("id") if isinstance(task, Mapping) else task
    # parallel reviewers of one step (security: claude and codex) each get their own log too
    parts = [
        x for x in (tid, ins.get("reviewer")) if isinstance(x, str) and x.replace("-", "").isalnum()
    ]
    attempt = ins.get("attempt")
    if isinstance(attempt, int) and attempt > 1:  # a retry never reopens an earlier call's log
        parts.append(f"a{attempt}")
    return f"{call.step}-v{call.visit}-i{call.iteration}" + "".join(f"-{x}" for x in parts)
