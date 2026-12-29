"""beads through the `bd` CLI.

- A top-level issue is an epic; milestones are its children (`bd create --parent`). Blockers are
  `blocks` dependencies (`bd dep add CHILD --blocked-by BLOCKER`).
- State labels are bd labels `factory:<state>`. Moving to ready, blocked or parked also
  releases the bead (open, no assignee) so a later run can claim it.
- `claim` is `bd update --claim --actor <run>`, which bd makes atomic: a second run is refused.
- Comments are bd's own (`bd comment`, `bd comments --json`); the author is bd's actor, by
  default the git user name.
- bd closes an epic by itself when its last child closes; the factory treats that as fine.
- Bodies travel on stdin. Titles go through `--title`, so a leading dash is just text.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Sequence
from typing import Any

from ._cli import Runner, fail
from .port import (
    STATE_LABELS,
    ClaimError,
    Comment,
    Issue,
    IssueNotFound,
    State,
    Tracker,
    TrackerError,
    id_sort_key,
    label_of,
    state_of,
)

ORIGIN = "factory"  # on every bead the factory creates, so the owner knows whose it is
QUESTION = "factory:question"
LOCKED = (
    "another process holds the exclusive lock"  # bd opens its database for one process at a time
)
LOCK_WAITS = 60  # seconds, one try each


class BeadsTracker(Tracker):
    def __init__(self, run: Runner) -> None:
        self._run = run

    # plumbing --------------------------------------------------------------------------

    def _bd(self, *args: str, stdin: str | None = None) -> str:
        argv = ["bd", *args]
        result = self._run(argv, stdin)
        for _ in range(LOCK_WAITS):  # another run holds the shared database: nothing was written
            if result.code == 0 or LOCKED not in f"{result.stderr}\n{result.stdout}":
                break
            time.sleep(1)
            result = self._run(argv, stdin)
        if result.code != 0:
            text = f"{result.stderr}\n{result.stdout}".lower()
            if "no issue found" in text or "no issues found" in text:
                raise IssueNotFound(f"bd {' '.join(args[:2])}: not found")
            raise fail("bd", argv[1:], result)
        return result.stdout

    def _json(self, *args: str, stdin: str | None = None) -> Any:
        try:
            return json.loads(self._bd(*args, stdin=stdin))
        except ValueError:
            raise TrackerError(f"bd {' '.join(args[:2])} printed no JSON") from None

    @staticmethod
    def _id(issue_id: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", issue_id):
            raise IssueNotFound(f"`{issue_id}` is not a bead id")
        return issue_id

    def _show(self, issue_id: str) -> dict[str, Any]:
        found = self._json("show", self._id(issue_id), "--json")
        if not isinstance(found, list) or not found:
            raise IssueNotFound(f"no bead {issue_id}")
        bead = found[0]
        assert isinstance(bead, dict)
        return bead

    @staticmethod
    def _issue(bead: dict[str, Any]) -> Issue:
        labels = tuple(str(label) for label in bead.get("labels") or [])
        return Issue(
            id=str(bead["id"]),
            title=str(bead["title"]),
            body=str(bead.get("description") or "").rstrip("\n"),
            state=state_of(labels),
            closed=bead.get("status") == "closed",
            labels=labels,
        )

    @staticmethod
    def _swap(labels: Sequence[str], state: State) -> list[str]:
        """bd flags that leave exactly the target factory label."""
        target = label_of(state)
        flags = ["--add-label", target]
        for label in labels:
            if label in STATE_LABELS and label != target:
                flags += ["--remove-label", label]
        return flags

    # port ------------------------------------------------------------------------------

    def probe(self) -> None:
        self._json("list", "-n", "1", "--json")

    def get(self, issue_id: str) -> Issue:
        return self._issue(self._show(issue_id))

    def children(self, issue_id: str) -> list[str]:
        self._show(issue_id)
        kids = self._json("list", "--parent", self._id(issue_id), "--all", "-n", "0", "--json")
        kids = [b for b in kids if QUESTION not in (b.get("labels") or [])]  # not milestones
        kids.sort(key=lambda b: (b.get("priority", 0), b["created_at"], id_sort_key(b["id"])))
        return [str(b["id"]) for b in kids]

    def parent(self, issue_id: str) -> str | None:
        parent = self._show(issue_id).get("parent")
        return str(parent) if parent else None

    def blockers(self, issue_id: str) -> list[str]:
        deps = self._show(issue_id).get("dependencies") or []
        return [
            str(d["id"])
            for d in deps
            if d.get("dependency_type") == "blocks" and d.get("status") != "closed"
        ]

    def claim(self, issue_id: str, run: str) -> None:
        bead = self._show(issue_id)
        issue = self._issue(bead)
        if issue.closed or issue.state in ("blocked", "parked", "done"):
            raise ClaimError(f"{issue_id} cannot be claimed (state {issue.state})")
        try:
            self._bd(
                "update", issue_id, "--claim", "--actor", run, *self._swap(issue.labels, "running")
            )
        except TrackerError as exc:
            if "already claimed" in str(exc):
                raise ClaimError(f"{issue_id} is claimed by another run") from None
            raise

    def set_state(self, issue_id: str, state: State) -> None:
        bead = self._show(issue_id)
        flags = self._swap(self._issue(bead).labels, state)
        if state in ("ready", "queued", "blocked", "parked"):
            flags += ["--status", "open", "--assignee", ""]
        self._bd("update", self._id(issue_id), *flags)

    def comment(self, issue_id: str, body: str) -> None:
        self._bd("comment", self._id(issue_id), "--stdin", stdin=body)

    def comments(self, issue_id: str) -> list[Comment]:
        rows = self._json("comments", self._id(issue_id), "--json")
        rows.sort(key=lambda c: c["created_at"])
        return [Comment(str(c["author"]), str(c["created_at"]), str(c["text"])) for c in rows]

    def block(self, issue_id: str, reason: str) -> None:
        self.set_state(issue_id, "blocked")
        self.comment(issue_id, reason)

    def close(self, issue_id: str, comment: str | None = None) -> None:
        if comment is not None:
            self.comment(issue_id, comment)
        self.set_state(issue_id, "done")
        self._bd("close", self._id(issue_id), "--reason", "done")

    def reopen(self, issue_id: str) -> None:
        self._show(issue_id)
        self._bd("update", self._id(issue_id), "--status", "open")

    def set_title(self, issue_id: str, title: str) -> None:
        self._bd("update", self._id(issue_id), "--title", title)

    def add_label(self, issue_id: str, name: str, description: str = "") -> None:
        self._bd("update", self._id(issue_id), "--add-label", name)

    def _create(self, title: str, body: str, labels: Sequence[str], *extra: str) -> str:
        made = self._json(
            "create", "--title", title, "--body-file", "-", *extra,
            "--labels", ",".join([ORIGIN, *labels]), "--json", stdin=body,
        )  # fmt: skip
        return str(made["id"])

    def create(self, title: str, body: str, labels: Sequence[str] = ()) -> str:
        return self._create(title, body, labels, "--type", "epic")

    def create_child(
        self, parent: str, title: str, body: str, blocked_by: Sequence[str] = ()
    ) -> str:
        for blocker in blocked_by:
            self._show(blocker)
        new_id = self._child(parent, title, body, ())
        for blocker in blocked_by:
            self._bd("dep", "add", new_id, "--blocked-by", blocker)
        return new_id

    def link_child(self, issue_id: str, parent: str, blocked_by: Sequence[str]) -> None:
        has = self.blockers(issue_id)
        for blocker in (b for b in blocked_by if b not in has):
            self._bd("dep", "add", issue_id, "--blocked-by", blocker)

    def _child(self, parent: str, title: str, body: str, labels: Sequence[str]) -> str:
        return self._create(
            title, body, labels,
            "--type", "task", "--parent", self._id(parent), "--no-inherit-labels",
        )  # fmt: skip

    def ask(self, run_issue: str, title: str, body: str) -> str:
        """A question is a child bead of the run issue; `children` leaves it out."""
        return self._child(run_issue, title, f"{body}\n\nRun issue: {run_issue}", [QUESTION])

    def upsert_status(self, run_issue: str, body: str) -> None:
        """bd cannot edit a comment, so the status lives in the bead's notes field: one note."""
        self._bd("update", self._id(run_issue), f"--notes={body}")

    def decided(self, run_issue: str, question_issue: str, body: str) -> None:
        if question_issue == run_issue:  # a question asked as a comment on the run issue
            return self.comment(run_issue, body)
        self.comment(question_issue, body)
        self._bd("close", self._id(question_issue), "--reason", "decided")  # labels stay

    def set_body(self, issue_id: str, body: str) -> None:
        self._bd(
            "update", self._id(issue_id), "--body-file", "-", "--allow-empty-description",
            stdin=body,
        )  # fmt: skip

    def find_open(self, text: str) -> list[Issue]:
        issues = (self._issue(b) for b in self._json("list", "-n", "0", "--json"))
        return [i for i in issues if not i.closed and text in i.body]

    def _open_with_state(self, state: State) -> list[Issue]:
        beads = self._json("list", "--label", label_of(state), "-n", "0", "--json")
        issues = [self._issue(b) for b in beads]
        return sorted((i for i in issues if not i.closed), key=lambda i: id_sort_key(i.id))
