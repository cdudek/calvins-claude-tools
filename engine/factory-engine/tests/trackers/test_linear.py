"""Linear adapter against a scripted transport: request shape, parsing, the key rules."""

from __future__ import annotations

import json
import logging
import urllib.request
from typing import Any

import pytest

from factory_engine.trackers.linear import ENDPOINT, LinearTracker, MissingKeyError
from factory_engine.trackers.port import ClaimError, IssueNotFound, TrackerError

KEY = "lin_api_SECRET0123456789"


class Scripted:
    """Answers the n-th request with the n-th reply and records every request."""

    def __init__(self, *replies: tuple[int, dict[str, Any]]) -> None:
        self.replies = list(replies)
        self.requests: list[urllib.request.Request] = []
        self.payloads: list[dict[str, Any]] = []

    def __call__(self, request: urllib.request.Request) -> tuple[int, bytes]:
        assert isinstance(request.data, bytes)
        self.requests.append(request)
        self.payloads.append(json.loads(request.data))
        status, body = self.replies.pop(0)
        return status, json.dumps(body).encode()

    def query(self, n: int) -> str:
        return str(self.payloads[n]["query"])

    def variables(self, n: int) -> dict[str, Any]:
        return dict(self.payloads[n]["variables"])


def ok(**data: Any) -> tuple[int, dict[str, Any]]:
    return 200, {"data": data}


def tracker(*replies: tuple[int, dict[str, Any]]) -> tuple[LinearTracker, Scripted]:
    script = Scripted(*replies)
    return LinearTracker("ENG", env={"LINEAR_API_KEY": KEY}, post=script), script


def node(identifier: str = "ENG-1", labels: tuple[str, ...] = (), state: str = "unstarted") -> dict:
    return {
        "id": f"uuid-{identifier}",
        "identifier": identifier,
        "title": "T",
        "description": "B",
        "url": f"https://linear.app/x/issue/{identifier}",
        "state": {"type": state},
        "labels": {"nodes": [{"id": f"l-{n}", "name": n} for n in labels]},
        "parent": None,
        "team": {"id": "team-uuid"},
    }


def test_get_parses_issue_and_sends_the_documented_request() -> None:
    t, script = tracker(ok(issue=node("ENG-7", ("bug", "factory:running"), "started")))
    issue = t.get("ENG-7")
    assert (issue.id, issue.title, issue.body, issue.state, issue.closed) == (
        "ENG-7",
        "T",
        "B",
        "running",
        False,
    )
    assert issue.labels == ("bug", "factory:running")
    request = script.requests[0]
    assert request.full_url == ENDPOINT
    assert request.get_method() == "POST"
    assert request.get_header("Authorization") == KEY
    assert request.get_header("Content-type") == "application/json"
    assert script.variables(0) == {"id": "ENG-7"}
    assert "issue(id: $id)" in script.query(0)


@pytest.mark.parametrize(
    "kind, closed", [("completed", True), ("canceled", True), ("started", False)]
)
def test_closed_follows_the_workflow_state_type(kind: str, closed: bool) -> None:
    t, _ = tracker(ok(issue=node(state=kind)))
    assert t.get("ENG-1").closed is closed


def test_unknown_issue_is_not_found_both_ways() -> None:
    t, _ = tracker(ok(issue=None), (200, {"errors": [{"message": "Entity not found: Issue"}]}))
    with pytest.raises(IssueNotFound):
        t.get("ENG-9")
    with pytest.raises(IssueNotFound):
        t.get("ENG-9")


def test_set_state_creates_the_label_on_demand_and_replaces_factory_labels() -> None:
    t, script = tracker(
        ok(issue=node("ENG-1", ("bug", "factory:ready"))),  # _node
        ok(teams={"nodes": [{"id": "team-uuid"}]}),
        ok(issueLabels={"nodes": []}),  # factory:blocked does not exist yet
        ok(issueLabelCreate={"success": True, "issueLabel": {"id": "l-new"}}),
        ok(issueUpdate={"success": True}),
    )
    t.set_state("ENG-1", "blocked")
    assert script.variables(3)["input"] == {"name": "factory:blocked", "teamId": "team-uuid"}
    assert script.variables(4) == {
        "id": "uuid-ENG-1",
        "input": {"labelIds": ["l-bug", "l-new"]},  # factory:ready dropped, bug kept
    }


def test_set_state_reuses_an_existing_team_or_workspace_label() -> None:
    t, script = tracker(
        ok(issue=node("ENG-1")),
        ok(teams={"nodes": [{"id": "team-uuid"}]}),
        ok(
            issueLabels={
                "nodes": [{"id": "other", "team": {"id": "elsewhere"}}, {"id": "ws", "team": None}]
            }
        ),
        ok(issueUpdate={"success": True}),
    )
    t.set_state("ENG-1", "ready")
    assert script.variables(3)["input"] == {"labelIds": ["ws"]}


def test_blockers_are_open_issues_that_block_this_one() -> None:
    relations = {
        "inverseRelations": {
            "nodes": [
                {"type": "blocks", "issue": {"identifier": "ENG-2", "state": {"type": "started"}}},
                {
                    "type": "blocks",
                    "issue": {"identifier": "ENG-3", "state": {"type": "completed"}},
                },
                {"type": "related", "issue": {"identifier": "ENG-4", "state": {"type": "started"}}},
            ]
        }
    }
    t, script = tracker(ok(issue=relations))
    assert t.blockers("ENG-5") == ["ENG-2"]
    assert "inverseRelations" in script.query(0)


def test_children_in_creation_order_and_parent() -> None:
    no_labels = {"labels": {"nodes": []}}
    kids = {
        "children": {
            "nodes": [
                {"identifier": "ENG-10", "createdAt": "2026-01-02T00:00:00Z", **no_labels},
                {"identifier": "ENG-9", "createdAt": "2026-01-01T00:00:00Z", **no_labels},
                {
                    "identifier": "ENG-11",
                    "createdAt": "2026-01-03T00:00:00Z",
                    "labels": {"nodes": [{"name": "factory:question"}]},
                },  # a question, not a milestone
            ]
        }
    }
    t, _ = tracker(
        ok(issue=kids), ok(issue={"parent": {"identifier": "ENG-1"}}), ok(issue={"parent": None})
    )
    assert t.children("ENG-1") == ["ENG-9", "ENG-10"]
    assert t.parent("ENG-9") == "ENG-1"
    assert t.parent("ENG-1") is None


def test_create_child_sets_parent_id_and_blocks_relations() -> None:
    t, script = tracker(
        ok(issue={"id": "uuid-parent"}),
        ok(issue={"id": "uuid-blocker"}),
        ok(teams={"nodes": [{"id": "team-uuid"}]}),
        ok(issueLabels={"nodes": [{"id": "l-factory", "team": None}]}),
        ok(issueCreate={"success": True, "issue": {"identifier": "ENG-12"}}),
        ok(issue={"id": "uuid-child"}),
        ok(issueRelationCreate={"success": True}),
    )
    assert t.create_child("ENG-1", "M2", "body", blocked_by=["ENG-11"]) == "ENG-12"
    assert script.variables(4)["input"] == {
        "teamId": "team-uuid",
        "title": "M2",
        "description": "body",
        "labelIds": ["l-factory"],
        "parentId": "uuid-parent",
    }
    assert script.variables(6)["input"] == {
        "issueId": "uuid-blocker",  # the blocker is the source of a `blocks` relation
        "relatedIssueId": "uuid-child",
        "type": "blocks",
    }


def test_comments_carry_the_author_email_oldest_first() -> None:
    nodes = [
        {
            "body": "later",
            "createdAt": "2026-01-02T00:00:00Z",
            "user": {"email": "o@x.dev", "name": "O"},
        },
        {
            "body": "first",
            "createdAt": "2026-01-01T00:00:00Z",
            "user": {"email": None, "name": "N"},
        },
        {
            "body": "bot",
            "createdAt": "2026-01-03T00:00:00Z",
            "user": None,
            "botActor": {"name": "CI"},
        },
    ]
    t, _ = tracker(ok(issue={"comments": {"nodes": nodes}}))
    got = t.comments("ENG-1")
    assert [(c.author, c.body) for c in got] == [
        ("N", "first"),
        ("o@x.dev", "later"),
        ("CI", "bot"),
    ]
    assert got[0].at == "2026-01-01T00:00:00Z"


def test_claim_refuses_a_blocked_issue_and_skips_the_write_when_already_running() -> None:
    t, script = tracker(ok(issue=node(labels=("factory:blocked",))))
    with pytest.raises(ClaimError):
        t.claim("ENG-1", "run-1")
    assert len(script.requests) == 1
    t, script = tracker(ok(issue=node(labels=("factory:running",))))
    t.claim("ENG-1", "run-1")
    assert len(script.requests) == 1


def test_close_moves_to_the_completed_state_with_the_done_label() -> None:
    t, script = tracker(
        ok(issue=node("ENG-1", ("bug",))),
        ok(
            team={
                "states": {
                    "nodes": [
                        {"id": "s-late", "type": "completed", "position": 5},
                        {"id": "s-todo", "type": "unstarted", "position": 0},
                        {"id": "s-done", "type": "completed", "position": 2},
                    ]
                }
            }
        ),
        ok(teams={"nodes": [{"id": "team-uuid"}]}),
        ok(issueLabels={"nodes": [{"id": "l-done", "team": None}]}),
        ok(issueUpdate={"success": True}),
    )
    t.close("ENG-1")
    assert script.variables(4) == {
        "id": "uuid-ENG-1",
        "input": {"stateId": "s-done", "labelIds": ["l-bug", "l-done"]},
    }


def test_reopen_moves_to_the_first_unstarted_state_and_keeps_the_labels() -> None:
    t, script = tracker(
        ok(issue=node("ENG-1", ("bug",), state="completed")),
        ok(
            team={
                "states": {
                    "nodes": [
                        {"id": "s-done", "type": "completed", "position": 2},
                        {"id": "s-late", "type": "unstarted", "position": 4},
                        {"id": "s-todo", "type": "unstarted", "position": 1},
                    ]
                }
            }
        ),
        ok(issueUpdate={"success": True}),
    )
    t.reopen("ENG-1")
    assert script.variables(2) == {"id": "uuid-ENG-1", "input": {"stateId": "s-todo"}}


def test_list_ready_filters_by_team_label_and_open_state_then_drops_blocked() -> None:
    t, script = tracker(
        ok(teams={"nodes": [{"id": "team-uuid"}]}),
        ok(
            issues={
                "nodes": [node("ENG-10", ("factory:ready",)), node("ENG-9", ("factory:ready",))]
            }
        ),
        ok(issue={"inverseRelations": {"nodes": []}}),
        ok(
            issue={
                "inverseRelations": {
                    "nodes": [
                        {
                            "type": "blocks",
                            "issue": {"identifier": "ENG-1", "state": {"type": "started"}},
                        }
                    ]
                }
            }
        ),
    )
    assert [i.id for i in t.list_ready()] == ["ENG-9"]
    assert script.variables(1) == {"team": "team-uuid", "label": "factory:ready"}
    assert '"completed", "canceled"' in script.query(1)


# the key ----------------------------------------------------------------------------------


def test_missing_key_names_the_variable_and_the_fix() -> None:
    with pytest.raises(MissingKeyError) as raised:
        LinearTracker("ENG", env={})
    message = str(raised.value)
    assert "LINEAR_API_KEY" in message
    assert "export LINEAR_API_KEY=" in message
    with pytest.raises(MissingKeyError, match="MY_KEY"):
        LinearTracker("ENG", api_key_env="MY_KEY", env={"LINEAR_API_KEY": KEY})
    with pytest.raises(MissingKeyError):
        LinearTracker("ENG", env={"LINEAR_API_KEY": "   "})


def test_the_key_never_leaves_through_an_exception_repr_or_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    hostile = f"bad token {KEY} rejected"
    t, script = tracker(
        (401, {"errors": [{"message": hostile}]}),
        (200, {"errors": [{"message": f"echo {KEY}"}]}),
        (500, {"oops": True}),
    )
    seen: list[str] = []
    for call in (lambda: t.get("ENG-1"), lambda: t.get("ENG-1"), lambda: t.get("ENG-1")):
        with pytest.raises(TrackerError) as raised:
            call()
        seen += [str(raised.value), repr(raised.value), repr(raised.value.__cause__)]
    seen += [repr(t), caplog.text]
    assert all(KEY not in text for text in seen)
    assert "[redacted]" in seen[0]
    assert "LINEAR_API_KEY" in seen[0]  # the hint names the variable, not the value
    assert KEY not in json.dumps(script.payloads)  # and never rides in the request body either


def test_network_failure_is_a_tracker_error_without_the_key() -> None:
    def boom(request: urllib.request.Request) -> tuple[int, bytes]:
        raise TrackerError("Linear is unreachable: timed out")

    t = LinearTracker("ENG", env={"LINEAR_API_KEY": KEY}, post=boom)
    with pytest.raises(TrackerError, match="unreachable") as raised:
        t.get("ENG-1")
    assert KEY not in str(raised.value)


def test_find_open_filters_by_team_description_and_open_state() -> None:
    hit = {**node("ENG-4"), "description": "x\nfuzz-fingerprint: ab12"}
    t, script = tracker(ok(teams={"nodes": [{"id": "team-uuid"}]}), ok(issues={"nodes": [hit]}))
    assert [i.id for i in t.find_open("fuzz-fingerprint: ab12")] == ["ENG-4"]
    assert script.variables(1) == {"team": "team-uuid", "text": "fuzz-fingerprint: ab12"}
    assert "description: { contains: $text }" in script.query(1)
