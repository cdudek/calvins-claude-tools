"""What a run's issues show: one table from the facts to the board, and the mark each issue has.

The facts are the run records and the ledger, read by `stepkit/standing.py`. The issue's state (a
`factory:*` label) and GitHub's own status are only views of them, so any look can put them right:
a write a stop swallowed, or one the tracker refused, is made by the next one."""

from __future__ import annotations

import hashlib
from collections.abc import Callable

from factory_engine.record import RunRecord
from factory_engine.stepkit import standing
from factory_engine.stepkit.standing import Records, Standing
from factory_engine.trackers import Tracker
from factory_engine.trackers.port import State

PR_CLOSED, PR_UNKNOWN = "CLOSED", "unknown"  # `issue.pr`: what the last look at GitHub said


def release_of(rec: RunRecord, recs: Records) -> Standing:
    """Where the release of the run `rec` stands."""
    if rec.issue.get("released"):
        return Standing(standing.MERGED, "its pull request is merged")
    ship, held = rec.plan.get("shipping") or {}, ""
    if rec.status == "done" and ship.get("hold"):
        held = "the plan holds the release"
    elif rec.status == "done" and ship.get("integration") and ship.get("spend") == "none":
        held = "the plan allows no paid checks, so nothing was pushed"
    return standing.release(recs, held)


def says(rec: RunRecord, recs: Records, milestone: str = "") -> str:
    """What `factory status` says of a record that is `done` beyond that word, "" for nothing: a
    run built everything, but its release waits; a milestone merged, but was reopened."""
    if rec.status != "done":
        return ""
    if milestone:
        now = standing.milestone(recs, milestone)
        return f"reopened: {now.why}" if now.state == standing.REOPENED else ""
    now = release_of(rec, recs)
    if now.state == standing.HANDED:
        seen = rec.issue.get("pr")
        if seen == PR_CLOSED:
            return f"done, its pull request was closed and not merged: {now.why}"
        if seen == PR_UNKNOWN:
            return f"done, unknown whether its pull request is merged: {now.why}"
        return f"done, waits for your merge: {now.why}"
    if now.state == standing.HELD:
        return f"done, release held: {now.why}"
    return "released" if now.state == standing.MERGED else ""


def run_state(rec: RunRecord, release: Standing) -> State | None:
    """None: the record does not decide it (GO and the watcher say `ready` or `queued`)."""
    if rec.issue.get("ended"):
        return "parked"
    if rec.status == "done":
        return "parked" if release.state == standing.HELD else "done"
    states: dict[str, State] = {"blocked": "blocked", "park": "parked", "running": "running"}
    return states.get(rec.status)


def milestone_state(now: Standing) -> State | None:
    """A milestone's issue says `done` while its merge stands. None: what it shows may stay, unless
    it says `done` (a reopening took the merge back)."""
    return "done" if now.state == standing.MERGED else None


def issue_mark(run_id: str, key: str, approved: str) -> str:
    """The hidden first line of an issue GO makes: which run and which part it is of. The approved
    commit tells two repositories apart that share a tracker and a change's name."""
    return f"<!-- factory:issue run={run_id} is={key} at={approved[:12]} -->"


def mark_of(kind: str, *parts: str) -> str:
    """The same for an issue that belongs to no run: what it is about, as a digest."""
    return f"<!-- factory:{kind} {hashlib.sha256(chr(0).join(parts).encode()).hexdigest()[:16]} -->"


def once(tracker: Tracker, body: str, make: Callable[[], str]) -> tuple[str, bool]:
    """(the issue, whether it was there already): the open issue that carries `body`'s first line,
    its marker, else a new one. A stop between making it and recording its number leaves it."""
    mark = body.partition("\n")[0]
    found = tracker.made(mark) if mark.startswith("<!-- factory:") else None
    return (found, True) if found else (make(), False)
