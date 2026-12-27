"""`factory adopt <slug> --approved <sha>`: take an in-flight 1.x run onto the engine.

A 1.x run left three things in the repo: the approved plan (`changes/<slug>/plan.md`), the ledger
(`refs/factory/<slug>/ledger`) and the integration ref and milestone branches. The engine reads the
same plan block and the same ledger format, so adopting writes only what 1.x never had: the run
record and the tracker issues. Tasks the ledger settled stay settled (`build-tasks` asks the
ledger), unbuilt tasks are built like any old plan, and every item the ledger left open
becomes an open item of the run record, which the owner answers through `factory answer`.

`--dry-run` reads the repo and writes nothing: no run record, no ref, no tracker call.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from factory_engine import ledger
from factory_engine.cli_go import (
    GoError,
    _check_off,
    _check_plan,
    _git,
    _intent,
    _validate_flows,
    engine_plan,
    freeze,
    read_block,
    write_issues,
)
from factory_engine.config import load_auto_merge, load_cadence, run_limits, stations_off
from factory_engine.executor import add_item
from factory_engine.loader import load_merged
from factory_engine.questions import surfacer
from factory_engine.record import READY, RunRecord, undetailed_ids, undetailed_reason
from factory_engine.schema import BLOCKED, PARK, SchemaError, StepDef
from factory_engine.stepkit import receipts
from factory_engine.store import GitRefStore, read_intake
from factory_engine.trackers import Tracker, TrackerError

# open items that describe the 1.x loop itself (`done` repeated a step; a milestone had no tasks
# yet), not the change: the engine has neither loop
ONE_X_ONLY = ("stuck", "plan-next")


milestone_states = receipts.milestone_states


def _item(rec: dict[str, Any]) -> dict[str, Any]:
    where = "/".join(str(rec[k]) for k in ("M", "T") if rec.get(k))
    what = str(rec.get("what") or rec.get("req") or rec.get("rule") or "").strip()
    reason = f"open item {rec['id']} of the 1.x run" + (f" ({where})" if where else "")
    return {"step": "adopt", "reason": f"{reason}: {what[:300]}" if what else reason}


def revise(r: RunRecord, plan: dict[str, Any], frozen: dict[str, Any]) -> None:
    """The record of a run parked on undetailed milestones, back to ready on the revised plan."""
    r.plan, r.frozen = plan, frozen
    r.status, r.reason, r.current, r.recent, r.stall = READY, "", None, [], {}


def only_shipping_differs(old: dict[str, Any], new: dict[str, Any]) -> bool:
    """A plan revision that changes how the run ships (integration branch, merge mode) and nothing
    it builds: the run keeps its history and goes on under the new shipping."""
    strip = lambda p: {k: v for k, v in p.items() if k not in ("shipping", "change")}  # noqa: E731
    keep = ("slug", "planPath")
    same_change = all(
        (old.get("change") or {}).get(k) == (new.get("change") or {}).get(k) for k in keep
    )
    return same_change and strip(old) == strip(new) and old.get("shipping") != new.get("shipping")


def only_tests_differ(repo: Path, existing: RunRecord, plan_rel: str, new_text: str) -> bool:
    """The owner-approved gate revision (`--gate-only`): the new plan block differs from the
    approved one in `tests` and nothing else, so what the run builds and ships is unchanged."""
    old = str(existing.plan.get("change", {}).get("approved", ""))
    shown = _git(repo, "show", f"{old}:{plan_rel}")
    if shown.returncode != 0:
        return False
    strip = lambda b: {k: v for k, v in b.items() if k != "tests"}  # noqa: E731
    try:
        a, b = read_block(shown.stdout), read_block(new_text)
    except GoError:
        return False
    return strip(a) == strip(b) and a.get("tests") != b.get("tests")


def stuck_at_entry(r: RunRecord, flow_paths: list[Path]) -> bool:
    """A run blocked or parked at its flow's entry step with nothing done past it: the run
    `preflight` refused (a broken approved commit). A revision may replace its approval."""
    path = next((p for p in flow_paths if p.stem == r.flow), None)
    entry = load_merged(path)[0].entry if path else None
    return (
        r.status in (BLOCKED, PARK)
        and entry is not None
        and r.current == entry
        and {*r.visits, *r.outcomes} <= {entry}
    )


def reset_to_ready(r: RunRecord, plan: dict[str, Any], frozen: dict[str, Any]) -> None:
    revise(r, plan, frozen)
    r.visits, r.outcomes, r.rejections, r.data = {}, {}, {}, {}  # the entry step runs afresh


def park_undetailed(r: RunRecord, todo: list[str]) -> None:
    r.status, r.current, r.reason = PARK, "milestones", undetailed_reason(todo)


def adopt(
    repo: Path,
    slug: str,
    approved: str,
    *,
    tracker: Tracker | None,
    defs: dict[str, StepDef],
    dry_run: bool = False,
    out: Callable[[str], None] = print,
    gate_only: bool = False,
) -> int:
    try:
        return _adopt(repo, slug, approved, tracker, defs, dry_run, out, gate_only)
    except (GoError, SchemaError, TrackerError) as e:
        print(f"factory adopt: {e}", file=sys.stderr)
        return 1


def _adopt(
    repo: Path,
    slug: str,
    approved: str,
    tracker: Tracker | None,
    defs: dict[str, StepDef],
    dry_run: bool,
    out: Callable[[str], None],
    gate_only: bool = False,
) -> int:
    rel = Path("changes") / slug
    plan_rel = (rel / "plan.md").as_posix()
    sha = _git(repo, "rev-parse", "--verify", "--quiet", f"{approved}^{{commit}}").stdout.strip()
    if not sha:
        raise GoError(f"{approved} is not a commit of this repository")
    shown = _git(repo, "show", f"{sha}:{plan_rel}")
    if shown.returncode != 0:
        raise GoError(f"{plan_rel} is not in commit {sha}: adopt needs the approved commit")
    store = GitRefStore(repo, slug)
    existing = store.load()
    flow_paths = _validate_flows(repo, defs)
    # a run parked on undetailed milestones is adopted again with the revision that details them;
    # so is one that stopped at its entry step, where nothing was built under the old approval
    again = existing is not None and (
        (existing.status == PARK and undetailed_ids(existing.plan.get("milestones") or []))
        or stuck_at_entry(existing, flow_paths)
    )
    reship = False
    if existing is not None and not again:
        revised = engine_plan(
            read_block(shown.stdout),
            {"planPath": plan_rel, "approved": sha, "slug": slug},
            load_cadence(repo),
        ) | run_limits(repo)  # GO records them too: no difference beyond shipping
        reship = only_shipping_differs(existing.plan, revised) or (
            gate_only and only_tests_differ(repo, existing, plan_rel, shown.stdout)
        )
        if not reship:
            raise GoError(f"{slug} already has a run record: nothing to adopt")
    again = again or reship
    if existing is not None:
        old = str(existing.plan.get("change", {}).get("approved", ""))
        if old and _git(repo, "merge-base", "--is-ancestor", old, sha).returncode != 0:
            raise GoError(f"{sha[:12]} does not build on the approved {old[:12]}: a revision "
                          "is a child of the approval it replaces")  # fmt: skip
    recs = ledger.read(repo, slug)
    if not recs and not reship:  # a queued run (go --no-start) has no ledger yet
        raise GoError(
            f"no ledger at {ledger.ref(slug)}: {slug} was never run by 1.x, start it with "
            f"`factory go changes/{slug}`"
        )
    refused = ""
    try:
        _check_plan(repo, plan_rel, sha, out, order=False)  # already running
    except GoError as e:
        if not dry_run:
            raise
        refused = str(e)  # a dry run still reports what the ledger holds
    off = stations_off(repo)
    _check_off(flow_paths, defs, off)
    plan = engine_plan(
        read_block(shown.stdout),
        {"planPath": plan_rel, "approved": sha, "slug": slug},
        load_cadence(repo),
        load_auto_merge(repo),
    ) | run_limits(repo)
    states = milestone_states(plan["milestones"], recs)
    items = [_item(r) for r in ledger.unresolved(recs) if r.get("kind") not in ONE_X_ONLY]

    out(f"ADOPT {slug}{' (dry run)' if dry_run else ''}: approved {sha[:12]}, "
        f"{len(recs)} ledger records")  # fmt: skip
    for s in states:
        built = f"{len(s['settled'])} of {len(s['settled']) + len(s['unbuilt'])} tasks settled"
        tail = "; merged" if s["merged"] else ""
        todo = f"; unbuilt: {', '.join(s['unbuilt'])}" if s["unbuilt"] else ""
        out(f"  {s['id']}: {'done' if s['done'] else 'open'}: {built}{tail}{todo}")
    for it in items:
        out(f"  open item: {it['reason']}")
    done = [s["id"] for s in states if s["done"]]
    bare = undetailed_ids(plan["milestones"])
    parks = bool(bare) and all(s["done"] for s in states if s["id"] not in bare)
    if parks:
        out(f"  {', '.join(bare)} have no tasks yet and the rest is done: the run parks and asks")
    if dry_run:
        if refused:
            out(f"adopt would stop: {refused}")
            out("a plan revision the owner approves fixes it; adopt runs again with the new SHA")
            return 1
        if existing is not None:
            kids = len(existing.issue.get("children", {}))
            out(f"would replace the run record {slug} ({'parked' if parks else 'ready'}), reuse "
                f"issue {existing.issue.get('id')} and its {kids} milestone issue(s), close "
                f"{len(done)} done milestone issue(s) ({', '.join(done) or 'none'}) and add "
                "the open items not yet recorded")  # fmt: skip
            return 0
        out(
            f"would write the run record {slug} ({'parked' if parks else 'ready'}), create 1 issue "
            f"and {len(states)} "
            f"milestone issue(s), close {len(done)} done milestone issue(s) "
            f"({', '.join(done) or 'none'}) and record {len(items)} open item(s)"
        )
        return 0
    if tracker is None:
        raise GoError("adopt needs a tracker: `factory init` writes .factory/factory.yaml")
    frozen = freeze(flow_paths, defs)
    if existing is None:
        rec = store.init(
            RunRecord(
                run_id=slug,
                flow="change",
                status=READY,
                plan=plan,
                started=time.time(),
                intake=read_intake(repo, slug) or 0.0,
                frozen=frozen,
                off=sorted(off),
            )  # fmt: skip
        )
    elif reship:  # history stays: only the plan (its shipping) and the way back to work change
        rec = store.update(lambda r: revise(r, plan, frozen))
    else:
        rec = store.update(lambda r: reset_to_ready(r, plan, frozen))
    pid, children = write_issues(
        store, rec, tracker, plan_rel, sha, slug, _intent(repo / rel), repo / rel
    )
    for mid in done:
        if not tracker.get(children[mid]).closed:
            tracker.close(children[mid], "Adopted: the 1.x run had already merged this milestone.")

    def record_items(r: RunRecord) -> None:
        for it in items:  # add_item skips what the run already holds (a re-adopt)
            add_item(r, it)

    store.update(record_items)
    if tracker.get(pid).state is None or existing is not None:  # last: never half-written
        tracker.set_state(pid, "ready")
    if parks:
        store.update(lambda r: park_undetailed(r, bare))
        surfacer(store, tracker)(store.load())  # type: ignore[arg-type]
    out(f"factory run {pid}")
    return 0
