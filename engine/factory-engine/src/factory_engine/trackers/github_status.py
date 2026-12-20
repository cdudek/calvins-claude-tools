"""GitHub's native issue statuses, and the one table that says which status each factory
situation gets. The labels stay the source of truth; a status is a view of them.

GitHub's statuses are a public preview with a fixed set per repository: Draft, Backlog, Todo,
In progress, In review, Done, Not planned, Duplicate. Setting one closes or reopens the issue
when its category calls for it.

| Situation                                                      | Status        |
| -------------------------------------------------------------- | ------------- |
| follow-up issue                                                | Backlog       |
| an approved run waiting to start (`factory:ready`, or          | Todo          |
| `factory:queued` from `go --no-start`), and its milestones     |               |
| not reached yet; an open question; a check                     |               |
| running, parked, blocked; a milestone merged but not released  | In progress   |
| the release PR is open and waits for the owner                 | In review     |
| closed (release merged, question answered, check verified)     | Done          |
| a question replaced or superseded                              | Not planned   |
| the release PR closed unmerged, the run dropped                | In progress   |
"""

from __future__ import annotations

from typing import Final

from .port import State, Status

# What an OPEN issue in each factory state shows. A closed issue is always `done`.
STATE_STATUS: Final[dict[State, Status]] = {
    "ready": "todo",
    "queued": "todo",  # approved, waiting for the owner to start it (`factory go --no-start`)
    "running": "in_progress",
    "blocked": "in_progress",
    "parked": "in_progress",
    "done": "in_progress",  # merged into the run, not released yet
}


def status_for(kind: str, state: State | None, closed: bool) -> Status | None:
    """The status an issue of this `kind` (run, milestone, question, followup, check) should
    show from its labels and open/closed state; None when the labels say nothing."""
    if closed:
        return "done"
    if kind == "followup":
        return "backlog"
    if kind == "question" or state is None:
        return "todo"  # an approved run, a milestone not reached yet: Todo, never Backlog
    return STATE_STATUS.get(state)


# GraphQL ------------------------------------------------------------------------------

STATUSES_QUERY: Final = (
    "query($owner:String!,$name:String!){repository(owner:$owner,name:$name)"
    "{planningStatuses(first:20){nodes{id name category{key name state stateReason}}}}}"
)
ISSUE_QUERY: Final = (
    "query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name)"
    "{issue(number:$number){id status{name}}}}"
)
SET_MUTATION: Final = (
    "mutation($issue:ID!,$status:ID!){setIssueStatus(input:{issueId:$issue,statusId:$status})"
    "{issue{number}}}"
)
