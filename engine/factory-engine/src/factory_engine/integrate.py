"""`update` and `integrate`, native (port batch P5).

Both work on a milestone checkout (`kit.cwd`, on its milestone branch) through the kit's shell.
The local integration ref `refs/factory/<slug>/integration` is advanced only by compare-and-swap
(`update-ref <ref> <new> <old>`): a tip that moved since the milestone was cut is `moved` (A1-4),
which the flow answers with a refresh, never a retry. The mandatory receipts are checked by the
step (`stepkit.publish.integrate_run`) before this runs.

The milestone's recorded target is read from `.factory/state/<M>.json`, the file `target` writes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from factory_engine.basetip import cut_ref
from factory_engine.stepkit.app import restore_recorded_dirt
from factory_engine.stepkit.kit import Kit

ZERO = "0" * 40
IDENT = ["-c", "user.name=factory", "-c", "user.email=factory@localhost"]


def local_ref(slug: str) -> str:
    return f"refs/factory/{slug}/integration"


def _rev(kit: Kit, ref: str) -> str | None:
    rc, out = kit.shell.run(
        ["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], kit.cwd
    )
    return out.strip() if rc == 0 and out.strip() else None


def _is_ancestor(kit: Kit, old: str, new: str) -> bool:
    return kit.shell.run(["git", "merge-base", "--is-ancestor", old, new], kit.cwd)[0] == 0


def tip_ref(kit: Kit, ship: dict[str, Any], slug: str) -> str:
    """What milestones are cut from and merged into: the local integration ref once it exists,
    else origin's integration branch (or base)."""
    if ship.get("integration") and _rev(kit, local_ref(slug)):
        return local_ref(slug)
    if ship.get("integration"):
        return f"refs/remotes/origin/{ship['integration']}"
    return cut_ref(str(ship.get("base") or "main"))


def recorded_target(cwd: Path, ms: str) -> str | None:
    try:
        target = json.loads((cwd / ".factory" / "state" / f"{ms}.json").read_text()).get("target")
        return str(target) if target else None
    except (OSError, ValueError, AttributeError):
        return None


# ---- update ----


def advance_local(kit: Kit, ship: dict[str, Any], slug: str) -> bool:
    """Fast-forward the local integration ref to the moved base when it holds nothing of its own
    (an ancestor of the base), so a fix that landed on the base reaches the milestones. True when
    it moved; a ref with its own commits is left for sync-base."""
    local = _rev(kit, local_ref(slug))
    if not (ship.get("integration") and local):
        return False
    kit.shell.run(["git", "fetch", "-q", "--", "origin"], kit.cwd)
    base = _rev(kit, cut_ref(str(ship.get("base") or "main")))
    if not base or base == local or not _is_ancestor(kit, local, base):
        return False
    return kit.shell.run(["git", "update-ref", local_ref(slug), base, local], kit.cwd)[0] == 0


def update(kit: Kit, ship: dict[str, Any], slug: str, plan: str) -> tuple[bool, str]:
    """Merge the integration tip into the checked-out milestone branch. A conflict that only
    touches the run's own files (`.factory/**`, the plan's progress log) is settled here; any
    other conflict stays in progress for a builder (sync-base does the same), never aborted."""
    advance_local(kit, ship, slug)
    tip = tip_ref(kit, ship, slug)
    if tip.startswith("refs/remotes/"):  # `target --resume` fetches too: merge what it will record
        kit.shell.run(["git", "fetch", "-q", "--", "origin"], kit.cwd)
    if _is_ancestor(kit, tip, "HEAD"):
        return True, f"already contains {tip}"
    restore_recorded_dirt(kit.cwd)  # the app's own rewrite of a tracked file is not in the way
    rc, out = kit.shell.run(
        ["git", *IDENT, "-c", "merge.conflictStyle=merge", "merge", "--no-edit", "-m",
         "chore(factory): sync the integration tip into the milestone", tip], kit.cwd
    )
    if rc == 0:
        return True, f"now contains {tip}"
    _, names = kit.shell.run(["git", "diff", "--name-only", "--diff-filter=U"], kit.cwd)
    conflicted = [x for x in names.splitlines() if x.strip()]
    if conflicted and all(f == plan or f.startswith(".factory/") for f in conflicted):
        from factory_engine.stepkit.simple import union_progress

        for f in conflicted:
            if f == plan:
                path = kit.cwd / f
                path.write_text(union_progress(path.read_text()))
            elif kit.shell.run(["git", "checkout", "--theirs", "--", f], kit.cwd)[0] != 0:
                kit.shell.run(["git", "rm", "-q", "--", f], kit.cwd)  # deleted on their side
            kit.shell.run(["git", "add", "--", f], kit.cwd)
        if kit.shell.run(["git", *IDENT, "commit", "--no-edit"], kit.cwd)[0] == 0:
            return True, f"now contains {tip}"
    return False, f"{tip} conflicts in {', '.join(conflicted) or 'the merge'}\n{out[-600:]}"


# ---- integrate ----


def integrate(kit: Kit, ms: str, ship: dict[str, Any], slug: str, new: str) -> tuple[str, str]:
    """Advance the local integration ref from the recorded target to `new`, the milestone head
    whose receipts were checked: only if HEAD is still `new` and the ref still holds
    the target. Returns (merged|moved|refused, log)."""
    if not ship.get("integration"):
        return "refused", "the plan has no integration branch: a milestone's PR goes into base"
    ref = local_ref(slug)
    if (now := _rev(kit, "HEAD")) != new:
        return "moved", f"HEAD moved from the checked {new} to {now}: nothing is merged"
    old = recorded_target(kit.cwd, ms)
    if not old or not new or not _is_ancestor(kit, old, new):
        return "refused", f"HEAD does not descend from the recorded target {old}: run `target`"
    cur = _rev(kit, ref)
    if cur is None:  # first milestone: seed the ref from origin's integration branch at the target
        kit.shell.run(["git", "update-ref", ref, old, ZERO], kit.cwd)
        cur = _rev(kit, ref)
    prev = next(
        (r for r in reversed(kit.change.records())
         if r.get("t") == "merged" and r.get("kind") == "milestone" and r.get("M") == ms),
        None,
    )  # fmt: skip
    if prev and prev.get("sha") == cur and cur != old and cur and _is_ancestor(kit, cur, new):
        old = cur  # this milestone's own earlier head (a spec-only commit after it): advance it
    if cur != old:
        return "moved", f"the local integration tip moved to {cur} since {ms} was cut from {old}"
    if kit.shell.run(["git", "update-ref", ref, new, old], kit.cwd)[0] != 0:
        return "moved", "the compare-and-swap lost a race: the tip moved"
    kit.change.add({"t": "merged", "kind": "milestone", "M": ms, "sha": new})
    return "merged", f"{ms} {old} -> {new}"
