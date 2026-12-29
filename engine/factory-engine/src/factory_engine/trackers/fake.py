"""In-memory tracker: the reference behaviour every adapter must match (see the contract suite)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from .port import (
    ClaimError,
    Comment,
    Issue,
    IssueNotFound,
    State,
    Status,
    Tracker,
    id_sort_key,
    label_of,
    now_iso,
    state_of,
)


@dataclass
class _Row:
    id: str
    title: str
    body: str
    state: State | None = None
    closed: bool = False
    parent: str | None = None
    blocked_by: list[str] = field(default_factory=list)
    assignee: str | None = None
    comments: list[Comment] = field(default_factory=list)
    labels: tuple[str, ...] = ()


class FakeTracker(Tracker):
    def __init__(self, author: str = "fake-user") -> None:
        self._rows: dict[str, _Row] = {}
        self._author = author
        self.asks: list[tuple[str, str]] = []  # (title, body) of each question put as an issue
        self.statuses: dict[str, str] = {}  # run issue -> its latest status text
        self.status_set: dict[str, str] = {}  # issue -> the last status `set_status` was given
        self.decisions: list[tuple[str, str]] = []  # (question issue, body)
        self.label_descriptions: dict[str, str] = {}  # label -> the description it was made with
        self.separate_questions = False  # True: `ask` makes an issue of its own, as GitHub does

    def _row(self, issue_id: str) -> _Row:
        try:
            return self._rows[issue_id]
        except KeyError:
            raise IssueNotFound(f"no issue {issue_id}") from None

    @staticmethod
    def _issue(row: _Row) -> Issue:
        labels = ((label_of(row.state),) if row.state else ()) + row.labels
        return Issue(row.id, row.title, row.body, state_of(labels), row.closed, labels)

    def get(self, issue_id: str) -> Issue:
        return self._issue(self._row(issue_id))

    def children(self, issue_id: str) -> list[str]:
        self._row(issue_id)
        return [r.id for r in self._rows.values() if r.parent == issue_id]

    def parent(self, issue_id: str) -> str | None:
        return self._row(issue_id).parent

    def blockers(self, issue_id: str) -> list[str]:
        return [b for b in self._row(issue_id).blocked_by if not self._row(b).closed]

    def blocking(self, issue_id: str) -> list[str]:
        return [r.id for r in self._rows.values()
                if issue_id in r.blocked_by and not r.closed]  # fmt: skip

    def unblock(self, issue_id: str) -> list[str]:
        freed = self.blocking(issue_id)
        for i in freed:
            self._rows[i].blocked_by.remove(issue_id)
        return freed

    def claim(self, issue_id: str, run: str) -> None:
        row = self._row(issue_id)
        if row.closed or row.state in ("blocked", "parked", "done"):
            raise ClaimError(f"{issue_id} cannot be claimed (state {row.state})")
        row.state = "running"

    def assign(self, issue_id: str, who: str) -> None:
        self._row(issue_id).assignee = who

    def claimed(self, issue_id: str) -> bool:
        return self._row(issue_id).assignee is not None or super().claimed(issue_id)

    def set_state(self, issue_id: str, state: State) -> None:
        self._row(issue_id).state = state

    def comment(self, issue_id: str, body: str) -> None:
        self._row(issue_id).comments.append(Comment(self._author, now_iso(), body))

    def comments(self, issue_id: str) -> list[Comment]:
        return list(self._row(issue_id).comments)

    def block(self, issue_id: str, reason: str) -> None:
        self.set_state(issue_id, "blocked")
        self.comment(issue_id, reason)

    def close(self, issue_id: str, comment: str | None = None) -> None:
        if comment is not None:
            self.comment(issue_id, comment)
        row = self._row(issue_id)
        row.state, row.closed = "done", True

    def set_status(self, issue_id: str, status: Status, unless: Sequence[Status] = ()) -> None:
        if self.status_set.get(issue_id) not in unless:
            self.status_set[issue_id] = status

    def reopen(self, issue_id: str) -> None:
        self._row(issue_id).closed = False

    def set_title(self, issue_id: str, title: str) -> None:
        self._row(issue_id).title = title

    def add_label(self, issue_id: str, name: str, description: str = "") -> None:
        row = self._row(issue_id)
        if name not in row.labels:
            row.labels = (*row.labels, name)
        self.label_descriptions[name] = description

    def _new(
        self,
        title: str,
        body: str,
        parent: str | None,
        blocked_by: Sequence[str],
        labels: Sequence[str] = (),
    ) -> str:
        for b in blocked_by:
            self._row(b)
        new_id = str(len(self._rows) + 1)
        self._rows[new_id] = _Row(
            new_id, title, body, parent=parent, blocked_by=list(blocked_by), labels=tuple(labels)
        )
        return new_id

    def create(self, title: str, body: str, labels: Sequence[str] = ()) -> str:
        return self._new(title, body, None, (), labels)

    def create_child(
        self, parent: str, title: str, body: str, blocked_by: Sequence[str] = ()
    ) -> str:
        self._row(parent)
        return self._new(title, body, parent, blocked_by)

    def ask(self, run_issue: str, title: str, body: str) -> str:
        self.asks.append((title, body))
        if not self.separate_questions:
            return super().ask(run_issue, title, body)
        self._row(run_issue)
        return self._new(title, f"{body}\n\nRun issue: {run_issue}", None, ())

    def upsert_status(self, run_issue: str, body: str) -> None:
        self._row(run_issue)
        self.statuses[run_issue] = body

    def decided(self, run_issue: str, question_issue: str, body: str) -> None:
        self.decisions.append((question_issue, body))
        if question_issue != run_issue and question_issue in self._rows:
            self.comment(question_issue, body)
            self._rows[question_issue].closed = True
        else:
            self.comment(run_issue, body)

    def set_body(self, issue_id: str, body: str) -> None:
        self._row(issue_id).body = body

    def find_open(self, text: str) -> list[Issue]:
        return [self._issue(r) for r in self._rows.values() if not r.closed and text in r.body]

    def _open_with_state(self, state: State) -> list[Issue]:
        rows = [r for r in self._rows.values() if r.state == state and not r.closed]
        return [self._issue(r) for r in sorted(rows, key=lambda r: id_sort_key(r.id))]
