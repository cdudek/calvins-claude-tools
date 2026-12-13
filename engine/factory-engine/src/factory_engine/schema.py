"""Typed flow and step schema. A flow routes by named outcome under `next`, never by expression."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from typing import Any

# Reserved route targets. done/blocked/park end the run; open-item and drop-task record
# something and then continue along the step's proceed route (see StepDef.proceed_outcome).
DONE, BLOCKED, PARK = "done", "blocked", "park"
OPEN_ITEM, DROP_TASK = "open-item", "drop-task"
TERMINAL_EXITS = (DONE, BLOCKED, PARK)
CONTINUING_EXITS = (OPEN_ITEM, DROP_TASK)
RESERVED = (*TERMINAL_EXITS, *CONTINUING_EXITS)
SKIPPED = "skipped"  # outcome of a step whose skipUnless was false
INVALID = "invalid"  # synthetic outcome: output still failed its schema after the correction
# a fix step's outcome when its budget is spent: routed on, the review's findings become items
EXHAUSTED = "exhausted"


class SchemaError(ValueError):
    """The YAML does not have the shape of a flow or step definition."""

    def __init__(self, message: str, step_id: str = "") -> None:
        super().__init__(message)
        self.step_id = step_id


@dataclass
class FlowStep:
    id: str
    uses: str = ""  # empty on a `parallel` group, which has no definition of its own
    agent: str | None = None
    with_: dict[str, Any] = field(default_factory=dict)
    next: dict[str, str] = field(default_factory=dict)
    max_visits: int | str | None = None  # an int, or a "plan.<key>" reference
    on_exhausted: str | None = None
    skip_unless: str | None = None
    max_iterations: int | None = None  # overrides StepDef.max_iterations
    budget: str | None = None  # opaque to the executor: a step module's own budget kind (M4)
    # "rejected": maxVisits counts only visits that rejected their candidate (a review), so a
    # clean report on an earlier candidate never spends the budget a later fix needs (defect 65)
    count_visits: str | None = None
    # a group: these steps (ordinary steps of the flow) run at the same time; `next.done` follows
    parallel: list[str] | None = None


@dataclass
class Flow:
    version: int
    entry: str
    steps: list[FlowStep]
    extends: str | None = None
    remove: list[str] = field(default_factory=list)  # only meaningful with `extends`
    source: str = "<flow>"  # where it was loaded from; not part of the digest

    def by_id(self) -> dict[str, FlowStep]:
        return {s.id: s for s in self.steps}


@dataclass
class InputSpec:
    required: bool = False


@dataclass
class RunSpec:
    kind: str  # prompt | script | shell | native
    target: str  # prompt file, script name or shell command


@dataclass
class StepDef:
    name: str
    inputs: dict[str, InputSpec] = field(default_factory=dict)
    outcomes: tuple[str, ...] = ()  # every outcome the step can emit
    run: RunSpec | None = None  # None is a stub: dispatched as a script named after the step
    output: dict[str, Any] | None = None  # JSON Schema of the run result
    prepare: str | None = None
    eval: str | None = None
    max_iterations: int = 1
    mandatory: bool = False  # an override may not remove or replace it (A1-8)
    proceed: str | None = None  # the outcome meaning "carry on"; default: the first outcome
    code_digest: str = ""  # sha256 of the step folder's files, frozen at GO (A1-8)

    @property
    def proceed_outcome(self) -> str | None:
        return self.proceed or (self.outcomes[0] if self.outcomes else None)


def digest(obj: Any) -> str:
    """Stable digest of a plain structure."""
    blob = json.dumps(obj, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


def flow_digest(flow: Flow) -> str:
    d = asdict(flow)
    d.pop("source")
    for st in d["steps"]:  # an unset newer field leaves the digest of a flow frozen before it
        if st["count_visits"] is None:
            del st["count_visits"]
        if st["parallel"] is None:
            del st["parallel"]
    return digest(d)


def stepdef_digest(sd: StepDef) -> str:
    return digest(asdict(sd))
