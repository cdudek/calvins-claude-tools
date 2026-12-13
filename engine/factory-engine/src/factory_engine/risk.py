"""L3: the risk tier of a milestone, decided in code from facts and a rules table (config.py).

The tier is the highest tier any rule gives: the plan's flags, the size of the diff against the
milestone base, the touched paths by category, and the findings the ledger holds on those paths.
The `stations` table of the rules then says which stations run at that tier. No model decides any
of it, and nothing here names a stack: file names and path patterns are config.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import Any

from factory_engine.config import TIERS
from factory_engine.profiles import PROTECTED

# Paths the engine and the owner write on a run (the same ones ledger.code_sha leaves out): they
# are never a signal about the code.
RUN_PATHS = ("changes/", "plan.md", "specs/", ".factory/")
# Stations whose flow predicate already runs them for a risky change (the release runs security when
# any milestone it ships is risky): `default` means that predicate, so the tier adds nothing.
# Every other station runs at `default`.
GATED = frozenset({"security"})


@dataclass(frozen=True)
class Signals:
    risky: bool = False
    guards: bool = False
    lines: int = 0
    files: int = 0
    paths: tuple[str, ...] = ()
    protected: tuple[str, ...] = ()  # the plan's own protected globs
    history: int = 0  # ledger findings on the touched paths
    unmeasured: str = ""  # why the diff could not be read (then the tier is high)
    others: dict[str, str] = field(default_factory=dict)  # milestone id -> tier, for the release


def is_run_path(path: str) -> bool:
    return any(path == p or path.startswith(p) for p in RUN_PATHS)


def match(path: str, glob: str) -> bool:
    """A glob without a slash matches any one folder or file name on the path; one with a slash is
    a path pattern that may sit under any folder. `*` crosses slashes."""
    if "/" not in glob:
        return any(fnmatchcase(part, glob) for part in path.split("/"))
    return fnmatchcase(path, glob) or fnmatchcase("/" + path, "*/" + glob)


def categories(path: str, rules: dict[str, Any], protected: Iterable[str] = ()) -> list[str]:
    out = []
    for cat, node in rules["paths"].items():
        globs = list(node.get("globs") or [])
        if cat == "protected":
            globs += [*PROTECTED, *protected]
        if any(match(path, g) for g in globs):
            out.append(cat)
    return out


def _step(value: int, bounds: dict[str, int]) -> str:
    if value >= bounds["high"]:
        return "high"
    return "normal" if value >= bounds["normal"] else "low"


def classify(sig: Signals, rules: dict[str, Any]) -> tuple[str, list[str]]:
    """The tier and the reasons that raised it."""
    tier, why = "low", []

    def raise_to(t: str, reason: str) -> None:
        nonlocal tier
        if t != "low":
            why.append(f"{reason} -> {t}")
        tier = max(tier, t, key=TIERS.index)

    if sig.unmeasured:
        raise_to("high", f"the diff cannot be measured ({sig.unmeasured})")
    for flag in ("risky", "guards"):
        if getattr(sig, flag):
            raise_to(rules["flags"][flag], f"the plan marks the milestone {flag}")
    raise_to(_step(sig.lines, rules["lines"]), f"{sig.lines} lines changed")
    raise_to(_step(sig.files, rules["files"]), f"{sig.files} files changed")
    for path in sig.paths:
        for cat in categories(path, rules, sig.protected):
            raise_to(rules["paths"][cat]["tier"], f"{path} is a {cat} path")
    raise_to(
        _step(sig.history, rules["history"]), f"{sig.history} earlier finding(s) on these paths"
    )
    for mid, t in sorted(sig.others.items()):
        raise_to(t, f"milestone {mid} is {t}")
    if tier == "low":
        why.append(f"{sig.lines} lines in {sig.files} files, no flag, no sensitive path")
    return tier, list(dict.fromkeys(why))


def stations_run(tier: str, rules: dict[str, Any]) -> dict[str, bool]:
    """station -> does it run at this tier. `default` runs a station unless the flow already gates
    it (then the flow's predicate alone decides, so this says False)."""
    table = rules["stations"]
    every = {s for t in TIERS for s in table.get(t, {})}
    out = {}
    for s in sorted(every):
        state = table.get(tier, {}).get(s, "default")
        out[s] = state == "on" or (state == "default" and s not in GATED)
    return out


def history_count(records: list[dict[str, Any]], paths: Iterable[str]) -> int:
    """How many `open` ledger records cite one of these paths (`file`, `files`, or a `finding`)."""
    want = set(paths)
    n = 0
    for r in records:
        if r.get("t") != "open":
            continue
        cited = [r.get("file"), *(r.get("files") or []), (r.get("finding") or {}).get("file")]
        n += bool(want & {c for c in cited if isinstance(c, str)})
    return n


def decide(sig: Signals, rules: dict[str, Any]) -> dict[str, Any]:
    """The step output: the tier, why, which stations run, and the reason each skipped one gets."""
    tier, why = classify(sig, rules)
    run = stations_run(tier, rules)
    note = f"tier {tier}: " + "; ".join(why)
    return {
        "status": "tiered", "tier": tier, "why": why, "lines": sig.lines, "files": sig.files,
        "run": run, "skips": {s: note for s, on in run.items() if not on},
    }  # fmt: skip
