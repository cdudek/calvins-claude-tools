"""Mandatory receipts, checked by the steps that publish work (A1-8).

`integrate` and `release-pr` call these themselves. Whatever the flow says, they refuse without
the receipts: gate, verify and integrity, and at the release one security PASS when any released
milestone is risky or guards (security runs once, on the release candidate). The
facts are the 1.x ledger records, keyed by the code SHA, so a receipt for other code counts for
nothing. Known approximation: the verify check matches the code SHA and the holdout digest, not
each requirement's input hash (the 1.x `integrate` still checks that one).
"""

from __future__ import annotations

import re
import sys
from collections.abc import Collection
from typing import Any

from factory_engine.stepkit import standing

Records = list[dict[str, Any]]
SETTLED = ("accepted", "nochange", "dropped")
KEPT = ("accepted", "nochange")

NO_PROOF = "no PASS evidence shows it already holds"

# a milestone that cannot start until the owner merges an earlier milestone's PR (per-milestone-PR
# mode): the park reason names the PR, and `questions` and `close` key on this text
WAITING_FOR_MERGE = "waiting for your merge of"
PR_URL = re.compile(r"https://\S+/pull/\d+")

# a build stopped at a task its builder reports as waiting for a person: the stop reason says what
# for after this text, and `questions` asks it instead of offering a retry by default
WAITS_FOR_PERSON = "waits for a person:"

# the gate's stale-evidence problem: only a fresh suites run answers it
STALE_SUITES = "the suites evidence is not for the candidate code"


def reopen_at(missing: list[str]) -> str | None:
    """Where a refused release PR is reopened: the step that can make the missing receipt. A gate
    receipt comes from the suites; a verifier PASS only from the reviews (final-verify), where
    triage sees the failing requirement and an owner's fix-round grant acts."""
    if any(m.startswith("gate: no gate receipt") for m in missing):
        return "suites"
    return "reviews" if any(m.startswith("verify: no verifier PASS") for m in missing) else None


def latest(recs: Records, t: str, **match: Any) -> dict[str, Any] | None:
    for r in reversed(recs):
        if r.get("t") == t and all(r.get(k) == v for k, v in match.items()):
            return r
    return None


def outcome(recs: Records, ms: str, task: str) -> str | None:
    last = None
    for r in recs:
        if r.get("M") == ms and r.get("T") == task:
            if r.get("t") in SETTLED:
                last = str(r["t"])
            elif r.get("t") == "reopen":  # a recovery: the task is owed again
                last = None
    return last


def merged(recs: Records, ms: str) -> bool:
    """The milestone's merge into the integration tip stands: a recovery that reopened one of its
    tasks (`reopen`) withdraws the merge until the milestone integrates again."""
    ok = False
    for r in recs:
        if r.get("M") == ms and r.get("t") == "reopen":
            ok = False
        elif r.get("M") == ms and r.get("t") == "merged":
            ok = True
    return ok


def reopened(recs: Records, milestones: list[dict[str, Any]]) -> list[str]:
    """The milestones a recovery reopened (`reopen`) that owe code, wherever their child record
    says `done`: a task is open again, or the merge the reopening withdrew was not made again (a
    change without an integration branch has no such merge)."""
    out = []
    for m in milestones:
        mine = [r for r in recs if r.get("M") == m["id"]]
        at = max((i for i, r in enumerate(mine) if r.get("t") == "reopen"), default=-1)
        if at < 0 or merged(recs, m["id"]):
            continue
        withdrawn = any(r.get("t") == "merged" for r in mine[:at])
        if withdrawn or any(outcome(recs, m["id"], t["id"]) is None for t in m.get("tasks") or []):
            out.append(str(m["id"]))
    return out


def milestone_states(
    milestones: list[dict[str, Any]], recs: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Per milestone: its settled and unbuilt tasks, and whether the ledger holds its merge."""
    out = []
    for m in milestones:
        tasks = [str(t["id"]) for t in m.get("tasks", [])]
        settled = [t for t in tasks if outcome(recs, m["id"], t) in SETTLED]
        done_merge = merged(recs, m["id"])
        out.append({
            "id": m["id"], "settled": settled, "unbuilt": [t for t in tasks if t not in settled],
            "merged": done_merge,
            "done": bool(tasks) and len(settled) == len(tasks) and done_merge,
        })  # fmt: skip
    return out


def waived(recs: Records) -> dict[str, str]:
    """The requirements the owner shipped without ("ship without req-65 for now"), each with the
    reason: no receipt is owed for them and the spec delta leaves them out."""
    return {
        str(req): str(r.get("why") or "waived by the owner")
        for r in recs if r.get("t") == "grant" and r.get("kind") == "waive"
        for req in r.get("reqs") or []
    }  # fmt: skip


def shipped(recs: Records) -> dict[str, Any] | None:
    """The owner's "ship what passes" grant: the release goes on with what passes, the rest is
    one follow-up change. Its requirements are waived (`waived`), its hidden checks withheld."""
    return latest(recs, "grant", kind="ship")


def ships(recs: Records) -> list[dict[str, Any]]:
    """Every "ship what passes" grant, oldest first: a failure found after one needs the next."""
    return [r for r in recs if r.get("t") == "grant" and r.get("kind") == "ship"]


def owner_ids(recs: Records, extra: Collection[str] = ()) -> list[str]:
    """The owner's own findings (`factory finding`) the ledger knows: the ones filed, and the ones
    a fix-round grant lists; `extra` are the open items of the run record, which also holds one no
    grant reached (r3: item-108)."""
    ids = {str(r["id"]) for r in recs if r.get("t") == "owner-finding" and r.get("id")}
    for r in recs:
        if r.get("t") == "grant" and r.get("kind") == "fix-round":
            ids |= {str(i["id"]) for i in r.get("items") or [] if i.get("review") == "owner"
                    and i.get("id")}  # fmt: skip
    return sorted(ids | set(extra), key=_num)


def _num(item: str) -> tuple[int, str]:
    tail = item.rpartition("-")[2]
    return (int(tail) if tail.isdigit() else 0, item)


ARCHITECTURE = "architecture"  # the `round` row of an architecture fix, which has no task


def landings(recs: Records) -> list[tuple[int, int, str, bool]]:
    """What the release's fix rounds for review findings landed: where in the ledger the round
    began and landed, the release commit that holds it, and whether it is only the architecture
    fix. A round is known by its file grant (`review: ...`); it lands with its merge (`accepted`),
    or with its end when code somebody else put there is what the reviews look at next."""
    mine: dict[Any, int] = {}
    for n, r in enumerate(recs):
        if r.get("t") == "grant" and r.get("kind") == "gap":
            if str(r.get("why")).startswith("review: "):
                mine.setdefault(r.get("T"), n)
    out = []
    for n, r in enumerate(recs):
        arch = r.get("t") == "round" and r.get("T") == ARCHITECTURE
        if arch or r.get("T") in mine:
            sha = r.get("merged") if r.get("t") == "accepted" else r.get("landed")
            if sha:
                out.append((n if arch else mine[r.get("T")], n, str(sha), arch))
    return out


def fixes(recs: Records, item: str, park: int, rules: bool = False) -> list[str]:
    """The commits of the rounds that began after the owner first granted one for `item` (or, for
    a finding only its twin names there, at triage visit `park`), oldest first. `rules`: an
    architecture fix alone counts too."""
    grants = [(n, r) for n, r in enumerate(recs)
              if r.get("t") == "grant" and r.get("kind") == "fix-round"]  # fmt: skip
    by_id = [n for n, r in grants if any(i.get("id") == item for i in r.get("items") or [])]
    start = min(by_id or [n for n, r in grants if r.get("park") == park], default=len(recs))
    return [sha for begun, _, sha, arch in landings(recs) if begun > start and (rules or not arch)]


def owner_passed(recs: Records) -> set[str]:
    """The findings whose latest check by id (`owner-check`, written from the verifier's `owner`
    rows) is a PASS. Nothing else closes one. A PASS from before a fix round for that finding
    landed says nothing about the code since: it is checked again."""
    last: dict[str, Any] = {}
    sent: dict[str, int] = {}  # id -> its newest grant no round has landed for yet
    landed = {n: begun for begun, n, _, _ in landings(recs)}
    for n, r in enumerate(recs):
        if r.get("t") == "owner-check" and r.get("id"):
            last[str(r["id"])] = r.get("result")
        elif r.get("t") == "grant" and r.get("kind") == "fix-round":
            sent |= {str(i.get("id")): n for i in r.get("items") or []}
        elif n in landed:
            fixed = {i for i, granted in sent.items() if granted < landed[n]}
            last = {i: v for i, v in last.items() if i not in fixed}
            sent = {i: at for i, at in sent.items() if i not in fixed}
    return {i for i, v in last.items() if v == "PASS"}


def owner_settled(recs: Records) -> set[str]:
    """The owner findings that need no PASS: proven, or the owner accepted, waived or shipped
    without them (an `accept` or `waive` grant naming them, the ship grant, an accepted answer)."""
    out = owner_passed(recs)
    for r in recs:
        if r.get("t") == "grant" and r.get("kind") in ("accept", "waive", "ship"):
            # a ship grant's `items` is a count; the ids it settles are its `owner` list
            ids = r.get("owner") if r.get("kind") == "ship" else r.get("items")
            out |= {str(i) for i in ids or []} if isinstance(ids, list) else set()
        if r.get("t") == "answer" and r.get("act") in ("accept", "ship-passing"):
            out |= {str(i) for i in r.get("members") or []}
    return out


def owner_open(
    recs: Records, extra: Collection[str] = (), settled: Collection[str] = ()
) -> list[str]:
    """The owner findings nobody proved fixed and nobody accepted, waived or shipped."""
    done = owner_settled(recs) | set(settled)
    return [i for i in owner_ids(recs, extra) if i not in done]


_OWNER_OF = re.compile(r"\bowner items?[ -]?(\d+(?:\s*(?:/|,|&|and)\s*(?:item-)?\d+)*)", re.I)


def owner_refs(reason: str, known: Collection[str]) -> list[str]:
    """The owner findings a final-verify finding says it repeats ("owner item-100/102"): only
    ids the run knows, so a stray number links nothing."""
    ids = [f"item-{n}" for m in _OWNER_OF.finditer(reason) for n in re.findall(r"\d+", m.group(1))]
    return [i for i in dict.fromkeys(ids) if i in known]


def followup(recs: Records) -> str:
    """The issue the follow-up change was filed as; empty until it is filed."""
    r = latest(recs, "followup")
    return str(r.get("id") or "") if r else ""


OWNER_ASSET = re.compile(r"\bneeds? (?:an? |the )?(?:approved|owner)", re.I)  # an approved icon
_AT = re.compile(r"([\w./-]+\.\w+):\d+")
_REQ = re.compile(r"\breq-\d+\b")


def waiver_files(milestones: list[dict[str, Any]], gone: dict[str, str]) -> set[str]:
    """The files of the tasks that cover a waived requirement: its signing script stays open."""
    return {
        f for m in milestones for t in m.get("tasks") or []
        if set(t.get("covers") or []) & set(gone) for f in t.get("files") or []
    }  # fmt: skip


def owner_held(reason: str, file: str, gone: dict[str, str], files: set[str]) -> bool:
    """A finding a builder cannot close: it needs an asset only the owner has (an approved icon
    design), or it is about a waived requirement (its text names it, or its file belongs to a task
    that covers it). The file says so only when the text names no requirement of its own: a task
    covers a dozen requirements and lists their files, so a finding on `Connect.tsx` that names
    `req-63` is about req-63 and not about the waived req-64 the same task covers (r3: it was held
    for the owner and never reached a builder)."""
    file = file or (m.group(1) if (m := _AT.search(reason)) else "")
    by_file = file in files and not _REQ.search(reason)
    return bool(OWNER_ASSET.search(reason) or by_file
                or any(re.search(rf"\b{re.escape(g)}\b", reason) for g in gone))  # fmt: skip


def kept_requirements(recs: Records, m: dict[str, Any]) -> list[str]:
    """The requirements of the milestone that still have work behind them: a requirement whose
    covering tasks were all dropped is excused (an open item holds it), see A1-5; so is one the
    owner waived."""
    kept: list[str] = []
    gone = waived(recs)
    for req in m.get("covers", []):
        if req in gone:
            continue
        tasks = [t for t in m.get("tasks", []) if req in t.get("covers", [])]
        if not tasks or any(outcome(recs, m["id"], t["id"]) in KEPT for t in tasks):
            kept.append(req)
    return kept


def has_pass(recs: Records, ms: str, req: str) -> bool:
    """Is there PASS evidence for `req` in milestone `ms`: its latest builder evidence row says
    PASS, or a verifier PASS exists. INCONCLUSIVE and FAIL never count."""
    if any(r.get("t") == "verify" and r.get("req") == req and r.get("result") == "PASS"
           and r.get("M") == ms for r in recs):  # fmt: skip
        return True
    rows = [
        r for r in recs if r.get("t") == "evidence" and r.get("M") == ms and r.get("req") == req
    ]
    return bool(rows) and rows[-1].get("result") == "PASS"


def holds(recs: Records, ms: str, req: str) -> bool:
    """Does `req` hold without a change? The answer from before `standing` and its own must both
    say so, for one version; a difference goes to the step's log."""
    was, now = has_pass(recs, ms, req), standing.already_holds(recs, ms, req)
    if was != now.proven:
        before = "proven" if was else "not proven"
        print(f"standing differs: {ms} {req}: {before} before, now {now.state} ({now.why})",
              file=sys.stderr)  # fmt: skip
    return was and now.proven


def nothing_built(recs: Records, m: dict[str, Any]) -> list[str]:
    """The milestone's requirements that nothing was built for (every kept task covering them
    ended `nochange`) and that have no PASS evidence. Whatever the cadence, a requirement with no
    code behind it needs proof that it already holds, or the milestone is not done."""
    ms = m["id"]
    out = []
    for req in kept_requirements(recs, m):
        kept = [
            outcome(recs, ms, t["id"]) for t in m.get("tasks", []) if req in t.get("covers", [])
        ]
        kept = [o for o in kept if o in KEPT]
        if kept and set(kept) == {"nochange"} and not holds(recs, ms, req):
            out.append(req)
    return out


def stale_nochange(recs: Records, milestones: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Per milestone, the tasks whose kept outcome is a `nochange` nothing vouches for: the
    builder never said done (an older engine took a blocked or failed builder's empty pass as
    done) and a requirement the task covers has no PASS evidence. A run that stopped on such a
    record reopens exactly these tasks; a real merge, or a `nochange` whose requirements are
    proved, stays."""
    out: dict[str, list[str]] = {}
    for m in milestones:
        ms = m["id"]
        for t in m.get("tasks", []):
            if outcome(recs, ms, t["id"]) != "nochange":
                continue
            rec = [r for r in recs if r.get("t") == "nochange" and r.get("M") == ms
                   and r.get("T") == t["id"]][-1]  # fmt: skip
            reqs = t.get("covers") or m.get("covers") or []
            if rec.get("said") != "done" and not all(has_pass(recs, ms, r) for r in reqs):
                out.setdefault(ms, []).append(str(t["id"]))
    return out


def needs_security(milestones: list[dict[str, Any]]) -> bool:
    """Does the release's security review run? When any milestone it ships is risky or guards."""
    return any(m.get("risky") or m.get("guards") for m in milestones)


def security_open(recs: Records, ms: str) -> bool:
    """The milestone's last security review failed and the run went on: its blocking findings are
    open items for the owner, which stand in for a PASS (1.x: a cap hit never stops the run)."""
    rows = [r for r in recs if r.get("t") == "verify" and r.get("req") == "security"
            and r.get("M") == ms]  # fmt: skip
    return bool(rows) and rows[-1].get("result") == "FAIL"


def security_verdict(recs: Records, ms: str) -> str | None:
    """The milestone's latest security result (PASS or FAIL) on any code SHA, None when no
    security review ever ran for it. The batch rule skips a re-review after a fix round; the gate
    then reads this: a pass stands, a FAIL is an open item (`security_open`)."""
    rows = [r for r in recs if r.get("t") == "verify" and r.get("req") == "security"
            and r.get("M") == ms]  # fmt: skip
    return str(rows[-1].get("result")) if rows else None


def verify_runs(ins: dict[str, Any]) -> bool:
    """Does the milestone's agent verifier run? Always under `full`; under `lean` only where the
    risk tier switched the `verify` station on. Unknown inputs count as yes, the strict reading."""
    return ins.get("cadence") != "lean" or bool((ins.get("run") or {}).get("verify", True))


def verified(recs: Records, req: str, code: str, holdout: str | None) -> bool:
    r = latest(recs, "verify", req=req, codeSha=code)
    return bool(r) and r is not None and r.get("result") == "PASS" and r.get("digest") == holdout


def proven(recs: Records, req: str, code: str, holdout: str | None) -> bool:
    """The gate's question: does the ledger hold a verifier's pass for this very code? Both the
    answer from before `standing` and its own must say so, for one version."""
    now = standing.requirement(standing.Candidate(recs, code, holdout), req)
    return verified(recs, req, code, holdout) and now.recorded


def milestone_missing(
    recs: Records, m: dict[str, Any], code: str, holdout: str | None, verify: bool = True
) -> list[str]:
    """The receipts a milestone lacks at this code SHA; empty means integrate may go on."""
    ms, tasks = m["id"], m.get("tasks", [])
    outs = [outcome(recs, ms, t["id"]) for t in tasks]
    missing: list[str] = []
    if not tasks or any(o not in SETTLED for o in outs) or not any(o in KEPT for o in outs):
        missing.append("integrity: every task needs a settled outcome and one must be kept")
    if not latest(recs, "gate", M=ms, codeSha=code):
        missing.append(f"gate: no gate receipt for {ms} at code {code}")
    # lean cadence: a milestone without an agent verifier is proved at the release's final verify
    gaps = [r for r in kept_requirements(recs, m) if not proven(recs, r, code, holdout)]
    if verify and gaps:
        missing.append(f"verify: no verifier PASS at code {code} for {', '.join(gaps)}")
    if empty := nothing_built(recs, m):
        missing.append(f"proof: {m['id']} built nothing for {', '.join(empty)}: {NO_PROOF}")
    return missing


def release_missing(
    recs: Records,
    milestones: list[dict[str, Any]],
    requirements: list[str],
    code: str,
    holdout: str | None,
    integration: bool,
    unproven: Collection[str] = (),
    owner: Collection[str] = (),
    owner_done: Collection[str] = (),
) -> list[str]:
    """The receipts of the whole run at the release candidate's code SHA. `unproven` names
    requirements the light path's proof rounds could not prove: the PR lists them. `owner` are the
    owner findings the run record holds, `owner_done` the ones it settled (accepted, fixed)."""
    missing: list[str] = []
    for m in milestones:
        outs = [outcome(recs, m["id"], t["id"]) for t in m.get("tasks", [])]
        built = bool(outs) and all(o in SETTLED for o in outs) and any(o in KEPT for o in outs)
        stands = merged(recs, m["id"])
        stands = stands and standing.milestone(recs, m["id"]).state == standing.MERGED
        if not built or (integration and not stands):
            missing.append(
                f"integrity: {m['id']} is not built" + (" and merged" if integration else "")
            )
        # a pass that was refuted later ships like any other unproven one: the PR names it
        empty = [r for r in nothing_built(recs, m)
                 if r not in unproven or not has_pass(recs, m["id"], r)]  # fmt: skip
        if empty:
            missing.append(f"proof: {m['id']} built nothing for {', '.join(empty)}: {NO_PROOF}")
    last = milestones[-1]["id"] if milestones else None
    if (
        last
        and needs_security(milestones)
        and not latest(recs, "verify", req="security", M=last, result="PASS")
        and not security_open(recs, last)
    ):  # the release review is recorded under the last milestone's id
        missing.append(f"security: no security PASS for the release review ({last})")
    if last and not latest(recs, "gate", M=last, codeSha=code):
        missing.append(f"gate: no gate receipt for {last} at the release candidate {code}")
    excused = {
        r for m in milestones for r in m.get("covers", []) if r not in kept_requirements(recs, m)
    }
    excused |= set(unproven)
    gaps = [r for r in requirements if r not in excused and not proven(recs, r, code, holdout)]
    if gaps:
        missing.append(f"verify: no verifier PASS at the release candidate for {', '.join(gaps)}")
    if open_ := owner_open(
        recs, owner, owner_done
    ):  # a finding the owner filed ships fixed or said
        missing.append(f"verify: no verifier PASS for owner finding(s) {', '.join(open_)}")
    return missing
