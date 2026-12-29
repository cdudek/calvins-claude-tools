"""The small script steps: preflight, ship-policy, refresh-from-tip, drop-failed, smoke, and the
shared `status` eval. Each step's `run` returns `{output: {status, ...}}`; its eval maps the
status to the outcome, so a script never names an outcome the step does not declare."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from factory_engine import integrate
from factory_engine.basetip import ship_branch
from factory_engine.stepkit import app, checks, itemreport, receipts, report, verify
from factory_engine.stepkit.adr import _BLOCK
from factory_engine.stepkit.findings import blocks, findings_of, format_finding, touched_line
from factory_engine.stepkit.kit import Kit, Shell, inputs, milestone_of, result
from factory_engine.stepkit.readiness import (
    check_readiness,
    effective_setup,
    missing_config,
    plan_block,
    plan_problem,
    run_preflight,
)
from factory_engine.tasks import mark_retry


def status_eval(doc: dict[str, Any], allowed: tuple[str, ...], default: str) -> dict[str, Any]:
    out = doc.get("output") or {}
    status = out.get("status")
    if status in allowed:
        return {"outcome": status, "log": str(out.get("note", ""))}
    return {"outcome": default, "log": f"unexpected status {status!r}"}


# ---- preflight ----


def preflight_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    ins = inputs(doc)
    change = dict(ins.get("change") or {})
    block = plan_block(kit, change)
    if why := plan_problem(kit, change, str(block.get("base") or "main")):
        return result(
            output={"status": "failed", "code": 1, "note": why}, log=f"PREFLIGHT FAIL {why}"
        )
    setup, start, health = (
        str(ins.get(k) or block.get(k) or "") for k in ("setup", "start", "health")
    )
    milestones = list(ins.get("milestones") or [])
    if missing := missing_config(kit.cwd, setup, start, health, milestones):
        text = "\n".join(f"preflight: {m}" for m in missing)
        return result(output={"status": "failed", "code": 1, "note": text}, log=text)
    pre = run_preflight(list(block.get("preflight") or []), kit.cwd)
    if pre.failures:
        text = "\n".join(pre.failures)
        return result(output={"status": "failed", "code": 1, "note": text}, log=text)
    approved = str(change.get("approved") or "")
    ready = check_readiness(  # L7: the toolchain works in a fresh checkout of the approved commit
        kit, approved, effective_setup(setup, kit.cwd), start, health, milestones,
        known_red=checks.known_red(kit.cwd, block),
    )  # fmt: skip
    text = "\n".join(ready.failures or ready.notes)
    status = "passed" if ready.ok else "failed"
    return result(
        output={"status": status, "code": 0, "note": text}, log=text, items=pre.items or None
    )


def preflight_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return status_eval(doc, ("passed", "failed"), "failed")


# ---- ship-policy (A1-3) ----


def route(
    shipping: dict[str, Any],
    milestone: dict[str, Any],
    milestones: list[dict[str, Any]],
    release: bool = False,
) -> str:
    """Decided from the approved plan before any push, in this order: a hold pushes nothing; an
    integration branch means integrate; in a milestone run the last milestone is shipped by the
    release flow (local there); `spend: none` means nothing that starts paid CI (an absent
    `spend` is no limit, as in 1.x); otherwise the owner gets a handoff (the release's PR)."""
    if shipping.get("hold"):
        return "hold"
    if shipping.get("integration"):
        return "integrate"
    if not release and milestones and milestone.get("id") == milestones[-1].get("id"):
        return "local"
    return "local" if shipping.get("spend") == "none" else "handoff"


def ship_policy_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    ins = inputs(doc)
    r = route(dict(ins.get("shipping") or {}), milestone_of(doc), list(ins.get("milestones") or []),
              bool(ins.get("release")))  # fmt: skip
    return result(output={"status": r, "note": f"shipping policy routes to {r}"})


def ship_policy_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return status_eval(doc, ("integrate", "handoff", "hold", "local"), "hold")


# ---- review-triage: every review ran on one candidate; one fix round for all of them ----

FAILING = {  # review -> the outcomes that mean it found something
    "security": ("findings",), "verify": ("bug", "gap"), "standards": ("findings", "architecture"),
    "architecture": ("stale", "adr-missing"),
}  # fmt: skip


def _first_line(text: Any) -> str:
    return next((ln.strip() for ln in str(text or "").splitlines() if ln.strip()), "")


PROOF_ROUNDS = 2  # proof rounds per release, however much progress each makes (the 3x time budget)
RECHECKED = ("security", "standards", "architecture")  # final-verify always runs again
# findings a granted round also covers: no review fails on them, so the grant itself is what sends
# the builder (final-verify's majors, a milestone's UI/UX items, the owner's own findings)
ASKED = ("verify", "ux", "owner")


def verify_feedback(kit: Kit, milestone: dict[str, Any]) -> str:
    """What a builder may be told about a failed final verify: the public requirement ids, read from
    the ledger rows on this candidate. Never the verifier's log, which can quote a holdout (its
    scenario ids and what it observed)."""
    port = kit.change if kit else None  # a triage with no change input has no ledger to read
    code = port.code_sha("HEAD", kit.cwd) if port else None
    last = {
        r["req"]: r.get("result")
        for r in (port.records() if port else [])
        if r.get("t") == "verify"
        and r.get("M") == milestone.get("id")
        and r.get("codeSha") == code
        and r.get("req")
    }
    ids = sorted(q for q, v in last.items() if v == "FAIL" and q != "*report*")
    if ids:
        return (
            f"final verify: requirement(s) {', '.join(ids)} fail. Fix the behaviour they describe."
        )
    if last.get("*report*") == "FAIL":
        return (
            "final verify: a hidden acceptance check failed. Re-check each requirement end to end."
        )
    return (
        "final verify: the project's checks failed on this candidate. Run them and fix what fails."
    )


def carried_items(ins: dict[str, Any]) -> list[dict[str, Any]]:
    """The blocking findings the last pass left open whose review did not run this pass (a CI
    repair re-enters the chain with it skipped): they stay open until that review runs again."""
    prev = ins.get("previous") or {}
    rows = [*(prev.get("items") or []), *(prev.get("carried") or [])]
    old = {i.get("reason"): i for i in rows}  # a carried item sits in both lists
    return [
        i
        for i in old.values()
        if isinstance(i.get("finding"), dict) and ins.get(i.get("review")) == "skipped"
    ]


def proof_round(
    ins: dict[str, Any], out: dict[str, Any], held: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """The light path's final check found requirements with no proof that fits: the builder gets
    one round to run and show them (the reasons are the brief: the proof check's own, never the
    verifier's text, which can quote a hidden scenario). The loop stops after
    a round that proved none of the ids it was asked for, and after PROOF_ROUNDS rounds regardless.
    `held` are the blocking review findings still open: they ride along and are handed to the
    owner with the unproven requirements."""
    prev = ins.get("previous") or {}
    rows = report.normalized((ins.get("verifyOut") or {}).get("requirements"))
    nocap = (ins.get("verifyOut") or {}).get("notCapturable") or {}  # no round can prove these
    left = sorted(str(r["id"]) for r in rows if r.get("result") != "PASS" and r["id"] not in nocap)
    reasons = (ins.get("verifyOut") or {}).get("proofReasons") or {}
    named = [{"id": i, "reason": str(v)} for i, v in sorted(nocap.items())]
    lines = {i: str(reasons.get(i) or f"{i}: no proof the engine accepts") for i in left}
    after = prev.get("status") == "proof"  # a proof round ran since the last visit
    rounds = int(prev.get("proofRounds") or 0) if after else 0
    # progress = an id the round was asked for has its proof now (code it changed may owe others a
    # new one); the gap text is no signal (the proof check words a gap differently every round,
    # w100/w101), the ids are
    stop = ""
    proved = {str(r["id"]) for r in rows if r.get("result") == "PASS"}
    if after and not proved & set(prev.get("proofIds") or []):
        stop = "no requirement newly proved"
    elif rounds >= PROOF_ROUNDS:
        stop = f"{rounds} proof rounds spent"
    kept = held if held is not None else list(out.get("carried") or [])
    out = {**out, "proofIds": left, "proofRounds": rounds + 1, "carried": kept}
    if not left:  # only requirements no capture can show: the PR names them, no round
        note = f"not provable by capture: {', '.join(i['id'] for i in named)}"
        return result(output={**out, "status": "done", "unproven": named, "items": kept,
                              "note": note})  # fmt: skip
    if stop:  # the release goes on: the PR names them and is never auto-merged
        unproven = [*({"id": i, "reason": line} for i, line in lines.items()), *named]
        note = f"proof rounds ended ({stop}); unproven: {', '.join(left)}"
        return result(
            output={**out, "status": "done", "unproven": unproven, "items": kept, "note": note}
        )
    return result(
        output={
            **out,
            "status": "proof",
            "log": "\n".join(lines.values()),
            "note": f"one proof round for: {', '.join(left) or 'the unproven'}",
        }
    )


def owed_rounds(
    kit: Kit, milestone: dict[str, Any]
) -> tuple[int, list[dict[str, Any]], dict[str, str]]:
    """The fix rounds the owner granted this release (`grant` `fix-round`, written when the owner
    answers "let a builder fix them"), and the findings they cover. Each grant lets one more round
    run, counted from the round count it was granted at, so a grant is spent by the round that
    follows it and never by an earlier one: triage allows visits up to the number returned. The
    third value is what the grant listed but sent to no builder, id -> why (`round_items`)."""
    port = kit.change if kit else None
    allow, grants, extra = 0, [], []
    for r in port.records() if port else []:
        # only the release is granted fix rounds, and its milestone id moves as milestones join
        # it (r3: granted at M12, triaged at M13), so the grant follows the release, not the id
        if r.get("t") == "grant" and r.get("kind") == "fix-round":
            if r.get("itemsOnly"):  # a sibling answer's items, or a grant scoped again: no round
                extra.append(r)
                continue
            allow = max(allow, int(r.get("rounds") or 0)) + 1
            grants.append(r)
    scoped = {g["narrows"]: g for g in extra if g.get("narrows")}
    grants = [scoped.get(g.get("why"), g) for g in grants] + [
        g for g in extra if not g.get("narrows")
    ]
    # the newest grants cover their findings: an older grant was spent by its round, and what it
    # covered was settled then (handing it to the builder again would repeat a fixed finding)
    newest = max((int(g.get("rounds") or 0) for g in grants), default=0)
    held: list[dict[str, Any]] = []
    left: dict[str, str] = {}
    for g in grants:
        if int(g.get("rounds") or 0) == newest:
            held += [i for i in g.get("items") or [] if i not in held]
            left |= dict(g.get("left") or {})
    # the owner's own findings stay in every later round until a verify passes them by id or the
    # owner says otherwise: a newer grant that lists only final-verify's findings must not drop
    # them (r3: item-100..107 left the scope at round 6 and were never checked again)
    owned = receipts.owner_settled(port.records() if port else [])
    for g in grants:
        for i in g.get("items") or []:
            if (
                i.get("review") == "owner"
                and i.get("id") not in owned
                and not any(h.get("id") == i.get("id") for h in held)
            ):
                held.append(i)
    return allow, held, left


def ship_stands(kit: Kit, ins: dict[str, Any]) -> dict[str, Any] | None:
    """The owner's "ship what passes" grant, unless the owner granted a fix round after it that
    has not run yet: the later word wins, so a finding that came up after the shipping answer
    gets its round (the older findings stay shipped: the round covers what its question covers)."""
    recs = kit.change.records() if kit and kit.change else []
    grant = receipts.shipped(recs)
    if grant is None:
        return None
    rounds = max(int(ins.get("rounds") or 0), int(ins.get("architectureRounds") or 0))
    later = recs[max(i for i, r in enumerate(recs) if r is grant) + 1 :]
    unspent = any(r.get("t") == "grant" and r.get("kind") == "fix-round"
                  and int(r.get("rounds") or 0) >= rounds for r in later)  # fmt: skip
    return None if unspent else grant


def owner_held_findings(
    kit: Kit, ins: dict[str, Any], failing: list[str]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """With a waiver in the ledger, the blocking findings of a failing security or standards
    review that are about the waived requirement (its signing script) are the owner's: they stay
    open items and no builder is sent for them. A review that fails on those alone no longer
    fails; one that fails on more keeps its own log without them. Returns the held items and the
    inputs to triage on."""
    gone = receipts.waived(kit.change.records()) if kit and kit.change else {}
    held: list[dict[str, Any]] = []
    if not gone:
        return held, ins
    files = receipts.waiver_files(list(ins.get("milestones") or []), gone)
    for n in [n for n in ("security", "standards") if n in failing]:
        found = [f for f in findings_of(ins.get(n + "Out")) or [] if blocks(f)]
        mine = [f for f in found if receipts.owner_held(
            f"{n}: {format_finding(f)}", str(f.get("file") or ""), gone, files)]  # fmt: skip
        if not mine:
            continue
        held += [{"reason": f"{n}: {format_finding(f)}", "finding": f, "review": n} for f in mine]
        if len(mine) == len(found):
            failing.remove(n)
        else:
            rest = "\n".join(format_finding(f) for f in found if f not in mine)
            ins = {**ins, n + "Log": rest}
    return held, ins


def ship_triage(
    ins: dict[str, Any],
    out: dict[str, Any],
    failing: list[str],
    carried: list[dict[str, Any]],
    accepted: list[str] | None = None,
) -> dict[str, Any]:
    """The owner shipped what passes: no round and no park. What the reviews still find stays
    open for the release PR and the follow-up; the failing requirements are waived and the failing
    hidden checks withheld (`ship.grant_ship`), so only a final-verify finding is left of its
    review, and only what it says in public (`public_reason`)."""
    from factory_engine.questions import public_reason, same_finding

    items = list(carried)
    for n in failing:
        found = [f for f in findings_of(ins.get(n + "Out")) or [] if blocks(f)]
        if n == "verify" or (n != "architecture" and found):
            for f in found:
                reason = f"{n}: {format_finding(f)}"
                if n != "verify" or public_reason(reason):
                    items.append({"reason": reason, "finding": f, "review": n})
        else:
            said = _first_line(ins.get(n + "Log")) or str(ins.get(n))
            items.append({"reason": said if n == "architecture" else f"{n}: {said}"})

    def key(reason: str) -> str:  # the same finding by review and file:line, else by its words
        m = re.match(r"(\w+): \w+ (\S+:\d+)", reason)
        return f"{m.group(1)} {m.group(2)}" if m else same_finding(reason)[:80]

    seen = {key(str(i["reason"])) for i in items}
    for line in accepted or []:  # what the owner's answer accepted (public text, once each)
        if key(line) not in seen:
            items.append({"reason": line})
            seen.add(key(line))
    note = f"shipped what passes at the owner's word: {len(items)} item(s) left open"
    return result(output={**out, "status": "done", "items": items, "note": note})


def candidate_moved(kit: Kit, ins: dict[str, Any]) -> bool:
    """New code since final-verify judged it (an owner's retry after commits): the stored verdict
    says nothing about HEAD. Once per move, so a verify that leaves no new verdict parks."""
    seen = str((ins.get("verifyOut") or {}).get("testedRevision") or "")
    port = kit.change if kit else None
    if not (port and seen) or (ins.get("previous") or {}).get("status") == "moved":
        return False
    was, now = port.code_sha(seen, kit.cwd), port.code_sha("HEAD", kit.cwd)
    return bool(was and now and was != now)


def unproven_why(ins: dict[str, Any]) -> tuple[list[str], str]:
    """The requirements the final check left without a PASS, and the reason a stop gives (the
    owner's questions read the ids from it). Never the log's first line: that is the model's."""
    log = str(ins.get("verifyLog") or "")
    if checks.UNCHECKED in log:  # said before any row was judged: no requirement to name
        return [], checks.UNCHECKED
    out = ins.get("verifyOut") or {}
    rows = {str(r["id"]): r for r in report.normalized(out.get("requirements")) if r.get("id")}
    ids = [i for i, r in rows.items() if r.get("result") != "PASS"]
    exp = {"requirements": [{"id": i} for i in ids], "candidate": out.get("testedRevision") or "-"}
    if ids:
        return ids, verify.unproven(rows, exp, "final")
    return [], _first_line(log) or "unproven"


def asked_anew(kit: Kit, ins: dict[str, Any]) -> str:
    """Whether the final check would be asked something else than what it left unproven: `moved`
    (another commit, other hidden checks), `recheck` (the owner waived a requirement) or ""
    (the same request: another visit would only pay for the same answer). Once per change."""
    out = ins.get("verifyOut") or {}
    seen = str(out.get("testedRevision") or "")
    if not (kit and kit.change and seen):
        return ""
    if (ins.get("previous") or {}).get("status") in ("moved", "recheck"):
        return ""
    now = verify.expected_for({"inputs": {**ins, "scope": "final"}}, kit)
    digest = str(out.get("holdoutDigest") or report.NO_DIGEST)
    if not report._same_rev(seen, str(now["candidate"])) or digest != (
        now["holdoutDigest"] or report.NO_DIGEST
    ):
        return "moved"
    want = {r["id"]: r["inputHash"] for r in now["requirements"]}
    rows = report.normalized(out.get("requirements"))
    # a row may leave its hash out: only one that differs says the requirement changed
    was = {r.get("id"): r.get("inputHash") or want.get(str(r.get("id"))) for r in rows}
    return "" if was == want else "recheck"


def beyond_grant(kit: Kit, ins: dict[str, Any], waived: set[str]) -> tuple[int, int]:
    """(not looked at, failing) in the last final check's report, without the requirements and the
    hidden checks the owner already shipped without."""
    seen = ins.get("verifyOut") or {}
    held = kit.change.withheld_checks() if kit and kit.change else set()
    rows = [r for r in seen.get("requirements") or []
            if isinstance(r, dict) and str(r.get("id")) not in waived]  # fmt: skip
    rows += [s for s in seen.get("scenarios") or []
             if isinstance(s, dict) and report._sid(s.get("id")) not in held]  # fmt: skip
    left = sum(1 for r in rows if r.get("result") == "UNVERIFIED")
    return left, sum(1 for r in rows if r.get("result") == "FAIL")


def triage_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """`recheck` names the reviews the next pass runs again: the ones that failed in this pass,
    and only when a fix round follows. Every other review keeps its verdict (the batch rule)."""
    ins = inputs(doc)
    carried = [*carried_items(ins)]
    failing = [n for n, bad in FAILING.items() if ins.get(n) in bad]
    requirement = ins.get("verify") in FAILING["verify"]
    unproven = ins.get("verify") == "unproven"  # no PASS and no failure: never goes on from here
    rounds = max(int(ins.get("rounds") or 0), int(ins.get("architectureRounds") or 0))
    held_open, ins = owner_held_findings(kit, ins, failing)
    out: dict[str, Any] = {"failing": failing, "recheck": {}, "carried": carried,
                           "judged": ins.get("verifyVisits")}  # fmt: skip
    # a "ship what passes" covers the requirements it waived, not one that lost its proof since
    gone = receipts.waived(kit.change.records()) if kit and kit.change else {}
    left_open = unproven and ((ids := unproven_why(ins)[0]) == [] or set(ids) - set(gone))
    if (grant := ship_stands(kit, ins)) and not left_open:
        # the last look stopped at the failure the owner now ships without: the rest gets its look.
        # What fails or stays unseen after that is not covered by their word: they are asked again
        unseen, fails = beyond_grant(kit, ins, set(gone))
        if unseen and (ins.get("previous") or {}).get("status") != "recheck":
            why = f"{unseen} requirement(s) or hidden check(s) not looked at on this candidate"
            return result(output={**out, "status": "recheck", "note": why})
        if not unseen and not fails:
            return ship_triage(ins, out, failing, [*carried, *held_open], grant.get("findings"))
    unverified = ins.get("verify") == "unverified"  # inconclusive is never a pass
    if unverified and not failing and int(ins.get("verifyVisits") or 0) < 2:
        why = _first_line(ins.get("verifyLog")) or "no reason given"
        return result(output={**out, "status": "recheck", "note": f"final check unverified: {why}"})
    if unverified:  # still unverified: the release goes on, named, and is never auto-merged
        why = _first_line(ins.get("verifyLog")) or "no reason given"
        out["unverified"] = [f"final check unverified after a re-check: {why}"]
    if ins.get("verify") == "proof" and not failing:
        return proof_round(ins, out)
    allow, covered, left_out = owed_rounds(kit, milestone_of(doc))
    granted = rounds < allow  # the owner's grant outranks a spent budget
    # a grant for findings no review "fails" on (final-verify majors, UI/UX items, a major the
    # engine marked as advice: `findings.advice`) is a round too
    owed = granted and any(
        c.get("review") in ASKED or str(c.get("reason")).endswith(": advice)") for c in covered
    )
    carried = [*carried, *held_open]  # open items for the release PR, never sent to a builder
    if not failing and not unverified and not carried and not owed and not unproven:
        return result(output={**out, "status": "clean", "note": "every review passed"})
    if not failing and not owed and not unproven:
        left = [*carried, *([{"reason": out["unverified"][0]}] if unverified else [])]
        return result(output={**out, "status": "done", "items": left, "note": left[-1]["reason"]})
    ordinary = rounds < (2 if requirement else 1) and ins.get("fixed") != "exhausted"
    if granted or (failing and ordinary):  # no round of its own for an unproven requirement
        arch = "architecture" in failing or ins.get("standards") == "architecture"
        # a standards `architecture` outcome means every blocking finding is in an architecture or
        # agent file: the architecture fixer's, so fix-all gets only the code reviews' sections
        code = [n for n in failing if n != "architecture" and not (
            n == "standards" and ins.get("standards") == "architecture")]  # fmt: skip
        sections = {n: ins.get(n + "Log") or "" for n in code}
        held_by = [c for c in covered if granted and c.get("review") in (*RECHECKED, *ASKED)]
        touched, summary = "", ""
        if "verify" in sections:  # never the verifier's own log: it can quote a holdout
            touched = touched_line(ins.get("verifyOut"))
            said = [verify_feedback(kit, milestone_of(doc)), touched]
            sections["verify"] = summary = "\n".join(x for x in said if x)
        if unproven and granted and (ids := [i for i in unproven_why(ins)[0] if i not in gone]):
            code.append("verify")
            touched = touched_line(ins.get("verifyOut"))
            what = (
                f"final verify: nothing proves requirement(s) {', '.join(ids)} on this candidate. "
                "Add the test that shows the behaviour they describe, and fix what it finds."
            )
            sections["verify"] = summary = "\n".join(x for x in (what, touched) if x)
        for n in dict.fromkeys(str(c["review"]) for c in held_by):
            if n not in sections:
                code.append(n)
            # the findings the owner granted the round for (made public at the grant), after the
            # review's own log when it failed too, each once
            text = sections.get(n, "")
            # an owner finding's lines start with the severity: the files they name are the
            # builder's to edit (`native.explicit_files`)
            more = [
                str(c["reason"]).removeprefix("owner: ") if n == "owner" else c["reason"]
                for c in held_by
                if c["review"] == n and str(c["reason"]) not in text
            ]
            sections[n] = "\n".join(x for x in (text, *more) if x)
        granted_for = "the findings the owner granted"
        # every granted item is sent to a builder or said here with why (r3: one went unsaid)
        sent = {str(c["id"]) for c in held_by if c.get("id")}
        unsent = {i: why for i, why in left_out.items() if i not in sent} if granted else {}
        unsaid = "".join(f"; not sent to a builder: {i} ({why})" for i, why in unsent.items())
        log = "\n\n".join(f"## {n}\n{text}".rstrip() for n, text in sections.items())
        recheck = {n: True for n in [*failing, *(c["review"] for c in held_by)] if n in RECHECKED}
        todo = round_todo(ins, code, sections, held_by)
        # the builder works from the items, not the log: granted findings need not name every
        # failing requirement's files, so those get their own item
        owes = summary if unproven else touched
        if owes and not any(owes in t["text"] for t in todo):
            todo.append(itemreport.item("verify", summary))
        return result(output={**out, "status": "fix", "log": log, "architecture": arch,
                              "code": bool(code), "todo": todo,
                              "recheck": recheck, **({"notSent": unsent} if unsent else {}),
                              "note": f"one fix round for: "
                              f"{', '.join(failing) or granted_for}{unsaid}"
                              })  # fmt: skip
    if requirement:
        why = _first_line(ins.get("verifyLog")) or str(ins.get("verify"))
        note = f"final-verify still fails a requirement after {rounds} fix round(s): {why}"
        if candidate_moved(kit, ins):
            again = dict.fromkeys(RECHECKED, True)
            moved = "the candidate moved since the verdict: verify it again"
            return result(output={**out, "status": "moved", "recheck": again, "note": moved})
        return result(output={**out, "status": "park", "note": note})
    if unproven:  # the receipts would refuse it: no station after this one runs
        if anew := asked_anew(kit, ins):
            # what failed beside it stays failed until its own review runs again
            every = {n: True for n in RECHECKED if anew == "moved" or n in failing}
            what = "the candidate or its hidden checks" if anew == "moved" else "what is asked"
            note = f"{what} changed since the verdict: verify it again"
            return result(output={**out, "status": anew, "recheck": every, "note": note})
        return result(output={**out, "status": "park", "note": unproven_why(ins)[1]})
    if "architecture" in failing:  # a code check, so the builder's one fix turn is its only round
        why = _first_line(ins.get("architectureLog")) or str(ins.get("architecture"))
        note = f"after the builder's fix turn, {why}"
        # the owner's retry checks the document again: the stored verdict predates any fix since
        again = {"reopenAt": "reviews", "recheck": {"architecture": True}}
        return result(output={**out, "status": "park", "note": note, **again})
    items: list[dict[str, Any]] = []
    for n in failing:
        found = [f for f in findings_of(ins.get(n + "Out")) or [] if blocks(f)]
        if n != "architecture" and found:
            items += [{"reason": f"{n}: {format_finding(f)}", "finding": f, "review": n}
                      for f in found]  # fmt: skip
        else:
            said = _first_line(ins.get(n + "Log")) or str(ins.get(n))
            items.append({"reason": said if n == "architecture" else f"{n}: {said}"})
    items += [*carried, *({"reason": u} for u in out.get("unverified", []))]
    if ins.get("verify") == "proof":  # the unproven requirement still gets its proof round
        return proof_round(ins, out, [i for i in items if isinstance(i.get("finding"), dict)])
    note = f"{len(items)} item(s) left open after the fix round"
    return result(output={**out, "status": "done", "items": items, "note": note})


def round_todo(
    ins: dict[str, Any], code: list[str], sections: dict[str, str], held_by: list[dict[str, Any]]
) -> list[dict[str, str]]:
    """The items the fix round must account for, each with an id: the findings the owner granted
    (their own item ids), then each failing review's blocking findings (`<review>-<n>`), or its
    whole section when it names none. A finding the grant already lists is listed once."""
    from factory_engine.questions import public_reason, same_finding

    todo: list[dict[str, str]] = []
    seen: set[str] = set()
    for k, c in enumerate(held_by, 1):
        text = str(c["reason"]).removeprefix("owner: ")
        todo.append(itemreport.item(str(c.get("id") or f"{c['review']}-held-{k}"), text))
        seen.add(same_finding(str(c["reason"])))
    for n in code:
        found = [f for f in findings_of(ins.get(n + "Out")) or [] if blocks(f)]
        mine = [(f"{n}: {format_finding(f)}", format_finding(f)) for f in found]
        if n == "verify":  # the builder's to read: never what the finding says of a hidden check
            mine = [(r, public_reason(r).removeprefix("verify: ")) for r, _ in mine]
            mine = [(r, t) for r, t in mine if t]
        fresh = [(k, t) for k, (r, t) in enumerate(mine, 1) if same_finding(r) not in seen]
        todo += [itemreport.item(f"{n}-{k}", t) for k, t in fresh]
        if not found and not any(c["review"] == n for c in held_by) and sections.get(n):
            todo.append(itemreport.item(n, sections[n]))
    return todo


def triage_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    out = doc.get("output") or {}
    # an interrupted run comes back here with the output of an earlier pass: judge afresh
    if out.get("judged") != inputs(doc).get("verifyVisits"):
        return {"outcome": "park", "retry": True, "log": "the final check ran since this verdict"}
    # shipped at the owner's word: the findings are already answered, never asked again
    asked = not ship_stands(kit, inputs(doc))
    known = ("clean", "fix", "done", "park", "recheck", "proof", "moved")
    return {**status_eval(doc, known, "park"),
            "items": list(out.get("items") or []) if asked else []}  # fmt: skip


# ---- refresh-from-tip (A1-4) ----


def refresh_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    if inputs(doc).get("retry"):  # the owner's retry: the next fix gets a fresh budget
        mark_retry(kit.tasks(doc), milestone_of(doc).get("id"), inputs(doc)["retry"])
    code, head = kit.shell.run(["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"], kit.cwd)
    if code == 0 and head.strip():  # a merge left in progress counts as a conflict (sous sync)
        return result(
            output={"status": "conflict", "mergeInProgress": True},
            log="a merge is already in progress (MERGE_HEAD): finish it, never abort it",
        )
    ins = inputs(doc)
    leg = dict(ins["change"])
    ok, text = integrate.update(kit, dict(ins.get("shipping") or {}), leg["slug"], leg["planPath"])
    if not ok:
        return result(output={"status": "conflict", "conflicted": unmerged(kit)}, log=text[-1500:])
    tg = kit.tasks(doc).target(resume=True)
    status = "clean" if tg.ok else "conflict"
    return result(output={"status": status, "code": int(not tg.ok)}, log=(text + tg.text)[-1500:])


def refresh_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return status_eval(doc, ("clean", "conflict"), "conflict")


# ---- sync-base (sous sync-resolve, defect 63) ----

IDENT = ["-c", "user.name=factory", "-c", "user.email=factory@localhost"]


def union_progress(text: str) -> str:
    """plan.md's progress log is append-only: a conflict in it keeps our lines, then their lines
    that ours lack, in order. A diff3 base section is dropped (both sides kept what it held)."""
    out: list[str] = []
    ours: list[str] = []
    theirs: list[str] = []
    state = ""
    for ln in text.splitlines(True):
        mark = ln[:7]
        if mark == "<" * 7:
            state, ours, theirs = "ours", [], []
        elif mark == "|" * 7 and state:
            state = "base"
        elif mark == "=" * 7 and state:
            state = "theirs"
        elif mark == ">" * 7 and state:
            out += ours + [x for x in theirs if x not in ours]
            state = ""
        elif state == "ours":
            ours.append(ln)
        elif state == "theirs":
            theirs.append(ln)
        elif not state:
            out.append(ln)
    return "".join(out)


def unmerged(kit: Kit) -> list[str]:
    _, out = kit.shell.run(["git", "diff", "--name-only", "--diff-filter=U"], kit.cwd)
    return [x for x in out.splitlines() if x.strip()]


def sync_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """Merge the base tip into the release candidate before the PR. Nothing came in: `current`.
    A merge that moved HEAD (plan.md's progress log union-resolved here) is `merged`, which the
    flow verifies again, or `same-code` when the code sha and the holdouts did not change and
    every path that came in (both sides of a rename) is inside this run's own change folder and
    is not a requirement input (its delta.md, the plan's json block): the evidence still holds,
    only the gate is re-recorded against the new base. Any other conflict stays in progress for a
    builder (`conflict`)."""
    ins = inputs(doc)
    base = ship_branch(kit.shell, kit.cwd, (ins.get("shipping") or {}).get("base") or "main")
    plan = str((ins.get("change") or {}).get("planPath") or "")
    code, _ = kit.shell.run(["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"], kit.cwd)
    if code == 0:  # a crash or a builder left the merge open: never merge on top of it
        return result(
            output={"status": "conflict", "conflicted": unmerged(kit), "mergeInProgress": True},
            log="a merge is already in progress (MERGE_HEAD): finish it, never abort it",
        )
    ref = f"refs/remotes/origin/{base}"
    rc, out = kit.shell.run(["git", "fetch", "-q", "origin", f"+refs/heads/{base}:{ref}"], kit.cwd)
    if rc != 0:
        return result(output={"status": "refused", "why": f"fetch {base} failed"}, log=out[-600:])
    up, _ = kit.shell.run(["git", "merge-base", "--is-ancestor", ref, "HEAD"], kit.cwd)
    if up == 0:
        return result(output={"status": "current"}, log=f"the candidate already contains {base}")
    before = (kit.change.code_sha("HEAD", kit.cwd), kit.change.holdout_digest())
    pre = kit.shell.run(["git", "rev-parse", "HEAD"], kit.cwd)[1].strip()
    own = f"{Path(plan).parent.as_posix()}/" if Path(plan).parent.parts[:1] == ("changes",) else ""

    def merged(log: str) -> dict[str, Any]:
        after = (kit.change.code_sha("HEAD", kit.cwd), kit.change.holdout_digest())
        # code_sha leaves out specs/, .factory/ and every change folder, yet a spec can be a
        # runtime contract and factory.yaml holds the checks: only this run's own folder is safe
        mine = bool(own and pre) and only_evidence(kit.shell, kit.cwd, pre, own, plan)
        if before[0] and after == before and mine:  # no holdouts is a None digest on both sides
            return result(output={"status": "same-code"}, log=f"{log}; only {own} came in")
        return result(output={"status": "merged"}, log=log)

    app.restore_recorded_dirt(kit.cwd)  # the app's own rewrite of a tracked file is not in the way
    rc, out = kit.shell.run(
        ["git", *IDENT, "-c", "merge.conflictStyle=merge", "merge", "--no-edit", "-m",
         "chore(factory): sync the base into the release candidate", ref], kit.cwd
    )
    if rc == 0:
        return merged(f"merged {base} cleanly")
    conflicted = unmerged(kit)
    if not conflicted:  # the merge stopped before touching the tree (a dirty checkout, ...)
        return result(output={"status": "refused", "why": f"merging {base} failed"}, log=out[-600:])
    if plan in conflicted:
        target = kit.cwd / plan
        target.write_text(union_progress(target.read_text()))
        kit.shell.run(["git", "add", "--", plan], kit.cwd)
    rest = [f for f in conflicted if f != plan]
    if not rest:
        rc, out = kit.shell.run(["git", *IDENT, "commit", "--no-edit"], kit.cwd)
        if rc == 0:
            return merged(f"merged {base}; {plan} kept both logs")
    pr = f"PR {ins['pr']}: " if ins.get("pr") else ""  # the log's first line is a park's reason
    return result(
        output={"status": "conflict", "conflicted": conflicted},
        log=f"{pr}merging {base} conflicts in {', '.join(rest) or plan}: resolve it, commit the "
        f"merge\n" + out[-600:],
    )


def changed_paths(shell: Shell, cwd: Path, old: str, new: str) -> list[str] | None:
    """Every path `old`..`new` changed (both sides of a rename, NUL-delimited so no name is
    split), or None when the diff failed: a failed diff proves nothing."""
    rc, out = shell.run(["git", "diff", "--name-status", "-z", old, new], cwd)
    if rc != 0:
        return None
    fields, paths = out.split("\0"), list[str]()
    while fields and fields[0]:  # `<status>\0<path>\0`, a rename or copy `R<n>\0<old>\0<new>\0`
        n = 2 if fields[0][:1] in "RC" else 1
        paths, fields = paths + fields[1 : 1 + n], fields[1 + n :]
    return paths


def only_inside(paths: list[str], *folders: str) -> bool:
    """The one path rule behind `same-code` and the premise check's `baseMoved`: every path sits
    inside one of the folders (prefixes ending in `/`)."""
    return all(p.startswith(folders) for p in paths)


def only_evidence(
    shell: Shell, cwd: Path, pre: str, own: str, plan: str, post: str = "HEAD"
) -> bool:
    """Every path a merge brought in (`pre`..`post`) lies in the run's own folder `own` and is no
    requirement input: not its delta.md, and plan.md only with the same json block. A failed
    diff, or a plan block that cannot be read or parsed on either side, proves nothing: False."""
    paths = changed_paths(shell, cwd, pre, post)
    if paths is None or not only_inside(paths, own) or f"{own}delta.md" in paths:
        return False

    def block(rev: str) -> Any:
        rc, text = shell.run(["git", "show", f"{rev}:{plan}"], cwd)
        m = _BLOCK.search(text) if rc == 0 else None
        try:
            return json.loads(m.group(1)) if m else None
        except ValueError:
            return None

    if plan not in paths:
        return True
    old = block(pre)
    return old is not None and old == block(post)


def sync_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return status_eval(doc, ("current", "merged", "same-code", "conflict", "refused"), "refused")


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
    recs = kit.change.records()
    victims = failing_tasks(recs, m)
    if not victims:
        return result(output={"status": "none", "dropped": []}, log="nothing left to drop")
    log: list[str] = []
    dropped: list[str] = []
    for t in victims:
        if _accepted(kit.change.records(), m["id"], t):  # an earlier drop took it as a dependent
            r = kit.tasks(doc).drop(t)
            log.append(r.tail(3))
            if not r.ok:
                return result(output={"status": "none", "dropped": dropped}, log="\n".join(log))
            dropped.append(t)
    left = [t for t in m.get("tasks", []) if _accepted(kit.change.records(), m["id"], t["id"])]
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
    return status_eval(doc, ("done", "partial", "none", "waiting"), "none")


def fix_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """A fix visit that ends `failed` (finish refused it) is never `done`: it is `exhausted`, so
    the flow parks or opens an item instead of pretending the fix landed (defect 61)."""
    out = dict(doc.get("output") or {})
    if out.get("status") == "failed" or out.get("left"):  # a listed item nobody accounted for
        out["status"] = "exhausted"
    return status_eval({"output": out}, ("done", "exhausted"), "exhausted")


def proof_fix_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """A proof round: `unchanged` (proof shown, no code changed) skips the suites."""
    out = dict(doc.get("output") or {})
    if out.get("status") == "failed":
        out["status"] = "exhausted"
    return status_eval({"output": out}, ("done", "unchanged", "exhausted"), "exhausted")


def architecture_fix_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return status_eval(doc, ("done", "exhausted"), "exhausted")
