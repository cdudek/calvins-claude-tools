"""Questions to the owner, on the issue (D9, A1-9).

A run that stops (`blocked`, `park`) or opens an owner item gets one question in the run record.
Each question has a stable id (`stop-1`, or the item's own `item-3`) and a digest of its text and
options. The engine posts it once as a comment on the issue and labels the issue `factory:blocked`
or `factory:parked`. An answer names the id and the digest, so it can never land on a different
question: `factory answer <issue> stop-1=a --rev <digest>`.

Writing rules are the decision sheet's: a question of at most 15 words without ids, two or three
real options, one marked recommended with its reason (or none, and why), and what each leads to.

Open choices, decided here: an item's question text is the engine's own (an item cannot bring its
own options yet), and questions about items are posted when the run ends, not while it runs.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from typing import Any

from factory_engine import board, ledger, naming, progress, waits
from factory_engine.basetip import cut_ref
from factory_engine.record import UNDETAILED, RunRecord, engine_revision, undetailed_ids
from factory_engine.replies import ambiguity_reply, parse_reply
from factory_engine.schema import BLOCKED, DONE, PARK
from factory_engine.stepkit.checks import UNCHECKED
from factory_engine.stepkit.findings import (
    FIX_TOUCHES,
    findings_of,
    format_finding,
    is_blocking,
)
from factory_engine.stepkit.receipts import PR_URL, WAITING_FOR_MERGE, WAITS_FOR_PERSON
from factory_engine.store import GitRefStore, Store
from factory_engine.trackers import Comment, Tracker, TrackerError
from factory_engine.trackers.port import ENGINE_MARK, now_iso

STOP, ITEM = waits.STOP, "item"
OWNER, DEFAULT = "owner", "default"  # who decided: a human, or the engine on a recommended option
OPEN, ANSWERED, SUPERSEDED = waits.OPEN, "answered", waits.SUPERSEDED
OWNER_PARK, OWNER_BLOCK = "parked by the owner", "blocked by the owner"  # reasons the owner's
# own answer leaves behind: a stop the owner chose is never taken up again by default
MAX_WORDS = 15
ISO = "%Y-%m-%dT%H:%M:%SZ"
_ANSWER = re.compile(r"^/answer\s+([\w.-]+)=(\w+)\s+--rev\s+([0-9a-f]+)\s*$", re.M)


class AnswerError(ValueError):
    """The answer was refused; the message says why and names the question."""


class AlreadyAnswered(AnswerError):
    """Somebody answered first (the first valid answer wins); `.qid` names the question."""

    def __init__(self, qid: str, message: str) -> None:
        super().__init__(message)
        self.qid = qid


def clip_words(text: str, n: int = MAX_WORDS) -> str:
    words = text.split()
    return text if len(words) <= n else " ".join(words[:n]) + "…"


def short(text: str, n: int = 32) -> str:
    """The question as a band label: at most `n` characters, cut at a word."""
    text = text.strip().rstrip("?.")
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0].rstrip(",;:")


def digest_of(q: dict[str, Any]) -> str:
    """Changes when the question or what an option means changes, not when it is posted."""
    body = [q["id"], q["text"], [[o["key"], o["label"], o["action"]] for o in q["options"]]]
    return hashlib.sha256(json.dumps(body).encode()).hexdigest()[:12]


def _option(key: str, label: str, action: str, leads: str, why: str = "") -> dict[str, Any]:
    return {
        "key": key, "label": label, "action": action, "leads": leads,
        "recommended": bool(why), "why": why,
    }  # fmt: skip


def _question(
    qid: str, kind: str, step: str, text: str, reason: str, options: list[Any], never: bool = False
) -> dict[str, Any]:
    """`never`: only the owner may decide it, so the engine never takes its recommended option."""
    q: dict[str, Any] = {
        "id": qid, "kind": kind, "step": step, "text": clip_words(text), "reason": reason,
        "options": options, "status": OPEN, "answer": None, "applied": False, "posted": False,
        "at": time.time(), "never": never or owner_only(reason),
    }  # fmt: skip
    q["digest"] = digest_of(q)
    return q


def owner_only(reason: str) -> bool:
    """The reason names one of the closed owner categories (money, secret, scope, ...)."""
    from factory_engine.stepkit.plan import OWNER_CATEGORIES

    names = "|".join([*sorted(OWNER_CATEGORIES), "spend cap"])
    return bool(re.search(rf"\b({names})\b", reason.lower()))


def _one_sentence(text: str, n: int) -> str:
    """`text` on one line, cut at `n` characters, with no sentence break (the context shown to
    the owner keeps only two sentences, and this must survive them)."""
    flat = re.sub(r"[.!?]+\s+", "; ", " ".join(text.split())).rstrip(".")
    return flat if len(flat) <= n else flat[: n - 1].rstrip() + "…"


def _builder_diagnosis(r: RunRecord) -> tuple[str, bool]:
    """What the fix step that gave up said: the failing check and why the builder refuted it.
    The bool is true when the builder refuted the failure and committed nothing."""
    out = (r.data.get(r.current or "") or {}).get("output") or {}
    refuted = [x for x in out.get("refuted") or [] if isinstance(x, dict)]
    if not refuted:
        return "", False
    first = next((ln for ln in str((r.data.get(r.current or "") or {}).get("log", "")).splitlines()
                  if ln.strip()), "")  # fmt: skip
    check = _one_sentence(str(refuted[0].get("finding") or first), 110)
    why = _one_sentence(str(refuted[0].get("reason") or ""), 170)
    return f"The check `{check}` still fails; the builder says: {why}", not out.get("commits")


FIX_ROUND = "fix-round"  # the owner's grant: one more fix round for the release's findings
FIXABLE = ("security", "final-verify", "standards", "owner")  # what a release fix round answers
REVIEW_OF = {"security": "security", "final-verify": "verify", "standards": "standards",
             "ux": "ux", "owner": "owner"}  # fmt: skip
WAIVE = "waive"  # the owner ships without requirements only they can prove, for now
UNPROVEN = re.compile(r"final.verify: ((?:req-\d+(?:, )?)+) UNVERIFIED")
NO_PASS = re.compile(  # release-pr refused: no verifier PASS for these at the release candidate
    r"verify: no verifier PASS at the release candidate for ((?:req-\d+(?:, )?)+)"
)
OWNER_NO_PASS = re.compile(  # release-pr refused: nothing shows these owner findings fixed
    r"verify: no verifier PASS for owner finding\(s\) ((?:item-\d+(?:, )?)+)"
)
ACCEPT_OWNER = "accept-owner"  # the owner goes on with the findings listed as open
APPROVE_PATHS = "approve-paths"  # the owner approves the protected paths a stop is about
SHIP = "ship-passing"  # the owner ships what passes; the rest becomes one follow-up change
ROUNDS = re.compile(r"still fails a requirement after (\d+) fix round")


def ship_ok(r: RunRecord) -> bool:
    """A release stopped for good: its fix rounds stopped converging (at least one ran), or its
    final check left a requirement unproven. The owner may ship what passes."""
    if r.current != "release" or r.status not in (BLOCKED, PARK):
        return False
    rounds = ROUNDS.search(r.reason)
    return bool(
        UNPROVEN.search(r.reason)
        or NO_PASS.search(r.reason)
        or OWNER_NO_PASS.search(r.reason)
        or (rounds and int(rounds.group(1)) >= 1)
    )


def fixable(step: str) -> bool:
    """A finding a builder round can fix: one of the release's reviews, or a milestone's UI and
    UX check (`M13/ux`)."""
    head, _, tail = step.partition("/")
    return (head == "release" and tail in FIXABLE) or (tail == "ux" and head != "release")


def _fix_option() -> dict[str, Any]:
    return _option(
        "a", "Let a builder fix them (one more round)", FIX_ROUND,
        "A builder gets the blocking findings once more, then the suites and every review run "
        "again; what is fixed closes, what still fails is asked again. This costs one more "
        "builder round.",
        "the findings are real code defects a builder can fix, and the release waits for them",
    )  # fmt: skip


def stop_question(r: RunRecord, number: int) -> dict[str, Any]:
    return {**_stop_question(r, number), "place": waits.place(r.current or "", r.reason)}


def _settled(r: RunRecord) -> set[str]:
    """What earlier stop questions named and the owner decided: the next one does not ask it."""
    names = {WAIVE: "waive", ACCEPT_OWNER: "owner"}
    return {
        str(x) for q in r.questions
        if q["kind"] == STOP and q["status"] == ANSWERED and q.get("by", OWNER) == OWNER
        and (act := next((o["action"] for o in q["options"] if o["key"] == q["answer"]), ""))
        in names for x in q.get(names[act]) or []
    }  # fmt: skip


def _stop_question(r: RunRecord, number: int) -> dict[str, Any]:
    step = r.current or "the run"
    if r.status == PARK and UNDETAILED in r.reason and (ids := undetailed_ids(_milestones(r))):
        return _undetailed_question(r, number, step, ids)
    if waits.of(r).get("kind") == waits.ENVIRONMENT:
        return _question(f"stop-{number}", STOP, step, "Is the machine mended?", r.reason, _keys([
            _option("a", "Yes: go on", "retry", "The step runs again."),
            _option("b", "Keep it parked", "park", "Nothing runs until you answer again."),
        ]), never=True)  # fmt: skip
    if r.status == PARK and (urls := PR_URL.findall(r.reason)) and WAITING_FOR_MERGE in r.reason:
        text = f"The run waits for your merge of {' and '.join(urls)}"
        if waits.again(r):  # it came back after the merge
            return _question(f"stop-{number}", STOP, step, text, r.reason, _keys([
                _option("a", "Go on: it is merged", "retry", "The milestone starts.",
                        "the engine saw the merge and stopped here again"),
                _option("b", "Keep it parked", "park", "Nothing runs until you answer again."),
            ]), never=True)  # fmt: skip
        options = [_option(
            "a", "Keep waiting", "park",
            "Nothing to do: the run goes on by itself once the PR is merged (the next status, "
            "resume or watch sees it).",
            "the milestone cannot start before that merge, so a retry would change nothing",
        )]  # fmt: skip
        return _question(f"stop-{number}", STOP, step, text, r.reason, _keys(options))
    close = _accept_open(r)
    if WAITS_FOR_PERSON in r.reason:
        return _person_question(number, step, r.reason, close)
    if r.status == BLOCKED:
        text = f"Run {step} again?"
        options = [
            _option("a", "Run it again", "retry",
                    "The step's check runs first and the run goes on if it now passes; "
                    "no agent starts unless the check fails.",
                    "the check is cheap and the cause may be fixed by now"),
            *close,
            _option("c" if close else "b", "Park the issue", "park",
                    "Nothing runs until you answer again; the issue is labelled parked."),
        ]  # fmt: skip
        return _question(f"stop-{number}", STOP, step, text, r.reason, _keys(options))
    text = f"Take {step} up again?"
    diagnosis, outside = _builder_diagnosis(r)
    owed = OWNER_NO_PASS.search(r.reason) if r.current == "release" else None
    # what an unproven requirement lacks is most often a test, which a builder can write; a release
    # with no check configured is not a builder's to fix
    builders = "triage" in r.reason and UNCHECKED not in r.reason or UNPROVEN.search(r.reason)
    fix = [_fix_option()] if r.current == "release" and (builders or owed) else []
    ids = [x for p in (UNPROVEN, NO_PASS, OWNER_NO_PASS) if r.current == "release"
           and (m := p.search(r.reason)) for x in m.group(1).split(", ")
           if x not in _settled(r)]  # fmt: skip
    waive = [_waive_option(ids)] if ids else []
    owner = [x for x in owed.group(1).split(", ") if x not in _settled(r)] if owed else []
    accept = [_accept_owner_option(owner)] if owner else []
    ship = [_ship_option()] if ship_ok(r) else []
    held = _held_approvals(r)
    approve = [_approve_option(held)] if held else []
    again, parked = (
        "a retry would repeat the same result: the builder refuted the failure as not "
        "fixable in its files",
        "the check may pass after a fix elsewhere, and a retry costs one check run",
    )
    options = [
        *fix,
        _option("a", "Take it up again", "retry",
                "The step's check runs first, then the run goes on.",
                "" if outside or fix or approve else parked),
        *approve,
        *close,
        *accept,
        *waive,
        *ship,
        _option("b", "Keep it parked", "park",
                "Nothing changes; the issue stays parked until you answer again.",
                again if outside else ""),
    ]  # fmt: skip
    reason = f"{diagnosis} ({r.reason})" if diagnosis and r.reason else diagnosis or r.reason
    q = _question(f"stop-{number}", STOP, step, text, reason, _keys(options))
    if ids:
        q["waive"] = ids
    if owner:
        q["owner"] = owner
    if held:
        q["approve"] = [i["id"] for i in held]
    return q


def _person_question(
    number: int, step: str, reason: str, close: list[dict[str, Any]]
) -> dict[str, Any]:
    """A task waits for something only a person can do: none recommended, since only they know
    whether it is there, and never decided by default."""
    options = [
        _option("a", "It is there: build the task now", "retry",
                "The milestone takes the newest base first, so a result merged there reaches the "
                "builder; then the waiting task is built. The finished tasks stay as they are."),
        *close,
        _option("b", "Not yet: keep it parked", "park",
                "Nothing runs until you answer again."),
    ]  # fmt: skip
    text = "Is what the build waits for there now?"
    return _question(f"stop-{number}", STOP, step, text, reason, _keys(options), never=True)


def _held_approvals(r: RunRecord) -> list[dict[str, Any]]:
    """The owner-approval items this stop is about, not yet answered."""
    done = {q["id"] for q in r.questions if q.get("status") == ANSWERED}
    return [i for i in r.items
            if i.get("kind") == "owner-approval" and i["id"] not in done and not i.get("closed")
            and i.get("reason") and i["reason"] in r.reason]  # fmt: skip


def _approve_option(held: list[dict[str, Any]]) -> dict[str, Any]:
    paths = ", ".join(sorted({p for i in held for p in i.get("paths") or []}))
    ms = ", ".join(dict.fromkeys(str(i.get("milestone")) for i in held))
    return _option(
        "b", f"Approve {paths} for {ms}", APPROVE_PATHS,
        "The engine records your approval for exactly these paths and the check runs again.",
    )  # fmt: skip


def _approve_items(r: RunRecord, ids: list[str]) -> None:
    """Answer the items' own questions `accept`: that answer is what the milestone's check reads
    and records as the ledger's `owner` grant."""
    for i in [i for i in r.items if i["id"] in ids]:
        q = next((q for q in r.questions if q["id"] == i["id"]), None)
        if q is None:
            r.questions.append(q := item_question(i))
        if q["status"] != ANSWERED:
            key = next(o["key"] for o in q["options"] if o["action"] == "accept")
            q.update(status=ANSWERED, answer=key, by=OWNER, applied=True,
                     recorded=True)  # fmt: skip  # by the ledger row of the stop's own answer


def _waive_option(reqs: list[str]) -> dict[str, Any]:
    return _option(
        "c", f"Ship without {', '.join(reqs)} for now (listed as open)", WAIVE,
        "The release goes on without them: the final check no longer asks for them, their spec "
        "entries stay out of the release, and the release PR lists them under Withheld with "
        "your reason. They ship later, in their own change. To withhold their failing hidden "
        "scenarios too and get one follow-up issue, choose the ship option instead.",
    )  # fmt: skip


def _accept_owner_option(items: list[str]) -> dict[str, Any]:
    return _option(
        "e", f"Go on with {', '.join(items)} as open items", ACCEPT_OWNER,
        "The release goes on without a verifier PASS for them: you accept them as they are, and "
        "the release PR lists them as open. Nothing is fixed or checked.",
    )  # fmt: skip


def _ship_option() -> dict[str, Any]:
    return _option(
        "d", "Ship what passes; the rest becomes a follow-up change", SHIP,
        "The release goes on without what still fails: those requirements are waived and listed "
        "under Withheld in the release PR, the failing hidden checks are withheld, and the "
        "open findings stay open. One follow-up issue (`factory:followup`) carries all of it for "
        "your next planned run. Every other question of this stop closes with it.",
    )  # fmt: skip


def _keys(options: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The recommended option first, then the others; letters a, b, c in the order shown."""
    options = sorted(options, key=lambda o: not o["recommended"])
    for key, o in zip("abcdef", options, strict=False):
        o["key"] = key
    return options


def _accept_open(r: RunRecord) -> list[dict[str, Any]]:
    """The way forward that closes the stopped milestones as open items, offered where the run
    stopped on its milestones: it goes on with them listed in the release PR."""
    if r.current != "milestones":
        return []
    return [
        _option("b", "Accept it as an open item and go on", "accept-open",
                "The stopped milestone closes with its work as it stands and is listed as an "
                "open item in the release PR; the milestones that need it run next."),
    ]  # fmt: skip


def _milestones(r: RunRecord) -> list[dict[str, Any]]:
    return list(r.plan.get("milestones") or [])


def _undetailed_question(r: RunRecord, number: int, step: str, ids: list[str]) -> dict[str, Any]:
    span = ids[0] if len(ids) == 1 else f"{ids[0]}..{ids[-1]}"
    slug = str((r.plan.get("change") or {}).get("slug") or "<slug>")
    then = (
        f"Commit and approve the revision, then `factory adopt {slug} --approved <new sha>` "
        "puts the run back to ready and `factory run` goes on."
    )
    options = [
        _option("a", f"Detail {span} in a plan revision", "park",
                f"Write their tasks with `factory plan` or by hand in changes/{slug}/plan.md. "
                f"{then}",
                "the plan's remaining scope gets built and shipped in the same release"),
        _option("b", f"Cut {span} from the plan", "park",
                f"Remove them from changes/{slug}/plan.md; they ship later as their own change. "
                f"{then}"),
    ]  # fmt: skip
    ran = ((r.data.get("milestones") or {}).get("output") or {}).get("runs") or {}
    if "done" in ran.values():
        options.append(_option("c", "Ship what is done, withhold the rest", "ship-done",
                               f"The release ships the finished milestones; {span} and their "
                               "requirements are withheld for a later change."))  # fmt: skip
    return _question(f"stop-{number}", STOP, step, f"Detail {span} before the run goes on?",
                     r.reason, options, never=True)  # fmt: skip


def _approval_question(item: dict[str, Any]) -> dict[str, Any]:
    """Protected changes only the owner may approve: the answer names the exact paths."""
    options = [
        _option("a", "Approve exactly these", "accept",
                "The engine records your approval for exactly these paths and the gate runs "
                "again on resume."
                if not item.get("task")
                else f"The engine records your approval for exactly these paths and builds "
                f"{item['task']} again with them approved."),
        _option("b", "Block the run here", "block",
                "The run stops with this item as the reason, until you answer again."),
    ]  # fmt: skip
    ms = item.get("milestone") or item["step"]
    text = f"Approve files outside {ms}'s own?" if item.get("scope") else (
        f"Approve the protected changes in {ms}?"
    )
    return _question(
        item["id"], ITEM, item["step"], text,
        item.get("reason", ""), options, never=True,
    )  # fmt: skip


def _tier_question(item: dict[str, Any]) -> dict[str, Any]:
    """A plan with no recorded tier whose diff is high-tier: the owner picks the tier."""
    options = [
        _option("a", "Yes, high tier: I merge", "accept",
                "The run goes on; the release PR waits for your review and never merges itself."),
        _option("b", "Block the run here", "block",
                "The run stops with this item as the reason, until you answer again."),
    ]  # fmt: skip
    return _question(
        item["id"], ITEM, item["step"], "Ship this change at high tier?",
        item.get("reason", ""), options, never=True,
    )  # fmt: skip


def _release_step(step: str) -> bool:
    return step.partition("/")[0] == "release"


def item_question(item: dict[str, Any], ship: bool = False) -> dict[str, Any]:
    if item.get("kind") == "owner-approval":
        return _approval_question(item)
    if item.get("kind") == "tier-approval":
        return _tier_question(item)
    options = [
        _option("a", "Go on with the item noted", "accept",
                "The run keeps its course and the item stays on record.",
                "it was opened on purpose so the run could finish the rest"),
        _option("b", "Block the run here", "block",
                "The run stops with this item as the reason, until you answer again."),
    ]  # fmt: skip
    from factory_engine.stepkit.plan import OWNER_CATEGORIES

    if fixable(item["step"]) and item.get("kind") not in SPECIAL:
        options[0].update(recommended=False, why="")  # the round is the one recommended option
        extra = [_ship_option()] if ship and _release_step(item["step"]) else []
        options = _keys([_fix_option(), *options, *extra])
    return _question(
        item["id"], ITEM, item["step"], f"Accept the open item from {item['step']}?",
        item.get("reason", ""), options,
        never=item.get("kind") == "credential" or item.get("category") in OWNER_CATEGORIES,
    )  # fmt: skip


SEVERITIES = ("blocker", "critical", "high", "major", "medium", "minor", "low", "info")
SPECIAL = (
    "credential",
    "owner-approval",
    "tier-approval",
)  # each asks its own thing: never grouped
TOP = 5  # findings shown above the fold in a grouped question


def _severity(item: dict[str, Any]) -> str:
    sev = (item.get("finding") or {}).get("severity")
    if not sev:
        m = re.match(r"\w+: (\w+) ", str(item.get("reason") or ""))
        sev = m.group(1) if m else ""
    return str(sev).lower() if str(sev).lower() in SEVERITIES else "unrated"


def _by_severity(items: list[dict[str, Any]]) -> str:
    counts = [_severity(i) for i in items]
    order = [*SEVERITIES, "unrated"]
    return ", ".join(f"{counts.count(s)} {s}" for s in order if s in counts)


def _line(item: dict[str, Any]) -> str:
    return _one_sentence(str(item.get("reason") or (item.get("finding") or {}).get("message")), 140)


def group_question(
    step: str, items: list[dict[str, Any]], qid: str, ship: bool = False
) -> dict[str, Any]:
    """ONE question for the items one step opened: the step, a count by severity, the worst
    findings first. The owner can accept them all, take them one by one, or block the run."""
    rank = {s: n for n, s in enumerate([*SEVERITIES, "unrated"])}
    ranked = sorted(items, key=lambda i: rank[_severity(i)])  # stable: the step's own order
    lines = [_line(i) for i in ranked]
    summary = f"{len(items)} open items from {step}: {_by_severity(items)}."
    options = [
        _option("a", "Accept them as open items and go on", "accept",
                "The run keeps its course and every item stays on record and in the release PR."),
        _option("b", "Review each one", "split",
                "Each item becomes its own question; nothing is accepted until you answer it."),
        _option("c", "Block the run here", "block",
                "The run stops with these items as the reason, until you answer again."),
    ]  # fmt: skip
    if fixable(step):
        extra = [_ship_option()] if ship and _release_step(step) else []
        options = _keys([_fix_option(), *options, *extra])
    q = _question(qid, ITEM, step, f"Decide the {len(items)} open items from {step}?",
                  "\n".join([summary, *lines[:TOP]]), options, never=True)  # fmt: skip
    q.update(members=[i["id"] for i in items], summary=summary, lines=lines)
    return q


def _group_id(step: str, taken: set[str]) -> str:
    base = "items-" + re.sub(r"[^\w]+", "-", step).strip("-")
    return next(c for c in (base, *(f"{base}-{n}" for n in range(2, 10_000))) if c not in taken)


def _group_id(step: str, taken: set[str]) -> str:
    base = "items-" + re.sub(r"[^\w]+", "-", step).strip("-")
    return next(c for c in (base, *(f"{base}-{n}" for n in range(2, 10_000))) if c not in taken)


def covered(r: RunRecord) -> set[str]:
    """The item ids some question already asks about: its own id, or a group's member."""
    return {q["id"] for q in r.questions} | {m for q in r.questions for m in q.get("members", ())}


_CARRIED = re.compile(r"carried from (?:the )?previous (?:visit|round)(?: \([^)]*\))?:?\s*", re.I)


def same_finding(reason: str) -> str:
    """A finding's reason as a key: a review that carries a finding forward adds a "carried from
    the previous visit" prefix to the same text, which is still the same finding."""
    return " ".join(_CARRIED.sub("", reason).lower().split())


def item_questions(r: RunRecord) -> list[dict[str, Any]]:
    """The questions the items nobody asked about yet owe: one per step that opened several,
    one per other item (a lone item, a credential, an approval). A finding that repeats an
    earlier one of the same batch is closed ("Same finding as ...") instead of asked twice."""
    new = [i for i in r.items if i["id"] not in covered(r) and not i.get("closed")]
    seen: dict[tuple[str, str], str] = {}
    for i in list(new):
        if i.get("kind") in SPECIAL or not i.get("reason"):
            continue
        first = seen.setdefault((i["step"], same_finding(str(i["reason"]))), i["id"])
        if first != i["id"]:
            i["closed"] = f"Same finding as {first}"
            new.remove(i)
    taken = {q["id"] for q in r.questions}
    ship = ship_ok(r)
    out: list[dict[str, Any]] = []
    for step in dict.fromkeys(i["step"] for i in new):
        plain = [i for i in new if i["step"] == step and i.get("kind") not in SPECIAL]
        if len(plain) > 1:
            out.append(group_question(step, plain, _group_id(step, taken), ship))
            taken.add(out[-1]["id"])
    grouped = {m for q in out for m in q["members"]}
    return [*out, *(item_question(i, ship) for i in new if i["id"] not in grouped)]


def _plain(r: RunRecord, q: dict[str, Any]) -> bool:
    """An open question about plain findings the owner was not asked to take one by one."""
    ids = set(q.get("members") or [q["id"]])
    mine = [i for i in r.items if i["id"] in ids]
    return (q["kind"] == ITEM and q["status"] == OPEN and not q.get("split") and bool(mine)
            and all(i.get("kind") not in SPECIAL for i in mine))  # fmt: skip


def _replaced(r: RunRecord) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """(old, newest) pairs: a step's review asks again at every visit with the findings it holds
    now (it carries the old ones forward itself), so only its newest open question stands."""
    steps: dict[str, list[dict[str, Any]]] = {}
    for q in r.questions:
        if _plain(r, q):
            steps.setdefault(q["step"], []).append(q)
    return [(old, qs[-1]) for qs in steps.values() for old in qs[:-1]]


def supersede_stale(r: RunRecord) -> int:
    """Supersede every earlier open item question of a step by its newest one (`replacedBy`, so
    its issue closes with "Replaced by #<new>"), and close the earlier findings the newest does
    not hold. Returns how many questions it replaced; a second call finds none."""
    items = {i["id"]: i for i in r.items}
    pairs = _replaced(r)
    for old, new in pairs:
        old.update(status=SUPERSEDED, replacedBy=new["id"])
        keep = set(new.get("members") or [new["id"]])
        for m in old.get("members") or [old["id"]]:
            if m in items and m not in keep and not items[m].get("closed"):
                items[m]["closed"] = f"Replaced by {new['id']}"
    return len(pairs)


def dedupe_questions(store: Store) -> int:
    """Repair for a run that asked about the same step again at every visit: the earlier open
    questions step aside for the newest. Returns how many it replaced."""
    done: list[int] = []

    def mutate(r: RunRecord) -> None:
        done.append(supersede_stale(r) if r.status != DONE else 0)

    store.update(mutate)
    return done[-1]


def _context(reason: str) -> str:
    sentences = re.split(r"(?<=[.!?])\s+", reason.strip())
    return " ".join(sentences[:2])[:300]


def marker(q: dict[str, Any], run_id: str) -> str:
    """The hidden line that ties a reply to its question, so reading it needs no code."""
    return f"<!-- factory:question run={run_id} id={q['id']} rev={q['digest']} -->"


def render(q: dict[str, Any], issue: str, run_id: str, comment_answers: bool) -> str:
    """The question body: marker, ask first, the cause in two sentences, the options (the
    recommended one first) with what each leads to, the recommendation, how to answer."""
    lines = [marker(q, run_id), f"## Question: {q['text']}", ""]
    if ctx := _context(q.get("summary") or q.get("reason", "")):
        lines += [f"- **Why you:** {ctx}"]
    if q.get("lines"):
        lines += ["- **Worst first:**", *(f"  - {ln}" for ln in q["lines"][:TOP])]
        if rest := q["lines"][TOP:]:
            lines += ["", "<details>", f"<summary>The other {len(rest)} items</summary>", "",
                      *(f"- {ln}" for ln in rest), "", "</details>", ""]  # fmt: skip
    for o in q["options"]:
        tag = " (recommended)" if o["recommended"] else ""
        why = f" Reason: {o['why']}." if o["why"] else ""
        lines += [f"- **{o['key']}{tag}:** {o['label']}.{why} Leads to: {o['leads']}"]
    best = next((o for o in q["options"] if o["recommended"]), None)
    lines += [
        f"- **Recommendation:** {best['key']}, because {best['why']}."
        if best
        else "- **Recommendation:** none; an explicit answer is needed."
    ]
    if q.get("by") == DEFAULT:
        lines += ["", f"**Taken by default: {_label(q)}.** Reply with another option to change it."]
    lines += [
        "",
        "Reply with the option's letter (`a`, `b`, ...), its number (`1`, `2`, ...) or its words.",
        f"- **From a terminal:** `factory answer {issue} {q['id']}=<option> --rev {q['digest']}`",
    ]
    if comment_answers:
        lines += [f"- **Or comment:** `/answer {q['id']}=<option> --rev {q['digest']}`"]
    lines += [f"- **Then:** `factory resume {issue}`", "", f"Refs: run {run_id}, step {q['step']}"]
    return "\n".join(lines)


def surfacer(
    store: Store, tracker: Tracker, *, comment_answers: bool = False
) -> Callable[[RunRecord], RunRecord]:
    """The `after_run` hook of an executor: record the questions a stopped run owes the owner,
    post each once, and label the issue. A tracker failure leaves the question unposted (it is
    posted the next time the run ends); it never loses the run's result."""

    def surface(rec: RunRecord) -> RunRecord:
        issue = str(rec.issue.get("id") or "")
        if not issue:
            return rec

        def record(r: RunRecord) -> None:
            seen = fingerprint(store, r)
            r.waits = waits.of(r)
            for q in _stale(r):
                q["status"] = SUPERSEDED
            reword(r)
            stops = [q for q in r.questions if q["kind"] == STOP]
            if (
                r.status in (BLOCKED, PARK)
                and not any(q["status"] == OPEN for q in stops)
                and asks_owner(r)
            ):
                r.questions.append(stop_question(r, len(stops) + 1))
                r.questions[-1]["seen"] = seen
                take_default(r, r.questions[-1])
            if r.status != DONE:  # on a finished run "block the run" would be a dead option
                r.questions.extend(item_questions(r))  # an item is never decided by default
                supersede_stale(r)  # one open question per step: the newest visit's

        settle_fix_rounds(store)
        rec = store.load() or rec
        if _owed(rec):
            rec = store.update(record)
        if any(q["status"] == ANSWERED and not q["applied"] and q.get("by") == DEFAULT
               and not q.get("engine") for q in rec.questions):  # fmt: skip
            after_answer(store, None)  # the ledger; the tracker hears it with the question
            rec = apply_answers(store)  # decided by default: the run goes on, even unposted
        rec = post_open(store, tracker, comment_answers=comment_answers) or rec
        if rec.status in (BLOCKED, PARK) and any(
            q["kind"] == STOP and q["status"] == OPEN and q["posted"] for q in rec.questions
        ):
            _show(store, tracker, rec, issue)
        elif rec.status in (DONE, "running") or waits.itself(rec.waits):
            # not `running` any more, sent on by default, or it waits without a question
            _show(store, tracker, rec, issue)
        _status(store, tracker, rec, issue)
        return rec

    return surface


def post_open(store: Store, tracker: Tracker, *, comment_answers: bool = False) -> RunRecord | None:
    """Post every question that is not on the tracker yet, then tell the tracker what changed
    for the others (decided, replaced, no longer asked). A tracker failure leaves the write
    for the next call."""
    rec = store.load()
    issue = str(rec.issue.get("id") or "") if rec else ""
    if rec is None or not issue:
        return rec
    slug = str((rec.plan.get("change") or {}).get("slug") or rec.run_id)
    batch = unposted(rec)
    nums = naming.question_numbers(rec.questions, {q["id"] for q in batch}, issue)
    for q in batch:
        if q.get("by") == DEFAULT:
            _went_on(store, tracker, rec, q)
            continue
        body = naming.with_header(
            render(q, issue, rec.run_id, comment_answers), slug, issue, f"Question {q['id']}"
        )
        title = naming.question_title(slug, nums[q["id"]], q["text"], rec.plan)
        try:
            there, where = _ask_once(store, tracker, rec, q, title, body)
        except (TrackerError, OSError) as e:  # or the ledger cannot be read: asked the next time
            _mark(store, q["id"], post_error=str(e))
            continue
        if where != issue:  # a question of its own: it belongs to the change like the rest
            naming.tag(tracker, where, slug, "question")
        # found again after a stop: a reply that came meanwhile still counts
        at = posted_at(q) if there else now_iso()
        _mark(store, q["id"], posted=True, issue=where, postedAt=at)
    for q in rec.questions:
        if q.get("reworded") and q["status"] == OPEN:
            _show_reworded(store, tracker, rec, q, comment_answers)
    mirror(store, tracker)  # an answer whose tracker write failed is told now
    return store.load()


def _show_reworded(
    store: Store, tracker: Tracker, rec: RunRecord, q: dict[str, Any], comment_answers: bool
) -> None:
    issue = str(rec.issue["id"])
    if (where := str(q.get("issue") or issue)) != issue:  # a comment stays as it was written
        slug = str((rec.plan.get("change") or {}).get("slug") or rec.run_id)
        body = naming.with_header(
            render(q, issue, rec.run_id, comment_answers), slug, issue, f"Question {q['id']}"
        )
        try:
            tracker.set_body(where, body)
        except TrackerError:
            return  # the next surface tries again
    _mark(store, q["id"], reworded=False)


def _went_on(store: Store, tracker: Tracker, rec: RunRecord, q: dict[str, Any]) -> None:
    """A decision the engine took by itself is an entry in the history: one comment on the run
    issue, no issue of its own and nobody asked. The owner can still choose otherwise there."""
    issue, others = str(rec.issue["id"]), [o for o in q["options"] if o["key"] != q["answer"]]
    other = "; ".join(
        f"`/answer {q['id']}={o['key']} --rev {q['digest']}` {o['label'].lower()}" for o in others
    )
    text = "\n".join([
        marker(q, rec.run_id),
        f"**Went on by itself: {_label(q)}.** {_context(q['reason'])}",
        *(["", f"To choose otherwise, comment here: {other}"] if other else []),
    ])  # fmt: skip
    try:  # told already when the engine was stopped before it wrote that down
        if not any(marker(q, rec.run_id) in c.body for c in tracker.comments(issue)):
            tracker.comment(issue, text)
    except TrackerError as e:
        _mark(store, q["id"], post_error=str(e))
        return
    _mark(store, q["id"], posted=True, issue=issue, postedAt=now_iso())


def _ask_once(
    store: Store, tracker: Tracker, rec: RunRecord, q: dict[str, Any], title: str, body: str
) -> tuple[bool, str]:
    """(whether it was asked before, the issue that holds it). A question is one operation: its
    start is in the ledger before it is asked, its end names the issue. An engine stopped between
    asking and either write finds the question by its marker: nobody is asked twice."""
    issue, repo = str(rec.issue["id"]), getattr(store, "repo", None)
    slug = str((rec.plan.get("change") or {}).get("slug") or rec.run_id)
    # with its words and when it came up: a later question may take the same id again
    of = [rec.run_id, str(q["id"]), q["digest"], str(q.get("at"))]
    row = {"t": "out", "op": ledger.digest("question", *of), "what": "question", "of": of}
    if repo is not None:
        recs = ledger.read(repo, slug)
        if done := ledger.latest(recs, "out", op=row["op"], state="ended"):
            return True, str(done["issue"])
        if ledger.latest(recs, "out", op=row["op"]) is None:
            ledger.add(repo, slug, {**row, "state": "begun"})
    there = tracker.asked(issue, marker(q, rec.run_id))
    where = there or tracker.ask(issue, title, body)
    if repo is not None:
        ledger.add(repo, slug, {**row, "state": "ended", "issue": where})
    return bool(there), where


def _try(write: Callable[..., None], *args: Any) -> None:
    try:
        write(*args)
    except TrackerError:
        pass  # the record wins; the tracker catches up at the next surface


def _show(store: Store, tracker: Tracker, rec: RunRecord, issue: str) -> None:
    repo = getattr(store, "repo", None)
    slug = str((rec.plan.get("change") or {}).get("slug") or rec.run_id)
    recs = ledger.read(repo, slug) if repo is not None else []
    if state := board.run_state(rec, board.release_of(rec, recs)):
        _try(tracker.set_state, issue, state)


def _status(store: Store, tracker: Tracker, rec: RunRecord, issue: str) -> None:
    """The run's status comment, its milestones' comments and the timeline (`progress.py`)."""
    progress.refresh(store, tracker, rec, issue)


def _one_line(text: str, n: int = 160) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= n else flat[: n - 1] + "…"


def asks_owner(r: RunRecord) -> bool:
    """The stop is the owner's to end: anything but a machine to mend or a merge to wait for, or
    one of these that came back after the run had gone on from it by itself."""
    return not waits.itself(waits.of(r)) or waits.again(r)


def decision(q: dict[str, Any]) -> list[Any]:
    """What an open stop question decides: where the run stands, the ways on, and what they name.
    The words of the reason are no part of it, but what a person is asked to do is, and so are
    the pull requests it waits for."""
    why = q["reason"]
    named = why.partition(WAITS_FOR_PERSON)[2] or sorted(PR_URL.findall(why))
    return [q["step"], q.get("place") or waits.place(q["step"], why), named,
            [[o["key"], o["action"]] for o in q["options"]],
            *(sorted(q.get(k) or []) for k in ("waive", "owner", "approve"))]  # fmt: skip


def _same_decision(r: RunRecord, q: dict[str, Any]) -> bool:
    return q["reason"] == r.reason or decision(q) == decision(stop_question(r, 0))


def _stale(r: RunRecord) -> list[dict[str, Any]]:
    """Open stop questions that no longer describe the run: it moved on, stopped elsewhere, or
    waits for something that ends by itself."""
    stopped = r.status in (BLOCKED, PARK) and asks_owner(r)
    return [
        q for q in r.questions
        if q["kind"] == STOP and q["status"] == OPEN
        and (not stopped or q["step"] != (r.current or "the run") or not _same_decision(r, q))
    ]  # fmt: skip


def reword(r: RunRecord) -> None:
    """The open stop question says what the run says now: the same decision, the same question."""
    for q in r.questions:
        if q["kind"] == STOP and q["status"] == OPEN and q["reason"] != r.reason:
            new = stop_question(r, int(q["id"].rpartition("-")[2]))
            q.update({k: new[k] for k in ("text", "reason", "options", "digest", "never")})
            q["reworded"] = bool(q["posted"])  # its issue still shows the old words


def _owed(r: RunRecord) -> bool:
    have = covered(r)
    stop_open = any(q["kind"] == STOP and q["status"] == OPEN for q in r.questions)
    return (
        bool(_stale(r))
        or (r.status in (BLOCKED, PARK) and not stop_open and asks_owner(r))
        or r.waits != waits.of(r)
        or (r.status != DONE and any(i["id"] not in have and not i.get("closed") for i in r.items))
        or (r.status != DONE and bool(_replaced(r)))
        or any(q["kind"] == STOP and q["status"] == OPEN and q["reason"] != r.reason
               for q in r.questions)  # fmt: skip
    )


def unposted(r: RunRecord) -> list[dict[str, Any]]:
    return [
        q
        for q in r.questions
        if not q["posted"] and (q["status"] == OPEN or q.get("by") == DEFAULT)
    ]


def unwritten(q: dict[str, Any]) -> bool:
    """An answer the ledger does not hold yet (`note_answers` writes it): it decides nothing."""
    return q.get("status") == ANSWERED and q.get("recorded") is False


def _mark(store: Store, qid: str, **fields: Any) -> RunRecord:
    return store.update(lambda r: _find(r, qid).update(fields))


def _find(r: RunRecord, qid: str) -> dict[str, Any]:
    for q in r.questions:
        if q["id"] == qid:
            return q
    raise AnswerError(f"no question `{qid}` in run {r.run_id}")


def record_answer(store: Store, qid: str, key: str, rev: str, by: str = OWNER) -> dict[str, Any]:
    """Record an answer with a compare-and-swap on the run record (A1-9). Refused when the
    digest is stale (the message names the question as it stands now), the option does not
    exist, or somebody answered first: the first valid answer wins. `by` says who decided:
    `owner` (a human) or `default` (the engine took the recommended option)."""

    def mutate(r: RunRecord) -> None:
        q = _find(r, qid)
        if q["status"] == SUPERSEDED:
            now = next(
                (x for x in r.questions if x["kind"] == q["kind"] and x["status"] == OPEN), None
            )
            raise AnswerError(
                f"`{qid}` is no longer asked: the run moved on"
                + (
                    f'; the question now is `{now["id"]}` "{now["text"]}" (--rev {now["digest"]})'
                    if now
                    else ""
                )
            )
        if q["status"] == ANSWERED:
            raise AlreadyAnswered(
                qid, f"`{qid}` was already answered with `{q['answer']}`: {q['text']}"
            )
        if q["digest"] != rev:
            raise AnswerError(
                f'`{qid}` changed since your digest {rev}: now "{q["text"]}" '
                f"with options {', '.join(o['key'] for o in q['options'])}; "
                f"use --rev {q['digest']} if the new question is still your answer"
            )
        if key not in {o["key"] for o in q["options"]}:
            raise AnswerError(f"`{qid}` has no option `{key}`: {q['text']}")
        q["status"], q["answer"], q["by"] = ANSWERED, key, by
        q["answeredAt"], q["recorded"] = time.time(), False

    return _find(store.update(mutate), qid)


def guard_key(r: RunRecord, q: dict[str, Any]) -> str:
    """One default per run record and stop reason: the reason with its numbers and hashes taken
    out (a fix/check cycle changes the step name and the counts, not the cause)."""
    reason = " ".join(q["reason"].lower().split())
    return f"{r.run_id}|{re.sub(r'[0-9a-f]{7,}|(?<![a-z])[0-9]+', '#', reason)}"


def may_retry(r: RunRecord, q: dict[str, Any]) -> bool:
    """A new engine may take this open stop's retry by itself: no default went on it (one for each
    stop, whichever comes first), and it offers none of the owner's real choices (a paid round,
    shipping without a requirement, a protected file), and the owner did not park it."""
    theirs = (FIX_ROUND, WAIVE, SHIP, ACCEPT_OWNER, APPROVE_PATHS)
    return (
        any(o["action"] == "retry" for o in q["options"])
        and guard_key(r, q) not in r.defaulted
        and not q.get("never")
        and not q["reason"].startswith((OWNER_PARK, OWNER_BLOCK))
        and not any(o["action"] in theirs for o in q["options"])
    )


def fingerprint(store: Store, r: RunRecord) -> str:
    """What a retry would meet: the engine, the plan, the base and integration tips (as this
    clone has them) and the owner's answers. Equal at two stops, nothing changed between them."""
    repo, change = getattr(store, "repo", None), r.plan.get("change") or {}
    ship = r.plan.get("shipping") or {}
    base = ship.get("base") or "main"
    integ = ship.get("integration")
    refs = [f"refs/factory/{change.get('slug')}/integration", cut_ref(base),
            f"refs/remotes/origin/{integ}" if integ else cut_ref(base)]  # fmt: skip
    tips = [
        subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", ref],
                       capture_output=True, text=True).stdout.strip()
        if repo is not None else "" for ref in refs
    ]  # fmt: skip
    owner = sum(q["status"] == ANSWERED and q.get("by", OWNER) == OWNER for q in r.questions)
    plan = json.dumps(r.plan, sort_keys=True, default=str)
    digest = hashlib.sha256(json.dumps([engine_revision(), plan, tips, owner]).encode())
    return digest.hexdigest()[:12]


def take_default(r: RunRecord, q: dict[str, Any]) -> bool:
    """Decide `q` with its recommended option when that is safe and has not been done for this
    stop before; the caller applies it. Only a stop question is ever decided: an item is
    something a person must judge, so every item question waits for the owner. Never for
    questions only the owner may decide (`never`), with no recommended option, or whose
    recommended option parks or blocks (that is a wait, not a way forward). A retry is not
    taken when an earlier stop of this run was already retried by default under the same
    `seen` fingerprint: it would change nothing, so the question waits for the owner."""
    best = next((o for o in q["options"] if o["recommended"]), None)
    guard = guard_key(r, q)
    owned = q.get("never") or q["reason"].startswith((OWNER_PARK, OWNER_BLOCK))
    if q["kind"] != STOP or owned or guard in r.defaulted:
        return False
    if best is None or best["action"] not in ("retry", "accept"):
        return False
    if (
        best["action"] == "retry"
        and q.get("seen")
        and any(
            p is not q
            and p["kind"] == STOP
            and p.get("by") == DEFAULT
            and p.get("seen") == q["seen"]
            for p in r.questions
        )
    ):
        return False
    r.defaulted.append(guard)
    q["status"], q["answer"], q["by"] = ANSWERED, best["key"], DEFAULT
    return True


def _ours(body: str) -> bool:
    """A comment the engine itself wrote (it may be the owner's own login): the engine marker, or
    the start of one an older engine wrote without it."""
    return ENGINE_MARK in body or body.lstrip().startswith(
        (
            "<!-- factory:",
            "Decided:",
            "Already decided:",
            "**Factory status**",
            "## Question:",
            "## Follow-up:",
        )
    )


def _ckey(c: Comment) -> str:
    return f"{c.at}|{hashlib.sha256(c.body.encode()).hexdigest()[:8]}"


def comment_answers(
    store: Store,
    tracker: Tracker,
    issue: str,
    owner: str | None,
    incoming: dict[str, list[Comment]] | None = None,
) -> tuple[list[str], list[str]]:
    """The owner's answers in comments, oldest first, on the question issues and the run issue:
    `/answer <id>=<option> --rev <digest>`, or plain words (`a`, `2`, `option B`, an option's
    words) on a question's own issue. Returns (recorded, refused). Without an `owner:` nothing
    counts. `incoming` holds comments already fetched (by issue id); else each issue is read.
    Never guessed: an unclear reply on a question issue gets one reply listing the options. A
    reply to a question somebody already decided gets one "Already decided"; one that changes
    a default takes effect (see `override`)."""
    rec = store.load()
    if not owner or rec is None:
        return [], []
    done: list[str] = []
    refused: list[str] = []
    changed = False
    where_all = [issue, *dict.fromkeys(str(q["issue"]) for q in rec.questions if q.get("issue"))]
    for where in dict.fromkeys(where_all):
        try:
            rows = incoming.get(where, []) if incoming is not None else tracker.comments(where)
        except TrackerError:
            continue  # the next read tries again
        for c in sorted(rows, key=lambda c: c.at):
            if c.author.casefold() != owner.casefold() or _ours(c.body):
                continue
            if legacy := _ANSWER.findall(c.body):
                for qid, key, rev in legacy:
                    try:
                        record_answer(store, qid, key, rev)
                        done.append(f"{qid}={key}")
                    except AlreadyAnswered as e:
                        if not (q := _by_itself(store, e.qid, key, rev)):
                            late_reply(store, tracker, issue, e.qid, key, c.at)
                        elif key == q["answer"]:
                            _mark(store, e.qid, confirmed=True)
                        elif override(store, tracker, issue, e.qid, key):
                            done.append(f"{qid}={key}")
                    except AnswerError as e:
                        refused.append(str(e))
                continue
            changed |= _plain_reply(store, tracker, issue, where, c, done, refused)
    if done or changed:
        after_answer(store, tracker)
    return done, refused


def _by_itself(store: Store, qid: str, key: str, rev: str) -> dict[str, Any]:
    """The question when the engine decided it, the owner has not spoken yet and `key` is one of
    its options as `rev` shows them, else {}."""
    rec = store.load()
    q = _find(rec, qid) if rec else {}
    mine = q.get("by") == DEFAULT and not q.get("engine") and not q.get("confirmed")
    known = q.get("digest") == rev and key in {o["key"] for o in q["options"]}
    return q if mine and known else {}


def _plain_reply(
    store: Store,
    tracker: Tracker,
    run_issue: str,
    where: str,
    c: Comment,
    done: list[str],
    refused: list[str],
) -> bool:
    """One comment in plain words; True when it changed a question without a new answer."""
    rec = store.load()
    if rec is None:
        return False
    mine = [
        q for q in rec.questions
        if q.get("posted") and q["status"] != SUPERSEDED
        and (q.get("issue") or run_issue) == where and c.at >= posted_at(q)
    ]  # fmt: skip
    dedicated = where != run_issue  # a question issue of its own: every reply there is an answer
    mine = mine if dedicated else [q for q in mine if q["status"] == OPEN]
    if len(mine) != 1:
        return False  # on the run issue plain words must name one open question to count
    q = mine[0]
    key = parse_reply(c.body, q["options"])
    if key is None:
        if dedicated and q["status"] == OPEN and _ckey(c) not in q.get("handled", []):
            try:
                tracker.comment(where, ambiguity_reply(q["options"]))
            except TrackerError:
                return False  # asked again at the next read
            _mark(store, q["id"], handled=[*q.get("handled", []), _ckey(c)])
        return False
    if q["status"] == OPEN:
        try:
            record_answer(store, q["id"], key, q["digest"])
            done.append(f"{q['id']}={key}")
        except AnswerError as e:
            refused.append(str(e))
        return False
    if q.get("by") == DEFAULT and not q.get("engine") and not q.get("confirmed"):
        if key == q["answer"]:
            _mark(store, q["id"], confirmed=True)
            return True
        if override(store, tracker, run_issue, q["id"], key):
            done.append(f"{q['id']}={key}")
        return True
    late_reply(store, tracker, run_issue, q["id"], key, c.at)
    return False


def override(store: Store, tracker: Tracker, run_issue: str, qid: str, key: str) -> bool:
    """The owner chose another option than the default the engine took. While the run is not
    done the owner's option replaces it and applies from the next step (True: apply it). Once it
    is done the merged work stays and a `factory:followup` issue carries the owner's choice."""
    rec = store.load()
    q = _find(rec, qid) if rec else None
    if rec is None or q is None:
        return False
    if rec.status != DONE:

        def flip(r: RunRecord) -> None:
            x = _find(r, qid)
            x.update(overrode=x["answer"], answer=key, by=OWNER, applied=False, recorded=False,
                     mirrored=False)  # fmt: skip

        store.update(flip)
        return True
    chosen = next((o["label"] for o in q["options"] if o["key"] == key), key)
    body = "\n".join([
        f"<!-- factory:followup run={rec.run_id} id={qid} issue={run_issue} -->",
        f"## Follow-up: {q['text']}", "",
        f"- **Question:** {q['text']}",
        f"- **Taken by default:** {_label(q)}",
        f"- **You chose:** {chosen}",
        "",
        "The run finished before you chose, so its merged work stays as it is. "
        f"Run {rec.run_id}, step {q['step']}.",
    ])  # fmt: skip
    try:
        slug = str((rec.plan.get("change") or {}).get("slug") or rec.run_id)
        title = naming.followup_title(slug, q["text"], naming.followup_no(rec), rec.plan)
        text = naming.with_header(body, slug, run_issue)
        make = partial(tracker.create, title, text, labels=("factory:followup",))
        fid, _ = board.once(tracker, text, make)
    except TrackerError:
        return False  # the next read files it
    naming.tag(tracker, fid, slug, "followup")
    _mark(store, qid, confirmed=True, followup=fid, overrode=key)
    note = f"The work already merged with the default ({_label(q)}). Follow-up filed: #{fid}"
    _try(tracker.comment, q.get("issue") or run_issue, note)
    return False


def watched(rec: RunRecord) -> list[str]:
    """The issues whose comments can still change this run: its open posted questions, and the
    ones the engine decided that the owner has not confirmed; plus the run issue."""
    run = str(rec.issue.get("id") or "")
    live = [q for q in rec.questions if q.get("posted") and (
        q["status"] == OPEN or (q.get("by") == DEFAULT and not q.get("confirmed")))]  # fmt: skip
    return [run, *dict.fromkeys(str(q.get("issue") or run) for q in live)] if live and run else []


def posted_at(q: dict[str, Any]) -> str:
    """When a question was posted; one posted before `postedAt` existed counts from when it was
    asked."""
    return str(q.get("postedAt") or datetime.fromtimestamp(float(q["at"]), UTC).strftime(ISO))


def since_of(rec: RunRecord) -> str:
    """Where to read replies from: the last poll, else when the first question was posted."""
    posted = [posted_at(q) for q in rec.questions if q.get("posted")]
    return str(rec.issue.get("polled") or min(posted, default=""))


def poll_answers(
    store: Store,
    tracker: Tracker,
    owner: str | None,
    *,
    incoming: list[tuple[str, Comment]] | None = None,
    apply: bool = True,
) -> bool:
    """One look at the tracker for the owner's replies (one `comments_since` call, not one per
    question). True when an answer was recorded; with `apply` it takes effect on the record now.
    A tracker that fails changes nothing and the poll time stays, so the next poll reads again."""
    rec = store.load()
    ids = watched(rec) if rec else []
    if not owner or rec is None or not ids:
        return False
    started = now_iso()
    try:
        rows = incoming if incoming is not None else tracker.comments_since(since_of(rec), ids)
    except TrackerError:
        return False
    by: dict[str, list[Comment]] = {}
    for where, c in rows:
        by.setdefault(where, []).append(c)
    done, _ = comment_answers(store, tracker, ids[0], owner, incoming=by)
    store.update(lambda r: r.issue.update(polled=started))
    if done and apply:
        apply_answers(store, tracker)
    return bool(done)


def late_reply(store: Store, tracker: Tracker, issue: str, qid: str, key: str, at: str) -> None:
    """One reply "Already decided: <option>" per late answer that differs from the decision.
    The answer that decided the question, read again at every resume, is not late."""
    rec = store.load()
    q = next((x for x in rec.questions if x["id"] == qid), None) if rec else None
    if q is None or key == q["answer"] or at in q.get("late", []):
        return
    by = q.get("by", OWNER)
    try:
        tracker.comment(q.get("issue") or issue, f"Already decided: {_label(q)} (by {by})")
    except TrackerError:
        return  # the next read answers it again
    _mark(store, qid, late=[*q.get("late", []), at])


def _label(q: dict[str, Any]) -> str:
    return next((o["label"] for o in q["options"] if o["key"] == q["answer"]), str(q["answer"]))


def note_answers(store: Store) -> None:
    """Write every decision the ledger does not hold yet to it, once each. OSError when it cannot
    be written: the answer stays on the question, unapplied, and the next call writes it."""
    rec = store.load()
    if rec is None:
        return
    repo = getattr(store, "repo", None)
    slug = str((rec.plan.get("change") or {}).get("slug") or "")
    for q in rec.questions:
        if q["status"] != ANSWERED or q.get("recorded"):
            continue
        if repo is not None and slug:
            act = next((o["action"] for o in q["options"] if o["key"] == q["answer"]), "")
            row = {"t": "answer", "run": rec.run_id, "q": q["id"], "key": q["answer"],
                   "by": q.get("by", OWNER), "act": act, "at": q.get("answeredAt"),
                   "members": list(q.get("members") or [])}  # fmt: skip
            if act == APPROVE_PATHS:  # one answer for several items: the row names them
                row["approve"] = list(q.get("approve") or [])

            def build(recs: list[dict[str, Any]], row: dict[str, Any] = row) -> list[Any] | None:
                # a stop between this write and the mark below comes here again; an older engine's
                # row says neither when nor which items
                held = ({"at": row["at"], "approve": row.get("approve"), **r} for r in recs)
                return None if any(row.items() <= r.items() for r in held) else [row]

            ledger.append(repo, slug, build)

        def written(r: RunRecord, q: dict[str, Any] = q) -> None:
            x = _find(r, q["id"])
            if (x.get("answer"), x.get("by")) == (q.get("answer"), q.get("by")):
                x["recorded"] = True  # else the owner chose again meanwhile: not written yet

        store.update(written)


def after_answer(store: Store, tracker: Tracker | None) -> None:
    """What every answer path does once `record_answer` succeeded: write the decision to the
    ledger and tell the tracker ("Decided: <option> (by owner|default)", the question issue
    closed). A write that fails stays undone: `apply_answers` makes the ledger's before the
    answer takes effect, the next surface the tracker's."""
    try:
        note_answers(store)
    except OSError as e:
        print(f"note: the answer is recorded, its ledger entry not yet ({e})", file=sys.stderr)
    if tracker is not None:
        mirror(store, tracker)


MOVED = "No longer asked: the run moved on"
BY_ITSELF = "No longer asked: the run goes on by itself once what it waits for is there"


def _moved_on(rec: RunRecord, q: dict[str, Any]) -> bool:
    """A stop question the run has left behind: a later stop exists, so the question can no
    longer be answered usefully and its issue is only noise."""
    later = rec.questions[rec.questions.index(q) + 1 :]
    return q["kind"] == STOP and any(x["kind"] == STOP for x in later)


def mirror(store: Store, tracker: Tracker) -> None:
    """Tell the tracker how each answered question was decided, once; and close the issue of a
    question that no longer waits for anybody (superseded, or a default the run moved past)."""
    rec = store.load()
    issue = str(rec.issue.get("id") or "") if rec else ""
    if rec is None or not issue:
        return
    for q in rec.questions:
        if q.get("mirrored") or q["status"] not in (ANSWERED, SUPERSEDED):
            continue
        extra: dict[str, Any] = {}
        if q["status"] == SUPERSEDED:
            if not q.get("posted"):
                continue
            by_itself = rec.status in (BLOCKED, PARK) and waits.itself(rec.waits)
            text = BY_ITSELF if by_itself else MOVED
            if new := next((x for x in rec.questions if x["id"] == q.get("replacedBy")), None):
                if not (new.get("posted") and new.get("issue")):
                    continue  # the pointer waits until the new question has an issue
                text = f"Replaced by #{new['issue']}"
        elif q.get("by") == DEFAULT and not q.get("engine") and not q.get("confirmed"):
            if rec.status == DONE:
                text = f"Decided: {_label(q)} (by {q.get('by', OWNER)})"
            elif _moved_on(rec, q):
                text, extra = MOVED, {"confirmed": True}  # no longer watched for a late override
            else:
                continue  # taken by default: the issue stays open for the owner to change it
        else:
            text = f"Decided: {_label(q)} (by {q.get('by', OWNER)})"
        where = q.get("issue") or issue
        if where == issue and (
            text in (MOVED, BY_ITSELF) or text.startswith("Replaced by") or q.get("by") == DEFAULT
        ):
            _mark(store, q["id"], mirrored=True, **extra)  # asked as a comment: nothing to close
            continue
        try:
            tracker.decided(issue, where, text)
            if q["status"] == SUPERSEDED:  # closed as replaced, not as answered
                tracker.set_status(where, "not_planned")
        except TrackerError:
            continue  # the record wins; the next surface tries again
        _mark(store, q["id"], mirrored=True, **extra)


def _in_milestone(store: Store, r: RunRecord, q: dict[str, Any]) -> str:
    """The stopped milestone whose own UX check `q` is about: a fix round answered on it runs
    there (`milestone_round`), not in the release. Empty when there is none."""
    repo, (key, _, tail) = getattr(store, "repo", None), str(q["step"]).partition("/")
    if repo is None or q["kind"] != ITEM or tail != "ux" or r.current != "milestones":
        return ""
    child = GitRefStore(repo, f"{r.run_id}/{key}").load()
    return key if child and child.status != DONE else ""


def _settle_order(store: Store, r: RunRecord) -> tuple[dict[str, str], set[str]]:
    """One resume may apply a fix round on a stopped milestone and "accept it as an open item and
    go on": the later word wins. Returns the rounds asked before the acceptance (their question,
    superseded by it) and the milestones whose round came after it, which stay open for it."""
    new = [q for q in r.questions
           if q["status"] == ANSWERED and not q["applied"] and not unwritten(q)]  # fmt: skip
    closing = next((q for q in new if _chose(q) == "accept-open"), None)
    if closing is None:
        return {}, set()

    def said(q: dict[str, Any]) -> float:
        return float(q.get("answeredAt") or q["at"])

    drop: dict[str, str] = {}
    keep: set[str] = set()
    for q in new:
        if _chose(q) == FIX_ROUND and (key := _in_milestone(store, r, q)):
            if said(q) > said(closing):
                keep.add(key)
            else:
                drop[q["id"]] = closing["id"]
    return drop, keep


def _close_stopped_children(store: Store, r: RunRecord, keep: set[str]) -> None:
    """Each stopped milestone record `<run>/<M>` of this run becomes `done`, carrying its stop
    reason as an open item, so the parent's milestones step finds it finished (`child_items`
    lifts the item into the parent's record), but not the ones in `keep`. A store without a
    repository has no children."""
    repo, ref = getattr(store, "repo", None), getattr(store, "ref", "")
    if repo is None:
        return
    run = ref.removeprefix("refs/factory/").removesuffix("/run")
    p = subprocess.run(["git", "-C", str(repo), "for-each-ref", "--format=%(refname)",
                        f"refs/factory/{run}/"], capture_output=True, text=True)  # fmt: skip
    for ref in p.stdout.split():
        tail = ref.removeprefix(f"refs/factory/{run}/")
        key = tail.removesuffix("/run")
        if key == tail or "/" in key or key == "release" or key in keep:  # own ref, a grandchild
            continue

        def close(c: RunRecord) -> None:
            if c.status in (BLOCKED, PARK):
                why = c.reason or "stopped"
                c.items.append(
                    {
                        "id": f"item-{len(c.items) + 1}",
                        "step": "owner",
                        "reason": f"accepted as an open item by the owner: {why}",
                    }
                )
                c.status, c.reason = DONE, ""

        GitRefStore(repo, f"{run}/{key}").update(close)


def reopen_defaulted_items(store: Store) -> int:
    """Repair for a run an engine before 2.9.5 left: its item questions the engine accepted by
    default (the owner never saw them) are asked again, grouped per step like any other items.
    Each old question is superseded and points at the one that replaces it, so its issue
    closes with "Replaced by #<new issue>" once the new one is posted. Nothing is rewound: a
    default only ever took `accept`, which changes nothing in the run (apply_answers has an
    effect for it only on an approval item, and those are never defaulted). Returns how many
    old questions it replaced; a second call finds none."""
    replaced: list[int] = []

    def mutate(r: RunRecord) -> None:
        items = {i["id"]: i for i in r.items}
        if r.status == DONE:  # "block the run" would be a dead option on a finished run
            return replaced.append(0)
        old = [
            q for q in r.questions
            if q["kind"] == ITEM and q["status"] == ANSWERED and q.get("by") == DEFAULT
            and not q.get("confirmed") and q["id"] in items
            and items[q["id"]].get("kind") not in SPECIAL
            and next(o["action"] for o in q["options"] if o["key"] == q["answer"]) == "accept"
        ]  # fmt: skip
        taken = {q["id"] for q in r.questions}
        fresh: list[dict[str, Any]] = []
        for step in dict.fromkeys(q["step"] for q in old):
            mine = [q for q in old if q["step"] == step]
            if len(mine) > 1:
                new = group_question(step, [items[q["id"]] for q in mine], _group_id(step, taken))
                taken.add(new["id"])
            else:
                new = item_question(items[mine[0]["id"]])
            fresh.append(new)
            for q in mine:
                q["replacedBy"] = new["id"]
        for q in old:  # the old question steps aside: its id is the item's, and the new one's too
            q.update(id=f"{q['id']}-default", status=SUPERSEDED)
        r.questions.extend(fresh)
        replaced.append(len(old))

    store.update(mutate)
    return replaced[-1]


_HOLDOUT = re.compile(r"scenario|holdout|hidden", re.I)
_NOTE = re.compile(r"^`[\w-]+` used its \d+ visit")  # the engine's own note, not a finding
_HEAD = re.compile(r"^(\S+: \w+ \S+:\d+) (.*)$", re.S)


_EXPECTS = re.compile(r"\b(?:expect|should|must|requires?|supposed)", re.I)
_TOUCHES = re.compile(rf"\s*{FIX_TOUCHES.pattern}\s*$")
PUBLIC_ROOM = 800  # characters of a finding's body a builder may read: whole sentences only


def public_reason(reason: str) -> str:
    """A final-verify finding as a builder may read it (the ledger is the builder's to read): only
    what names a hidden scenario is withheld, never the defect statement. A sentence that names a
    scenario or holdout loses just the clauses that do (", so scenario-3 step 5 fails"); a
    sentence that says what is expected has its quoted spans masked (a quote there may be the
    hidden expected value). Whole sentences up to `PUBLIC_ROOM` characters, and the `(the fix
    touches ...)` list always (it is the files the builder may edit). shortcut: a clause is cut at
    commas and semicolons; upgrade to a fixed vocabulary if a run leaks."""
    from factory_engine.stepkit.hidden import QUOTED

    head, body = (m.group(1), m.group(2)) if (m := _HEAD.match(reason)) else ("", reason)
    touches = ""
    if t := _TOUCHES.search(body):
        touches, body = t.group(0).strip(), body[: t.start()]
    kept: list[str] = []
    for s in re.split(r"(?<=[.!?])\s+", body):
        if _HOLDOUT.search(s):
            s = " ".join(c for c in re.split(r"(?<=[,;])\s+", s) if not _HOLDOUT.search(c))
            s = s.rstrip(",; ")
            s += "." if s and s[-1] not in ".!?" else ""
        if s and _EXPECTS.search(s):
            s = QUOTED.sub("<value>", s)
        if s := " ".join(s.split()):
            if kept and len(" ".join(kept)) + len(s) > PUBLIC_ROOM:
                break
            kept.append(s)
    text = " ".join(kept)
    text = f"{text} {touches}" if text and touches else text
    return f"{head} {text}".strip() if text else ""


def _at(reason: str) -> str:
    m = _HEAD.match(reason)
    return m.group(1).split(" ", 2)[2] if m else ""  # file:line


def owner_bound(r: RunRecord, i: dict[str, Any], gone: dict[str, str]) -> bool:
    """A finding a builder cannot close (see `receipts.owner_held`): the signing script stays open
    with the requirement it serves."""
    from factory_engine.stepkit.receipts import owner_held, waiver_files

    files = waiver_files(list(r.plan.get("milestones") or []), gone)
    return owner_held(str(i.get("reason") or ""), str((i.get("finding") or {}).get("file") or ""),
                      gone, files)  # fmt: skip


def accepted_ids(r: RunRecord) -> set[str]:
    """The items the owner already decided to go on with: answered "go on with the item noted",
    or settled by "ship what passes". No fix round covers them."""
    out: set[str] = set()
    for o in r.questions:
        if unwritten(o):
            continue
        if o["status"] == ANSWERED and o.get("answer"):
            act = next((x["action"] for x in o["options"] if x["key"] == o["answer"]), "")
            if act not in ("accept", SHIP):
                continue
        elif not o.get("ships"):
            continue
        out.update(o.get("members") or [o["id"]])
    return out


def hear_answers(parent: RunRecord, child: Store) -> None:
    """A child run asks nothing itself: an answer of the owner on the parent since it last ran is
    its answer too, so a step that kept stopping the engine may start again."""
    n = sum(q["status"] == ANSWERED and q["applied"] and q.get("by", OWNER) == OWNER
            for q in parent.questions)  # fmt: skip

    def mutate(r: RunRecord) -> None:
        r.cuts, r.answers = {}, n

    if (rec := child.load()) and rec.answers != n:
        child.update(mutate)


def _no_grant(text: str) -> str:
    """The text on one line, with no form a fix round reads as "the builder may edit this file"
    (`native.explicit_files`, an INTEGRITY FAIL line). It still names the files; a builder that
    needs one asks for it."""
    from factory_engine.stepkit.native import AT_LINE

    text = re.sub(AT_LINE.pattern + r"(?::\d+)*", r"\1", " ".join(text.split()))
    text = text.replace("(the fix touches", "(it touches")
    return "not checked: " + text.replace("INTEGRITY FAIL", "integrity fail")


def ux_left(child: RunRecord | None, said: list[str] | None = None) -> list[str]:
    """What the milestone's newest UX check failed or could not run, a line per row; with `said`,
    only the rows those reasons quote. A failing row names the file the builder may edit, as in
    any fix round; a check that could not run found no defect, so it opens no file."""
    from factory_engine.stepkit.review import ux_line

    def line(c: dict[str, Any]) -> str:
        if c.get("verdict") not in ("BLOCKED", "OUT-OF-SCOPE"):
            return ux_line(c)
        where = f" ({c['file']})" if c.get("file") else ""
        return _no_grant(f"{c.get('check', '?')}{where}: {c.get('evidence', '')}")

    out = ((child.data.get("ux") if child else None) or {}).get("output") or {}
    rows = [c for c in out.get("checks") or [] if isinstance(c, dict)]
    if said is not None:
        return [line(c) for c in rows if any(str(c.get("evidence") or "-") in x for x in said)]
    return [line(c) for c in rows if c.get("verdict") not in ("PASS", "OUT-OF-SCOPE")]


def _chose(q: dict[str, Any]) -> str:
    return next((str(o["action"]) for o in q["options"] if o["key"] == q.get("answer")), "")


def _round_key(q: dict[str, Any]) -> str:
    """Names one asking of a question: its id moves on when its item is asked again."""
    return f"{q['at']}:{q['digest']}"


ROUND_BRIEF = (
    "The owner asked for one more builder round on what the UX check left open. Fix each line; "
    "where a check could not run, build what the line says would unblock it (a page, a sample, a "
    "test journey), so the next check can run it:\n"
)


def milestone_round(parent: RunRecord, child: Store, key: str) -> None:
    """Hand a stopped milestone the fix round the owner answered on its UX check, once per
    question: the run sends it to a builder when it reaches the check (`Executor._gate`). Read
    from the answers, so a round an older engine recorded and never ran starts too."""

    def mutate(c: RunRecord) -> None:
        had = c.rounds.get("ux") or {}
        new = [q for q in parent.questions
               if q["kind"] == ITEM and q["step"] == f"{key}/ux" and q["status"] == ANSWERED
               and q["applied"] and _chose(q) == FIX_ROUND
               and _round_key(q) not in had.get("asked", [])]  # fmt: skip
        if c.status == DONE or not new:
            return
        ids = {m for q in new for m in q.get("members") or [q["id"]]}
        said = [str(i["reason"]) for i in parent.items if i["id"] in ids and i.get("reason")]
        # taken one by one the owner chose which; else the newest check holds what is still open
        picked = any(q.get("split") for q in new) and [x for x in said if not x.startswith("`")]
        lines = ux_left(c, picked or None) or [_no_grant(x) for x in picked or said]
        c.rounds["ux"] = {**had, "asked": [*had.get("asked", []), *map(_round_key, new)],
                          "log": ROUND_BRIEF + "\n".join(lines)}  # fmt: skip

    if child.load() is not None:
        child.update(mutate)


def settle_milestone_rounds(store: Store) -> None:
    """Close the items of each milestone fix round whose check passed after it. A row the check
    calls older than this change is carried, not checked again, so its item stays open."""
    from factory_engine.stepkit.review import UX_ITEM

    older = UX_ITEM["OUT-OF-SCOPE"]
    repo, rec = getattr(store, "repo", None), store.load()
    if repo is None or rec is None:
        return
    fixed: dict[str, str] = {}
    for q in rec.questions:
        key, _, tail = str(q["step"]).partition("/")
        if tail != "ux" or q["status"] != ANSWERED or _chose(q) != FIX_ROUND:
            continue
        c = GitRefStore(repo, f"{rec.run_id}/{key}").load()
        rnd = (c.rounds.get("ux") or {}) if c else {}
        ran = _round_key(q) in rnd.get("asked", []) and not rnd.get("log") and not rnd.get("due")
        if c and ran and c.outcomes.get("ux") == "passed":
            n = rnd["asked"].index(_round_key(q)) + 1
            fixed |= {m: f"Fixed in round {n}" for m in q.get("members") or [q["id"]]}
    fixed = {i["id"]: fixed[i["id"]] for i in rec.items
             if i["id"] in fixed and not str(i.get("reason")).startswith(older)}  # fmt: skip
    if any(i["id"] in fixed and not i.get("closed") for i in rec.items):

        def close(r: RunRecord) -> None:
            for i in r.items:
                if i["id"] in fixed and not i.get("closed"):
                    i["closed"] = fixed[i["id"]]

        store.update(close)
    reopen_returned(store)


def reopen_returned(store: Store) -> None:
    """A finding a round closed that the milestone's newest check says again, word for word, is
    open and asked again: `add_item` keeps one item per text, so no new one is recorded."""
    repo, rec = getattr(store, "repo", None), store.load()
    if repo is None or rec is None:
        return

    def fixed(i: dict[str, Any], seen: tuple[str, ...] = ()) -> int:
        """The round that closed `i`, itself or through the item or question that replaced it."""
        said = str(i.get("closed") or "")
        if m := re.fullmatch(r"Fixed in round (\d+)", said):
            return int(m.group(1))
        m = re.fullmatch(r"(?:Replaced by|Same finding as) (\S+)", said)
        if m is None or m.group(1) in seen:
            return 0
        q = next((q for q in rec.questions if q["id"] == m.group(1)), {})
        ids = {m.group(1), *(q.get("members") or [])}
        return max((fixed(o, (*seen, m.group(1))) for o in rec.items if o["id"] in ids), default=0)

    back: dict[str, int] = {}
    for step in {i["step"] for i in rec.items if i["step"].endswith("/ux") and fixed(i)}:
        c = GitRefStore(repo, f"{rec.run_id}/{step.partition('/')[0]}").load()
        if c is None or c.outcomes.get("ux") == "passed":
            continue
        for row in ((c.data.get("ux") or {}).get("output") or {}).get("checks") or []:
            if row.get("verdict") in ("PASS", "OUT-OF-SCOPE") or not row.get("evidence"):
                continue
            said = same_finding(str(row["evidence"]))
            mine = [i for i in rec.items if i["step"] == step]
            same = [i for i in mine if said in same_finding(str(i.get("reason")))]
            if same and all(fixed(i) for i in same):
                back[same[-1]["id"]] = fixed(same[-1])

    def reopen(r: RunRecord) -> None:
        for i in r.items:
            if i["id"] in back and i.pop("closed", None):
                _ask_again(r, i, back[i["id"]])

    if back:
        store.update(reopen)


def round_items(
    r: RunRecord,
    q: dict[str, Any],
    recs: list[dict[str, Any]],
    note: str = "",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], set[str], dict[str, str]]:
    """The open items a granted round covers, and the findings handed to the builder for them
    (each once: a finding carried forward is the same finding), the ids of the items the owner's
    side holds, and `left`: each open item of the question that no builder is sent for, with why
    (the owner may not have to guess it). An answer on one item question covers that item, on a
    grouped question that group's items; only a stop question offers the round for the whole
    release. Left out, so they stay open: an item the owner already accepted or shipped, one the
    owner's asset or a waived requirement holds, one a later question replaced, and a UI/UX item
    nobody asks about any more. Every open item of the question is in `held` or in `left`.
    `note` is the finding behind the engine's own note, for a question that holds only that."""
    from factory_engine.stepkit.receipts import waived

    gone = waived(recs)
    scope = None if q["kind"] != ITEM else set(q.get("members") or [q["id"]])
    taken = accepted_ids(r)
    live = {
        m
        for o in r.questions
        if o["status"] == OPEN or o is q or (o["status"] == ANSWERED and not o["applied"])
        for m in o.get("members") or [o["id"]]
    }
    held: list[dict[str, Any]] = []
    covered: dict[str, dict[str, Any]] = {}
    owners: set[str] = set()
    left: dict[str, str] = {}
    for i in r.items:
        if (scope is not None and i["id"] not in scope) or i["id"] in taken - (scope or set()):
            continue
        if i.get("closed") or not i.get("reason") or (_NOTE.match(i["reason"]) and not note):
            continue  # settled, or the engine's own note: nothing to dispatch
        review = REVIEW_OF.get(i["step"].partition("/")[2]) if fixable(i["step"]) else None
        if review is None:
            if scope is not None:  # a stop question lists the whole release: only say it for one
                left[i["id"]] = f"{i['step']} is not a step a fix round reaches"
            continue
        if review == "ux" and i["id"] not in live:
            left[i["id"]] = "a UI/UX item no question asks about any more"
            continue
        # the owner's own finding is never the owner's to close: they filed it to be fixed
        if review != "owner" and owner_bound(r, i, gone):
            owners.add(i["id"])
            left[i["id"]] = "held for the owner: it names a waived requirement or needs an asset"
            continue
        reason = note or i["reason"]
        if review == "verify":  # the newest copy of a carried finding is often all scenario text:
            reason = next((p for x in [i, *r.items] if x["step"] == i["step"] and x.get("reason")
                           and not str(x.get("closed") or "").startswith("Fixed")
                           and _at(x["reason"]) == _at(i["reason"])
                           and (p := public_reason(x["reason"]))), "")  # fmt: skip
        if not reason:
            left[i["id"]] = "nothing of it is public: the builder may not read it"
            continue
        held.append(i)
        # a finding keeps its item id: the builder's report and the verify after the round
        # answer for it by that id
        covered.setdefault(
            same_finding(reason), {"review": review, "reason": reason, "id": i["id"]}
        )
    for i in list(held):  # a final-verify finding that repeats an owner finding settles with it
        for o in r.items:
            if o["id"] in (i.get("of") or ()) and o not in held and not o.get("closed") \
                    and o["id"] not in taken and o.get("reason"):  # fmt: skip
                held.append(o)
                covered.setdefault(
                    same_finding(o["reason"]),
                    {"review": "owner", "reason": o["reason"], "id": o["id"]},
                )
    if scope is not None:  # the check: every granted id is dispatched, settled or said
        settled = {i["id"] for i in r.items if i.get("closed")} | {i["id"] for i in held}
        for m in sorted(scope - settled - set(left)):
            left[m] = "not dispatched: no open finding of that id"
    return held, list(covered.values()), owners, left


def grant_fix_round(store: Store, r: RunRecord, q: dict[str, Any]) -> None:
    """Record the owner's grant of one more fix round for the release, once per park: the grouped
    questions of one park share it. It lands in the ledger (`grant` `fix-round`, with the round
    count and the triage visit it was granted at), where triage reads it; no visit counter moves.
    The items the question covers wait for that triage (`settle_fix_rounds`)."""
    repo = getattr(store, "repo", None)
    slug = str((r.plan.get("change") or {}).get("slug") or "")
    if repo is None or not slug:
        return
    # no release yet (a milestone's UI/UX question answered while the run is still building): the
    # grant waits in the ledger and the release's first triage runs the round
    qid, key, note = q["id"], str(q["step"]).partition("/")[0], ""
    if q["kind"] == ITEM and str(q["step"]).endswith("/ux"):
        if _in_milestone(store, r, q):
            for o in r.questions:  # the round is the milestone's own (`milestone_round`)
                if o["status"] == OPEN and o["kind"] == STOP:
                    o.update(status=SUPERSEDED, covers=qid)
            return
        ids = set(q.get("members") or [qid])
        if all(str(i.get("reason")).startswith("`") for i in r.items if i["id"] in ids):
            left = ux_left(GitRefStore(repo, f"{r.run_id}/{key}").load())
            note = "ux: " + "; ".join(left) if left else ""
    release = GitRefStore(repo, f"{r.run_id}/release")
    child = release.load()
    ms = str((child.plan.get("milestone") or {}).get("id") or "") if child else ""
    park = child.visits.get("triage", 0) if child else 0
    rounds = (
        max(child.spent("fix-all"), child.spent("fix-architecture-only"))
        if child
        else 0
    )

    held, covered, owners, unsent = round_items(r, q, ledger.read(repo, slug), note)
    fresh = False

    def build(recs: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
        mine = [x for x in recs if x.get("t") == "grant" and x.get("kind") == FIX_ROUND
                and x.get("M") == ms and x.get("park") == park]  # fmt: skip
        why = f"owner answered {qid}"
        if any(x.get("why") == why for x in mine):
            return None
        grant = {"t": "grant", "kind": FIX_ROUND, "M": ms, "park": park, "rounds": rounds,
                 "why": why, "items": covered, "scoped": True,
                 **({"left": unsent} if unsent else {})}  # fmt: skip
        if mine:  # a sibling answer of the same park: its items join the round, which is one
            return [{**grant, "itemsOnly": True}]
        nonlocal fresh
        fresh = True
        # the `retry` mark buys the builder a fresh attempt budget too: without it the granted
        # round reaches fix-all and stops at once on the spent review attempts
        return [grant, {"t": "retry", "M": ms, "why": why}]

    ledger.append(repo, slug, build)
    if fresh and child:  # "every review runs again": also one whose visits are spent

        def again(c: RunRecord) -> None:
            for sid in ("security", "standards"):
                c.rounds[sid] = {**(c.rounds.get(sid) or {}), "due": True}

        release.update(again)
    ids = {i["id"] for i in held} | owners  # the owner's own items stay open, asked no more
    for i in held:
        i["fixRound"] = park  # open until the triage after the round settles it
    for o in r.questions:  # the park's other questions are answered by the same round
        mine = set(o.get("members") or [o["id"]])
        if o is not q and o["status"] == OPEN and o["kind"] in (ITEM, STOP) and (
            mine <= ids or o["kind"] == STOP
        ):  # fmt: skip
            o.update(status=SUPERSEDED, covers=qid)


def rescope_fix_rounds(store: Store) -> int:
    """Repair for a run an engine before 2.12.3 left: a round the owner granted on one item or one
    group covered every open finding of the release, the ones already accepted or shipped too.
    The grant is scoped again to what its own question covers (a record that replaces the items
    of the old one, `narrows`), and the other items give up the round they were stamped with.
    Returns how many grants it narrowed; a second call finds none."""
    repo = getattr(store, "repo", None)
    rec = store.load()
    slug = str(((rec.plan if rec else {}).get("change") or {}).get("slug") or "")
    if repo is None or rec is None or not slug:
        return 0
    done: list[dict[str, Any]] = []

    def build(recs: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
        done.clear()
        out: list[dict[str, Any]] = []
        # only the newest grants can still act: an older one was spent by its round
        newest = max(
            (int(x.get("rounds") or 0) for x in recs if x.get("kind") == FIX_ROUND), default=0
        )
        for q in rec.questions:
            if q["kind"] != ITEM or q["status"] != ANSWERED or not q.get("applied"):
                continue
            act = next((o["action"] for o in q["options"] if o["key"] == q.get("answer")), "")
            if act != FIX_ROUND:
                continue
            why = f"owner answered {q['id']}"
            grant = next(
                (
                    x
                    for x in recs
                    if x.get("t") == "grant"
                    and x.get("kind") == FIX_ROUND
                    and x.get("why") == why
                    and not x.get("itemsOnly")
                ),
                None,
            )
            if grant is None or grant.get("scoped") or int(grant.get("rounds") or 0) < newest:
                continue
            if any(x.get("narrows") == why for x in recs):
                continue
            held, covered, _, _ = round_items(rec, q, recs)
            keep = {k: v for k, v in grant.items() if k not in ("n", "ts")}
            out.append({**keep, "items": covered, "itemsOnly": True, "narrows": why})
            if len(covered) < len(grant.get("items") or []):
                done.append({"park": grant.get("park"), "keep": [i["id"] for i in held]})
        return out or None

    ledger.append(repo, slug, build)

    def mutate(r: RunRecord) -> None:
        for d in done:
            for i in r.items:
                if i.get("fixRound") == d["park"] and i["id"] not in d["keep"]:
                    i.pop("fixRound")

    if done:
        store.update(mutate)
    return len(done)


# the release's steps after triage: only triage starts a granted round, and they do not reach it
PAST_TRIAGE = ("score", "delta", "ship", "sync", "fix-sync", "regate", "release-pr", "fix-ci")


def start_fix_round(store: Store) -> bool:
    """A round granted while the release stood past triage (its PR open, waiting for CI) would never
    run: the release goes back to its reviews, whose triage starts it. Only a round no triage has
    seen yet, so a second resume does not send the release back again."""
    repo = getattr(store, "repo", None)
    rec = store.load()
    slug = str(((rec.plan if rec else {}).get("change") or {}).get("slug") or "")
    if repo is None or rec is None or not slug:
        return False
    child = GitRefStore(repo, f"{rec.run_id}/release")
    now = child.load()
    if now is None or now.status == DONE or now.current not in PAST_TRIAGE:
        return False
    seen = now.visits.get("triage", 0)
    if not any(
        g.get("t") == "grant" and g.get("kind") == FIX_ROUND and g.get("park") == seen
        and not g.get("itemsOnly") for g in ledger.read(repo, slug)
    ):  # fmt: skip
        return False

    def mutate(r: RunRecord) -> None:
        data = r.data.setdefault(str(r.current), {})
        data["output"] = {**(data.get("output") or {}), "reopenAt": "reviews"}
        r.pending, r.inflight, r.reopened = None, None, True

    child.update(mutate)
    return True


def rebuild_never_built(store: Store) -> list[str]:
    """Repair for a run an engine before 2.25.18 left at its release: a task that built nothing
    was accepted with the session's merge (`tasks.never_built`). The owner's retry reopens it in
    the ledger and goes back to the milestones, which build it as planned. Returns the tasks; a
    second call finds none."""
    from factory_engine.tasks import never_built

    repo, rec = getattr(store, "repo", None), store.load()
    slug = str(((rec.plan if rec else {}).get("change") or {}).get("slug") or "")
    if repo is None or rec is None or not slug or not rec.reopened or rec.current != "release":
        return []
    found = never_built(repo, ledger.read(repo, slug), list(rec.plan.get("milestones") or []))
    for ms, task in found:
        ledger.add(repo, slug, {"t": "reopen", "M": ms, "T": task,
                                "why": "accepted without a change of its own"})  # fmt: skip

    def back(r: RunRecord) -> None:
        data = r.data.setdefault("release", {})
        data["output"] = {**(data.get("output") or {}), "reopenAt": "milestones"}

    if found:
        store.update(back)
    return [t for _, t in found]


OWNER_STEP = "release/owner"  # where the findings the owner files themselves are recorded


def file_findings(
    store: Store, found: list[dict[str, Any]], tracker: Tracker | None = None
) -> list[str]:
    """The owner's own findings on the release (`factory finding`): each becomes an open item of
    `release/owner`, asked as the one item or group question the run owes for any such items, and
    answered at once with the owner's fix round (filing it is the decision). The answer goes the
    usual way: the grant lands in the ledger, the findings reach `fix-all`'s log, the verify after
    the round re-checks each by its item id. With a tracker the question is posted first, so the
    finding's text is on the issue and the decision is mirrored under it. Returns the item ids.
    Refused unless the run waits for the owner (parked or blocked) or has no release yet."""
    from factory_engine.stepkit.findings import format_finding

    rec = store.load()
    if rec is None:
        raise AnswerError("no run record to file findings on")
    if not (rec.status in (BLOCKED, PARK) or rec.reopened or no_release(store, rec)):
        raise AnswerError(
            f"run {rec.run_id} is {rec.status}: a round granted now would not reach it; "
            "file the findings once it parks"
        )
    ids: list[str] = []

    def add(r: RunRecord) -> None:
        for f in found:
            reason = f"owner: {format_finding(f)}"
            item = next((i for i in r.items if i["step"] == OWNER_STEP
                         and i.get("reason") == reason and not i.get("closed")), None)  # fmt: skip
            if item is None:
                item = {"id": f"item-{len(r.items) + 1}", "step": OWNER_STEP, "reason": reason,
                        "finding": f}  # fmt: skip
                r.items.append(item)
            ids.append(item["id"])
        r.questions.extend(item_questions(r))

    store.update(add)
    note_owner_findings(store, ids)
    if tracker is not None:
        post_open(store, tracker)
    rec = store.load() or rec
    for q in [q for q in rec.questions if q["status"] == OPEN and q["kind"] == ITEM
              and set(q.get("members") or [q["id"]]) & set(ids)]:  # fmt: skip
        key = next((o["key"] for o in q["options"] if o["action"] == FIX_ROUND), None)
        if key is None:
            raise AnswerError(f"`{q['id']}` offers no fix round")
        record_answer(store, q["id"], key, q["digest"], by=OWNER)
    after_answer(store, tracker)
    apply_answers(store, tracker)
    return ids


def note_owner_findings(store: Store, ids: list[str]) -> None:
    """Write each owner finding to the ledger once (`owner-finding`): the release's receipts
    owe a verify PASS for each by id, whatever a later grant lists."""
    repo = getattr(store, "repo", None)
    rec = store.load()
    slug = str(((rec.plan if rec else {}).get("change") or {}).get("slug") or "")
    if repo is None or rec is None or not slug:
        return
    mine = {i["id"]: str(i.get("reason") or "").removeprefix("owner: ")
            for i in rec.items if i["id"] in ids}  # fmt: skip

    def build(recs: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
        have = {x.get("id") for x in recs if x.get("t") == "owner-finding"}
        new = [
            {"t": "owner-finding", "id": i, "finding": f} for i, f in mine.items() if i not in have
        ]
        return new or None

    ledger.append(repo, slug, build)


def no_release(store: Store, r: RunRecord) -> bool:
    repo = getattr(store, "repo", None)
    return repo is not None and GitRefStore(repo, f"{r.run_id}/release").load() is None


def grant_waiver(store: Store, r: RunRecord, q: dict[str, Any]) -> None:
    """Record the owner's waiver in the ledger (`grant` `waive`): the requirements the release
    ships without for now. final-verify, the delta and the receipts read it there; the release
    PR lists them under Withheld with the reason."""
    repo = getattr(store, "repo", None)
    from factory_engine.stepkit import receipts

    slug = str((r.plan.get("change") or {}).get("slug") or "")
    if repo is None or not slug:
        return
    reqs = [x for x in q.get("waive") or [] if not x.startswith("item-")]
    items = [x for x in q.get("waive") or [] if x.startswith("item-")]  # owner findings
    cause = m.group(1) if (m := re.search(r"UNVERIFIED at \w+: (.+)", q.get("reason", ""))) else ""
    if not cause and NO_PASS.search(q.get("reason", "")):
        cause = "no verifier PASS at the release candidate"
    why = f"{cause or 'shipped without it for now'} (owner answered {q['id']})"

    def build(recs: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
        done = {x for g in recs if g.get("t") == "grant" and g.get("kind") == WAIVE
                for x in g.get("reqs") or []}  # fmt: skip
        left = [x for x in reqs if x not in done]
        gone = receipts.owner_settled(recs)
        owner = [x for x in items if x not in gone]
        return (
            [
                {
                    "t": "grant",
                    "kind": WAIVE,
                    "reqs": left,
                    "why": why,
                    "by": q.get("by", OWNER),
                    **({"items": owner} if owner else {}),
                }
            ]
            if left or owner
            else None
        )

    ledger.append(repo, slug, build)


def grant_owner_accept(store: Store, r: RunRecord, q: dict[str, Any]) -> None:
    """Record that the owner goes on with the owner findings the release refused for (`grant`
    `accept`, naming the ids): the receipts take them as said, the release PR lists them open."""
    repo = getattr(store, "repo", None)
    slug = str((r.plan.get("change") or {}).get("slug") or "")
    if repo is None or not slug:
        return
    ids = list(q.get("owner") or [])
    why = f"accepted as open items (owner answered {q['id']})"
    ledger.append(repo, slug, lambda recs: [{"t": "grant", "kind": "accept", "items": ids,
                                              "why": why, "by": q.get("by", OWNER)}]
                  if ids else None)  # fmt: skip


def settle_ship(store: Store, r: RunRecord, q: dict[str, Any]) -> None:
    """The owner shipped what passes: this answer settles every open question that offers it (one
    answer for the whole park: the others are superseded, closed on the tracker, and told where
    the follow-up went), then the grant is recorded (`ship.grant_ship`)."""
    from factory_engine.ship import grant_ship

    mine = [o for o in r.questions if o is q or (
        o["status"] == OPEN and o["kind"] in (ITEM, STOP)
        and any(x["action"] == SHIP for x in o["options"]))]  # fmt: skip
    for o in mine:
        o["ships"] = True
        if o is not q:
            o.update(status=SUPERSEDED, covers=q["id"])
    known = {i["id"] for i in r.items}
    held = {m for o in mine if o["kind"] == ITEM for m in o.get("members") or [o["id"]]}
    grant_ship(store, r, q, held & known)


def _ask_again(r: RunRecord, i: dict[str, Any], rounds: int) -> None:
    """An item a round did not close is covered by no answered question any more."""
    for q in r.questions:
        if i["id"] in q.get("members", ()):
            q["members"] = [m for m in q["members"] if m != i["id"]]
        if q["id"] == i["id"]:
            q["id"] = f"{q['id']}-round-{rounds}"


def _round_running(child: RunRecord) -> bool:
    """Triage's last word sent work on (a builder, a check): the reviews have not judged it yet."""
    said = ((child.data.get("triage") or {}).get("output") or {}).get("status")
    return said in ("fix", "proof", "recheck", "moved")


def _shown_fixed(
    repo: Any, child: RunRecord, recs: list[dict[str, Any]]
) -> Callable[[dict[str, Any], int], bool]:
    """(item, park) -> whether the item's own review looked at a candidate that holds what the
    round granted at `park` landed, and reached a verdict. final-verify answers by the item's id,
    after that landing; security and standards are asked about it and leave the commit they saw."""
    from factory_engine.stepkit import receipts

    passed = receipts.owner_passed(recs)

    def seen(step: str) -> str:
        out = (child.data.get(step) or {}).get("output") or {}
        if step == "standards":
            return str(out.get("reviewedAt") or "")
        sha, reviews = out.get("sha"), out.get("reviews") or []
        whole = all(r.get("sha") == sha and findings_of(r) is not None for r in reviews)
        return str(sha or "") if reviews and whole else ""

    def shown(i: dict[str, Any], park: int) -> bool:
        step = i["step"].partition("/")[2]
        fixes = receipts.fixes(recs, i["id"], park, step == "standards")
        if not fixes or step in ("owner", "final-verify"):
            return bool(fixes) and i["id"] in passed
        return bool(at := seen(step)) and subprocess.run(
            ["git", "-C", str(repo), "merge-base", "--is-ancestor", fixes[0], at],
            capture_output=True,
        ).returncode == 0  # fmt: skip

    return shown


_PLACE = re.compile(r"^(\w+: )\w+ (\S+?)(?::\d+)? ")  # a finding's severity and line may change


def _still_said(child: RunRecord) -> Callable[[dict[str, Any]], bool]:
    """item -> whether triage lists it as open, or a review's last answer says it: the same words
    about the same file. An advice item ends in why it is advice, which may change too."""

    def same(text: Any) -> str:
        return _PLACE.sub(r"\1\2 ", str(text))

    out = (child.data.get("triage") or {}).get("output") or {}
    left = {str(i.get("reason")) for i in out.get("items") or []}
    told = tuple(
        same(f"{name}: {format_finding(f)}")
        for name, sid in (("verify", "final-verify"), ("security",) * 2, ("standards",) * 2)
        for f in findings_of((child.data.get(sid) or {}).get("output")) or [] if is_blocking(f)
    )  # fmt: skip
    return lambda i: i.get("reason") in left or same(i.get("reason")).startswith(told)


def settle_fix_rounds(store: Store) -> None:
    """Once the reviews after an owner-granted round have judged it, each item that round covered
    is settled. It is closed ("Fixed in round N", never asked again) only when its own review
    looked at a candidate that holds what the round landed and does not say it again; else it is
    covered by no question any more, so it is asked again. A round still on its way (its builder,
    a suite or a review was stopped) settles nothing."""
    settle_milestone_rounds(store)
    repo = getattr(store, "repo", None)
    rec = store.load()
    if repo is None or rec is None or not any(i.get("fixRound") is not None for i in rec.items):
        return
    child = GitRefStore(repo, f"{rec.run_id}/release").load()
    if child is None or _round_running(child):
        return
    said = _still_said(child)
    # the owner's findings a verify passed, by id: nothing else closes one. The ledger holds every
    # visit's rows; the last visit's output is the one an older engine kept only here
    from factory_engine.stepkit import receipts

    slug = str((rec.plan.get("change") or {}).get("slug") or "")
    recs = ledger.read(repo, slug) if slug else []
    rows = {str(r.get("id")) for r in recs if r.get("t") == "owner-check"}
    last = {
        str(x.get("id"))
        for x in ((child.data.get("final-verify") or {}).get("output") or {}).get("owner") or []
        if isinstance(x, dict) and x.get("result") == "PASS"
        and child.outcomes.get("final-verify") in (None, "passed", "gap")  # a report code accepted
    } - rows
    if slug and last:  # keep the pass where the receipts read it
        ledger.append(repo, slug, lambda recs: [
            {"t": "owner-check", "id": i, "result": "PASS", "M": "", "codeSha": ""}
            for i in sorted(last - receipts.owner_passed(recs))] or None)  # fmt: skip
        recs = ledger.read(repo, slug)
    passed = receipts.owner_passed(recs)
    rounds = max(child.spent("fix-all"), child.spent("fix-architecture-only"))
    # a final-verify finding that repeats an owner finding ("owner item-N") settles with it
    fixed = {i["id"] for i in rec.items if str(i.get("closed") or "").startswith("Fixed")}
    again = {o for i in rec.items if i.get("of") and said(i) for o in i["of"]}
    shown = _shown_fixed(repo, child, recs)

    def settle(r: RunRecord) -> None:
        for i in r.items:
            park = i.get("fixRound")
            if park is None or child.visits.get("triage", 0) <= park:
                continue
            i.pop("fixRound")
            if i["step"].endswith("/ux") and receipts.fixes(recs, i["id"], park):
                # no review looks at it again
                i["worked"] = f"worked on in round {rounds}, not re-checked"
            elif any(o not in passed and o not in fixed for o in i.get("of") or ()):
                _ask_again(r, i, rounds)  # its owner finding is not shown fixed yet
            elif said(i) or i["id"] in again or not shown(i, park):
                _ask_again(r, i, rounds)  # still failing, or nobody checked the fix for it
            else:
                i["closed"] = f"Fixed in round {rounds}"

    store.update(settle)


def reopen_unjudged(store: Store) -> int:
    """Repair for a run an engine before 2.25.22 left: it closed a round's findings as fixed when
    the round was sent. One whose round is still on its way waits for its review again; one whose
    round ran and landed nothing, or that its review still says, is asked again. Returns how many;
    a second call finds none."""
    from factory_engine.stepkit import receipts

    repo, rec = getattr(store, "repo", None), store.load()
    child = GitRefStore(repo, f"{rec.run_id}/release").load() if repo and rec else None
    slug = str((rec.plan.get("change") or {}).get("slug") or "") if rec else ""
    if repo is None or rec is None or child is None or not slug or rec.status == DONE:
        return 0
    recs = ledger.read(repo, slug)
    grants = [(n, r) for n, r in enumerate(recs)
              if r.get("t") == "grant" and r.get("kind") == FIX_ROUND]  # fmt: skip
    of = {str(i.get("id")): n for n, r in grants for i in r.get("items") or []}  # its newest one
    shown, said = _shown_fixed(repo, child, recs), _still_said(child)
    back: dict[str, int | None] = {}
    for i in rec.items:
        if i["id"] not in of or not str(i.get("closed") or "").startswith("Fixed"):
            continue
        n = of[i["id"]]
        park, newest = int(recs[n].get("park") or 0), grants[-1][1].get("park")
        ran = any(r.get("kind") == "gap" and str(r.get("why")).startswith("review: ")
                  for r in recs[n:])  # fmt: skip
        if _round_running(child) and park == newest and child.visits.get("triage", 0) > park:
            if not shown(i, park):
                back[i["id"]] = park
        elif ran and (said(i) or not receipts.fixes(recs, i["id"], park, True)):
            back[i["id"]] = None

    def reopen(r: RunRecord) -> None:
        for i in r.items:
            if i["id"] in back and i.pop("closed", None):
                if (park := back[i["id"]]) is None:
                    _ask_again(r, i, child.spent("fix-all"))
                else:
                    i["fixRound"] = park
        if None in back.values():  # a run that stays parked has nobody else to ask
            r.questions.extend(item_questions(r))
            supersede_stale(r)

    if back:
        store.update(reopen)
    return len(back)


def refresh_fix_offer(store: Store) -> int:
    """Repair for a run an engine before 2.12.0 left: an open question about the release's
    findings that does not offer the owner's one more fix round, the waiver or "ship what
    passes" is asked again with it. The old
    question steps aside (its id gets `-old`, it points at the new one) and the new one keeps
    the id, so the owner's `factory answer` line is the one they know. Returns how many it
    replaced; a second call finds none."""
    replaced: list[int] = []

    def mutate(r: RunRecord) -> None:
        items = {i["id"]: i for i in r.items}
        fresh: list[dict[str, Any]] = []
        ship = ship_ok(r)
        for q in r.questions:
            if q["status"] != OPEN:
                continue
            if q["kind"] == STOP:
                new = stop_question(r, int(q["id"].rpartition("-")[2] or 1))
            elif q.get("members") and all(m in items for m in q["members"]):
                new = group_question(q["step"], [items[m] for m in q["members"]], q["id"], ship)
            elif q["id"] in items and items[q["id"]].get("kind") not in SPECIAL:
                new = item_question(items[q["id"]], ship)
            else:
                continue
            if new["id"] != q["id"] or new["digest"] == q["digest"]:
                continue
            if not any(o["action"] in (FIX_ROUND, WAIVE, SHIP) for o in new["options"]):
                continue
            new["seen"] = q.get("seen")
            q.update(id=f"{q['id']}-old", status=SUPERSEDED, replacedBy=new["id"])
            fresh.append(new)
        r.questions.extend(fresh)
        replaced.append(len(fresh))

    store.update(mutate)
    return replaced[-1]


def apply_answers(store: Store, tracker: Tracker | None = None) -> RunRecord:
    """Turn each recorded, unapplied answer into its effect on the run, once. `retry` reopens a
    stopped run (and clears the loop guard: the owner chose to go again; a retry the engine took
    by default keeps it, so the same stop again waits for the owner), `park` parks it,
    `block` blocks it, `accept` changes nothing, except on an owner-approval item: it reopens a
    stopped run like `retry`, so the milestone finds the answer and records the approval.
    `split` turns a grouped item question into one question per item.
    `accept-open` closes every stopped milestone child as `done` with an open item (the release PR
    lists it) and goes on; `ship-done` sets `plan.shipDone`, so the milestones step ships the
    finished milestones and withholds the undetailed rest instead of parking.
    Nothing is applied that the ledger does not hold (`note_answers`)."""
    note_answers(store)

    def waives(q: dict[str, Any]) -> bool:
        return any(
            o["key"] == q.get("answer") and o["action"] in (WAIVE, SHIP) for o in q["options"]
        )

    def mutate(r: RunRecord) -> None:
        stopped = r.status in (BLOCKED, PARK)
        for q in r.questions:
            if q["id"] in drop and q["status"] == ANSWERED:
                q.update(status=SUPERSEDED, covers=drop[q["id"]], applied=True)
        # a waiver first: the round granted in the same pass leaves out what it holds open
        for q in sorted(r.questions, key=lambda x: not waives(x)):
            if q["status"] != ANSWERED or q["applied"] or unwritten(q):
                continue  # `unwritten`: answered since `note_answers`, the next call applies it
            q["applied"] = True
            action = next(o["action"] for o in q["options"] if o["key"] == q["answer"])
            if action == "split":  # the group's items are asked one by one, none accepted
                asked = {x["id"] for x in r.questions}
                r.questions.extend(
                    {**item_question(i), "split": True} for i in r.items
                    if i["id"] in q.get("members", ()) and i["id"] not in asked
                )  # fmt: skip  # asked one by one on purpose: never folded into a newer group
            tier = next(
                (i for i in r.items if i["id"] == q["id"] and i.get("kind") == "tier-approval"),
                None,
            )
            if action == "accept" and tier:  # the tier sticks: every milestone and the release
                r.plan["plannedTier"] = tier.get("tier") or "high"
            approved = q.get("approve", []) if action == APPROVE_PATHS else [q["id"]]
            if action == APPROVE_PATHS:
                _approve_items(r, approved)
            approval = action == APPROVE_PATHS or (action == "accept" and (
                tier is not None
                or any(i["id"] == q["id"] and i.get("kind") == "owner-approval" for i in r.items)
            ))  # fmt: skip
            if action == FIX_ROUND and (
                r.status in (BLOCKED, PARK) or r.reopened or no_release(store, r)
            ):
                grant_fix_round(store, r, q)  # once per park: a sibling answer of the same batch
            if action == WAIVE and (r.status in (BLOCKED, PARK) or r.reopened):
                grant_waiver(store, r, q)
            if action == ACCEPT_OWNER and (r.status in (BLOCKED, PARK) or r.reopened):
                grant_owner_accept(store, r, q)
            if action == SHIP and (r.status in (BLOCKED, PARK) or r.reopened):
                settle_ship(store, r, q)
            # `stopped`: an earlier answer of this pass may have set the run going already
            if action in ("accept-open", "ship-done") and stopped:
                if action == "accept-open":
                    _close_stopped_children(store, r, keep)
                else:  # the milestones step ships the finished ones and withholds the rest
                    r.plan["shipDone"] = True
                r.status, r.reason, r.recent, r.reopened = "running", "", [], False
            elif (
                action in ("retry", FIX_ROUND, WAIVE, SHIP, ACCEPT_OWNER) or approval
            ) and r.status in (
                BLOCKED,
                PARK,
            ):
                r.status, r.reason = "running", ""
                # the next resume honours the step's `reopenAt`
                r.reopened = action not in ("accept", APPROVE_PATHS)
                held = any(i["id"] in approved and i.get("task") for i in r.items)
                if approval and held and "milestones" in r.data:  # a held task is rebuilt there
                    r.current = "milestones"
                    r.data["milestones"]["unavailable"] = "reopened"  # no reuse of its stop
                if q.get("by") != DEFAULT or q.get("engine"):  # only a default keeps the guard
                    r.recent = []
                if q.get("by") != DEFAULT:
                    r.cuts = {}
            elif action == "park" and r.status != DONE:
                r.status, r.reason = PARK, f"{OWNER_PARK} ({q['id']})"
            elif action == "block" and r.status != DONE:
                r.status, r.reason = BLOCKED, f"{OWNER_BLOCK} on {q['id']}"

    # decided once: a lost race runs `mutate` again, when the milestones may be closed already
    drop, keep = _settle_order(store, now) if (now := store.load()) else ({}, set())
    rec = store.update(mutate)
    owed = rec.issue.get("followupDraft") or rec.issue.get("followupMore")
    if tracker is not None and owed:
        from factory_engine.ship import file_followup

        file_followup(store, tracker)  # before the release goes on: its PR links the follow-up
        rec = store.load() or rec
    return rec
