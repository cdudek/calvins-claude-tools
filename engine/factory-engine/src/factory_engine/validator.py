"""Static checks on a merged flow. Every problem prints as `<file> [<id>]: <rule>: <message>`."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from factory_engine.graph import edges
from factory_engine.loader import load_merged
from factory_engine.refs import (
    PredicateError,
    is_ref,
    parse_predicate,
    predicate_refs,
    ref_error,
)
from factory_engine.schema import (
    CONTINUING_EXITS,
    DONE,
    INVALID,
    RESERVED,
    SKIPPED,
    Flow,
    FlowStep,
    SchemaError,
    StepDef,
)

# The keys of a plan a flow may refer to, with their types. M4 replaces this with the real one.
DEFAULT_PLAN_SCHEMA: dict[str, str] = {
    "change": "dict",
    "milestone": "dict",
    "milestones": "list",
    "requirements": "list",
    "shipping": "dict",
    "hardenerCommands": "list",
    "uxCommands": "list",
    "securityRounds": "int",
    "securityVisits": "int",
    "gapRounds": "int",
    "setup": "str",
    "start": "str",
    "health": "str",
    "stallVisits": "int",
    "sameCauseStops": "int",  # failures in a row with one cause before the run parks (default 3)
    "maxDispatches": "int",  # optional cap on the step visits and retries of one run record
    "baseMoved": "bool",
    "plannedTier": "str",  # the tier intake recorded (a light run) or the plan implies
    "withheldRequirements": "list",  # a partial release: requirements of milestones not shipped
    "withheldMilestones": "dict",  # a partial release: milestone id -> why it is not shipped
    "closes": "list",  # the issue numbers the release PR closes when it merges
    "light": "bool",  # the light path: no planner, the builder writes change.md
    "off": "list",
    "cadence": "str",  # lean | full: how often the milestone verifier runs
    "full": "bool",
    "holdoutFlagged": "list",  # the release: what the hidden-check writer left uncovered
    "holdoutNote": "str",  # the release: the hidden-check writer failed twice
    "openItems": "list",  # the release: what the milestones left open
    "protected": "list",
    "tiers": "dict",  # the milestones' tiers, for the release
    "issueText": "str",  # the plan flow: the issue as filed
    "slug": "str",
    "fuzzMinutes": "int",  # the fuzz flow: the time budget of the agent's drive
    "kind": "str",  # bug | feature: the plan's own size word
    "releaseType": "str",  # the release PR's Conventional Commit type, over the one code works out
    "breaking": "bool",  # the release is breaking: `feat!` and a BREAKING CHANGE footer
    "workType": "str",  # bug | feature | project | migration, set by code at intake
    "designParts": "list",  # the plan flow: the design documents the issue calls for
    "designTool": "str",  # the plan flow: builtin | impeccable | claude-design
    "autoMerge": "bool",  # a milestone PR is armed for auto-merge once CI is green (false: owner)
    "noAutoMerge": "bool",  # the release: a migration is never armed for auto-merge
    "tier": "str",  # the plan flow: the tier intake recorded
    "base": "str",  # the plan flow: the branch the plan ships against
    "risky": "bool",  # the release: any milestone it ships is risky or has guards
    "milestone.risky": "bool",
    "milestone.guards": "bool",
    "milestone.ui": "bool",
}


@dataclass(frozen=True)
class Problem:
    file: str
    id: str
    rule: str
    message: str

    def __str__(self) -> str:
        return f"{self.file} [{self.id}]: {self.rule}: {self.message}"


def validate_flow(
    flow: Flow,
    defs: dict[str, StepDef],
    plan_schema: dict[str, str] | None = None,
    base: Flow | None = None,
) -> list[Problem]:
    """Validate an extends-merged flow. `base` is what it extends, for the mandatory rule."""
    schema = DEFAULT_PLAN_SCHEMA if plan_schema is None else plan_schema
    found: list[Problem] = []

    def add(sid: str, rule: str, message: str) -> None:
        found.append(Problem(flow.source, sid or "flow", rule, message))

    if flow.version != 1:
        add("", "bad-version", f"version must be 1, got {flow.version}")
    ids = [s.id for s in flow.steps]
    for sid in sorted({i for i in ids if ids.count(i) > 1}):
        add(sid, "duplicate-id", "step id is used more than once")
    by_id = flow.by_id()
    if flow.entry not in by_id:
        add("", "missing-entry", f"entry `{flow.entry}` is not a step")
    step_ids = set(by_id)
    listed = [m for s in flow.steps for m in s.parallel or []]

    for s in flow.steps:
        if s.parallel is not None:
            _check_group(s, by_id, listed, add)
        elif (sd := defs.get(s.uses)) is None:
            add(s.id, "unknown-step-def", f"`uses: {s.uses}` names no step definition")
        else:
            _check_step_def(s, sd, add)
        for key, value in s.with_.items():
            if is_ref(value) and (err := ref_error(value, step_ids, schema)):
                add(s.id, "bad-ref", f"`with.{key}`: {err}")
            elif is_ref(value) and (err := _output_field_error(value, by_id, defs)):
                add(s.id, "bad-ref", f"`with.{key}`: {err}")
        if s.skip_unless is not None:
            try:
                for r in predicate_refs(parse_predicate(s.skip_unless)):
                    if err := ref_error(r, step_ids, schema) or _output_field_error(r, by_id, defs):
                        add(s.id, "bad-ref", f"`skipUnless`: {err}")
            except PredicateError as e:
                add(s.id, "bad-predicate", f"`skipUnless`: {e}")
        _check_budget(s.id, s.max_visits, s.on_exhausted, step_ids, schema, add)
        for target in [*s.next.values(), *([s.on_exhausted] if s.on_exhausted else [])]:
            if target not in step_ids and target not in RESERVED:
                add(s.id, "unknown-target", f"`{target}` is neither a step nor a reserved exit")
            elif target in listed:
                add(
                    s.id,
                    "member-target",
                    f"`{target}` runs inside a `parallel` group: route to the group",
                )

    if flow.entry in by_id:
        es = edges(flow, defs)
        seen, todo = set(), [flow.entry]
        while todo:
            cur = todo.pop()
            if cur not in seen:
                seen.add(cur)
                todo += [e.dst for e in es if e.src == cur and e.dst in by_id]
        for sid in ids:
            if sid not in seen:
                add(sid, "unreachable", f"not reachable from entry `{flow.entry}`")
        if not any(e.dst == DONE for e in es if e.src in seen):
            add("", "no-done", "`done` is not reachable from the entry")

    if base is not None:
        for b in base.steps:
            bd = defs.get(b.uses)
            now = by_id.get(b.id)
            if bd and bd.mandatory and (now is None or now.uses != b.uses):
                add(b.id, "mandatory-removed", f"`{b.uses}` is mandatory and cannot be removed")
    return found


def _output_field_error(
    ref: str, by_id: dict[str, FlowStep], defs: dict[str, StepDef]
) -> str | None:
    """`steps.<id>.output.<field>` names a field the step's declared output never has."""
    parts = ref.split(".")
    if len(parts) < 4 or parts[0] != "steps" or parts[2] != "output":
        return None
    step = by_id.get(parts[1])
    sd = defs.get(step.uses) if step else None
    props = (sd.output or {}).get("properties") if sd else None
    if props and parts[3] not in props:
        return f"`{ref}`: `{sd.name if sd else ''}` declares no output field `{parts[3]}`"
    return None


Add = Callable[[str, str, str], None]


def _check_group(s: FlowStep, by_id: dict[str, FlowStep], listed: list[str], add: Add) -> None:
    for m in s.parallel or []:
        if m not in by_id:
            add(s.id, "unknown-member", f"`{m}` is not a step of the flow")
        elif by_id[m].parallel is not None:
            add(s.id, "nested-group", f"`{m}` is a group: a group lists ordinary steps")
        elif listed.count(m) > 1:
            add(s.id, "shared-member", f"`{m}` is listed in more than one place")
    if s.next.get("done") in CONTINUING_EXITS:
        add(s.id, "bad-group-route", "`done` of a group cannot be open-item or drop-task")


def _check_step_def(s: FlowStep, sd: StepDef, add: Add) -> None:
    for key in s.with_:
        if key not in sd.inputs:
            add(s.id, "unknown-input", f"`with.{key}` is not an input of `{sd.name}`")
    for key, spec in sd.inputs.items():
        if spec.required and key not in s.with_:
            add(s.id, "missing-input", f"required input `{key}` of `{sd.name}` is not given")
    declared = set(sd.outcomes)
    if sd.proceed and sd.proceed not in declared:
        add(s.id, "bad-proceed", f"proceed outcome `{sd.proceed}` is not declared by `{sd.name}`")
    for outcome in sd.outcomes:
        if outcome not in s.next:
            add(s.id, "unrouted-outcome", f"outcome `{outcome}` of `{sd.name}` has no route")
    if sd.output is not None and INVALID not in s.next:  # the executor emits it on a bad output
        add(s.id, "unrouted-outcome", f"`{sd.name}` checks its output, so `invalid` needs a route")
    for outcome in s.next:
        if outcome not in declared and outcome not in (SKIPPED, INVALID):
            add(s.id, "unknown-outcome", f"`{sd.name}` never emits `{outcome}`")
    proceed = s.next.get(sd.proceed_outcome or "")
    exits = {*s.next.values(), s.on_exhausted} & set(CONTINUING_EXITS)
    if (exits or s.skip_unless is not None) and SKIPPED not in s.next:
        if proceed is None:
            add(
                s.id,
                "no-proceed",
                f"needs a `next.{sd.proceed_outcome}` route to continue after a "
                "skip or an open item",
            )
        elif proceed in CONTINUING_EXITS:
            add(s.id, "no-proceed", "the proceed route may not itself be open-item or drop-task")


def _check_budget(
    sid: str,
    max_visits: int | str | None,
    on_exhausted: str | None,
    step_ids: set[str],
    schema: dict[str, str],
    add: Add,
) -> None:
    if max_visits is None:
        return
    if isinstance(max_visits, int):
        if max_visits < 1:
            add(sid, "bad-max-visits", "maxVisits must be at least 1")
    elif err := ref_error(max_visits, step_ids, schema):
        add(sid, "bad-ref", f"`maxVisits`: {err}")
    elif not max_visits.startswith("plan.") or schema[max_visits[5:]] != "int":
        add(sid, "bad-max-visits", f"`{max_visits}` must be an integer key of the plan")
    if on_exhausted is None:
        add(sid, "missing-on-exhausted", "maxVisits is set, so onExhausted is required")


def validate_file(
    path: Path, defs: dict[str, StepDef], plan_schema: dict[str, str] | None = None
) -> list[Problem]:
    try:
        flow, base = load_merged(path)
    except SchemaError as e:
        return [Problem(str(path), e.step_id or "flow", "schema", str(e))]
    return validate_flow(flow, defs, plan_schema, base)
