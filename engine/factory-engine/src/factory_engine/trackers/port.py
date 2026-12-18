"""The tracker port: what the factory flows need from an issue tracker, and nothing more.

The tracker mirrors the run record; on conflict the run record wins. Every method takes
the tracker's own issue id exactly as `Issue.id` carries it (a Linear identifier such as
`ENG-12`, a GitHub issue number, a bead or bean id).
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, Literal

State = Literal["ready", "running", "blocked", "parked", "done"]

STATES: Final[tuple[State, ...]] = ("ready", "running", "blocked", "parked", "done")
LABEL_PREFIX: Final = "factory:"


def label_of(state: State) -> str:
    return f"{LABEL_PREFIX}{state}"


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
    def create(self, title: str, body: str) -> str:
        """A new open top-level issue with no factory state; returns its id."""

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

<<<<<<< HEAD
    def reopen(self, issue_id: str) -> None:
        """Open a closed issue again. An adapter without a way raises TrackerError."""
        raise TrackerError(f"this tracker cannot reopen {issue_id}: reopen it by hand")

    def claimed(self, issue_id: str) -> bool:
        """Someone holds the issue: the `running` state here; adapters add their own signal."""
        return self.get(issue_id).state == "running"
=======
    def find_open(self, text: str) -> list[Issue]:
        """Open issues whose body holds `text`. A tracker that cannot search says so by
        returning nothing (shortcut: beads, beans and Linear rely on the id the caller kept)."""
        return []
>>>>>>> 2d069145 (fix(factory): Bombadil fuzz review findings: failures never pass, nothing closes unseen, one bug one issue)

    def list_ready(self) -> list[Issue]:
        """Open `factory:ready` issues with no open blocker, in ascending id order."""
        return [i for i in self._open_with_state("ready") if not self.blockers(i.id)]


def id_sort_key(issue_id: str) -> list[tuple[int, int, str]]:
    """Natural order: `9` before `10`, `bd-9` before `bd-10`."""
    parts = re.split(r"(\d+)", issue_id)
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in parts if p != ""]
