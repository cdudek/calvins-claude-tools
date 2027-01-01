"""The tracker port: what the factory flows need from an issue tracker, and nothing more.

The tracker mirrors the run record; on conflict the run record wins. Every method takes
the tracker's own issue id exactly as `Issue.id` carries it (a Linear identifier such as
`ENG-12`, a GitHub issue number, a bead or bean id).
"""

from __future__ import annotations

import inspect
import re
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final, Literal

State = Literal["ready", "queued", "running", "blocked", "parked", "done"]

# A tracker's own workflow status, named for what it means; only GitHub has one to set (its
# native issue statuses). Each adapter reads the word its own way.
Status = Literal["backlog", "todo", "in_progress", "in_review", "done", "not_planned"]

# `queued`: approved and set up but meant to wait (`factory go --no-start`): the watcher never
# starts it, `factory run <issue>` does.
STATES: Final[tuple[State, ...]] = ("ready", "queued", "running", "blocked", "parked", "done")
LABEL_PREFIX: Final = "factory:"


ENGINE_MARK: Final = "<!-- factory:engine -->"  # on every body the engine writes, so no reader
# of owner replies takes it for one (the engine posts with the owner's own login)


def stamp(body: str) -> str:
    """`body` carrying the engine marker once, at the end (a status comment starts with its own)."""
    return body if ENGINE_MARK in body else f"{body.rstrip()}\n\n{ENGINE_MARK}"


def label_of(state: State) -> str:
    return f"{LABEL_PREFIX}{state}"


STATE_LABELS: Final = frozenset(label_of(s) for s in STATES)  # the only labels a state swap touches


def state_of(labels: Sequence[str]) -> State | None:
    """The factory state a label list carries; the first match wins, none is None."""
    for state in STATES:
        if label_of(state) in labels:
            return state
    return None


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class TrackerError(Exception):
    """Any failure talking to a tracker. Messages never carry credentials."""


class IssueNotFound(TrackerError):
    """The tracker definitely holds no issue under this id (as opposed to failing to answer)."""


class ClaimError(TrackerError):
    """The issue cannot be claimed: another run holds it, or it is blocked, parked or done."""


@dataclass(frozen=True)
class Comment:
    author: str  # the identity the tracker recorded; M6 checks it against the configured owner
    at: str  # ISO 8601, UTC
    body: str


@dataclass(frozen=True)
class Issue:
    id: str
    title: str
    body: str
    state: State | None  # the factory state label, None when the issue carries none
    closed: bool
    labels: tuple[str, ...] = ()
    url: str = ""


class Tracker(ABC):
    def probe(self) -> None:
        """A read that writes nothing, so a missing or broken tracker refuses before GO writes
        anything. Raises TrackerError; a tracker that needs no setup has nothing to probe."""
        return None

    @abstractmethod
    def get(self, issue_id: str) -> Issue:
        """Raises IssueNotFound."""

    @abstractmethod
    def children(self, issue_id: str) -> list[str]:
        """Ids of the native children (milestones), open and closed, in creation order."""

    @abstractmethod
    def parent(self, issue_id: str) -> str | None:
        """Id of the native parent, None for a top-level issue."""

    @abstractmethod
    def blockers(self, issue_id: str) -> list[str]:
        """Ids of the blockers that are still open."""

    def blocking(self, issue_id: str) -> list[str]:
        """Ids of the issues that list this one as an open blocker. A tracker whose blocker
        links never leave a built milestone showing `blocked` has none to report."""
        return []

    def unblock(self, issue_id: str) -> list[str]:
        """Remove the blocker links that point at this issue (it is built and merged into the
        run, so nothing waits for it any more); the ids of the issues freed from it."""
        return []

    @abstractmethod
    def claim(self, issue_id: str, run: str) -> None:
        """Mark the issue `running` for run id `run`. Idempotent for the same run.

        Raises ClaimError when it is blocked, parked, done or closed. Atomicity depends on
        the tracker: beans (etag) and beads (`--claim`) are compare-and-swap, the others are
        a best-effort read then write.
        """

    @abstractmethod
    def set_state(self, issue_id: str, state: State) -> None:
        """Replace the factory state label; any other factory:* label is removed."""

    @abstractmethod
    def comment(self, issue_id: str, body: str) -> None:
        """Add a comment as the authenticated identity."""

    @abstractmethod
    def comments(self, issue_id: str) -> list[Comment]:
        """Oldest first, with the author identity the tracker recorded."""

    @abstractmethod
    def block(self, issue_id: str, reason: str) -> None:
        """State `blocked` plus a comment holding `reason`."""

    @abstractmethod
    def close(self, issue_id: str, comment: str | None = None) -> None:
        """State `done`, the issue closed, with an optional last comment."""

    @abstractmethod
    def create(self, title: str, body: str, labels: Sequence[str] = ()) -> str:
        """A new open top-level issue with no factory state; returns its id. `labels` are extra
        labels for a tracker that has them; the others ignore them."""

    @abstractmethod
    def create_child(
        self, parent: str, title: str, body: str, blocked_by: Sequence[str] = ()
    ) -> str:
        """A new open child of `parent`, blocked by `blocked_by` (ids of this tracker)."""

    @abstractmethod
    def set_body(self, issue_id: str, body: str) -> None:
        """Replace the body; comments are untouched."""

    @abstractmethod
    def _open_with_state(self, state: State) -> list[Issue]:
        """Open issues carrying the state label, ascending by id (numbers as numbers)."""

    def ask(self, run_issue: str, title: str, body: str) -> str:
        """Put a question to the owner; returns the id of the issue that holds it. The default
        has no room for a second issue: it is a comment on the run issue (and its id)."""
        self.comment(run_issue, body)
        return run_issue

    def upsert_status(self, run_issue: str, body: str) -> None:
        """The run's status text. The default adds a comment; an adapter edits one in place."""
        self.comment(run_issue, body)

    def decided(self, run_issue: str, question_issue: str, body: str) -> None:
        """Say how a question was decided and close it where it has an issue of its own. The
        default comments on the run issue, where `ask` put the question."""
        self.comment(run_issue, body)

    def comments_since(
        self, since: str, issue_ids: Sequence[str] = ()
    ) -> list[tuple[str, Comment]]:
        """Comments written at or after `since` (ISO, UTC), as (issue id, comment). The default
        reads each of `issue_ids`; an adapter with one call for a whole repository overrides it."""
        return [(i, c) for i in issue_ids for c in self.comments(i) if c.at >= since]

    def reopen(self, issue_id: str) -> None:
        """Open a closed issue again. An adapter without a way raises TrackerError."""
        raise TrackerError(f"this tracker cannot reopen {issue_id}: reopen it by hand")

    def set_title(self, issue_id: str, title: str) -> None:
        """Rename an issue. An adapter without a way raises TrackerError."""
        raise TrackerError(f"this tracker cannot rename {issue_id}: rename it by hand")

    def add_label(self, issue_id: str, name: str, description: str = "") -> None:
        """Put a label on an issue (created with `description` where it does not exist yet).
        Idempotent. An adapter without labels does nothing."""
        return None

    def set_status(self, issue_id: str, status: Status, unless: Sequence[Status] = ()) -> None:
        """Set the tracker's own workflow status (GitHub's native issue status), leaving it as it
        is when it is one of `unless`. Never fails a run. The default does nothing: the labels
        carry the state and a tracker with no such status has nothing to set."""
        return None

    def claimed(self, issue_id: str) -> bool:
        """Someone holds the issue: the `running` state here; adapters add their own signal."""
        return self.get(issue_id).state == "running"

    def find_open(self, text: str) -> list[Issue]:
        """Open issues whose body holds `text`. An adapter overrides it with its own search; this
        default (nothing found) is the fake of a tracker that cannot search."""
        return []

    def made(self, mark: str) -> str | None:
        """The open issue whose body holds the engine's `mark`: one it made before a stop kept it
        from writing the number down. A search index that lags is no answer here."""
        return next((i.id for i in self.find_open(mark)), None)

    def asked(self, run_issue: str, mark: str) -> str | None:
        """The issue that already holds the question with this `mark`; the default looks at the
        comments of the run issue, where `ask` puts it, then for an issue of its own."""
        if any(mark in c.body for c in self.comments(run_issue)):
            return run_issue
        mine = f"Run issue: {run_issue}"  # another repository can ask the same in this tracker
        return next((i.id for i in self.find_open(mark) if mine in i.body.splitlines()), None)

    def link_child(self, issue_id: str, parent: str, blocked_by: Sequence[str]) -> None:
        """Finish a child issue whose making was cut off after the issue itself. Nothing to do
        where `create_child` is one write."""
        return None

    def list_ready(self) -> list[Issue]:
        """Open `factory:ready` issues with no open blocker, in ascending id order."""
        return [i for i in self._open_with_state("ready") if not self.blockers(i.id)]


def id_sort_key(issue_id: str) -> list[tuple[int, int, str]]:
    """Natural order: `9` before `10`, `bd-9` before `bd-10`."""
    parts = re.split(r"(\d+)", issue_id)
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in parts if p != ""]


# method -> index of the text it writes among its arguments; `close` may carry none
_WRITES: Final = {"comment": 1, "ask": 2, "upsert_status": 1, "decided": 2, "create": 1,
                  "create_child": 2, "set_body": 1, "block": 1, "close": 1}  # fmt: skip


def stamped[T: Tracker](tracker: T) -> T:
    """The same tracker, with the engine marker on every comment, question, status and issue body
    it writes. One choke point for the whole engine: a new writer cannot forget it."""
    for name, at in _WRITES.items():
        write = getattr(tracker, name)
        names = list(inspect.signature(write).parameters)

        def marked(*args: Any, _w: Any = write, _at: int = at, _n: str = names[at],
                   **kw: Any) -> Any:  # fmt: skip
            if kw.get(_n) is not None:
                kw[_n] = stamp(kw[_n])
            elif len(args) > _at and args[_at] is not None:
                args = (*args[:_at], stamp(args[_at]), *args[_at + 1 :])
            return _w(*args, **kw)

        setattr(tracker, name, marked)
    return tracker
