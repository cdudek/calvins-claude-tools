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
import time
from collections.abc import Callable
from typing import Any

from factory_engine.record import UNDETAILED, RunRecord, undetailed_ids
from factory_engine.schema import BLOCKED, DONE, PARK
from factory_engine.store import GitRefStore, Store
from factory_engine.trackers import Tracker, TrackerError

STOP, ITEM = "stop", "item"
OPEN, ANSWERED, SUPERSEDED = "open", "answered", "superseded"
MAX_WORDS = 15
_ANSWER = re.compile(r"^/answer\s+([\w.-]+)=(\w+)\s+--rev\s+([0-9a-f]+)\s*$", re.M)


class AnswerError(ValueError):
    """The answer was refused; the message says why and names the question."""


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
    qid: str, kind: str, step: str, text: str, reason: str, options: list[Any]
) -> dict[str, Any]:
    q: dict[str, Any] = {
        "id": qid, "kind": kind, "step": step, "text": clip_words(text), "reason": reason,
        "options": options, "status": OPEN, "answer": None, "applied": False, "posted": False,
        "at": time.time(),
    }  # fmt: skip
    q["digest"] = digest_of(q)
    return q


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


def stop_question(r: RunRecord, number: int) -> dict[str, Any]:
    step = r.current or "the run"
    if r.status == PARK and UNDETAILED in r.reason and (ids := undetailed_ids(_milestones(r))):
        return _undetailed_question(r, number, step, ids)
    close = _accept_open(r)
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
    again, parked = (
        "a retry would repeat the same result: the builder refuted the failure as not "
        "fixable in its files",
        "the check may pass after a fix elsewhere, and a retry costs one check run",
    )
    options = [
        _option("a", "Take it up again", "retry",
                "The step's check runs first, then the run goes on.",
                "" if outside else parked),
        *close,
        _option("b", "Keep it parked", "park",
                "Nothing changes; the issue stays parked until you answer again.",
                again if outside else ""),
    ]  # fmt: skip
    reason = f"{diagnosis} ({r.reason})" if diagnosis and r.reason else diagnosis or r.reason
    return _question(f"stop-{number}", STOP, step, text, reason, _keys(options))


def _keys(options: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Letters a, b, c in the order shown."""
    for key, o in zip("abcd", options, strict=False):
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
                     r.reason, options)  # fmt: skip


def _approval_question(item: dict[str, Any]) -> dict[str, Any]:
    """Protected changes only the owner may approve: the answer names the exact paths."""
    options = [
        _option("a", "Approve exactly these", "accept",
                "The engine records your approval for exactly these paths and the gate runs "
                "again on resume."),
        _option("b", "Block the run here", "block",
                "The run stops with this item as the reason, until you answer again."),
    ]  # fmt: skip
    ms = item.get("milestone") or item["step"]
    return _question(
        item["id"], ITEM, item["step"], f"Approve the protected changes in {ms}?",
        item.get("reason", ""), options,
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
        item.get("reason", ""), options,
    )  # fmt: skip


def item_question(item: dict[str, Any]) -> dict[str, Any]:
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
    return _question(
        item["id"], ITEM, item["step"], f"Accept the open item from {item['step']}?",
        item.get("reason", ""), options,
    )  # fmt: skip


def _context(reason: str) -> str:
    sentences = re.split(r"(?<=[.!?])\s+", reason.strip())
    return " ".join(sentences[:2])[:300]


def render(q: dict[str, Any], issue: str, run_id: str, comment_answers: bool) -> str:
    """The comment on the issue: ask first, two sentences of context, labelled options."""
    lines = [f"## Question: {q['text']}", ""]
    if ctx := _context(q.get("reason", "")):
        lines += [f"- **Why you:** {ctx}"]
    for o in q["options"]:
        tag = " (recommended)" if o["recommended"] else ""
        why = f" Reason: {o['why']}." if o["why"] else ""
        lines += [f"- **{o['key']}{tag}:** {o['label']}.{why} Leads to: {o['leads']}"]
    if not any(o["recommended"] for o in q["options"]):
        lines += ["- **Recommendation:** none; an explicit answer is needed."]
    cmd = f"factory answer {issue} {q['id']}=<option> --rev {q['digest']}"
    lines += ["", f"- **Answer here:** `{cmd}`"]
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
            for q in _stale(r):
                q["status"] = SUPERSEDED
            stops = [q for q in r.questions if q["kind"] == STOP]
            if r.status in (BLOCKED, PARK) and not any(q["status"] == OPEN for q in stops):
                r.questions.append(stop_question(r, len(stops) + 1))
            have = {q["id"] for q in r.questions}
            if r.status != DONE:  # on a finished run "block the run" would be a dead option
                r.questions += [item_question(i) for i in r.items if i["id"] not in have]

        if _owed(rec):
            rec = store.update(record)
        for q in _unposted(rec):
            try:
                tracker.comment(issue, render(q, issue, rec.run_id, comment_answers))
            except TrackerError as e:
                _mark(store, q["id"], post_error=str(e))
                continue
            rec = _mark(store, q["id"], posted=True)
        if rec.status in (BLOCKED, PARK) and any(
            q["kind"] == STOP and q["status"] == OPEN and q["posted"] for q in rec.questions
        ):
            try:
                tracker.set_state(issue, "blocked" if rec.status == BLOCKED else "parked")
            except TrackerError:
                pass  # the record wins; the label catches up at the next surface
        return rec

    return surface


def _stale(r: RunRecord) -> list[dict[str, Any]]:
    """Open stop questions that no longer describe the run: it moved on, or stopped elsewhere."""
    now = (r.current or "the run", r.reason)
    stopped = r.status in (BLOCKED, PARK)
    return [
        q for q in r.questions
        if q["kind"] == STOP and q["status"] == OPEN
        and (not stopped or (q["step"], q["reason"]) != now)
    ]  # fmt: skip


def _owed(r: RunRecord) -> bool:
    have = {q["id"] for q in r.questions}
    stop_open = any(q["kind"] == STOP and q["status"] == OPEN for q in r.questions)
    return (
        bool(_stale(r))
        or (r.status in (BLOCKED, PARK) and not stop_open)
        or (r.status != DONE and any(i["id"] not in have for i in r.items))
    )


def _unposted(r: RunRecord) -> list[dict[str, Any]]:
    return [q for q in r.questions if q["status"] == OPEN and not q["posted"]]


def _mark(store: Store, qid: str, **fields: Any) -> RunRecord:
    return store.update(lambda r: _find(r, qid).update(fields))


def _find(r: RunRecord, qid: str) -> dict[str, Any]:
    for q in r.questions:
        if q["id"] == qid:
            return q
    raise AnswerError(f"no question `{qid}` in run {r.run_id}")


def record_answer(store: Store, qid: str, key: str, rev: str) -> dict[str, Any]:
    """Record an answer with a compare-and-swap on the run record (A1-9). Refused when the
    digest is stale (the message names the question as it stands now), the option does not
    exist, or somebody answered first: the first valid answer wins."""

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
            raise AnswerError(f"`{qid}` was already answered with `{q['answer']}`: {q['text']}")
        if q["digest"] != rev:
            raise AnswerError(
                f'`{qid}` changed since your digest {rev}: now "{q["text"]}" '
                f"with options {', '.join(o['key'] for o in q['options'])}; "
                f"use --rev {q['digest']} if the new question is still your answer"
            )
        if key not in {o["key"] for o in q["options"]}:
            raise AnswerError(f"`{qid}` has no option `{key}`: {q['text']}")
        q["status"], q["answer"] = ANSWERED, key

    return _find(store.update(mutate), qid)


def comment_answers(
    store: Store, tracker: Tracker, issue: str, owner: str | None
) -> tuple[list[str], list[str]]:
    """Answers given as comments `/answer <id>=<option> --rev <digest>` by the configured owner,
    oldest first. Returns (recorded, refused). Without an `owner:` nothing counts."""
    if not owner:
        return [], []
    done: list[str] = []
    refused: list[str] = []
    for c in tracker.comments(issue):
        if c.author.casefold() != owner.casefold():
            continue
        for qid, key, rev in _ANSWER.findall(c.body):
            try:
                record_answer(store, qid, key, rev)
                done.append(f"{qid}={key}")
            except AnswerError as e:
                if "already answered" not in str(e):
                    refused.append(str(e))
    return done, refused


def _close_stopped_children(store: Store, r: RunRecord) -> None:
    """Each stopped milestone record `<run>/<M>` of this run becomes `done`, carrying its stop
    reason as an open item, so the parent's milestones step finds it finished (`child_items`
    lifts the item into the parent's record). A store without a repository has no children."""
    repo, ref = getattr(store, "repo", None), getattr(store, "ref", "")
    if repo is None:
        return
    run = ref.removeprefix("refs/factory/").removesuffix("/run")
    p = subprocess.run(["git", "-C", str(repo), "for-each-ref", "--format=%(refname)",
                        f"refs/factory/{run}/"], capture_output=True, text=True)  # fmt: skip
    for ref in p.stdout.split():
        tail = ref.removeprefix(f"refs/factory/{run}/")
        key = tail.removesuffix("/run")
        if key == tail or "/" in key or key == "release":  # the run's own ref, a grandchild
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


def apply_answers(store: Store) -> RunRecord:
    """Turn each recorded, unapplied answer into its effect on the run, once. `retry` reopens a
    stopped run (and clears the loop guard: the owner chose to go again), `park` parks it,
    `block` blocks it, `accept` changes nothing, except on an owner-approval item: it reopens a
    stopped run like `retry`, so the milestone finds the answer and records the approval.
    `accept-open` closes every stopped milestone child as `done` with an open item (the release PR
    lists it) and goes on; `ship-done` sets `plan.shipDone`, so the milestones step ships the
    finished milestones and withholds the undetailed rest instead of parking."""

    def mutate(r: RunRecord) -> None:
        for q in r.questions:
            if q["status"] != ANSWERED or q["applied"]:
                continue
            q["applied"] = True
            action = next(o["action"] for o in q["options"] if o["key"] == q["answer"])
            tier = next(
                (i for i in r.items if i["id"] == q["id"] and i.get("kind") == "tier-approval"),
                None,
            )
            if action == "accept" and tier:  # the tier sticks: every milestone and the release
                r.plan["plannedTier"] = tier.get("tier") or "high"
            approval = action == "accept" and (
                tier is not None
                or any(i["id"] == q["id"] and i.get("kind") == "owner-approval" for i in r.items)
            )
            if action in ("accept-open", "ship-done") and r.status in (BLOCKED, PARK):
                if action == "accept-open":
                    _close_stopped_children(store, r)
                else:  # the milestones step ships the finished ones and withholds the rest
                    r.plan["shipDone"] = True
                r.status, r.reason, r.recent, r.reopened = "running", "", [], False
            elif (action == "retry" or approval) and r.status in (BLOCKED, PARK):
                r.status, r.reason, r.recent = "running", "", []
                r.reopened = action == "retry"
            elif action == "park" and r.status != DONE:
                r.status, r.reason = PARK, f"parked by the owner ({q['id']})"
            elif action == "block" and r.status != DONE:
                r.status, r.reason = BLOCKED, f"blocked by the owner on {q['id']}"

    return store.update(mutate)
