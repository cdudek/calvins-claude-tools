"""risk-tier (L3): measure the diff against the milestone's base, then let `factory_engine.risk`
decide. The measuring is the only part that touches git; a diff that cannot be read is tier high."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_engine import ci_paths, risk
from factory_engine.config import TIERS, load_risk
from factory_engine.stepkit.kit import Kit, inputs, milestone_of, result
from factory_engine.stepkit.simple import status_eval


def base_ref(kit: Kit, ins: dict[str, Any]) -> str | None:
    """The first ref of: the change's integration ref, the base branch, origin's base."""
    ship = dict(ins.get("shipping") or {})
    slug = str((ins.get("change") or {}).get("slug", ""))
    base = str(ship.get("base") or "main")
    refs = ([f"refs/factory/{slug}/integration"] if ship.get("integration") else []) + [
        base, f"origin/{base}",
    ]  # fmt: skip
    for ref in refs:
        if kit.shell.run(["git", "rev-parse", "--verify", "--quiet", ref], kit.cwd)[0] == 0:
            return ref
    return None


def pr_base(kit: Kit, ins: dict[str, Any]) -> str:
    """The ref the release PR merges into (origin's tip first), "" when git has neither."""
    base = str(dict(ins.get("shipping") or {}).get("base") or "main")
    for ref in (f"origin/{base}", base):
        if kit.shell.run(["git", "rev-parse", "--verify", "--quiet", ref], kit.cwd)[0] == 0:
            return ref
    return ""


def measure(kit: Kit, ins: dict[str, Any]) -> tuple[int, int, list[str], str]:
    """(lines, files, paths, why-unmeasured) of base...HEAD, without the paths a run writes."""
    ref = base_ref(kit, ins)
    if ref is None:
        return 0, 0, [], "no base ref found"
    code, out = kit.shell.run(["git", "diff", "--numstat", f"{ref}...HEAD"], kit.cwd)
    if code != 0:
        return 0, 0, [], f"git diff against {ref} failed"
    lines, paths = 0, []
    for row in out.splitlines():
        parts = row.split("\t")
        if len(parts) != 3 or risk.is_run_path(parts[2]):
            continue
        # a binary file counts as one line, so it is never size zero
        lines += sum(int(p) if p.isdigit() else 0 for p in parts[:2]) or 1
        paths.append(parts[2])
    return lines, len(paths), paths, ""


def scope_check(
    paths: list[str], planned: str, protected: tuple[str, ...], rules: dict[str, Any]
) -> dict[str, Any] | None:
    """The release's own tier from the changed paths alone (size and history never leave the
    light path), against the tier the plan was approved at. None while it stays within it."""
    rank = TIERS.index
    over = []
    for path in paths:
        sig = risk.Signals(paths=(path,), protected=protected)
        if rank(risk.classify(sig, rules)[0]) > rank(planned):
            over.append(f"{path} ({', '.join(risk.categories(path, rules, protected))})")
    if not over:
        return None
    actual = risk.classify(risk.Signals(paths=tuple(paths), protected=protected), rules)[0]
    note = (
        f"The diff leaves the approved scope: {'; '.join(over[:8])} make this a {actual}-tier "
        f"change, but the plan was approved as {planned}. Approve a plan for the {actual} tier "
        "(run `factory plan` again), or take those files out of the change."
    )
    return {"planned": planned, "actual": actual, "paths": over, "note": note}


def release_paths(kit: Kit, ins: dict[str, Any]) -> list[str] | None:
    """What the PR changes: the PR base to the candidate, renames off (a moved file is a delete
    and an add). None when git cannot say."""
    base = pr_base(kit, ins)
    if not base:
        return None
    code, out = kit.shell.run(["git", "diff", "--name-only", "--no-renames", f"{base}...HEAD"],
                              kit.cwd)  # fmt: skip
    if code != 0:
        return None
    return [p for p in out.splitlines() if p.strip() and not risk.is_run_path(p)]


def scope_problem(kit: Kit, ins: dict[str, Any]) -> str:
    """The release's last word before the PR: the owner question when the final candidate's own
    tier (from the paths the PR changes) is above the tier the plan was approved at, else "". Runs
    on the final candidate, so a fix round that added a sensitive path is seen. When git cannot
    list the paths the scope is unchecked, so nothing is published."""
    recorded = ins.get("plannedTier")
    # no recorded tier never releases a high diff: it is checked as a normal plan, so only a
    # high-tier path is over it
    planned = recorded if recorded in TIERS else "normal"
    paths = release_paths(kit, ins)
    if paths is None:
        return "git cannot list the paths this PR changes against its base: the scope is unchecked"
    protected = tuple(g for g in ins.get("protected") or [] if isinstance(g, str))
    repo = Path(getattr(kit.change, "repo", kit.cwd))
    over = scope_check(paths, planned, protected, load_risk(repo))
    if over and recorded not in TIERS:
        return (
            "No tier was recorded for this plan, and its diff is high-tier: "
            f"{'; '.join(over['paths'][:8])}. Run `factory plan` so intake records one, or take "
            "those files out of the change."
        )
    return str(over["note"]) if over else ""


def risk_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    ins, m = inputs(doc), milestone_of(doc)
    repo = Path(getattr(kit.change, "repo", kit.cwd))
    lines, files, paths, unmeasured = measure(kit, ins)
    protected = tuple(g for g in ins.get("protected") or [] if isinstance(g, str))
    tiers = {k: str((v or {}).get("tier")) for k, v in dict(ins.get("tiers") or {}).items()}
    sig = risk.Signals(
        risky=bool(m.get("risky")), guards=bool(m.get("guards")), lines=lines, files=files,
        paths=tuple(paths), protected=protected,
        history=risk.history_count(kit.change.records(), paths), unmeasured=unmeasured,
        others={k: t for k, t in tiers.items() if t in ("normal", "high")},
    )  # fmt: skip
    rules = load_risk(repo)
    out = risk.decide(sig, rules)
    if ins.get("ci") and (base := pr_base(kit, ins)):  # the release: what CI will select
        if found := ci_paths.for_candidate(kit.shell, kit.cwd, base):  # None: no rules file
            out["ci"] = found
    return result(output=out, log=f"tier {out['tier']}: " + "; ".join(out["why"]))


def risk_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return status_eval(doc, ("tiered",), "tiered")
