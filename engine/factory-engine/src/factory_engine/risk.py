"""L3: the risk tier of a milestone, decided in code from facts and a rules table (config.py).

The tier is the highest tier any rule gives: the plan's flags, the size of the diff against the
milestone base, the touched paths by category, and the findings the ledger holds on those paths.
Size and history raise a tier to `normal` at most: `high` is a kind of change (a path category or
a plan flag), never a number of lines.
The `stations` table of the rules then says which stations run at that tier. No model decides any
of it, and nothing here names a stack: file names and path patterns are config.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from factory_engine.config import TIERS
from factory_engine.profiles import PROTECTED
from factory_engine.record import undetailed_ids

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


def _tokens(part: str) -> list[str]:
    """The words of a file or folder name: `authService.ts` is auth, service, ts."""
    return re.split(r"[^a-z0-9]+", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", part).lower())


STYLESHEETS = (".css", ".scss", ".sass", ".less")


def match(path: str, glob: str) -> bool:
    """A glob of lowercase letters only is a word: it matches a whole word of any folder or file
    name (`token` matches `token.ts` and `api-token/`, never `tokenizer` or `authors`). Any other
    glob without a slash matches any one folder or file name on the path; one with a slash is a
    path pattern that may sit under any folder. `*` crosses slashes."""
    if glob.isalpha() and glob.islower():
        if path.lower().endswith(STYLESHEETS):  # design `tokens.css` holds no secret
            return False
        return any(glob in _tokens(part) for part in path.split("/"))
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


def tracked(root: Path) -> list[str]:
    """The files git tracks under `root` (none when it is no repository)."""
    p = subprocess.run(["git", "-C", str(root), "ls-files"], capture_output=True, text=True)
    return p.stdout.splitlines() if p.returncode == 0 else []


def expand(globs: Iterable[str], tree: list[str]) -> tuple[str, ...]:
    """The globs as written plus every file of `tree` a wildcard one covers: `src/**` owns
    `src/auth/session.py`, so a plan owning it is as sensitive as that file."""
    out = list(globs)
    for g in globs:
        if any(c in g for c in "*?["):
            out += [p for p in tree if fnmatchcase(p, g)]
    return tuple(dict.fromkeys(out))


def plan_tier(
    milestones: list[dict[str, Any]],
    protected: Iterable[str],
    rules: dict[str, Any],
    root: Path | None = None,
) -> str:
    """The tier a plan implies before anything is built: its flags and the paths its tasks own,
    wildcards expanded against the files of `root`. `high` runs the full multi-milestone path with
    every review; anything else the light one."""
    owned = [
        f for m in milestones for t in m.get("tasks") or []
        for f in [*(t.get("files") or []), *(t.get("allowTestEdits") or [])] if isinstance(f, str)
    ]  # fmt: skip
    paths = expand(owned, tracked(root) if root else [])
    sig = Signals(
        risky=any(m.get("risky") for m in milestones),
        guards=any(m.get("guards") for m in milestones),
        paths=paths,
        protected=tuple(protected),
    )
    return classify(sig, rules)[0]


def collapses(
    milestones: list[dict[str, Any]],
    protected: Iterable[str],
    work_type: str | None,
    rules: dict[str, Any],
    root: Path | None = None,
) -> bool:
    """Whether the run builds these milestones as ONE session (the light path): the run and the
    plan check's start order both ask here."""
    if not milestones or undetailed_ids(milestones):
        return False
    if work_type == "migration":  # expand, backfill and contract keep their gates
        return False
    return plan_tier(milestones, protected, rules, root) != "high"


def collapse(milestones: list[dict[str, Any]]) -> dict[str, Any]:
    """The light path's one milestone: every task in plan order, the union of what they cover. It
    keeps the last milestone's id (the release keys its receipts on the last one) and builds in
    one session (`session`), so there is one branch, one gate and one builder visit."""
    last = milestones[-1]
    covers = list(dict.fromkeys(r for m in milestones for r in m.get("covers") or []))
    touch = list(dict.fromkeys(g for m in milestones for g in m.get("mayTouch") or []))
    return {
        **last,
        "tasks": [t for m in milestones for t in m.get("tasks") or []],
        "covers": covers, "mayTouch": touch, "needs": [], "session": True,
        "ui": any(m.get("ui") for m in milestones),
    }  # fmt: skip
