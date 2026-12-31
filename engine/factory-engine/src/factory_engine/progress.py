"""What the tracker shows of a run, in plain words: one status comment on the run issue, one on
each milestone issue (both edited in place), and the few timeline events worth a notification.

Every line is made from engine state (run records, the plan, the ledger); no model writes any of
it. The old engine state string stays at the end of the run comment, folded, for debugging.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from typing import Any, Final

from factory_engine import ledger, naming, waits
from factory_engine.record import RunRecord, now_utc
from factory_engine.stepkit import standing
from factory_engine.store import GitRefStore, Store
from factory_engine.trackers import Tracker, TrackerError

DONE_MARK, RUN_MARK, PARK_MARK, STOP_MARK, WAIT_MARK = "✓", "▶", "⏸", "✗", "·"

STEP_WORDS: Final = {
    "build": "building", "verify": "verifying", "ux": "reviewing the UX",
    "gate": "running the gate",
    "suites": "running the test suites", "integrate": "merging into the run",
    "refresh": "catching up with the base", "risk": "sizing the risk", "ship": "shipping",
    "harden": "testing the tests", "hidden-tests": "running the hidden tests",
    "ui-check": "checking the UI", "reviews": "running the final reviews",
    "security": "reviewing security", "final-verify": "the final check",
    "standards": "reviewing standards", "architecture-check": "checking the architecture",
    "triage": "sorting the findings", "score": "scoring", "delta": "comparing with the plan",
    "sync": "syncing with the base", "release-pr": "opening the release PR",
    "preflight": "checking the setup", "milestones": "building the milestones",
    "release": "preparing the release",
}  # fmt: skip
_ARROW = re.compile(r"^.*-> (?:refused|parked|blocked|failed|park): ")


def suites_said(rec: RunRecord, *states: str) -> dict[str, str]:
    """What each suite came to in the last look at them, only those in one of `states` when given
    ("not run", "passed (repeated"): what did not run is said, never counted."""
    said = ((rec.data.get("suites") or {}).get("output") or {}).get("checks") or {}
    return {n: s for n, s in said.items() if not states or str(s).startswith(states)}


def words(step: str | None) -> str:
    step = step or ""
    if step.startswith("fix-"):
        return "fixing findings"
    return STEP_WORDS.get(step, step.replace("-", " ") or "working")


def plain_reason(reason: str, step: str | None = None, n: int = 160) -> str:
    """A stop reason without the engine's arrows and backticks, at most `n` characters."""
    tail = " ".join(_ARROW.sub("", reason.replace("`", "")).split())
    text = f"while {words(step)}: {tail}" if step and tail else tail or words(step)
    return text if len(text) <= n else text[: n - 1] + "…"


def fixing(rec: RunRecord | None) -> bool:
    return rec is not None and str((rec.inflight or rec.current) or "").startswith("fix-")


def fix_rounds(rec: RunRecord | None) -> int:
    """Fix rounds of the release so far: every visit of a `fix-*` step that changes code."""
    v = rec.visits if rec else {}
    return int(v.get("fix-all", 0)) + int(v.get("fix-architecture-only", 0))


def open_findings(rec: RunRecord | None) -> int | None:
    """Findings still open on the release: what triage left open, else the final check's."""
    if rec is None:
        return None
    for step, key in (("triage", "items"), ("final-verify", "findings")):
        value = ((rec.data.get(step) or {}).get("output") or {}).get(key)
        if isinstance(value, (list, dict)):
            return len(value)
        if isinstance(value, int):
            return value
    return None


def mark(child: RunRecord | None) -> str:
    if child is None:
        return WAIT_MARK
    return {"done": DONE_MARK, "park": PARK_MARK, "blocked": STOP_MARK}.get(child.status, RUN_MARK)


def _own(q: Mapping[str, Any], run_issue: str) -> bool:
    """The question has an issue of its own, apart from the run issue."""
    return bool(q.get("issue")) and str(q["issue"]) != run_issue


def _link(q: Mapping[str, Any], run_issue: str) -> str:
    return f" (#{q['issue']})" if _own(q, run_issue) else ""


def _cur(release: RunRecord | None) -> str | None:
    return release.current if release else None


def now_line(
    rec: RunRecord, kids: Mapping[str, RunRecord | None], release: RunRecord | None,
    titles: Mapping[str, str], open_q: Sequence[Mapping[str, Any]], run_issue: str, pr: str = "",
) -> str:  # fmt: skip
    """One sentence on what the factory is doing."""
    if rec.issue.get("released"):
        return "Released."
    if open_q:
        links = [f"#{q['issue']}" for q in open_q if _own(q, run_issue)]
        shown = f" ({', '.join(links)})" if links else ""
        return f"Waiting for you: {len(open_q)} question{'s' * (len(open_q) != 1)}{shown}"
    if rec.status in ("blocked", "park"):
        return f"Stopped: {plain_reason(rec.reason, _cur(release) or rec.current)}"
    if rec.status == "done":
        return f"Finished; release PR #{pr} opened, waits for you." if pr else "Finished."
    if release is not None and rec.current in (None, "release") and rec.visits.get("release"):
        if fixing(release):
            n = open_findings(release)
            what = f"{n} findings" if n is not None else "findings"
            rnd = fix_rounds(release) + 1
            return f"Fixing {what} from the final check (round {rnd} of the release)"
        return f"Release: {words(_cur(release))}"
    live = next(
        (m for m, c in kids.items() if c is not None and c.status in ("running", "ready")), None
    )
    live = live or next((m for m, c in kids.items() if c is None), None)
    if live:
        why = f": {titles[live]}" if titles.get(live) else ""
        step = _cur(kids[live])
        return f"Building {live}{why}" + (f" ({words(step)})" if step and step != "build" else "")
    return f"Working: {words(rec.current)}"


def release_line(rec: RunRecord, release: RunRecord | None, was: int | None, pr: str = "") -> str:
    if rec.issue.get("released"):
        return f"Release: shipped in #{rec.issue['released']}"
    if pr:
        return f"Release: PR #{pr} opened, waiting for you to merge it"
    if release is None:
        return "Release: not started"
    n = open_findings(release)
    bits = [words(_cur(release))]
    if rounds := fix_rounds(release):
        bits.append(f"fix round {rounds}")
    if n is not None:
        prior = f" (was {was})" if was is not None and was != n else ""
        bits.append(f"{n} findings open{prior}")
    return "Release: " + ", ".join(bits)


def run_comment(
    rec: RunRecord, kids: Mapping[str, RunRecord | None], release: RunRecord | None,
    titles: Mapping[str, str], open_q: Sequence[Mapping[str, Any]], run_issue: str,
    was: int | None, updated: str, raw: str, pr: str = "", merging: Mapping[str, str] | None = None,
) -> str:  # fmt: skip
    built = sum(1 for c in kids.values() if c is not None and c.status == "done")
    lines = [
        f"**Factory status** for run {rec.run_id}",
        "",
        f"**Now:** {now_line(rec, kids, release, titles, open_q, run_issue, pr)}",
        "",
        "**Progress**",
        f"- {built} of {len(kids)} milestones built",
    ]
    for m, c in kids.items():
        lines.append(
            f"  - {mark(c)} {m}"
            + (f": {titles[m]}" if titles.get(m) else "")
            + (f" (PR #{merging[m]} merging when CI is green)" if m in (merging or {}) else "")
        )
    lines += [f"- {release_line(rec, release, was, pr)}", ""]
    asks = [f"- {q['text']}{_link(q, run_issue)}" for q in open_q]
    lines += ["**Needs you**", *(asks or ["- nothing"]), "", f"**Updated:** {updated}", ""]
    lines += ["<details><summary>Raw state</summary>", "", *raw.splitlines(), "", "</details>"]
    return "\n".join(lines)


def milestone_comment(
    mid: str, plan_ms: Mapping[str, Any], child: RunRecord | None,
    task_titles: Mapping[str, str], run: RunRecord, updated: str, again: str = "",
) -> str:  # fmt: skip
    """What one milestone issue shows: its tasks, the verify result, merged or waiting. `again`: why
    it was reopened after its merge."""
    built = child is not None and (
        child.status == "done" or (child.visits.get("build") and child.current != "build")
    )
    tmark = DONE_MARK if built else (RUN_MARK if child is not None else WAIT_MARK)
    tasks = []
    for t in plan_ms.get("tasks") or []:
        title = task_titles.get(str(t["id"]))
        tasks.append(f"- {tmark} {t['id']}" + (f": {title}" if title else ""))
    verify = (child.outcomes.get("verify") if child else None) or "not yet"
    if run.issue.get("released"):
        where = f"Released in #{run.issue['released']}"
    elif child is not None and child.status == "done":
        where = f"Reopened: {again}" if again else "Merged into the run; waiting for the release"
    elif child is None:
        where = "Not started"
    elif child.status in ("blocked", "park"):
        where = f"Stopped: {plain_reason(child.reason, child.current)}"
    else:
        where = f"Now: {words(child.current)}"
    said = "; ".join(f"{n} {s}" for n, s in (suites_said(child) if child else {}).items())
    suites = [f"**Suites:** {said}"] if said else []
    return "\n".join(
        [f"**Milestone {mid}** {mark(child)}", "", "**Tasks**", *(tasks or ["- none listed"]), "",
         *suites, f"**Verify:** {verify}", f"**Where:** {where}", "", f"**Updated:** {updated}"]
    )  # fmt: skip


# the I/O: collect the state, render, write what changed ------------------------------------


def _load(store: Store, run_id: str) -> RunRecord | None:
    repo = getattr(store, "repo", None)
    return GitRefStore(repo, run_id).load() if repo else None


def _events(
    rec: RunRecord, kids: Mapping[str, RunRecord | None], release: RunRecord | None,
    titles: Mapping[str, str], open_q: Sequence[Mapping[str, Any]], run_issue: str,
    merged: Sequence[Mapping[str, Any]], handoff: Mapping[str, Any] | None,
) -> list[tuple[str, str]]:  # fmt: skip
    """(key, text) of every event worth a notification that has happened, oldest first."""
    built = sum(1 for c in kids.values() if c is not None and c.status == "done")
    out = []
    for r in merged:
        what = f" ({titles[r['M']]})" if titles.get(r["M"]) else ""
        out.append(
            (f"merged:{r['M']}", f"{r['M']} built and merged{what}: {built} of {len(kids)}.")
        )
    if handoff and handoff.get("pr") and not rec.issue.get("released"):
        where = handoff.get("url") or f"#{handoff['pr']}"
        out.append((f"pr:{handoff['pr']}", f"Release PR opened: {where}"))
    for q in open_q:
        stopped = q["kind"] == "stop" and q.get("posted") and rec.status in ("blocked", "park")
        if stopped and _own(q, run_issue):  # a question asked as a comment is its own notification
            why = plain_reason(rec.reason).rstrip(".")
            text = f"Stopped: {why}. Waiting for you: #{q['issue']}."
            out.append((f"stopped:{q['id']}", text))
    if waits.itself(rec.waits) and not open_q and rec.status in ("blocked", "park"):
        n = len(rec.went_on)  # the same stop after it went on once is told again
        text = f"Stopped: {plain_reason(rec.reason).rstrip('.')}. No answer needed."
        out.append((f"waits:{rec.waits['at']}:{rec.waits['why'][:60]}:{n}", text))
    return out


def refresh(store: Store, tracker: Tracker, rec: RunRecord, issue: str) -> None:
    """Bring the run issue's status comment, each milestone issue's comment and the timeline up
    to date, writing only what changed. Never fails the run: the next surface retries."""
    plan_ms = {str(m["id"]): m for m in rec.plan.get("milestones") or []}
    run_kids = {str(m): str(c) for m, c in (rec.issue.get("children") or {}).items()}
    kids = {m: _load(store, f"{rec.run_id}/{m}") for m in plan_ms}
    release = _load(store, f"{rec.run_id}/release")
    repo = getattr(store, "repo", None)
    slug = str((rec.plan.get("change") or {}).get("slug") or rec.run_id)
    plan_text = ""
    records: list[dict[str, Any]] = []
    if repo:
        from factory_engine import close  # a late import: close reads this module's callers

        plan_text, records = close._plan_text(repo, rec, slug), ledger.read(repo, slug)
    titles, ttitles = naming.headings(plan_text), naming.task_titles(plan_text)
    merged = [r for r in records if r.get("t") == "merged" and r.get("M")]
    final = [r for r in records if r.get("t") == "handoff" and r.get("final")]
    handoff = final[-1] if final else None
    open_q = [q for q in rec.questions if q["status"] == "open"]
    now_open = open_findings(release)
    state = dict(rec.issue.get("rel") or {})
    was = state.get("open") if state.get("open") != now_open else state.get("was")
    pr = "" if rec.issue.get("released") or not handoff else str(handoff.get("pr") or "")
    raw = "\n".join(
        [f"- State: {rec.status}" + (f": {' '.join(rec.reason.split())}" if rec.reason else ""),
         f"- Step: {rec.current or 'none'}"]
    )  # fmt: skip
    # a milestone PR the factory armed: it merges itself, so it is not something the owner waits on
    open_ms = {str(r["M"]): str(r.get("pr")) for r in records
               if r.get("t") == "handoff" and not r.get("final") and r.get("M")}  # fmt: skip
    for r in merged:
        open_ms.pop(str(r["M"]), None)
    merging = open_ms if rec.plan.get("autoMerge", True) else {}
    body = run_comment(rec, kids, release, titles, open_q, issue, was, "{when}", raw, pr, merging)
    digest = hashlib.sha256(body.encode()).hexdigest()[:12]
    first = "posted" not in rec.issue  # a run that predates timeline comments: no flood
    posted: list[str] = list(rec.issue.get("posted") or [])
    fresh = [
        (k, t)
        for k, t in _events(rec, kids, release, titles, open_q, issue, merged, handoff)
        if k not in posted
    ]
    now_fixing, rounds = fixing(release), fix_rounds(release)
    left = str(now_open) if now_open is not None else "?"
    if not first and release is not None:
        if now_fixing and not state.get("fixing"):
            text = f"Release fix round {rounds + 1} started: {left} findings to fix."
            fresh.append((f"fix:{rounds + 1}", text))
        elif state.get("fixing") and not now_fixing:
            fixed = max((state.get("at") or 0) - (now_open or 0), 0)
            text = f"Release fix round {rounds} ended: {fixed} fixed, {left} left."
            fresh.append((f"fixend:{rounds}", text))
    wrote: list[str] = []
    for key, text in fresh:
        if first:
            wrote.append(key)  # seen, not announced
            continue
        try:
            tracker.comment(issue, text)
            wrote.append(key)
        except TrackerError:
            break  # in order: the rest waits for the next surface
    at = now_open if now_fixing and not state.get("fixing") else state.get("at")
    new_state = {"fixing": now_fixing, "round": rounds, "open": now_open, "was": was, "at": at}
    mdigests = dict(rec.issue.get("mdigest") or {})
    if digest != rec.issue.get("status"):
        when = now_utc()
        try:
            tracker.upsert_status(issue, body.replace("{when}", when))
        except TrackerError:
            digest = str(rec.issue.get("status") or "")
        for mid, cid in run_kids.items():
            now = standing.milestone(records, mid)
            again = now.why if now.state == standing.REOPENED else ""
            text = milestone_comment(
                mid, plan_ms.get(mid, {}), kids.get(mid), ttitles, rec, when, again
            )
            sig = hashlib.sha256(text.encode()).hexdigest()[:12]
            if mdigests.get(mid) == sig:
                continue
            try:
                tracker.upsert_status(cid, text)
                if kids.get(mid) is not None and not tracker.get(cid).closed:
                    tracker.set_status(cid, "in_progress", unless=("in_review",))
                mdigests[mid] = sig
            except TrackerError:
                continue

    def keep(r: RunRecord) -> None:
        r.issue.update(status=digest, rel=new_state, mdigest=mdigests, posted=[*posted, *wrote])

    store.update(keep)
