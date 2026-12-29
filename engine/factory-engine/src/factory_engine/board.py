"""What a run's issues show: one table from the facts to the board, and the mark each issue has.

The facts are the run records and the ledger, read by `stepkit/standing.py`. The issue's state (a
`factory:*` label) and GitHub's own status are only views of them, so any look can put them right:
a write a stop swallowed, or one the tracker refused, is made by the next one."""

from __future__ import annotations

from collections.abc import Callable

from factory_engine.record import RunRecord
from factory_engine.stepkit import standing
from factory_engine.stepkit.standing import Records, Standing
from factory_engine.trackers import Tracker
from factory_engine.trackers.port import State

HOLD = "the plan holds the release"
RELEASE_SAYS = {
    standing.HANDED: "done, waits for your merge",
    standing.MERGED: "released",
    standing.HELD: "done, release held",
}  # `factory status`, for a run that built everything


def release_of(rec: RunRecord, recs: Records) -> Standing:
    """Where the release of the run `rec` stands."""
    if rec.issue.get("released"):
        return Standing(standing.MERGED, "its pull request is merged")
    held = HOLD if (rec.plan.get("shipping") or {}).get("hold") and rec.status == "done" else ""
    return standing.release(recs, held)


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


def issue_mark(run_id: str, key: str) -> str:
    """The hidden first line of an issue the engine makes: which run and which part it is of."""
    return f"<!-- factory:issue run={run_id} is={key} -->"


def once(tracker: Tracker, body: str, make: Callable[[], str]) -> tuple[str, bool]:
    """(the issue, whether it was there already): the open issue that carries `body`'s first line,
    its marker, else a new one. A stop between making it and recording its number leaves it."""
    mark = body.partition("\n")[0]
    found = tracker.made(mark) if mark.startswith("<!-- factory:") else None
    return (found, True) if found else (make(), False)
