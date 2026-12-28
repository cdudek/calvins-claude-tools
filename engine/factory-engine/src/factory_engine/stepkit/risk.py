"""risk-tier (L3): measure the diff against the milestone's base, then let `factory_engine.risk`
decide. The measuring is the only part that touches git; a diff that cannot be read is tier high."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_engine import ci_paths, risk
from factory_engine.config import TIERS, load_risk
from factory_engine.record import RunRecord
from factory_engine.stepkit.kit import Kit, inputs, milestone_of, result
from factory_engine.stepkit.simple import status_eval
from factory_engine.store import GitRefStore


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


TIER_APPROVAL = "tier-approval"  # the item kind a plan with no recorded tier opens for the owner


def parent_record(kit: Kit, run: str) -> RunRecord | None:
    """The run record that owns this child run (`<run>/<milestone>`), None for a top-level run."""
    parent = run.rpartition("/")[0]
    repo = Path(getattr(kit.change, "repo", kit.cwd))
    return GitRefStore(repo, parent).load() if parent else None


def in_round(kit: Kit, run: str, review: str) -> list[dict[str, str]]:
    """The findings of a release review the owner sent to a builder and nothing has closed since:
    that review is asked about each, or its silence would say nothing."""
    parent = parent_record(kit, run)
    return [{"id": str(i["id"]), "finding": str(i.get("reason") or "")}
            for i in (parent.items if parent else [])
            if i["step"] == f"release/{review}" and i.get("fixRound") is not None
            and not i.get("closed")]  # fmt: skip


OWNER_STEP = "release/owner"


def owner_state(parent: RunRecord | None) -> tuple[dict[str, str], set[str]]:
    """The owner's own findings (`factory finding`) the run record holds, id -> finding, and the
    ids it has settled: closed as fixed or as the same finding, or answered "go on with it" or
    "ship what passes". Empty for a top-level run."""
    from factory_engine.questions import accepted_ids

    if parent is None:
        return {}, set()
    held = {i["id"]: str(i.get("reason") or "").removeprefix("owner: ")
            for i in parent.items if i["step"] == OWNER_STEP}  # fmt: skip
    done = {i["id"] for i in parent.items if i["step"] == OWNER_STEP
            and str(i.get("closed") or "").startswith(("Fixed", "Same finding"))}  # fmt: skip
    return held, done | (accepted_ids(parent) & set(held))


def approved_tier(parent: RunRecord | None) -> str:
    """The tier the parent run holds for the plan: what it persisted (`plannedTier`), else the tier
    of an item of kind tier-approval the owner answered `accept`. "" when there is none."""
    if parent is None:
        return ""
    if (tier := parent.plan.get("plannedTier")) in TIERS:
        return str(tier)
    for q in parent.questions:
        if q.get("status") != "answered" or q.get("kind") != "item" or q.get("recorded") is False:
            continue  # `recorded` False: the ledger does not hold the answer yet
        accepted = any(o["key"] == q["answer"] and o["action"] == "accept" for o in q["options"])
        item = next((i for i in parent.items if i["id"] == q["id"]), None)
        if accepted and item and item.get("kind") == TIER_APPROVAL and item.get("tier") in TIERS:
            return str(item["tier"])
    return ""


def scope_stop(
    kit: Kit, ins: dict[str, Any], parent: RunRecord | None = None
) -> tuple[str, list[dict[str, Any]]]:
    """The release's last word before the PR: the owner question when the final candidate's own
    tier (from the paths the PR changes) is above the tier the plan was approved at, else "". Runs
    on the final candidate, so a fix round that added a sensitive path is seen. When git cannot
    list the paths the scope is unchecked, so nothing is published. With no recorded tier the
    parent run's tier (the owner's answer) stands in; without one, a high diff stops the run and
    opens one `tier-approval` item."""
    recorded = ins.get("plannedTier")
    if recorded not in TIERS:
        recorded = approved_tier(parent)
    # no recorded tier never releases a high diff: it is checked as a normal plan, so only a
    # high-tier path is over it
    planned = recorded if recorded in TIERS else "normal"
    paths = release_paths(kit, ins)
    if paths is None:
        return (
            "git cannot list the paths this PR changes against its base: the scope is unchecked",
            [],
        )
    protected = tuple(g for g in ins.get("protected") or [] if isinstance(g, str))
    repo = Path(getattr(kit.change, "repo", kit.cwd))
    over = scope_check(paths, planned, protected, load_risk(repo))
    if over and recorded not in TIERS:
        names = "; ".join(over["paths"][:8])
        why = (
            "No tier was recorded for this plan, and its diff is high-tier: "
            f"{names}. Answer the open question to ship it at high tier, or take those files out "
            "of the change."
        )
        item = {
            "kind": TIER_APPROVAL, "tier": "high", "reason": (
                f"The change edits {names}; shipping it needs a recorded tier. High means you "
                "review and merge the release PR."
            ),
            "paths": [p.partition(" (")[0] for p in over["paths"]],
        }  # fmt: skip
        return why, [item]
    return (str(over["note"]) if over else ""), []


def scope_problem(kit: Kit, ins: dict[str, Any], parent: RunRecord | None = None) -> str:
    return scope_stop(kit, ins, parent)[0]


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
