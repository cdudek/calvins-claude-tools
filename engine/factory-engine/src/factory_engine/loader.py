"""YAML to dataclasses. Strict on shape: unknown keys and bare boolean keys are errors."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path
from typing import Any

import yaml

from factory_engine.schema import (
    SKIPPED,
    Flow,
    FlowStep,
    InputSpec,
    RunSpec,
    SchemaError,
    StepDef,
)

SHIPPED = Path(__file__).parent
_STEP_KEYS = {
    "id", "uses", "agent", "with", "next", "maxVisits", "onExhausted", "skipUnless",
    "maxIterations", "budget", "countVisits", "parallel",
}  # fmt: skip
_FLOW_KEYS = {"version", "entry", "steps", "extends", "remove"}
_DEF_KEYS = {
    "inputs", "outcomes", "proceed", "run", "output", "prepare", "eval", "maxIterations",
    "mandatory",
}  # fmt: skip


def _check_keys(node: Any, where: str, step_id: str = "") -> dict[str, Any]:
    if not isinstance(node, dict):
        raise SchemaError(f"{where} must be a mapping", step_id)
    for key in node:
        if isinstance(key, bool):
            raise SchemaError(
                f"{where} has the boolean key `{str(key).lower()}`: YAML 1.1 reads a bare "
                "`on`, `off`, `yes` or `no` as a boolean. Routes use `next`; quote any other "
                "key that collides",
                step_id,
            )
        if not isinstance(key, str):
            raise SchemaError(f"{where} has a non-string key {key!r}", step_id)
    return node


def _load_yaml(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text()
    except OSError as e:
        raise SchemaError(f"cannot read: {e.strerror}") from e
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise SchemaError(f"invalid YAML: {e}") from e
    return _check_keys(data, "document")


def _int(value: Any, what: str, step_id: str = "") -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SchemaError(f"{what} must be an integer", step_id)
    return value


def _opt_str(node: dict[str, Any], key: str, step_id: str = "") -> str | None:
    value = node.get(key)
    if value is not None and not isinstance(value, str):
        raise SchemaError(f"`{key}` must be a string", step_id)
    return value


def _step(node: Any) -> FlowStep:
    hint = node.get("id") if isinstance(node, dict) else None
    raw = _check_keys(node, "a step", hint if isinstance(hint, str) else "")
    sid = raw.get("id")
    if not isinstance(sid, str) or not sid:
        raise SchemaError("a step needs a string `id`")
    unknown = set(raw) - _STEP_KEYS
    if unknown:
        raise SchemaError(f"unknown key(s) {sorted(unknown)}", sid)
    if (members := raw.get("parallel")) is not None:
        return _group(sid, raw, members)
    uses = raw.get("uses")
    if not isinstance(uses, str):
        raise SchemaError("`uses` must name a step definition", sid)
    with_ = _check_keys(raw.get("with", {}), "`with`", sid)
    nxt = _check_keys(raw.get("next", {}), "`next`", sid)
    if not all(isinstance(v, str) for v in nxt.values()):
        raise SchemaError("every `next` target must be a string", sid)
    mv = raw.get("maxVisits")
    if mv is not None and not isinstance(mv, str):
        mv = _int(mv, "`maxVisits`", sid)
    mi = raw.get("maxIterations")
    count = _opt_str(raw, "countVisits", sid)
    if count not in (None, "all", "rejected"):
        raise SchemaError("`countVisits` must be `all` or `rejected`", sid)
    return FlowStep(
        id=sid,
        uses=uses,
        agent=_opt_str(raw, "agent", sid),
        with_=dict(with_),
        next=dict(nxt),
        max_visits=mv,
        on_exhausted=_opt_str(raw, "onExhausted", sid),
        skip_unless=_opt_str(raw, "skipUnless", sid),
        max_iterations=None if mi is None else _int(mi, "`maxIterations`", sid),
        budget=_opt_str(raw, "budget", sid),
        count_visits=None if count == "all" else count,
    )


def _group(sid: str, raw: dict[str, Any], members: Any) -> FlowStep:
    if not isinstance(members, list) or not members or not all(isinstance(m, str) for m in members):
        raise SchemaError("`parallel` must be a list of step ids", sid)
    if extra := set(raw) - {"id", "parallel", "next"}:
        raise SchemaError(f"a `parallel` step takes only `next`; found {sorted(extra)}", sid)
    nxt = _check_keys(raw.get("next", {}), "`next`", sid)
    if set(nxt) != {"done"} or not isinstance(nxt["done"], str):
        raise SchemaError("a `parallel` step has exactly one route, `done: <target>`", sid)
    return FlowStep(id=sid, parallel=list(members), next=dict(nxt))


def parse_flow(data: dict[str, Any], source: str = "<flow>") -> Flow:
    unknown = set(data) - _FLOW_KEYS
    if unknown:
        raise SchemaError(f"unknown key(s) {sorted(unknown)}")
    steps = data.get("steps", [])
    if not isinstance(steps, list):
        raise SchemaError("`steps` must be a list")
    remove = data.get("remove", [])
    if not isinstance(remove, list) or not all(isinstance(r, str) for r in remove):
        raise SchemaError("`remove` must be a list of step ids")
    extends = data.get("extends")
    if extends is not None and not isinstance(extends, str):
        raise SchemaError("`extends` must be a flow name or path")
    entry = data.get("entry", "")
    if not isinstance(entry, str):
        raise SchemaError("`entry` must be a step id")
    return Flow(
        version=_int(data.get("version"), "`version`"),
        entry=entry,
        steps=[_step(s) for s in steps],
        extends=extends,
        remove=list(remove),
        source=source,
    )


def load_flow(path: Path) -> Flow:
    return parse_flow(_load_yaml(path), str(path))


def parse_stepdef(name: str, data: dict[str, Any]) -> StepDef:
    unknown = set(data) - _DEF_KEYS
    if unknown:
        raise SchemaError(f"unknown key(s) {sorted(unknown)}", name)
    inputs: dict[str, InputSpec] = {}
    for key, spec in _check_keys(data.get("inputs", {}), "`inputs`", name).items():
        spec = _check_keys(spec or {}, f"input `{key}`", name)
        inputs[key] = InputSpec(required=bool(spec.get("required", False)))
    outcomes = data.get("outcomes", [])
    if not isinstance(outcomes, list) or not all(isinstance(o, str) for o in outcomes):
        raise SchemaError("`outcomes` must be a list of names", name)
    run: RunSpec | None = None
    if (raw_run := data.get("run")) is not None:
        raw_run = _check_keys(raw_run, "`run`", name)
        kinds = [k for k in ("prompt", "script", "shell", "native") if k in raw_run]
        if len(kinds) != 1 or len(raw_run) != 1 or not isinstance(raw_run[kinds[0]], str):
            raise SchemaError("`run` takes exactly one of prompt, script, shell, native", name)
        run = RunSpec(kinds[0], raw_run[kinds[0]])
    output = data.get("output")
    if output is not None:
        output = _check_keys(output, "`output`", name)
    mi = data.get("maxIterations", 1)
    return StepDef(
        name=name,
        inputs=inputs,
        outcomes=tuple(outcomes),
        run=run,
        output=output,
        prepare=_opt_str(data, "prepare", name),
        eval=_opt_str(data, "eval", name),
        max_iterations=_int(mi, "`maxIterations`", name),
        mandatory=bool(data.get("mandatory", False)),
        proceed=_opt_str(data, "proceed", name),
    )


def _folder_def(folder: Path) -> StepDef:
    """`<dir>/<name>/step.yaml`: file names in `run`, `prepare` and `eval` are relative to the
    folder, so they are stored as `<name>/<file>` (what the step directories are searched for)."""
    name = folder.name
    data = _load_yaml(folder / "step.yaml")
    sd = parse_stepdef(name, data)
    if sd.run:
        sd.run = RunSpec(
            sd.run.kind,
            sd.run.target if sd.run.kind in ("shell", "native") else f"{name}/{sd.run.target}",
        )
    sd.prepare = f"{name}/{sd.prepare}" if sd.prepare else None
    sd.eval = f"{name}/{sd.eval}" if sd.eval else None
    h = hashlib.sha256()
    for f in sorted(p for p in folder.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        h.update(f.relative_to(folder).as_posix().encode() + b"\0" + f.read_bytes() + b"\0")
    sd.code_digest = h.hexdigest()
    return sd


def load_stepdefs(*dirs: Path) -> dict[str, StepDef]:
    """A step is `<dir>/<name>/step.yaml` with its prompt, script and eval beside it, or a flat
    `<dir>/<name>.yaml` (stubs and tests). A later directory overrides an earlier one."""
    defs: dict[str, StepDef] = {}
    for d in dirs:
        for path in sorted(d.glob("*.yaml")):
            defs[path.stem] = parse_stepdef(path.stem, _load_yaml(path))
        for path in sorted(d.glob("*/step.yaml")):
            defs[path.parent.name] = _folder_def(path.parent)
    return defs


def resolve_flow_path(ref: str) -> Path:
    """A path, or the name of a shipped flow."""
    p = Path(ref)
    return p if p.exists() else SHIPPED / "flows" / f"{ref}.yaml"


def merge_flows(base: Flow, override: Flow) -> Flow:
    """Apply an `extends` override: entries replace or are appended by id, `remove` drops ids."""
    steps = {s.id: s for s in base.steps}
    for s in override.steps:
        steps[s.id] = s
    for sid in override.remove:
        steps.pop(sid, None)
    return Flow(
        version=override.version,
        entry=override.entry or base.entry,
        steps=list(steps.values()),
        source=override.source,
    )


def load_merged(path: Path) -> tuple[Flow, Flow | None]:
    """The flow with `extends` applied, plus the base it extends (None when it extends nothing)."""
    flow = load_flow(path)
    if not flow.extends:
        return flow, None
    candidates = [path.parent / flow.extends, Path(flow.extends), resolve_flow_path(flow.extends)]
    base_path = next((c for c in candidates if c.is_file()), None)
    if base_path is None:
        raise SchemaError(f"`extends` names no flow: {flow.extends}")
    base, _ = load_merged(base_path)
    return merge_flows(base, flow), base


# A plan key nothing sets: the predicate is false, so the executor ends the step `skipped`.
STATION_OFF = "plan.stationOff"


def apply_off(flow: Flow, defs: dict[str, StepDef], off: frozenset[str] | set[str]) -> Flow:
    """Switch stations off: each named step that is in the flow ends `skipped` with no agent, and
    the run goes on along its skip route. Refuses a mandatory station and one with no skip route
    (no `next.skipped`, and none for its proceed outcome). Ids that are not in this flow are
    ignored here; GO checks that each is a station of some flow."""
    steps = flow.by_id()
    for sid in sorted(set(off) & steps.keys()):
        step, sd = steps[sid], defs.get(steps[sid].uses)
        if sd is not None and sd.mandatory:
            raise SchemaError(f"station `{sid}` is mandatory and cannot be switched off", sid)
        if not (step.next.get(SKIPPED) or step.next.get((sd and sd.proceed_outcome) or "")):
            raise SchemaError(f"station `{sid}` has no skip route and cannot be switched off", sid)
    return replace(
        flow, steps=[replace(s, skip_unless=STATION_OFF) if s.id in off else s for s in flow.steps]
    )
