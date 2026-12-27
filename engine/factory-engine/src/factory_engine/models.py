"""The model aliases a plan's tasks name (`haiku`, `sonnet`, `opus`) and what each resolves to.

The claude CLI takes the alias and resolves it itself, and an alias can change meaning between two
milestones. The only offline source is the `ANTHROPIC_DEFAULT_<ALIAS>_MODEL` variable the CLI also
reads; without it the alias is recorded as `unresolved` (shortcut: no probe call, so a change on
the provider's side is not seen, only a change of that variable).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

UNRESOLVED = "unresolved"


def aliases(plan: Mapping[str, Any]) -> list[str]:
    """The aliases the plan's tasks name, sorted."""
    tasks = [t for m in plan.get("milestones") or [] for t in m.get("tasks") or []]
    return sorted({str(t["model"]) for t in tasks if isinstance(t, Mapping) and t.get("model")})


def resolve(names: list[str], env: Mapping[str, str] | None = None) -> dict[str, str]:
    env = os.environ if env is None else env
    return {
        n: env.get(f"ANTHROPIC_DEFAULT_{n.upper()}_MODEL", "").strip() or UNRESOLVED for n in names
    }


def lines(resolved: Mapping[str, str]) -> list[str]:
    return [f"model {a} -> {r}" for a, r in resolved.items()]


def resume_notes(plan: Mapping[str, Any], env: Mapping[str, str] | None = None) -> list[str]:
    """One line per alias whose resolution differs from the one GO recorded."""
    was = dict(plan.get("resolvedModels") or {})
    now = resolve(list(was), env)
    return [f"model {a} resolved to {was[a]} at GO and now resolves to {now[a]}"
            for a in was if now[a] != was[a]]  # fmt: skip
