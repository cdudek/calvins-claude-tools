"""The factory gate shares CI's rules file (owner 2026-12-13).

When `.github/ci-paths.json` exists at the BASE commit, the engine reads it with the semantics of
the blueprint selector `core/references/ci-select.py`, so the gate and CI never disagree about a
change: for each changed path the first matching rule wins (`*` crosses `/`); the jobs are the union
over the paths and the tier is the strictest (ask > show > ship). A path no rule matches selects
every job and is `ask`, so do an empty diff and unreadable rules. Workflows, the rules file,
`scripts/ci-*` and `terraform/*` are always every job and `ask`, whatever the rules say. The rules
come from the base, so a change cannot relabel its own paths. No file at the base: `None`, and the
factory behaves as it did before this file existed.
"""

from __future__ import annotations

import fnmatch
import json
from pathlib import Path
from typing import Any

from factory_engine.stepkit.kit import Shell

STAGES = ["static", "unit", "build", "extras"]
TIERS = {"ship": 0, "show": 1, "ask": 2}
RULES = ".github/ci-paths.json"
PROTECTED = (".github/workflows/*", RULES, "scripts/ci-*", "terraform/*")
# Paths that run nothing: only a change made of these may skip the suites on an empty selection.
DOC_SUFFIXES = (".md", ".mdx", ".txt", ".rst", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp")


class Unreadable(Exception):
    pass


def parse(text: str) -> tuple[list[str], list[dict[str, Any]]]:
    """(jobs, rules) of the file's text, or raise Unreadable."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise Unreadable(f"{RULES} is not JSON: {e}") from e
    if not isinstance(data, dict) or not isinstance(data.get("rules"), list):
        raise Unreadable(f"{RULES} must be an object with a `rules` list")
    jobs = data.get("jobs", STAGES)
    if not (isinstance(jobs, list) and jobs and all(isinstance(j, str) for j in jobs)):
        raise Unreadable("`jobs` must be a nonempty list of job names")
    for number, rule in enumerate(data["rules"], 1):
        ok = isinstance(rule, dict) and isinstance(rule.get("tier"), str) and rule["tier"] in TIERS
        ok = ok and isinstance(rule.get("paths"), list) and bool(rule["paths"])
        ok = ok and all(isinstance(p, str) for p in rule["paths"])
        run = rule.get("run") if ok else None
        ok = ok and (run == "all" or (isinstance(run, list) and all(j in jobs for j in run)))
        if not ok:
            raise Unreadable(f"{RULES} rule {number} needs `paths`, `tier` and `run`")
    return jobs, data["rules"]


def matches(path: str, patterns: Any) -> bool:
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)


def select(
    paths: list[str], jobs: list[str], rules: list[dict[str, Any]]
) -> tuple[list[str], str, list[str]]:
    """(jobs, tier, reasons) for the changed paths."""
    if not paths:
        return jobs, "ask", ["empty diff: every job, ask"]
    chosen: set[str] = set()
    tier, reasons = "ship", []
    for path in paths:
        if matches(path, PROTECTED):
            run, level, why = jobs, "ask", "gate file"
        else:
            hit = next((r for r in rules if matches(path, r["paths"])), None)
            if hit is None:
                run, level, why = jobs, "ask", "no rule"
            else:
                run = jobs if hit["run"] == "all" else hit["run"]
                level, why = hit["tier"], f"rule {rules.index(hit) + 1}"
        chosen.update(run)
        if TIERS[level] > TIERS[tier]:
            tier = level
        reasons.append(f"{path}: {why} -> {level}, {list(run)}")
    return [j for j in jobs if j in chosen], tier, reasons


def for_candidate(shell: Shell, cwd: Path, base: str, head: str = "HEAD") -> dict[str, Any] | None:
    """What CI will select for `base...head`: `{jobs, tier, docsOnly, reasons, baseRef, base,
    head}`, or None when the base has no rules file (behave as before). Unreadable rules, or a
    diff git cannot give, select every job and are `ask`. `docsOnly` (the suites may be skipped)
    needs no job selected AND every changed path to be documentation: an unrecognised file is
    verified. The selection names the commits it was made for: `current` recomputes it when
    either moved."""
    code, _ = shell.run(["git", "cat-file", "-e", f"{base}:{RULES}"], cwd)
    if code != 0:
        return None
    jobs = STAGES
    try:
        code, text = shell.run(["git", "show", f"{base}:{RULES}"], cwd)
        if code != 0:
            raise Unreadable(f"{RULES} is unreadable at {base}")
        jobs, rules = parse(text)
        code, out = shell.run(
            ["git", "diff", "--name-only", "--no-renames", "--ignore-submodules=none",
             f"{base}...{head}"], cwd,
        )  # fmt: skip
        if code != 0:
            raise Unreadable(f"git diff {base}...{head} failed")
        names = [p for p in out.splitlines() if p.strip()]
        chosen, tier, reasons = select(names, jobs, rules)
    except Unreadable as e:
        names = []
        chosen, tier, reasons = jobs, "ask", [f"{e}: every job, ask"]
    docs = not chosen and all(p.lower().endswith(DOC_SUFFIXES) for p in names)
    return {
        "jobs": chosen, "tier": tier, "docsOnly": docs, "reasons": reasons,
        "baseRef": base, "base": _rev(shell, cwd, base), "head": _rev(shell, cwd, head),
    }  # fmt: skip


def _rev(shell: Shell, cwd: Path, ref: str) -> str:
    code, out = shell.run(["git", "rev-parse", "--verify", "--quiet", ref], cwd)
    return out.strip() if code == 0 else ""


def current(shell: Shell, cwd: Path, ci: Any) -> dict[str, Any] | None:
    """`ci` while it is the selection for the base and the candidate as they are now, else the
    selection recomputed (a base merge or a fix makes a new candidate; None when the base no
    longer has a rules file). A selection that names no base cannot be recomputed: it is every job
    and `ask`."""
    if not isinstance(ci, dict):
        return None
    ref = str(ci.get("baseRef") or "")
    if not ref:
        return {"jobs": STAGES, "tier": "ask", "docsOnly": False,
                "reasons": ["the CI selection names no base: every job"]}  # fmt: skip
    if ci.get("base") and (ci["base"], ci.get("head")) == (
        _rev(shell, cwd, ref),
        _rev(shell, cwd, "HEAD"),
    ):
        return ci
    return for_candidate(shell, cwd, ref)
