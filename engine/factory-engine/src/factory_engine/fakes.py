"""Scripted fakes for the three ports: what M1 ships instead of real agents."""

from __future__ import annotations

from collections import defaultdict, deque
from pathlib import Path
from typing import Any

import yaml

from factory_engine.ports import PendingJob, Ports, Result, StepCall


class ScriptedPorts:
    """One object that is the agent, script and shell port at once.

    `script` maps a step id to a list of entries, one per call of the run phase, in order. An
    entry is an outcome name or a mapping with `outcome`, `output`, `log`, `retry`, `session`,
    `pending` ({id, deadline}), `commits`, `model`, `tokens`, `first_turn` and `cost`. The eval
    phase answers with the outcome of the entry the run phase just consumed; prepare answers
    with an empty output, so it never skips. A step with no entries left raises, so a walk that
    goes off script fails loudly.
    """

    def __init__(self, script: dict[str, list[Any]]) -> None:
        self.queues: dict[str, deque[Any]] = {k: deque(v) for k, v in script.items()}
        self.prepared: dict[str, deque[Any]] = defaultdict(deque)
        self.current: dict[str, dict[str, Any]] = {}
        self.calls: list[StepCall] = []
        self.ports = Ports(agent=self, script=self, shell=self)

    @classmethod
    def from_file(cls, path: Path) -> tuple[ScriptedPorts, dict[str, Any]]:
        doc = yaml.safe_load(path.read_text()) or {}
        return cls(doc.get("outcomes", {})), doc.get("plan", {})

    def agent_calls(self) -> list[StepCall]:
        return [c for c in self.calls if c.phase == "run"]

    def run(self, call: StepCall) -> Result:
        self.calls.append(call)
        if call.phase == "prepare":
            return Result(output={}, log="prepared")
        if call.phase == "eval":
            e = self.current.get(call.step, {})
            return Result(
                outcome=e.get("outcome"),
                retry=bool(e.get("retry")),
                log=str(e.get("log", "")),
                items=list(e.get("items", [])),
            )
        queue = self.queues.get(call.step)
        if not queue:
            raise LookupError(f"the script has no more outcomes for step `{call.step}`")
        entry = queue.popleft()
        e = {"outcome": entry} if isinstance(entry, str) else dict(entry)
        self.current[call.step] = e
        pending = e.get("pending")
        return Result(
            output=e.get("output", {}),
            log=str(e.get("log", f"{call.step} visit {call.visit}")),
            outcome=e.get("outcome"),
            session=e.get("session"),
            commits=list(e.get("commits", [])),
            model=e.get("model"),
            tokens=e.get("tokens"),
            first_turn=e.get("first_turn"),
            cost=e.get("cost"),
            pending=PendingJob(pending["id"], float(pending["deadline"])) if pending else None,
            items=list(e.get("items", [])),
            unavailable=str(e.get("unavailable", "")),
        )
