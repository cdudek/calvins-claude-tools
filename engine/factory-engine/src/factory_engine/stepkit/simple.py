"""The small script steps: preflight, ship-policy, refresh-from-tip, drop-failed, smoke, and the
shared `status` eval. Each step's `run` returns `{output: {status, ...}}`; its eval maps the
status to the outcome, so a script never names an outcome the step does not declare."""

from __future__ import annotations

from typing import Any

from factory_engine.stepkit.kit import Kit, inputs, milestone_of, result


def status_eval(doc: dict[str, Any], allowed: tuple[str, ...], default: str) -> dict[str, Any]:
    out = doc.get("output") or {}
    status = out.get("status")
    if status in allowed:
        return {"outcome": status, "log": str(out.get("note", ""))}
    return {"outcome": default, "log": f"unexpected status {status!r}"}


# ---- preflight ----


def preflight_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    r = kit.legacy.run("preflight", cwd=kit.cwd)
    status = "passed" if r.code == 0 else "failed"
    return result(output={"status": status, "code": r.code}, log=r.tail(20))


def preflight_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return status_eval(doc, ("passed", "failed"), "failed")


# ---- ship-policy (A1-3) ----


def route(
    shipping: dict[str, Any], milestone: dict[str, Any], milestones: list[dict[str, Any]]
) -> str:
    """Decided from the approved plan before any push, in this order: a hold pushes nothing; an
    integration branch means integrate; the last milestone is shipped by the release flow (local
    here); `spend: none` means nothing that starts paid CI (an absent `spend` is no limit, as in
    1.x); otherwise the owner gets a handoff."""
    if shipping.get("hold"):
        return "hold"
    if shipping.get("integration"):
        return "integrate"
    if milestones and milestone.get("id") == milestones[-1].get("id"):
        return "local"
    return "local" if shipping.get("spend") == "none" else "handoff"


def ship_policy_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    ins = inputs(doc)
    r = route(dict(ins.get("shipping") or {}), milestone_of(doc), list(ins.get("milestones") or []))
    return result(output={"status": r, "note": f"shipping policy routes to {r}"})


def ship_policy_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return status_eval(doc, ("integrate", "handoff", "hold", "local"), "hold")


# ---- refresh-from-tip (A1-4) ----


def refresh_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    ms = milestone_of(doc)["id"]
    code, head = kit.shell.run(["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"], kit.cwd)
    if code == 0 and head.strip():  # a merge left in progress counts as a conflict (sous sync)
        return result(
            output={"status": "conflict", "mergeInProgress": True},
            log="a merge is already in progress (MERGE_HEAD): finish it, never abort it",
        )
    up = kit.legacy.run("update", milestone=ms, cwd=kit.cwd)
    if up.code != 0:
        return result(output={"status": "conflict", "code": up.code}, log=up.tail(15))
    tg = kit.legacy.run("target", "--resume", milestone=ms, cwd=kit.cwd)
    status = "clean" if tg.code == 0 else "conflict"
    return result(output={"status": status, "code": tg.code}, log=(up.text + tg.text)[-1500:])


def refresh_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return status_eval(doc, ("clean", "conflict"), "conflict")


# ---- drop-failed (A1-5) ----


def failing_reqs(recs: list[dict[str, Any]], m: dict[str, Any]) -> list[str]:
    failed = []
    for req in m.get("covers", []):
        rows = [r for r in recs if r.get("t") == "verify" and r.get("req") == req]
        if rows and rows[-1].get("result") == "FAIL":
            failed.append(req)
    return failed


def failing_tasks(recs: list[dict[str, Any]], m: dict[str, Any]) -> list[str]:
    """The accepted tasks that cover a requirement whose newest verifier row at this milestone is
    a FAIL, or that an open requirement item names: what `drop` reverts, dependents included."""
    failed: set[str] = set()
    for req in m.get("covers", []):
        rows = [r for r in recs if r.get("t") == "verify" and r.get("req") == req]
        if rows and rows[-1].get("result") == "FAIL":
            failed.add(req)
    return [
        t["id"]
        for t in m.get("tasks", [])
        if failed & set(t.get("covers", [])) and _accepted(recs, m["id"], t["id"])
    ]


def _accepted(recs: list[dict[str, Any]], ms: str, task: str) -> bool:
    last = None
    for r in recs:
        if (
            r.get("t") in ("accepted", "dropped", "nochange")
            and r.get("M") == ms
            and r.get("T") == task
        ):
            last = r["t"]
    return last == "accepted"


def drop_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """Drop every task behind a failing requirement (1.x `drop` also takes the dependents), which
    records the requirement as dropped work an item names. The rest is verified again."""
    m = milestone_of(doc)
    recs = kit.legacy.records()
    victims = failing_tasks(recs, m)
    if not victims:
        return result(output={"status": "none", "dropped": []}, log="nothing left to drop")
    log: list[str] = []
    dropped: list[str] = []
    for t in victims:
        if _accepted(kit.legacy.records(), m["id"], t):  # an earlier drop took it as a dependent
            r = kit.legacy.run("drop", t, milestone=m["id"], cwd=kit.cwd)
            log.append(r.tail(3))
            if r.code != 0:
                return result(output={"status": "none", "dropped": dropped}, log="\n".join(log))
            dropped.append(t)
    left = [t for t in m.get("tasks", []) if _accepted(kit.legacy.records(), m["id"], t["id"])]
    status = "dropped" if left else "none"
    items = [
        {"kind": "requirement", "req": r, "reason": f"{r} fails verification after the gap rounds"}
        for r in failing_reqs(recs, m)
    ]
    return result(output={"status": status, "dropped": dropped}, log="\n".join(log), items=items)


def drop_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return status_eval(doc, ("dropped", "none"), "none")


# ---- smoke (bench flow) ----


def smoke_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return result(output={"status": "ok"}, log="smoke: touched nothing")


def smoke_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return status_eval(doc, ("ok",), "ok")


# ---- build-tasks and builder-fix: the native step reports a status ----


def build_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return status_eval(doc, ("done", "partial", "none"), "none")


def fix_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """A fix visit that ends `failed` (finish refused it) is never `done`: it is `exhausted`, so
    the flow parks or opens an item instead of pretending the fix landed (defect 61)."""
    out = dict(doc.get("output") or {})
    if out.get("status") == "failed":
        out["status"] = "exhausted"
    return status_eval({"output": out}, ("done", "exhausted"), "exhausted")


def architecture_fix_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return status_eval(doc, ("done", "exhausted"), "exhausted")
