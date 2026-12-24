"""beans through the `beans` CLI.

- A top-level issue is an epic; milestones are its children (`--parent`), blockers are
  `--blocked-by`. State labels are bean tags `factory:<state>`; running also sets the bean
  status in-progress, ready, blocked and parked set it back to todo, close sets completed.
- Every change is read-modify-write under `--if-match <etag>`, retried on a conflict, so two
  writers never overwrite each other (this is also what makes `claim` safe). A bean file beans
  has not rewritten yet (just created, or hand-made) reports an etag that `update` rejects; the
  first conflict with an unchanged etag rewrites the file in place and retries.
- beans has no comments, so they live in a `## Log` section at the end of the body:

      ## Log

      ### 2026-12-10T23:12:48Z · author
      comment text

  The section is last, `comments()` parses it back, `get()` returns the body without it and
  `set_body()` keeps it. A comment line starting with `#` is stored with one more backslash in
  front, so a comment can never forge a header or a second `## Log`.
- Entry authors are the configured name, else `git config user.name`, else $USER. They are
  local text: the owner check does not trust them (answers on beans come from the CLI only).
- Bean ids are random, and `created_at` has one-second resolution, so `create_child` waits for
  the next second after its previous sibling to keep `children()` in creation order.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, Sequence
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
    now_iso,
    state_of,
)

_LOG = re.compile(r"(?m)^## Log[ \t]*$")
_HEADER = re.compile(r"^### (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ) · (.*)$")
_ESCAPED = re.compile(r"^(\\*)#")
_STATUS = {"running": "in-progress", "ready": "todo", "queued": "todo", "blocked": "todo",
           "parked": "todo"}  # fmt: skip
_CLOSED = ("completed", "scrapped")


def _escape(text: str) -> str:
    return "\n".join(_ESCAPED.sub(r"\1\\#", line) for line in text.split("\n"))


def _unescape(text: str) -> str:
    return "\n".join(re.sub(r"^\\(\\*#)", r"\1", line) for line in text.split("\n"))


def split_body(body: str) -> tuple[str, str]:
    """(body without the log, the log section's text after its heading)."""
    marks = list(_LOG.finditer(body))
    if not marks:
        return body.strip("\n"), ""
    last = marks[-1]
    return body[: last.start()].strip("\n"), body[last.end() :].strip("\n")


def parse_log(log: str) -> list[Comment]:
    entries: list[Comment] = []
    current: tuple[str, str, list[str]] | None = None
    for line in log.split("\n"):
        header = _HEADER.match(line)
        if header:
            if current:
                entries.append(Comment(current[1], current[0], _unescape("\n".join(current[2]))))
            current = (header.group(1), header.group(2), [])
        elif current:
            current[2].append(line)
    if current:
        entries.append(Comment(current[1], current[0], _unescape("\n".join(current[2]))))
    return [Comment(c.author, c.at, c.body.rstrip("\n")) for c in entries]


class BeansTracker(Tracker):
    def __init__(self, run: Runner, author: str | None = None) -> None:
        self._run = run
        self._author = author

    # plumbing --------------------------------------------------------------------------

    @staticmethod
    def _id(issue_id: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", issue_id):
            raise IssueNotFound(f"`{issue_id}` is not a bean id")
        return issue_id

    def _beans(self, *args: str, stdin: str | None = None) -> Any:
        argv = ["beans", *args]
        result = self._run(argv, stdin)
        if result.code != 0:
            if "NOT_FOUND" in result.stdout or "not found" in result.stderr.lower():
                raise IssueNotFound(f"beans {' '.join(args[:2])}: not found")
            raise fail("beans", argv[1:], result)
        try:
            return json.loads(result.stdout)
        except ValueError:
            raise TrackerError(f"beans {' '.join(args[:2])} printed no JSON") from None

    def _show(self, issue_id: str) -> dict[str, Any]:
        bean = self._beans("show", self._id(issue_id), "--json")
        assert isinstance(bean, dict)
        return bean

    def _name(self) -> str:
        if self._author is None:
            git = self._run(["git", "config", "user.name"], None)
            self._author = git.stdout.strip() if git.code == 0 else ""
            self._author = self._author or os.environ.get("USER", "") or "unknown"
        return self._author.replace("\n", " ")

    @staticmethod
    def _issue(bean: dict[str, Any]) -> Issue:
        labels = tuple(str(t) for t in bean.get("tags") or [])
        return Issue(
            id=str(bean["id"]),
            title=str(bean["title"]),
            body=split_body(str(bean.get("body") or ""))[0],
            state=state_of(labels),
            closed=bean.get("status") in _CLOSED,
            labels=labels,
        )

    def _edit(
        self, issue_id: str, plan: Callable[[dict[str, Any]], tuple[list[str], str | None]]
    ) -> None:
        """Read, plan flags (and a new body for stdin), write under the etag; retry on conflict."""
        for _ in range(5):
            bean = self._show(issue_id)
            flags, body = plan(bean)
            if body is not None:
                flags = [*flags, "--body", "-"]
            argv = ["beans", "update", issue_id, *flags, "--if-match", str(bean["etag"]), "--json"]
            result = self._run(argv, body)
            if result.code == 0:
                return
            if "CONFLICT" not in result.stdout and "etag mismatch" not in result.stderr:
                raise fail("beans", argv[1:], result)
            if self._show(issue_id)["etag"] == bean["etag"]:
                # Nobody wrote in between: beans hashes a file it has not rewritten yet
                # differently in `show` and in `update` (new or hand-made beans). Rewrite it.
                self._beans(
                    "update",
                    issue_id,
                    "--priority",
                    str(bean.get("priority") or "normal"),
                    "--json",
                )
        raise TrackerError(f"beans: gave up on {issue_id} after repeated edit conflicts")

    @staticmethod
    def _state_flags(bean: dict[str, Any], state: State) -> list[str]:
        target = label_of(state)
        flags = ["--tag", target]
        for tag in bean.get("tags") or []:
            if tag in STATE_LABELS and tag != target:
                flags += ["--remove-tag", tag]
        if state in _STATUS:
            flags += ["--status", _STATUS[state]]
        return flags

    # port ------------------------------------------------------------------------------

    def get(self, issue_id: str) -> Issue:
        return self._issue(self._show(issue_id))

    def _kids(self, issue_id: str) -> list[dict[str, Any]]:
        self._show(issue_id)
        kids = self._beans("list", "--parent", self._id(issue_id), "--json") or []
        kids.sort(key=lambda b: (b["created_at"], id_sort_key(b["id"])))
        return list(kids)

    def children(self, issue_id: str) -> list[str]:
        return [str(b["id"]) for b in self._kids(issue_id)]

    def parent(self, issue_id: str) -> str | None:
        parent = self._show(issue_id).get("parent")
        return str(parent) if parent else None

    def blockers(self, issue_id: str) -> list[str]:
        ids = self._show(issue_id).get("blocked_by") or []
        return [b for b in map(str, ids) if self._show(b).get("status") not in _CLOSED]

    def claim(self, issue_id: str, run: str) -> None:
        def plan(bean: dict[str, Any]) -> tuple[list[str], str | None]:
            issue = self._issue(bean)
            if issue.closed or issue.state in ("blocked", "parked", "done"):
                raise ClaimError(f"{issue_id} cannot be claimed (state {issue.state})")
            return self._state_flags(bean, "running"), None

        self._edit(issue_id, plan)

    def set_state(self, issue_id: str, state: State) -> None:
        self._edit(issue_id, lambda bean: (self._state_flags(bean, state), None))

    def comment(self, issue_id: str, body: str) -> None:
        entry = f"### {now_iso()} · {self._name()}\n{_escape(body)}"

        def plan(bean: dict[str, Any]) -> tuple[list[str], str | None]:
            text = str(bean.get("body") or "").strip("\n")
            sep = "\n\n" if _LOG.search(text) else "\n\n## Log\n\n"
            return [], f"{text}{sep}{entry}\n" if text else f"## Log\n\n{entry}\n"

        self._edit(issue_id, plan)

    def comments(self, issue_id: str) -> list[Comment]:
        return parse_log(split_body(str(self._show(issue_id).get("body") or ""))[1])

    def block(self, issue_id: str, reason: str) -> None:
        self.set_state(issue_id, "blocked")
        self.comment(issue_id, reason)

    def close(self, issue_id: str, comment: str | None = None) -> None:
        if comment is not None:
            self.comment(issue_id, comment)
        self._edit(
            issue_id,
            lambda bean: ([*self._state_flags(bean, "done"), "--status", "completed"], None),
        )

    def reopen(self, issue_id: str) -> None:
        self._edit(issue_id, lambda bean: (["--status", "todo"], None))

    def set_title(self, issue_id: str, title: str) -> None:
        self._edit(issue_id, lambda bean: (["--title", title.rstrip()], None))

    def add_label(self, issue_id: str, name: str, description: str = "") -> None:
        self._edit(issue_id, lambda bean: (["--tag", name], None))

    def _create(self, title: str, body: str, *extra: str) -> str:
        title = title.rstrip()  # a trailing space fails a repo's docs format check
        made = self._beans("create", "--json", "--body", "-", *extra, "--", title, stdin=body)
        return str(made["bean"]["id"])

    def create(self, title: str, body: str, labels: Sequence[str] = ()) -> str:
        return self._create(title, body, "--type", "epic")

    def create_child(
        self, parent: str, title: str, body: str, blocked_by: Sequence[str] = ()
    ) -> str:
        for blocker in blocked_by:
            self._show(blocker)
        kids = self._kids(parent)
        if kids:  # strictly after the newest sibling, see the module docstring
            newest = max(str(b["created_at"]) for b in kids)
            for _ in range(30):
                if now_iso() > newest:
                    break
                time.sleep(0.1)
        flags = ["--type", "task", "--parent", self._id(parent)]
        for blocker in blocked_by:
            flags += ["--blocked-by", blocker]
        return self._create(title, body, *flags)

    def set_body(self, issue_id: str, body: str) -> None:
        if _LOG.search(body):
            raise TrackerError("a body cannot hold a line `## Log`: beans keeps comments there")

        def plan(bean: dict[str, Any]) -> tuple[list[str], str | None]:
            log = split_body(str(bean.get("body") or ""))[1]
            text = body.strip("\n")
            return [], f"{text}\n\n## Log\n\n{log}\n" if log else f"{text}\n"

        self._edit(issue_id, plan)

    def find_open(self, text: str) -> list[Issue]:
        beans = self._beans("list", "--no-status", "completed", "--no-status", "scrapped",
                            "--full", "--json") or []  # fmt: skip
        return [i for i in (self._issue(b) for b in beans) if text in i.body]

    def _open_with_state(self, state: State) -> list[Issue]:
        beans = (
            self._beans(
                "list", "--tag", label_of(state), "--no-status", "completed",
                "--no-status", "scrapped", "--full", "--json",
            )
            or []
        )  # fmt: skip
        return sorted((self._issue(b) for b in beans), key=lambda i: id_sort_key(i.id))
