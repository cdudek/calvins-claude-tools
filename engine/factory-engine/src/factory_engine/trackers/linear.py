"""Linear adapter (the default tracker): GraphQL over urllib, no SDK.

- Auth: the API key comes from the environment variable named in config (default
  LINEAR_API_KEY) and goes out as the `Authorization` header. It is never read from a file,
  never logged and never part of an exception message (server text is scrubbed of it too).
- Milestones are sub-issues (`parentId`), blockers are issue relations of type `blocks`,
  state labels are Linear labels named `factory:<state>`, created on demand in the team.
- Ids are Linear identifiers such as `ENG-12`; writes resolve them to the issue UUID first.
- Lists are read one page deep (250 children and comments, 100 relations and ready issues).
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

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

ENDPOINT: Final = "https://api.linear.app/graphql"
ORIGIN: Final = "factory"  # on every issue the factory creates, so the owner knows whose it is
QUESTION: Final = "factory:question"
STATUS_MARK: Final = "<!-- factory:status -->"
CLOSED_TYPES: Final = ("completed", "canceled")

# One request out, (status, body) back. Tests pass a fake; production uses urllib.
Post = Callable[[urllib.request.Request], tuple[int, bytes]]


class MissingKeyError(TrackerError):
    """The API key variable is unset. The message carries the one-line fix."""


def _urllib_post(request: urllib.request.Request) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return int(response.status), bytes(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except urllib.error.URLError as exc:
        raise TrackerError(f"Linear is unreachable: {exc.reason}") from None


_ISSUE = (
    "id identifier title description url state { type } "
    "labels { nodes { id name } } parent { identifier } team { id }"
)


class LinearTracker(Tracker):
    def __init__(
        self,
        team: str,
        api_key_env: str = "LINEAR_API_KEY",
        *,
        env: Mapping[str, str] | None = None,
        post: Post | None = None,
    ) -> None:
        key = (os.environ if env is None else env).get(api_key_env, "").strip()
        if not key:
            raise MissingKeyError(
                f"Linear API key missing: the environment variable {api_key_env} is not set. "
                f"Fix: export {api_key_env}=<your Linear personal API key> "
                "(Linear > Settings > Security & access > Personal API keys)"
            )
        self._key = key
        self._key_env = api_key_env
        self._team = team
        self._post = post or _urllib_post
        self._team_id: str | None = None
        self._label_ids: dict[str, str] = {}

    # transport -------------------------------------------------------------------------

    def _scrub(self, text: str) -> str:
        return text.replace(self._key, "[redacted]")

    def _gql(self, query: str, variables: Mapping[str, Any] | None = None) -> dict[str, Any]:
        body = json.dumps({"query": query, "variables": dict(variables or {})}).encode()
        request = urllib.request.Request(
            ENDPOINT,
            data=body,
            method="POST",
            headers={"Content-Type": "application/json", "Authorization": self._key},
        )
        status, raw = self._post(request)
        try:
            payload = json.loads(raw)
        except ValueError:
            raise TrackerError(f"Linear answered HTTP {status} with no JSON") from None
        errors = payload.get("errors") if isinstance(payload, dict) else None
        if errors or status >= 400:
            messages = "; ".join(
                str(e.get("message", e)) if isinstance(e, dict) else str(e) for e in errors or []
            )
            text = self._scrub(messages or f"HTTP {status}")
            if status in (401, 403):
                text += f" (Linear rejected the key; check the value of {self._key_env})"
            raise _GraphQLError(f"Linear request failed (HTTP {status}): {text}", text)
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise TrackerError("Linear answered without data")
        return data

    def _mutate(self, query: str, variables: Mapping[str, Any]) -> dict[str, Any]:
        data = self._gql(query, variables)
        for field in data.values():
            if isinstance(field, dict) and field.get("success") is False:
                raise TrackerError("Linear refused the change (success: false)")
        return data

    # lookups ---------------------------------------------------------------------------

    def _node(self, issue_id: str, fields: str = _ISSUE) -> dict[str, Any]:
        try:
            data = self._gql(
                f"query($id: String!) {{ issue(id: $id) {{ {fields} }} }}", {"id": issue_id}
            )
        except _GraphQLError as exc:
            if "not found" in exc.detail.lower():
                raise IssueNotFound(f"no Linear issue {issue_id}") from None
            raise
        node = data.get("issue")
        if not isinstance(node, dict):
            raise IssueNotFound(f"no Linear issue {issue_id}")
        return node

    def _team_uuid(self) -> str:
        if self._team_id is None:
            data = self._gql(
                "query($key: String!) { teams(filter: { key: { eq: $key } }) { nodes { id } } }",
                {"key": self._team},
            )
            nodes = data["teams"]["nodes"]
            if not nodes:
                raise TrackerError(f"Linear team `{self._team}` not found; check tracker.team")
            self._team_id = str(nodes[0]["id"])
        return self._team_id

    def _label_id(self, name: str) -> str:
        if name not in self._label_ids:
            team_id = self._team_uuid()
            found = self._gql(
                "query($name: String!) { issueLabels(first: 50, filter: { name: { eq: $name } }) "
                "{ nodes { id team { id } } } }",
                {"name": name},
            )["issueLabels"]["nodes"]
            ours = [n for n in found if (n.get("team") or {}).get("id") in (team_id, None)]
            if ours:
                self._label_ids[name] = str(ours[0]["id"])
            else:
                made = self._mutate(
                    "mutation($input: IssueLabelCreateInput!) "
                    "{ issueLabelCreate(input: $input) { success issueLabel { id } } }",
                    {"input": {"name": name, "teamId": team_id}},
                )
                self._label_ids[name] = str(made["issueLabelCreate"]["issueLabel"]["id"])
        return self._label_ids[name]

    @staticmethod
    def _issue(node: Mapping[str, Any]) -> Issue:
        labels = tuple(str(label["name"]) for label in node["labels"]["nodes"])
        return Issue(
            id=str(node["identifier"]),
            title=str(node["title"]),
            body=str(node.get("description") or ""),
            state=state_of(labels),
            closed=node["state"]["type"] in CLOSED_TYPES,
            labels=labels,
            url=str(node.get("url") or ""),
        )

    def _update(self, issue_uuid: str, **fields: Any) -> None:
        self._mutate(
            "mutation($id: String!, $input: IssueUpdateInput!) "
            "{ issueUpdate(id: $id, input: $input) { success } }",
            {"id": issue_uuid, "input": fields},
        )

    def _label_ids_with(self, node: Mapping[str, Any], state: State) -> list[str]:
        keep = [
            str(label["id"])
            for label in node["labels"]["nodes"]
            if str(label["name"]) not in STATE_LABELS
        ]
        return [*keep, self._label_id(label_of(state))]

    # port ------------------------------------------------------------------------------

    def get(self, issue_id: str) -> Issue:
        return self._issue(self._node(issue_id))

    def children(self, issue_id: str) -> list[str]:
        node = self._node(
            issue_id,
            "children(first: 250) { nodes { identifier createdAt labels { nodes { name } } } }",
        )["children"]["nodes"]
        node = [n for n in node if QUESTION not in _names(n)]  # a question is not a milestone
        node.sort(key=lambda n: (n["createdAt"], id_sort_key(n["identifier"])))
        return [str(n["identifier"]) for n in node]

    def parent(self, issue_id: str) -> str | None:
        parent = self._node(issue_id, "parent { identifier }").get("parent")
        return str(parent["identifier"]) if parent else None

    def blockers(self, issue_id: str) -> list[str]:
        relations = self._node(
            issue_id,
            "inverseRelations(first: 100) { nodes { type issue { identifier state { type } } } }",
        )["inverseRelations"]["nodes"]
        return [
            str(r["issue"]["identifier"])
            for r in relations
            if r["type"] == "blocks" and r["issue"]["state"]["type"] not in CLOSED_TYPES
        ]

    def claim(self, issue_id: str, run: str) -> None:
        issue = self.get(issue_id)
        if issue.closed or issue.state in ("blocked", "parked", "done"):
            raise ClaimError(f"{issue_id} cannot be claimed (state {issue.state})")
        if issue.state != "running":
            self.set_state(issue_id, "running")

    def set_state(self, issue_id: str, state: State) -> None:
        node = self._node(issue_id)
        self._update(node["id"], labelIds=self._label_ids_with(node, state))

    def comment(self, issue_id: str, body: str) -> None:
        node = self._node(issue_id, "id")
        self._mutate(
            "mutation($input: CommentCreateInput!) { commentCreate(input: $input) { success } }",
            {"input": {"issueId": node["id"], "body": body}},
        )

    def comments(self, issue_id: str) -> list[Comment]:
        nodes = self._node(
            issue_id,
            "comments(first: 250) { nodes { body createdAt "
            "user { email name } botActor { name } } }",
        )["comments"]["nodes"]
        nodes.sort(key=lambda n: n["createdAt"])
        return [Comment(_author(n), str(n["createdAt"]), str(n["body"])) for n in nodes]

    def block(self, issue_id: str, reason: str) -> None:
        self.set_state(issue_id, "blocked")
        self.comment(issue_id, reason)

    def _completed_state(self, node: Mapping[str, Any]) -> str:
        states = self._gql(
            "query($id: String!) { team(id: $id) { states { nodes { id type position } } } }",
            {"id": node["team"]["id"]},
        )["team"]["states"]["nodes"]
        done = sorted((s for s in states if s["type"] == "completed"), key=lambda s: s["position"])
        if not done:
            raise TrackerError("the Linear team has no workflow state of type completed")
        return str(done[0]["id"])

    def close(self, issue_id: str, comment: str | None = None) -> None:
        if comment is not None:
            self.comment(issue_id, comment)
        node = self._node(issue_id)
        self._update(
            node["id"],
            stateId=self._completed_state(node),
            labelIds=self._label_ids_with(node, "done"),
        )

    def reopen(self, issue_id: str) -> None:
        node = self._node(issue_id)
        states = self._gql(
            "query($id: String!) { team(id: $id) { states { nodes { id type position } } } }",
            {"id": node["team"]["id"]},
        )["team"]["states"]["nodes"]
        todo = sorted((s for s in states if s["type"] == "unstarted"), key=lambda s: s["position"])
        if not todo:
            raise TrackerError("the Linear team has no workflow state of type unstarted")
        self._update(node["id"], stateId=todo[0]["id"])

    def set_title(self, issue_id: str, title: str) -> None:
        self._update(self._node(issue_id, "id")["id"], title=title)

    def add_label(self, issue_id: str, name: str, description: str = "") -> None:
        node = self._node(issue_id)
        have = [str(label["id"]) for label in node["labels"]["nodes"]]
        if (new := self._label_id(name)) not in have:
            self._update(node["id"], labelIds=[*have, new])

    def create(self, title: str, body: str, labels: Sequence[str] = ()) -> str:
        return self._create(self._fields(title, body, labels))

    def _fields(self, title: str, body: str, labels: Sequence[str]) -> dict[str, Any]:
        names = [ORIGIN, *labels]
        return {
            "teamId": self._team_uuid(),
            "title": title,
            "description": body,
            "labelIds": [self._label_id(n) for n in names],
        }

    def create_child(
        self, parent: str, title: str, body: str, blocked_by: Sequence[str] = ()
    ) -> str:
        parent_uuid = self._node(parent, "id")["id"]
        blocker_uuids = [self._node(b, "id")["id"] for b in blocked_by]
        new_id = self._create({**self._fields(title, body, ()), "parentId": parent_uuid})
        self._block(new_id, blocker_uuids)
        return new_id

    def link_child(self, issue_id: str, parent: str, blocked_by: Sequence[str]) -> None:
        has = self.blockers(issue_id)
        self._block(issue_id, [self._node(b, "id")["id"] for b in blocked_by if b not in has])

    def _block(self, new_id: str, blocker_uuids: Sequence[str]) -> None:
        if blocker_uuids:
            child_uuid = self._node(new_id, "id")["id"]
            for blocker in blocker_uuids:
                self._mutate(
                    "mutation($input: IssueRelationCreateInput!) "
                    "{ issueRelationCreate(input: $input) { success } }",
                    {"input": {"issueId": blocker, "relatedIssueId": child_uuid, "type": "blocks"}},
                )

    def ask(self, run_issue: str, title: str, body: str) -> str:
        """A question is a sub-issue of the run issue, so the owner sees it in the issue list."""
        parent_uuid = self._node(run_issue, "id")["id"]
        link = f"Run issue: {run_issue}"
        fields = self._fields(title, f"{body}\n\n{link}", [QUESTION])
        return self._create({**fields, "parentId": parent_uuid})

    def upsert_status(self, run_issue: str, body: str) -> None:
        """One comment on the run issue, found by its marker and edited in place."""
        text = f"{STATUS_MARK}\n{body}"
        rows = self._node(run_issue, "comments(first: 250) { nodes { id body } }")["comments"][
            "nodes"
        ]
        found = next((r for r in rows if str(r["body"]).startswith(STATUS_MARK)), None)
        if found is None:
            return self.comment(run_issue, text)
        self._mutate(
            "mutation($id: String!, $input: CommentUpdateInput!) "
            "{ commentUpdate(id: $id, input: $input) { success } }",
            {"id": found["id"], "input": {"body": text}},
        )

    def decided(self, run_issue: str, question_issue: str, body: str) -> None:
        if question_issue == run_issue:  # a question asked as a comment on the run issue
            return self.comment(run_issue, body)
        self.comment(question_issue, body)
        node = self._node(question_issue)  # the state only: the labels stay as they are
        self._update(node["id"], stateId=self._completed_state(node))

    def comments_since(
        self, since: str, issue_ids: Sequence[str] = ()
    ) -> list[tuple[str, Comment]]:
        """One query for the whole workspace (read one page deep); `issue_ids` only filters."""
        nodes = self._gql(
            "query($since: DateTimeOrDuration!) { comments(first: 250, filter: "
            "{ createdAt: { gte: $since } }) { nodes { body createdAt "
            "user { email name } botActor { name } issue { identifier } } } }",
            {"since": since},
        )["comments"]["nodes"]
        rows = [n for n in nodes if n.get("issue") and n["createdAt"] >= since]
        rows.sort(key=lambda n: n["createdAt"])
        return [
            (
                str(n["issue"]["identifier"]),
                Comment(_author(n), str(n["createdAt"]), str(n["body"])),
            )
            for n in rows
            if not issue_ids or n["issue"]["identifier"] in issue_ids
        ]

    def _create(self, fields: Mapping[str, Any]) -> str:
        made = self._mutate(
            "mutation($input: IssueCreateInput!) "
            "{ issueCreate(input: $input) { success issue { identifier } } }",
            {"input": dict(fields)},
        )
        return str(made["issueCreate"]["issue"]["identifier"])

    def set_body(self, issue_id: str, body: str) -> None:
        self._update(self._node(issue_id, "id")["id"], description=body)

    def find_open(self, text: str) -> list[Issue]:
        data = self._gql(
            "query($team: ID!, $text: String!) { issues(first: 20, filter: "
            "{ team: { id: { eq: $team } }, description: { contains: $text }, "
            f"state: {{ type: {{ nin: {json.dumps(list(CLOSED_TYPES))} }} }} }}) "
            f"{{ nodes {{ {_ISSUE} }} }} }}",
            {"team": self._team_uuid(), "text": text},
        )
        return [i for i in map(self._issue, data["issues"]["nodes"]) if text in i.body]

    def _open_with_state(self, state: State) -> list[Issue]:
        data = self._gql(
            "query($team: ID!, $label: String!) { issues(first: 100, filter: "
            "{ team: { id: { eq: $team } }, labels: { name: { eq: $label } }, "
            f"state: {{ type: {{ nin: {json.dumps(list(CLOSED_TYPES))} }} }} }}) "
            f"{{ nodes {{ {_ISSUE} }} }} }}",
            {"team": self._team_uuid(), "label": label_of(state)},
        )
        issues = [self._issue(n) for n in data["issues"]["nodes"]]
        return sorted(issues, key=lambda i: id_sort_key(i.id))


def _names(node: Mapping[str, Any]) -> list[str]:
    return [str(label["name"]) for label in node["labels"]["nodes"]]


def _author(node: Mapping[str, Any]) -> str:
    """The email of the user (stable, what the owner check compares), else name, else bot."""
    user = node.get("user") or {}
    bot = node.get("botActor") or {}
    return str(user.get("email") or user.get("name") or bot.get("name") or "unknown")


class _GraphQLError(TrackerError):
    def __init__(self, message: str, detail: str) -> None:
        super().__init__(message)
        self.detail = detail
