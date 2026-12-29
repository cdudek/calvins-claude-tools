"""GitHub issues through the `gh` CLI.

Choices the plan left open:
- Milestones are GitHub sub-issues, through `gh api` on the REST sub-issues endpoints
  (`/issues/N/sub_issues`, `/issues/N/parent`); the child is linked by its database id.
- Blockers use GitHub's issue dependency API (`/issues/N/dependencies/blocked_by`), not a
  section in the issue body, so GitHub itself shows and enforces them. Same-repository
  blockers only: a blocker is a plain issue number.
- State labels are repository labels `factory:<state>`, created on demand with
  `gh label create --force`.
- Comment authors are GitHub logins, which is what the owner check compares.
- Bodies travel on stdin (`--body-file -`), never on the command line.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any

from ._cli import Runner, fail
from .github_status import ISSUE_QUERY, SET_MUTATION, STATE_STATUS, STATUSES_QUERY
from .port import (
    STATES,
    ClaimError,
    Comment,
    Issue,
    IssueNotFound,
    State,
    Status,
    Tracker,
    TrackerError,
    id_sort_key,
    label_of,
    state_of,
)

_FIELDS = "number,title,body,state,labels,url"
ORIGIN = "factory"  # on every issue the factory creates, so the owner knows whose it is
QUESTION = "factory:question"
FOLLOWUP = "factory:followup"
STATUS_MARK = "<!-- factory:status -->"


class GitHubTracker(Tracker):
    def __init__(self, run: Runner, repo: str | None = None) -> None:
        self._run = run
        self._repo = repo
        self._labels_made: set[str] = set()
        self._status_ids: dict[str, str] | None = None  # lower-case status name -> id, per repo

    # plumbing --------------------------------------------------------------------------

    def _gh(self, *args: str, stdin: str | None = None) -> str:
        argv = ["gh", *args]
        result = self._run(argv, stdin)
        if result.code != 0:
            text = f"{result.stderr}\n{result.stdout}"
            if "Could not resolve to an issue" in text or "HTTP 404" in text:
                raise IssueNotFound(f"gh {' '.join(args[:2])}: not found")
            raise fail("gh", argv[1:], result)
        return result.stdout

    def _json(self, *args: str) -> Any:
        out = self._gh(*args)
        try:
            return json.loads(out)
        except ValueError:
            raise TrackerError(f"gh {' '.join(args[:2])} printed no JSON") from None

    def repo_name(self) -> str:
        if self._repo is None:
            data = self._json("repo", "view", "--json", "nameWithOwner")
            self._repo = str(data["nameWithOwner"])
        return self._repo

    @staticmethod
    def _num(issue_id: str) -> str:
        if not re.fullmatch(r"[0-9]+", issue_id):
            raise IssueNotFound(f"`{issue_id}` is not a GitHub issue number")
        return issue_id

    def _api(self, issue_id: str, tail: str, *fields: str) -> Any:
        path = f"repos/{self.repo_name()}/issues/{self._num(issue_id)}{tail}"
        method = ["--method", "POST"] if fields else []
        return self._json("api", path, *method, *fields)

    def _db_id(self, issue_id: str) -> str:
        return str(self._api(issue_id, "")["id"])

    @staticmethod
    def _issue(data: dict[str, Any]) -> Issue:
        labels = tuple(str(label["name"]) for label in data["labels"])
        return Issue(
            id=str(data["number"]),
            title=str(data["title"]),
            body=str(data.get("body") or ""),
            state=state_of(labels),
            closed=str(data["state"]).upper() == "CLOSED",
            labels=labels,
            url=str(data.get("url") or ""),
        )

    def _view(self, issue_id: str) -> dict[str, Any]:
        data = self._json(
            "issue", "view", self._num(issue_id), "-R", self.repo_name(), "--json", _FIELDS
        )
        assert isinstance(data, dict)
        return data

    def _ensure_label(self, name: str, description: str = "") -> None:
        if name not in self._labels_made:
            extra = ["--description", description] if description else []
            self._gh("label", "create", name, "--force", "-R", self.repo_name(), *extra)
            self._labels_made.add(name)

    # statuses --------------------------------------------------------------------------

    def _graphql(self, query: str, **variables: str | int) -> Any:
        owner, name = self.repo_name().split("/", 1)
        args = [
            "api",
            "graphql",
            "-f",
            f"query={query}",
            "-f",
            f"owner={owner}",
            "-f",
            f"name={name}",
        ]
        for key, value in variables.items():
            args += ["-F" if isinstance(value, int) else "-f", f"{key}={value}"]
        reply = self._json(*args)
        if reply.get("errors") or reply.get("data") is None:
            raise TrackerError("gh api graphql answered with errors")
        return reply["data"]

    def _ids(self) -> dict[str, str]:
        """The repository's status ids by lower-case name; empty when it has none (preview gone,
        GHE) or the API fails, and then no status is ever set."""
        if self._status_ids is None:
            try:
                nodes = self._graphql(STATUSES_QUERY)["repository"]["planningStatuses"]["nodes"]
                self._status_ids = {str(n["name"]).lower(): str(n["id"]) for n in nodes}
            except (TrackerError, KeyError, TypeError):
                self._status_ids = {}
        return self._status_ids

    def status_of(self, issue_id: str) -> str | None:
        """The name of the issue's status, None when it has none or the API has no statuses."""
        try:
            return self._issue_status(issue_id)[1]
        except (TrackerError, KeyError, TypeError):
            return None

    def _issue_status(self, issue_id: str) -> tuple[str, str | None]:
        node = self._graphql(ISSUE_QUERY, number=int(self._num(issue_id)))["repository"]["issue"]
        return str(node["id"]), (node["status"] or {}).get("name")

    def set_status(self, issue_id: str, status: Status, unless: Sequence[Status] = ()) -> None:
        try:
            wanted = status.replace("_", " ")
            if (sid := self._ids().get(wanted)) is None:
                return
            node, now = self._issue_status(issue_id)
            if (now or "").lower() in (wanted, *(u.replace("_", " ") for u in unless)):
                return
            self._graphql(SET_MUTATION, issue=node, status=sid)
        except (TrackerError, KeyError, TypeError, ValueError):
            return  # a status is a view of the labels: it never fails a run

    # port ------------------------------------------------------------------------------

    def get(self, issue_id: str) -> Issue:
        return self._issue(self._view(issue_id))

    def claimed(self, issue_id: str) -> bool:
        view = self._json("issue", "view", self._num(issue_id), "-R", self.repo_name(),
                          "--json", "assignees")  # fmt: skip
        return bool(view["assignees"]) or super().claimed(issue_id)

    def children(self, issue_id: str) -> list[str]:
        subs = self._api(issue_id, "/sub_issues?per_page=100")
        return [str(s["number"]) for s in subs]

    def parent(self, issue_id: str) -> str | None:
        try:
            return str(self._api(issue_id, "/parent")["number"])
        except IssueNotFound:
            self.get(issue_id)  # a missing issue raises, a top-level one has no parent
            return None

    def blockers(self, issue_id: str) -> list[str]:
        deps = self._api(issue_id, "/dependencies/blocked_by?per_page=100")
        return [str(d["number"]) for d in deps if str(d["state"]).lower() == "open"]

    def blocking(self, issue_id: str) -> list[str]:
        deps = self._api(issue_id, "/dependencies/blocking?per_page=100")
        return [str(d["number"]) for d in deps if str(d["state"]).lower() == "open"]

    def unblock(self, issue_id: str) -> list[str]:
        """GitHub shows `Blocked` on every issue with an open blocker, and a milestone issue stays
        open until the release merges: drop the link once the milestone is merged into the run."""
        freed = self.blocking(issue_id)
        if freed:
            mine = self._db_id(issue_id)
            for number in freed:
                self._gh("api", "--method", "DELETE", f"repos/{self.repo_name()}/issues/"
                         f"{self._num(number)}/dependencies/blocked_by/{mine}")  # fmt: skip
        return freed

    def claim(self, issue_id: str, run: str) -> None:
        issue = self.get(issue_id)
        if issue.closed or issue.state in ("blocked", "parked", "done"):
            raise ClaimError(f"#{issue_id} cannot be claimed (state {issue.state})")
        if issue.state != "running":
            self.set_state(issue_id, "running")

    def set_state(self, issue_id: str, state: State) -> None:
        closed = self._swap_label(issue_id, state)
        if closed:
            return self.set_status(issue_id, "done")
        # `done` on an open issue: merged into the run, not released. A release PR that is
        # open already shows In review, and a surface that re-marks `done` must not undo it.
        keep: tuple[Status, ...] = ("in_review",) if state == "done" else ()
        self.set_status(issue_id, STATE_STATUS[state], unless=keep)

    def _swap_label(self, issue_id: str, state: State) -> bool:
        """Put the state label on; True when the issue is closed."""
        issue = self._view(issue_id)
        target = label_of(state)
        self._ensure_label(target)
        states = {label_of(s) for s in STATES}  # `factory:question` and the like stay
        stale = [
            str(label["name"])
            for label in issue["labels"]
            if str(label["name"]) in states and label["name"] != target
        ]
        args = [
            "issue",
            "edit",
            self._num(issue_id),
            "-R",
            self.repo_name(),
            "--add-label",
            target,
        ]
        if stale:
            args += ["--remove-label", ",".join(stale)]
        self._gh(*args)
        return str(issue["state"]).upper() == "CLOSED"

    def comment(self, issue_id: str, body: str) -> None:
        self._gh(
            "issue", "comment", self._num(issue_id), "-R", self.repo_name(), "--body-file", "-",
            stdin=body,
        )  # fmt: skip

    def comments(self, issue_id: str) -> list[Comment]:
        data = self._json(
            "issue", "view", self._num(issue_id), "-R", self.repo_name(), "--json", "comments"
        )
        rows = sorted(data["comments"], key=lambda c: c["createdAt"])
        return [
            Comment(
                str((c.get("author") or {}).get("login") or "unknown"),
                str(c["createdAt"]),
                str(c["body"]),
            )
            for c in rows
        ]

    def comments_since(
        self, since: str, issue_ids: Sequence[str] = ()
    ) -> list[tuple[str, Comment]]:
        """One call for the whole repository, not one per issue; `issue_ids` only filters."""
        pages = self._json(
            "api", "--paginate", "--slurp",
            f"repos/{self.repo_name()}/issues/comments?since={since}&per_page=100",
        )  # fmt: skip
        rows = [(str(c["issue_url"]).rsplit("/", 1)[-1], c) for page in pages for c in page]
        return [
            (num, Comment(str((c.get("user") or {}).get("login") or "unknown"),
                          str(c["created_at"]), str(c.get("body") or "")))
            for num, c in sorted(rows, key=lambda r: r[1]["created_at"])
            if (not issue_ids or num in issue_ids) and str(c["created_at"]) >= since
        ]  # fmt: skip

    def block(self, issue_id: str, reason: str) -> None:
        self.set_state(issue_id, "blocked")
        self.comment(issue_id, reason)

    def close(self, issue_id: str, comment: str | None = None) -> None:
        if comment is not None:
            self.comment(issue_id, comment)
        self._swap_label(issue_id, "done")
        self._gh("issue", "close", self._num(issue_id), "-R", self.repo_name())
        self.set_status(issue_id, "done")

    def set_title(self, issue_id: str, title: str) -> None:
        self._gh("issue", "edit", self._num(issue_id), "-R", self.repo_name(), "--title", title)

    def add_label(self, issue_id: str, name: str, description: str = "") -> None:
        self._ensure_label(name, description)
        self._gh("issue", "edit", self._num(issue_id), "-R", self.repo_name(), "--add-label", name)

    def reopen(self, issue_id: str) -> None:
        self._gh("issue", "reopen", self._num(issue_id), "-R", self.repo_name())

    def create(self, title: str, body: str, labels: Sequence[str] = ()) -> str:
        names = [ORIGIN, *labels]
        for name in names:
            self._ensure_label(name)
        out = self._gh(
            "issue", "create", "-R", self.repo_name(), "--title", title, "--body-file", "-",
            *(a for name in names for a in ("--label", name)), stdin=body,
        )  # fmt: skip
        match = re.search(r"/issues/(\d+)\s*$", out.strip())
        if match is None:
            raise TrackerError("gh issue create printed no issue url")
        # only a follow-up waits in the backlog: a run, its milestones and a question are Todo
        self.set_status(match.group(1), "backlog" if FOLLOWUP in names else "todo")
        return match.group(1)

    def create_child(
        self, parent: str, title: str, body: str, blocked_by: Sequence[str] = ()
    ) -> str:
        self._num(parent)
        blocker_ids = [self._db_id(b) for b in blocked_by]
        new_id = self.create(title, body)
        self._link(new_id, parent, blocker_ids)
        return new_id

    def _link(self, issue_id: str, parent: str, blocker_ids: Sequence[int | str]) -> None:
        if parent:
            self._api(parent, "/sub_issues", "-F", f"sub_issue_id={self._db_id(issue_id)}")
        for blocker in blocker_ids:
            self._api(issue_id, "/dependencies/blocked_by", "-F", f"issue_id={blocker}")

    def link_child(self, issue_id: str, parent: str, blocked_by: Sequence[str]) -> None:
        has = self.blockers(issue_id)
        missing = [self._db_id(b) for b in blocked_by if b not in has]
        self._link(issue_id, "" if self.parent(issue_id) else parent, missing)

    def ask(self, run_issue: str, title: str, body: str) -> str:
        """A question is an issue of its own, so the owner sees it in the issue list."""
        link = f"Run issue: {self.repo_name()}#{self._num(run_issue)}"
        return self.create(title, f"{body}\n\n{link}", [QUESTION])

    def upsert_status(self, run_issue: str, body: str) -> None:
        """One comment on the run issue, found by its marker and edited in place."""
        text = f"{STATUS_MARK}\n{body}"
        rows = self._api(run_issue, "/comments?per_page=100")
        found = next((c for c in rows if str(c.get("body") or "").startswith(STATUS_MARK)), None)
        if found is None:
            return self.comment(run_issue, text)
        self._gh("api", "--method", "PATCH",
                 f"repos/{self.repo_name()}/issues/comments/{found['id']}", "-F", "body=@-",
                 stdin=text)  # fmt: skip

    def decided(self, run_issue: str, question_issue: str, body: str) -> None:
        if question_issue == run_issue:  # a question asked as a comment on the run issue
            return self.comment(run_issue, body)
        self.comment(question_issue, body)
        self._gh("issue", "close", self._num(question_issue), "-R", self.repo_name())
        self.set_status(question_issue, "done")

    def set_body(self, issue_id: str, body: str) -> None:
        self._gh(
            "issue", "edit", self._num(issue_id), "-R", self.repo_name(), "--body-file", "-",
            stdin=body,
        )  # fmt: skip

    def find_open(self, text: str) -> list[Issue]:
        rows = self._json(
            "issue", "list", "-R", self.repo_name(), "--state", "open", "--limit", "20",
            "--search", f'"{text}" in:body', "--json", _FIELDS,
        )  # fmt: skip
        return [self._issue(r) for r in rows]

    def made(self, mark: str) -> str | None:
        """Read from the list, not from the search: its index knows a new issue only later."""
        rows = self._json(
            "issue", "list", "-R", self.repo_name(), "--label", ORIGIN,
            "--state", "open", "--limit", "5000", "--json", "number,body",
        )  # fmt: skip
        return next((str(r["number"]) for r in rows if mark in str(r.get("body") or "")), None)

    def asked(self, run_issue: str, mark: str) -> str | None:
        return self.made(mark)  # `ask` makes an issue of its own, in this one repository

    def _open_with_state(self, state: State) -> list[Issue]:
        rows = self._json(
            "issue", "list", "-R", self.repo_name(), "--label", label_of(state),
            "--state", "open", "--limit", "200", "--json", _FIELDS,
        )  # fmt: skip
        return sorted((self._issue(r) for r in rows), key=lambda i: id_sort_key(i.id))
