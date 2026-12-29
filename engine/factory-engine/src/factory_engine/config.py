"""`.factory/factory.yaml`: the `roles:` map is read here and the `tests:` map is checked (the
task lifecycle reads it). Other keys (the tracker, M3) are somebody else's and are never
rejected."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import yaml

from factory_engine.schema import SchemaError
from factory_engine.settings import settings_file

KINDS = ("claude", "codex")
PARALLEL = 3  # builder visits at a time, per milestone
# The only roles whose retry may resume their own session (D7). Everything else starts fresh.
BUILDER_ROLES = frozenset({"builder"})
# the longest a plan's suite may ask for: what a step gives one shell command (`kit.TIMEOUT`)
MAX_SUITE_TIMEOUT = 3600
_ROLE_KEYS = {"kind", "model", "effort", "fast", "idleTimeout", "deadline", "lowModel", "maxTurns",
              "maxParallel"}  # fmt: skip


@dataclass(frozen=True)
class Role:
    kind: str = "claude"
    model: str | None = None
    effort: str | None = None
    fast: bool = False  # claude fast mode; only on an opus or fable model
    # seconds without a line of output; above the 600 s a single agent tool call may run silent
    idle_timeout: float = 900.0
    deadline: float = 3600.0  # seconds in total
    low_model: str | None = None  # the model on a low-risk milestone (L3); verifier default below
    max_turns: int | None = None  # the turn budget the final check is told (the CLI has no flag)
    max_parallel: int = 4  # builder only: task builders at work at once in one run
    # factory.yaml named a model: it then wins over a task's `model`
    model_set: bool = field(default=False, compare=False)


# Roles the engine itself needs a model for; factory.yaml's `roles:` overrides them.
DEFAULT_ROLES = {
    # owner 2026-12-13: no fast mode (it needs extra usage on the account); Sonnet builds
    "builder": Role(model="sonnet"),
    "planner": Role(model="opus", effort="high"),  # `factory plan`: an issue to a change folder
    # owner 2026-12-13: Opus verifies and reviews; Sonnet builds
    "verifier": Role(model="opus", max_turns=30),  # the final check is told to stop here
    "standards-reviewer": Role(model="opus"),
    "architecture-reviewer": Role(model="opus"),
    "ux-verifier": Role(model="opus"),
    "hardener": Role(model="opus"),
    "run-scorer": Role(model="opus"),
    "holdout-writer": Role(model="sonnet"),  # the light path's hidden checks, from the issue alone
    # runtime verification: the setup writes the skill once (Opus), the rest reads, drives, fuzzes
    "verify-setup": Role(model="opus", effort="high"),
    "verify-reader": Role(model="sonnet"),  # one per feature, read-only
    "verify-driver": Role(model="sonnet"),  # the live pass over every feature
    "fuzzer": Role(model="sonnet"),  # drives a release build like a user for a time budget
}


LOW_MODEL_DEFAULT = "sonnet"  # the verifier's model on a low-tier milestone, unless lowModel says


MIN_FREE_GIB = 10
SAME_CAUSE_STOPS = 3  # failures in a row with one cause before the run parks for the owner


def parse_roles(doc: Any) -> dict[str, Role]:
    raw = (doc or {}).get("roles") if isinstance(doc, dict) else None
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise SchemaError("`roles` must be a mapping of role name to settings")
    roles: dict[str, Role] = {}
    for name, node in raw.items():
        where = f"role `{name}`"
        if not isinstance(node, dict):
            raise SchemaError(f"{where} must be a mapping")
        if unknown := set(node) - _ROLE_KEYS:
            raise SchemaError(f"{where} has unknown key(s) {sorted(unknown)}")
        kind = node.get("kind", "claude")
        if kind not in KINDS:
            raise SchemaError(f"{where}: `kind` must be one of {list(KINDS)}")
        # A codex child can read any file on disk, holdouts included ([A1-7]); a builder that
        # could read them would write to the test. Codex runs reviewer roles only.
        if kind == "codex" and str(name) in BUILDER_ROLES:
            raise SchemaError(f"{where}: a builder must run on claude; codex can read the holdouts")
        for key in ("model", "effort", "lowModel"):
            if node.get(key) is not None and not isinstance(node[key], str):
                raise SchemaError(f"{where}: `{key}` must be a string")
        if not isinstance(node.get("fast", False), bool):
            raise SchemaError(f"{where}: `fast` must be true or false")
        # field by field over the engine's default for this role: `builder: {kind: claude}` (what
        # `factory init` writes) keeps the default model, a lone timeout keeps it too
        fields: dict[str, Any] = {"kind": kind}
        for key, attr in (("model", "model"), ("effort", "effort"), ("lowModel", "low_model")):
            if key in node:
                fields[attr] = node[key]
        if "fast" in node:
            fields["fast"] = bool(node["fast"])
        if "model" in node:
            fields["model_set"] = True
        if "maxParallel" in node and str(name) not in BUILDER_ROLES:
            raise SchemaError(f"{where}: `maxParallel` is a builder setting")
        for key, attr in (("maxTurns", "max_turns"), ("maxParallel", "max_parallel")):
            if key in node:
                v = node[key]
                if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
                    raise SchemaError(f"{where}: `{key}` must be a positive integer")
                fields[attr] = v
        for key, attr in (("idleTimeout", "idle_timeout"), ("deadline", "deadline")):
            v = node.get(key)
            if v is not None:
                if isinstance(v, bool) or not isinstance(v, int | float) or v <= 0:
                    raise SchemaError(f"{where}: `{key}` must be a positive number of seconds")
                fields[attr] = float(v)
        roles[str(name)] = replace(DEFAULT_ROLES.get(str(name), Role()), **fields)
    return roles


def check_tests(doc: Any) -> None:
    """`tests.namesRequirement` (opt-in: every new test's title names its requirement id) is a
    bool when set. Any other key under `tests` is somebody else's and is never rejected."""
    raw = doc.get("tests") if isinstance(doc, dict) else None
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise SchemaError("`tests` must be a mapping, e.g. `tests: {namesRequirement: true}`")
    if not isinstance(raw.get("namesRequirement", False), bool):
        raise SchemaError("`tests.namesRequirement` must be true or false")


def known_red_errors(raw: Any, where: str = "knownRed") -> list[str]:
    """`knownRed: [{command, why}]`: checks that are red on the base on purpose, each with the
    reason. Both keys are required, so a red check is never excused without saying why."""
    if not isinstance(raw, list):
        return [f"{where} must be a list of {{command, why}}"]
    errs: list[str] = []
    for i, e in enumerate(raw):
        ok = isinstance(e, dict) and all(
            isinstance(e.get(k), str) and e[k].strip() for k in ("command", "why")
        )
        if not ok:
            errs.append(f"{where}[{i}] must be {{command, why}}, both non-empty text")
    return errs


def check_settings(doc: Any) -> None:
    """The factory.yaml keys readiness reads: `knownRed` and `minFreeGiB` (a number, 0 or more)."""
    if not isinstance(doc, dict):
        return
    if "knownRed" in doc and (errs := known_red_errors(doc["knownRed"])):
        raise SchemaError("; ".join(errs))
    free = doc.get("minFreeGiB", MIN_FREE_GIB)
    if isinstance(free, bool) or not isinstance(free, int | float) or free < 0:
        raise SchemaError("`minFreeGiB` must be a number of 0 or more")
    for key, floor in (("sameCauseStops", 1), ("maxDispatches", 0)):
        n = doc.get(key, floor)
        if isinstance(n, bool) or not isinstance(n, int) or n < floor:
            raise SchemaError(f"`{key}` must be a whole number of {floor} or more")


def min_free_gib(repo: Path) -> float:
    """`minFreeGiB` in factory.yaml: the free space readiness wants on the repo's volume before GO
    (default 10). A build leaves worktrees and dependency installs behind."""
    path = settings_file(repo)
    doc = yaml.safe_load(path.read_text()) if path.is_file() else None
    check_settings(doc)
    return float(doc.get("minFreeGiB", MIN_FREE_GIB)) if isinstance(doc, dict) else MIN_FREE_GIB


def run_limits(repo: Path) -> dict[str, int]:
    """The plan keys `sameCauseStops` (default 3) and `maxDispatches` (a cap on the step visits and
    retries of one run record; unset: no cap) from factory.yaml, for the executor to read."""
    path = settings_file(repo)
    doc = yaml.safe_load(path.read_text()) if path.is_file() else None
    check_settings(doc)
    doc = doc if isinstance(doc, dict) else {}
    out = {"sameCauseStops": int(doc.get("sameCauseStops", SAME_CAUSE_STOPS))}
    if doc.get("maxDispatches"):
        out["maxDispatches"] = int(doc["maxDispatches"])
    return out


def check_milestones(doc: Any) -> None:
    """`milestones.maxParallel` (opt-in cap on milestones building at once) is a positive int."""
    raw = doc.get("milestones") if isinstance(doc, dict) else None
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise SchemaError("`milestones` must be a mapping, e.g. `milestones: {maxParallel: 2}`")
    v = raw.get("maxParallel")
    if v is not None and (isinstance(v, bool) or not isinstance(v, int) or v <= 0):
        raise SchemaError("`milestones.maxParallel` must be a positive integer")


def milestones_max_parallel(repo: Path) -> int | None:
    """`milestones.maxParallel` in factory.yaml: the milestones one run builds at once. None (the
    default) is read as 1 by the run; a large number starts every free milestone."""
    path = settings_file(repo)
    doc = yaml.safe_load(path.read_text()) if path.is_file() else None
    check_milestones(doc)
    ms = doc.get("milestones") if isinstance(doc, dict) else None
    return ms.get("maxParallel") if isinstance(ms, dict) else None


def names_requirement(repo: Path) -> bool:
    """`tests.namesRequirement` in factory.yaml (default false); `check_tests` has validated it."""
    path = settings_file(repo)
    doc = yaml.safe_load(path.read_text()) if path.is_file() else None
    tests = doc.get("tests") if isinstance(doc, dict) else None
    return isinstance(tests, dict) and tests.get("namesRequirement") is True


def load_roles(repo: Path) -> dict[str, Role]:
    path = settings_file(repo)
    if not path.is_file():
        return {}
    try:
        doc = yaml.safe_load(path.read_text())
        check_tests(doc)
        check_milestones(doc)
        check_settings(doc)
        return parse_roles(doc)
    except yaml.YAMLError as e:
        raise SchemaError(f"{path}: invalid YAML: {e}") from e


def score_enabled(repo: Path) -> bool:
    """`score: true` in factory.yaml turns the run-scorer on. Off by default: the score is advice
    for improving the factory itself, and costs an agent visit per run."""
    path = settings_file(repo)
    doc = yaml.safe_load(path.read_text()) if path.is_file() else None
    return isinstance(doc, dict) and doc.get("score") is True


def stations_off(repo: Path, env: Mapping[str, str] | None = None) -> frozenset[str]:
    """Stations switched off: `stations: {<step-id>: off}` in factory.yaml plus `FACTORY_OFF=a,b`.
    YAML reads a bare `off` as false, so false and "off" both mean off; true and "on" mean on."""
    env = os.environ if env is None else env
    path = settings_file(repo)
    try:
        doc = yaml.safe_load(path.read_text()) if path.is_file() else None
    except yaml.YAMLError as e:
        raise SchemaError(f"{path}: invalid YAML: {e}") from e
    raw = doc.get("stations") if isinstance(doc, dict) else None
    off: set[str] = set()
    if raw is not None:
        if not isinstance(raw, dict):
            raise SchemaError("`stations` must be a mapping, e.g. `stations: {standards: off}`")
        for sid, value in raw.items():
            if value is False or value == "off":
                off.add(str(sid))
            elif value is not True and value != "on":
                raise SchemaError(f"station `{sid}`: the value must be `off` or `on`")
    off |= {s.strip() for s in env.get("FACTORY_OFF", "").split(",") if s.strip()}
    return frozenset(off)


# ---- L3: risk tiers ----

TIERS = ("low", "normal", "high")
STATION_STATES = ("on", "off", "default")  # default: the flow's own predicate decides
# The rules that turn a milestone's facts into a tier, and the tier into stations. All data: a repo
# overrides any key under `risk:` in factory.yaml (dicts merge, lists replace). The tier of a
# milestone is the highest tier any rule gives it. The `stations` table is a default, not a
# benchmark result: the ablation runs set it.
# Tier by kind, not size (owner 2026-12-13): the size rules (lines, files, history) can raise a
# change to `normal` at most, so they have no `high` bound. `high` comes only from a path category
# (sensitive, migrations, manifests, ci, protected) or the plan's `risky`/`guards` flags.
DEFAULT_RISK: dict[str, Any] = {
    "lines": {"normal": 100},  # added + deleted lines against the milestone base
    "files": {"normal": 6},
    "history": {"normal": 1},  # findings the ledger holds on the touched paths
    "flags": {"risky": "high", "guards": "high"},  # the plan's milestone flags
    "paths": {
        "protected": {"tier": "high", "globs": []},  # plus the engine's and the plan's protected
        "manifests": {"tier": "high", "globs": [
            "package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock",
            "pyproject.toml", "uv.lock", "poetry.lock", "requirements*.txt", "Pipfile*",
            "Gemfile", "Gemfile.lock", "go.mod", "go.sum", "Cargo.toml", "Cargo.lock",
            "pom.xml", "build.gradle*", "composer.json", "composer.lock",
        ]},  # fmt: skip
        "migrations": {"tier": "high", "globs": [
            "migrations/*", "migrate/*", "db/migrate/*", "alembic/*", "prisma/migrations/*",
        ]},  # fmt: skip
        # a lowercase word is a filename token (`authors.md` is not `auth`): see risk.match
        "sensitive": {"tier": "high", "globs": [
            "auth", "authn", "authz", "authentication", "authorization", "oauth", "secret",
            "secrets", "credential", "credentials", "password", "passwords", "token", "tokens",
            "*.pem", "*.key", ".env*",
        ]},  # fmt: skip
        "ci": {"tier": "high", "globs": [
            ".github/*", ".gitlab-ci.yml", ".circleci/*", "Jenkinsfile", "azure-pipelines.yml",
        ]},  # fmt: skip
    },
    "stations": {
        # `verify`: the milestone's agent verifier, off under lean on every tier (owner 2026-12-12):
        # the builder proves each change live and the release's final verify checks the PR head
        # once; a repo sets `risk.stations.high.verify: on` to keep it for its high tier
        # ARCHITECTURE.md is kept current before release on every change (owner 2026-12-13)
        # `ux`: the milestone's UX visit, high tier only; on the light path the one final check
        # drives the changed screens (owner 2026-12-13)
        "low": {"security": "off", "standards": "off", "architecture-check": "on",
                "harden": "off", "score": "off", "verify": "off", "ux": "off"},
        # light path: build, repo checks, one final check
        "normal": {"security": "default", "standards": "off", "harden": "off", "verify": "off",
                   "ux": "off"},
        "high": {"security": "on", "standards": "on", "architecture-check": "on", "verify": "off",
                 "ux": "on"},
    },
}  # fmt: skip


def _merge(base: dict[str, Any], over: Mapping[str, Any], where: str) -> dict[str, Any]:
    out = dict(base)
    for key, value in over.items():
        if key not in base:
            raise SchemaError(f"`{where}.{key}` is not a risk setting")
        if isinstance(base[key], dict):
            if not isinstance(value, dict):
                raise SchemaError(f"`{where}.{key}` must be a mapping")
            out[key] = _merge(base[key], value, f"{where}.{key}")
        else:
            out[key] = value
    return out


def parse_risk(doc: Any) -> dict[str, Any]:
    """DEFAULT_RISK with the `risk:` map of factory.yaml laid over it, checked."""
    raw = doc.get("risk") if isinstance(doc, dict) else None
    if raw is None:
        return DEFAULT_RISK
    if not isinstance(raw, dict):
        raise SchemaError("`risk` must be a mapping")
    # the station and path tables hold open keys (a station id, a path category)
    stations = raw.get("stations") or {}
    paths = raw.get("paths") or {}
    rules = _merge(DEFAULT_RISK, {k: v for k, v in raw.items() if k not in ("stations", "paths")},
                   "risk")  # fmt: skip
    rules["stations"] = {t: dict(s) for t, s in DEFAULT_RISK["stations"].items()}
    for tier, table in stations.items():
        if tier not in TIERS or not isinstance(table, dict):
            raise SchemaError(f"`risk.stations.{tier}` must name a tier of {list(TIERS)}")
        for sid, state in table.items():
            if state is False:  # a bare `off` is YAML for false
                state = "off"
            elif state is True:
                state = "on"
            if state not in STATION_STATES:
                raise SchemaError(f"`risk.stations.{tier}.{sid}` must be one of {STATION_STATES}")
            rules["stations"][tier][str(sid)] = state
    rules["paths"] = {k: dict(v) for k, v in DEFAULT_RISK["paths"].items()}
    for cat, node in paths.items():
        if not isinstance(node, dict) or set(node) - {"tier", "globs"}:
            raise SchemaError(f"`risk.paths.{cat}` takes `tier` and `globs`")
        rules["paths"].setdefault(str(cat), {"tier": "high", "globs": []}).update(node)
    for name in ("lines", "files", "history"):
        v = rules[name].get("normal")
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            raise SchemaError(f"`risk.{name}.normal` must be a whole number")
    tiers = [*rules["flags"].values(), *(p.get("tier") for p in rules["paths"].values())]
    if bad := [t for t in tiers if t not in TIERS]:
        raise SchemaError(f"a risk tier must be one of {list(TIERS)}, not {bad[0]!r}")
    for cat, node in rules["paths"].items():
        if not isinstance(node.get("globs", []), list):
            raise SchemaError(f"`risk.paths.{cat}.globs` must be a list")
    return rules


def _factory_yaml(repo: Path) -> Any:
    path = settings_file(repo)
    try:
        return yaml.safe_load(path.read_text()) if path.is_file() else None
    except yaml.YAMLError as e:
        raise SchemaError(f"{path}: invalid YAML: {e}") from e


CADENCES = ("lean", "full")


def load_cadence(repo: Path) -> str:
    """`cadence:` in factory.yaml. `lean` (the default) runs the milestone's agent verifier on a
    high tier only; `full` runs it on every milestone, as before."""
    doc = _factory_yaml(repo)
    value = doc.get("cadence", "lean") if isinstance(doc, dict) else "lean"
    if value not in CADENCES:
        raise SchemaError(f"`cadence` must be one of {list(CADENCES)}, not {value!r}")
    return str(value)


def load_auto_merge(repo: Path) -> bool:
    """`autoMerge:` in factory.yaml, true by default: every PR the factory opens except a release
    PR is armed for auto-merge once its CI is green. `false` leaves them all to the owner."""
    doc = _factory_yaml(repo)
    value = doc.get("autoMerge", True) if isinstance(doc, dict) else True
    if not isinstance(value, bool):
        raise SchemaError(f"`autoMerge` must be true or false, not {value!r}")
    return value


DESIGN_TOOLS = ("builtin", "impeccable", "claude-design")


def load_design(repo: Path) -> str:
    """`design: {tool: ...}` in factory.yaml; `builtin` when the key is absent."""
    doc = _factory_yaml(repo)
    raw = doc.get("design") if isinstance(doc, dict) else None
    tool = raw.get("tool", "builtin") if isinstance(raw, dict) else "builtin"
    if raw is not None and not isinstance(raw, dict):
        raise SchemaError("`design` must be a mapping: `design: {tool: builtin}`")
    if tool not in DESIGN_TOOLS:
        raise SchemaError(f"`design.tool` must be one of {list(DESIGN_TOOLS)}, not {tool!r}")
    return str(tool)


def load_visual(repo: Path) -> dict[str, Any] | None:
    """`visual:` in factory.yaml (fonts, viewports, screens: see `stepkit.visualcheck`), None when
    the repo declares none."""
    from factory_engine.stepkit import visualcheck

    doc = _factory_yaml(repo)
    try:
        return visualcheck.config(doc.get("visual") if isinstance(doc, dict) else None)
    except ValueError as e:
        raise SchemaError(str(e)) from e


def load_risk(repo: Path) -> dict[str, Any]:
    return parse_risk(_factory_yaml(repo))


# ---- L6: how long stored notes live ----

DEFAULT_MEMORY: dict[str, Any] = {
    "noteDays": 30,  # a note of a ledger expires this long after it was written
    "itemDays": None,  # an open item never expires by default
    "noteTypes": ["decide", "decided", "handoff", "score"],  # the ledger records that are notes
}


def load_memory(repo: Path) -> dict[str, Any]:
    doc = _factory_yaml(repo)
    raw = doc.get("memory") if isinstance(doc, dict) else None
    if raw is None:
        return dict(DEFAULT_MEMORY)
    if not isinstance(raw, dict) or set(raw) - set(DEFAULT_MEMORY):
        raise SchemaError(f"`memory` takes only {sorted(DEFAULT_MEMORY)}")
    out = {**DEFAULT_MEMORY, **raw}
    for key in ("noteDays", "itemDays"):
        v = out[key]
        if v is not None and (isinstance(v, bool) or not isinstance(v, int) or v < 1):
            raise SchemaError(f"`memory.{key}` must be a whole number of days, or null")
    if not isinstance(out["noteTypes"], list):
        raise SchemaError("`memory.noteTypes` must be a list of ledger record types")
    return out
