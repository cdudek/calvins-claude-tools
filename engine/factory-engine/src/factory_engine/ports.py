"""Ports to the outside world. The executor only knows these; M2 and M4 plug real ones in."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class StepCall:
    """One call through a port. `phase` is run, prepare or eval."""

    step: str
    phase: str
    name: str  # prompt file, script name or shell command
    visit: int
    iteration: int
    inputs: dict[str, Any]
    role: str | None = None  # the flow step's `agent`
    session: str | None = None  # resume this agent session (a retry inside one visit)
    feedback: str | None = None  # the eval log of the failed iteration before
    correction: str | None = None  # the schema error: fix the output and answer again
    output: dict[str, Any] | None = None  # the run result, for the eval phase
    cwd: str | None = None  # run in this checkout instead of the run's one (a task worktree)
    schema: dict[str, Any] | None = None  # the step's output JSON Schema, for the prompt (run)
    since: int = 0  # the first of the visits in a row the engine was stopped in (0: it was not)


@dataclass
class PendingJob:
    id: str
    deadline: float  # epoch seconds


@dataclass
class Result:
    output: dict[str, Any] | None = None
    log: str = ""
    outcome: str | None = None  # an eval names it; a script or shell step may name it directly
    retry: bool = False  # eval only: run the agent again with this log, if iterations remain
    session: str | None = None
    commits: list[str] = field(default_factory=list)
    pending: PendingJob | None = None  # a detached job is still running
    items: list[dict[str, Any]] = field(default_factory=list)  # open items the step records
    model: str | None = None
    tokens: int | None = None
    cost: float | None = None
    turns: int | None = None
    first_turn: int | None = None  # input tokens of the agent's first turn (its context cost)
    # the agent cannot run at all (out of quota, logged out): the run stops with this line
    unavailable: str = ""
    log_name: str = ""  # the log file stem of the agent call that made this result
    denied: list[str] = field(default_factory=list)  # Bash commands the profile refused the agent


class AgentPort(Protocol):
    def run(self, call: StepCall) -> Result: ...


class ScriptPort(Protocol):
    def run(self, call: StepCall) -> Result: ...


class ShellPort(Protocol):
    def run(self, call: StepCall) -> Result: ...


class NativePort(Protocol):
    def run(self, call: StepCall) -> Result: ...


@dataclass
class Ports:
    agent: AgentPort
    script: ScriptPort
    shell: ShellPort
    native: NativePort | None = None  # steps that start agents themselves; None: the script port
    cleanup: Callable[[dict[str, Any]], None] | None = (
        None  # after every visit: stop what it started
    )
    # step definition -> what such a review judges (commit, settings, hidden checks, the owner's
    # decisions) as one text; "" or None: not known, so its finished visit is not used again
    candidate: Callable[[str], str] | None = None
