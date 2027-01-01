"""Ship what passes (2.12.0): the owner's way out of a release whose fix rounds stopped converging.

The release goes on with what passes. Every requirement that still fails or is unproven is waived
(the 2.11.0 grant: `receipts.waived`), every hidden check that still fails or never passed is
withheld (a private file beside the results, never the ledger a builder reads), the open findings
of the park's questions stay open, and ONE follow-up issue carries all of it for the next planned
run. The grant is written once (a second answer or a resume finds it and does nothing), the issue
is filed once (its id is on the run record and in the ledger).
"""

from __future__ import annotations

import json
import re
from functools import partial
from typing import Any

from factory_engine import board, holdouts, ledger, naming
from factory_engine.stepkit import receipts, report
from factory_engine.store import GitRefStore, Store
from factory_engine.trackers import Tracker, TrackerError

FOLLOWUP_LABEL = "factory:followup"
FALLBACK = "not proven when the owner shipped what passes"


def failing_checks(store: Store) -> list[str]:
    """The hidden checks that did not pass on the latest candidate: the newest result is FAIL, or
    it is not a PASS and the check never passed (a check that passed before and was merely not
    re-run is carried, not failing). Read from the verifier-private results."""
    repo = getattr(store, "repo", None)
    rec = store.load()
    slug = str(((rec.plan if rec else {}).get("change") or {}).get("slug") or "")
    file = holdouts.results_file(repo, slug) if repo is not None and slug else None
    last: dict[str, str] = {}
    passed: set[str] = set()
    for ln in file.read_text().splitlines() if file and file.is_file() else []:
        try:
            row = json.loads(ln)
        except ValueError:
            continue
        if check := report._sid(row.get("check") or ""):
            last[check] = str(row.get("result"))
            if row.get("result") == "PASS":
                passed.add(check)
    return sorted(c for c, v in last.items() if v == "FAIL" or (v != "PASS" and c not in passed))


def number(check: str) -> str:
    """A hidden check as the follow-up names it: its number, never its text."""
    m = re.search(r"(\d+)$", check)
    return m.group(1) if m else check


def numbers(checks: list[str]) -> str:
    return ", ".join(number(c) for c in sorted(checks, key=lambda c: (len(number(c)), number(c))))


def _public(text: Any, room: int = 320) -> str:
    """A final-verify observation as the follow-up may say it: the sentences that name a hidden
    scenario are dropped, each kept one follows the house rule (`hidden.sanitize`), whole
    sentences up to `room` characters."""
    from factory_engine.questions import _HOLDOUT
    from factory_engine.stepkit.hidden import sanitize

    flat = " ".join(str(text or "").split())
    kept: list[str] = []
    for s in (x for x in re.split(r"(?<=[.!?])\s+", flat) if not _HOLDOUT.search(x)):
        if kept and len(" ".join(kept)) + len(s) > room:
            break
        kept.append(sanitize(s) + ("…" if len(" ".join(s.split())) > 160 else ""))
    return " ".join(kept)


def failing_requirements(store: Store, r: Any) -> dict[str, str]:
    """Each requirement the final check asks for that has no PASS row in the ledger (a FAIL, or
    never proven) or that the stop names as unproven, with the finding the follow-up quotes."""
    from factory_engine.questions import UNPROVEN

    repo = getattr(store, "repo", None)
    slug = str((r.plan.get("change") or {}).get("slug") or "")
    recs = ledger.read(repo, slug) if repo is not None and slug else []
    gone = receipts.waived(recs)
    kept = [x for m in r.plan.get("milestones") or [] for x in receipts.kept_requirements(recs, m)]
    rows = {str(x["req"]): x for x in recs if x.get("t") == "verify" and x.get("req")}
    child = GitRefStore(repo, f"{r.run_id}/release").load() if repo is not None else None
    out = ((child.data.get("final-verify") or {}).get("output") or {}) if child else {}
    raw = {x["id"]: x for x in report.normalized(out.get("requirements") if out else None)}
    cause = m.group(1) if (m := re.search(r"UNVERIFIED at \w+: (.+)", r.reason)) else ""
    unproven = u.group(1).split(", ") if (u := UNPROVEN.search(r.reason)) else []
    found: dict[str, str] = {}
    for req in dict.fromkeys(kept):
        row = rows.get(req)
        passed = row and row.get("result") == "PASS"
        if req in gone or (passed and req not in unproven):
            continue
        said = _public(((not passed and row) or raw.get(req) or {}).get("observed")) or (
            cause if req in unproven else ""
        )
        found[req] = said or FALLBACK
    return found


def _findings(r: Any, members: set[str]) -> dict[str, list[str]]:
    """The open findings the answered questions held, by step; a final-verify finding keeps only
    what it says in public (`public_reason`)."""
    from factory_engine.questions import _NOTE, _one_sentence, public_reason

    out: dict[str, list[str]] = {}
    for i in r.items:
        if i["id"] not in members or i.get("closed") or not i.get("reason"):
            continue
        if _NOTE.match(i["reason"]):  # the engine's own note, not a finding
            continue
        said = public_reason(i["reason"]) if i["step"].endswith("final-verify") else i["reason"]
        if said and (line := _one_sentence(said, 220)) not in out.setdefault(i["step"], []):
            out[i["step"]].append(line)
    return {k: v for k, v in out.items() if v}


def draft(r: Any, qid: str, reqs: dict[str, str], checks: list[str],
          found: dict[str, list[str]]) -> dict[str, str]:  # fmt: skip
    """The follow-up issue, as text: what the release left out and why, for the next run."""
    slug = str((r.plan.get("change") or {}).get("slug") or "")
    n = len(reqs) + sum(len(v) for v in found.values())
    lines = [
        f"<!-- factory:followup run={r.run_id} ship={qid} issue={r.issue.get('id')} -->",
        f"## Follow-up: {n} requirements and findings left open",
        "",
        f'The owner answered {qid} with "ship what passes": the release of {slug} (run '
        f"{r.run_id}) went out without what is listed here. Plan it as one change.",
    ]
    if reqs:
        lines += ["", "### Requirements left out", *(f"- **{q}:** {w}" for q, w in reqs.items())]
    if checks:
        lines += [
            "",
            "### Hidden checks still failing or unverified",
            f"- **Checks:** {numbers(checks)} (numbers only, their text stays hidden)",
        ]
    for step, rows in found.items():
        lines += ["", f"### Open findings of {step} ({len(rows)})", *(f"- {x}" for x in rows)]
    what = f"{n} open requirements and findings"
    lines.insert(1, naming.header(slug, str(r.issue.get("id") or "")))
    lines.insert(2, "")
    return {
        "title": naming.followup_title(slug, what, naming.followup_no(r), r.plan),
        "body": "\n".join(lines),
    }


def grant_ship(store: Store, r: Any, q: dict[str, Any], members: set[str]) -> None:
    """Record the owner's answer (`grant` `waive` per requirement, then one `grant` `ship`), keep
    the withheld hidden checks in the private file, and draft the one follow-up issue. A retry of
    the update finds this question's grant and writes nothing new; the answer to a later question
    adds what failed since."""
    from factory_engine.questions import OWNER

    repo = getattr(store, "repo", None)
    slug = str((r.plan.get("change") or {}).get("slug") or "")
    if repo is None or not slug:
        return
    qid = q["id"]
    # the owner's own findings no PASS has closed ship as open too, named in the grant by id
    owners = [i["id"] for i in r.items if i["step"] == "release/owner" and not i.get("closed")]
    members = members | set(owners)
    if not any(g.get("q") == qid for g in receipts.ships(ledger.read(repo, slug))):
        reqs, checks = failing_requirements(store, r), failing_checks(store)
        found = _findings(r, members)
        file = holdouts.withheld_file(repo, slug)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps(sorted({*checks, *read_withheld(file)})))

        def build(recs: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
            if any(g.get("q") == qid for g in receipts.ships(recs)):
                return None
            by = q.get("by", OWNER)
            gone = receipts.waived(recs)
            why = " (owner shipped what passes: " + qid + ")"
            return [
                *({"t": "grant", "kind": "waive", "reqs": [x], "why": w + why, "by": by}
                  for x, w in reqs.items() if x not in gone),
                {"t": "grant", "kind": "ship", "q": qid, "reqs": list(reqs), "items": len(members),
                 "owner": owners,
                 "findings": [x for rows in found.values() for x in rows],  # public, once each
                 "by": by, "why": "ship what passes" + why},
            ]  # fmt: skip

        ledger.append(repo, slug, build)
    recs = ledger.read(repo, slug)
    grant = receipts.shipped(recs) or {}
    gone = receipts.waived(recs)
    reqs = {x: gone.get(x, FALLBACK).partition(" (owner shipped what passes: ")[0]
            for g in receipts.ships(recs) for x in g.get("reqs") or []}  # fmt: skip
    checks = sorted(read_withheld(holdouts.withheld_file(repo, slug)))
    if not r.issue.get("followup") and not receipts.followup(recs):
        r.issue["followupDraft"] = draft(r, str(grant.get("q") or qid), reqs, checks,
                                         _findings(r, members))  # fmt: skip
    elif len(receipts.ships(recs)) > len(r.issue.get("followupTold") or [qid]):
        r.issue["followupMore"] = True  # filed before this word: `file_followup` adds it there


def read_withheld(file: Any) -> set[str]:
    return {str(i) for i in json.loads(file.read_text())} if file.is_file() else set()


def file_followup(store: Store, tracker: Tracker | None) -> str:
    """File the follow-up issue once (labels `factory` and `factory:followup`, not `factory:ready`:
    the owner plans it), note "Follow-up filed: #N" on each question the answer settled, and let
    `mirror` close them. A tracker that fails leaves it owed: the next call files it. Returns the
    issue id, or "" while none exists."""
    from factory_engine.questions import mirror

    rec = store.load()
    repo = getattr(store, "repo", None)
    slug = str(((rec.plan if rec else {}).get("change") or {}).get("slug") or "")
    if tracker is None or rec is None or repo is None or not slug:
        return ""
    recs = ledger.read(repo, slug)
    fid = str(rec.issue.get("followup") or receipts.followup(recs))
    drafted = rec.issue.get("followupDraft")
    if not fid and (drafted and receipts.shipped(recs)):
        try:
            make = partial(
                tracker.create, drafted["title"], drafted["body"], labels=(FOLLOWUP_LABEL,)
            )
            fid, _ = board.once(tracker, drafted["body"], make)
        except TrackerError:
            return ""
        ledger.add(repo, slug, {"t": "followup", "id": fid, "run": rec.run_id})
        naming.tag(tracker, fid, slug, "followup")
    if not fid:
        return ""

    grants = receipts.ships(recs)
    # filed just now: the draft held them all. Filed before: only what it was filed for
    told = [str(g.get("q")) for g in (grants if drafted else grants[:1])]
    told = list(rec.issue.get("followupTold") or told)
    gone = receipts.waived(recs)
    for g in grants:
        if str(g.get("q")) in told:
            continue
        rows = [f"- **{x}:** {gone.get(x, FALLBACK).partition(' (owner shipped')[0]}"
                for x in g.get("reqs") or []]  # fmt: skip
        rows += [f"- {x}" for x in g.get("findings") or []]
        checks = sorted(read_withheld(holdouts.withheld_file(repo, slug)))
        rows += [f"- **Hidden checks left out by now:** {numbers(checks)}"] if checks else []
        said = f'The owner answered {g.get("q")} with "ship what passes" too. Also left out:'
        try:
            tracker.comment(fid, "\n".join([said, "", *rows]))
        except TrackerError:
            break  # the next call says it
        told.append(str(g.get("q")))

    def keep(r: Any) -> None:
        r.issue.update(followup=fid, followupTold=told)
        if len(told) >= len(grants):
            r.issue.pop("followupMore", None)
        r.issue.pop("followupDraft", None)

    rec = store.update(keep)
    issue = str(rec.issue.get("id") or "")
    noted: list[str] = []
    for q in rec.questions:
        if q.get("ships") and not q.get("followNoted"):
            try:
                tracker.comment(str(q.get("issue") or issue), f"Follow-up filed: #{fid}")
            except TrackerError:
                continue
            noted.append(q["id"])

    def mark(r: Any) -> None:
        for x in r.questions:
            if x["id"] in noted:
                x["followNoted"] = True

    store.update(mark)
    mirror(store, tracker)
    return fid
