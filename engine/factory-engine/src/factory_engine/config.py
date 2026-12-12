"""`.factory/factory.yaml`: the `roles:` map is read here and the `tests:` map is checked (the
task lifecycle reads it). Other keys (the tracker, M3) are somebody else's and are never
rejected."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from factory_engine.schema import SchemaError

KINDS = ("claude", "codex")
# The only roles whose retry may resume their own session (D7). Everything else starts fresh.
BUILDER_ROLES = frozenset({"builder"})
_ROLE_KEYS = {"kind", "model", "effort", "fast", "idleTimeout", "deadline"}


@dataclass(frozen=True)
class Role:
    kind: str = "claude"
    model: str | None = None
    effort: str | None = None
    fast: bool = False  # claude fast mode; only on an opus or fable model
    idle_timeout: float = 600.0  # seconds without a line of output
    deadline: float = 3600.0  # seconds in total


# Roles the engine itself needs a model for; factory.yaml's `roles:` overrides them.
DEFAULT_ROLES = {
    "rules-planner": Role(model="opus"),
    "planner": Role(model="opus", effort="high"),  # `factory plan`: an issue to a change folder
}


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
        for key in ("model", "effort"):
            if node.get(key) is not None and not isinstance(node[key], str):
                raise SchemaError(f"{where}: `{key}` must be a string")
        if not isinstance(node.get("fast", False), bool):
            raise SchemaError(f"{where}: `fast` must be true or false")
        times = {}
        for key, attr in (("idleTimeout", "idle_timeout"), ("deadline", "deadline")):
            v = node.get(key)
            if v is not None:
                if isinstance(v, bool) or not isinstance(v, int | float) or v <= 0:
                    raise SchemaError(f"{where}: `{key}` must be a positive number of seconds")
                times[attr] = float(v)
        roles[str(name)] = Role(
            kind, node.get("model"), node.get("effort"), bool(node.get("fast")), **times
        )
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


def load_roles(repo: Path) -> dict[str, Role]:
    path = repo / ".factory" / "factory.yaml"
    if not path.is_file():
        return {}
    try:
        doc = yaml.safe_load(path.read_text())
        check_tests(doc)
        return parse_roles(doc)
    except yaml.YAMLError as e:
        raise SchemaError(f"{path}: invalid YAML: {e}") from e


def score_enabled(repo: Path) -> bool:
    """`score: true` in factory.yaml turns the run-scorer on. Off by default: the score is advice
    for improving the factory itself, and costs an agent visit per run."""
    path = repo / ".factory" / "factory.yaml"
    doc = yaml.safe_load(path.read_text()) if path.is_file() else None
    return isinstance(doc, dict) and doc.get("score") is True


def stations_off(repo: Path, env: Mapping[str, str] | None = None) -> frozenset[str]:
    """Stations switched off: `stations: {<step-id>: off}` in factory.yaml plus `FACTORY_OFF=a,b`.
    YAML reads a bare `off` as false, so false and "off" both mean off; true and "on" mean on."""
    env = os.environ if env is None else env
    path = repo / ".factory" / "factory.yaml"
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
