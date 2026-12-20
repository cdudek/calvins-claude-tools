"""GitHub adapter against a fake `gh`: argv shape and response parsing."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import Any

import pytest

from factory_engine.trackers._cli import RunResult
from factory_engine.trackers.github import GitHubTracker
from factory_engine.trackers.port import ClaimError, IssueNotFound, TrackerError


class FakeGh:
    """Routes each call to the first (command prefix after `gh`, reply) pair and records it."""

    def __init__(self, *routes: tuple[str, RunResult | Callable[[], RunResult]]) -> None:
        self.routes = list(routes)
        self.calls: list[tuple[list[str], str | None]] = []

    def __call__(self, argv: Sequence[str], stdin: str | None = None) -> RunResult:
        self.calls.append((list(argv), stdin))
        line = " ".join(argv)
        for needle, reply in self.routes:
            if line == f"gh {needle}" or line.startswith(f"gh {needle} "):
                return reply() if callable(reply) else reply
        raise AssertionError(f"unexpected call: {line}")

    def lines(self) -> list[str]:  # the status lookups are tested in test_github_status
        return [" ".join(a) for a, _ in self.calls if a[:3] != ["gh", "api", "graphql"]]


def out(data: Any) -> RunResult:
    return RunResult(0, data if isinstance(data, str) else json.dumps(data), "")


def issue_json(
    number: int = 7, labels: tuple[str, ...] = (), state: str = "OPEN"
) -> dict[str, Any]:
    return {
        "number": number,
        "title": "T",
        "body": "B",
        "state": state,
        "labels": [{"name": n} for n in labels],
        "url": f"https://github.com/o/r/issues/{number}",
    }


def tracker(
    *routes: tuple[str, RunResult | Callable[[], RunResult]],
) -> tuple[GitHubTracker, FakeGh]:
    gh = FakeGh(*routes, ("api graphql", RunResult(1, "", "no planningStatuses")))
    return GitHubTracker(gh, repo="o/r"), gh


def test_get_parses_and_names_the_repo() -> None:
    t, gh = tracker(("issue view 7", out(issue_json(7, ("factory:blocked", "bug")))))
    issue = t.get("7")
    assert (issue.id, issue.title, issue.body, issue.state, issue.closed) == (
        "7",
        "T",
        "B",
        "blocked",
        False,
    )
    assert gh.lines() == ["gh issue view 7 -R o/r --json number,title,body,state,labels,url"]


def test_closed_issue() -> None:
    t, _ = tracker(("issue view", out(issue_json(state="CLOSED"))))
    assert t.get("7").closed is True


def test_missing_issue_and_malformed_ids_are_not_found() -> None:
    t, gh = tracker(
        ("issue view", RunResult(1, "", "GraphQL: Could not resolve to an issue or pull request"))
    )
    with pytest.raises(IssueNotFound):
        t.get("999")
    with pytest.raises(IssueNotFound):
        t.get("--repo=evil")  # never reaches the CLI as a flag
    assert len(gh.calls) == 1


def test_other_failures_name_the_command_but_not_the_body() -> None:
    t, _ = tracker(("issue edit", RunResult(1, "", "HTTP 500: boom")))
    with pytest.raises(TrackerError, match=r"gh issue edit failed \(exit 1\): HTTP 500") as raised:
        t.set_body("7", "SECRET BODY")
    assert "SECRET BODY" not in str(raised.value)


def test_set_state_creates_the_label_and_swaps_factory_labels() -> None:
    t, gh = tracker(
        ("issue view", out(issue_json(7, ("bug", "factory:ready", "factory:parked")))),
        ("label create", out("")),
        ("issue edit", out("")),
    )
    t.set_state("7", "running")
    assert gh.lines() == [
        "gh issue view 7 -R o/r --json number,title,body,state,labels,url",
        "gh label create factory:running --force -R o/r",
        "gh issue edit 7 -R o/r --add-label factory:running "
        "--remove-label factory:ready,factory:parked",
    ]


def test_bodies_go_on_stdin_not_argv() -> None:
    t, gh = tracker(("issue comment", out("")), ("issue edit", out("")))
    t.comment("7", "a long\nmultiline comment")
    t.set_body("7", "new body")
    assert gh.calls[0] == (
        ["gh", "issue", "comment", "7", "-R", "o/r", "--body-file", "-"],
        "a long\nmultiline comment",
    )
    assert gh.calls[1][1] == "new body"
    assert not any("multiline" in a or "new body" in a for argv, _ in gh.calls for a in argv)


def test_comments_carry_the_login_oldest_first() -> None:
    rows = [
        {"author": {"login": "bob"}, "createdAt": "2026-01-02T00:00:00Z", "body": "two"},
        {"author": {"login": "alice"}, "createdAt": "2026-01-01T00:00:00Z", "body": "one"},
        {"author": None, "createdAt": "2026-01-03T00:00:00Z", "body": "ghost"},
    ]
    t, _ = tracker(("issue view 7 -R o/r --json comments", out({"comments": rows})))
    assert [(c.author, c.body) for c in t.comments("7")] == [
        ("alice", "one"),
        ("bob", "two"),
        ("unknown", "ghost"),
    ]


def test_create_returns_the_number_from_the_url() -> None:
    t, gh = tracker(
        ("label create", out("")), ("issue create", out("https://github.com/o/r/issues/42\n"))
    )
    assert t.create("Title", "Body") == "42"
    assert gh.calls[0][0] == ["gh", "label", "create", "factory", "--force", "-R", "o/r"]
    assert gh.calls[1] == (
        ["gh", "issue", "create", "-R", "o/r", "--title", "Title", "--body-file", "-",
         "--label", "factory"],
        "Body",
    )  # fmt: skip


def test_create_child_links_the_sub_issue_and_blockers_by_database_id() -> None:
    # parent #1, blocker #3, new child #9
    t, gh = tracker(
        ("api repos/o/r/issues/3", out({"id": 3003})),
        ("api repos/o/r/issues/9", out({"id": 9009})),
        ("label create", out("")),
        ("issue create", out("https://github.com/o/r/issues/9")),
        ("api repos/o/r/issues/1/sub_issues", out(issue_json(9))),
        ("api repos/o/r/issues/9/dependencies/blocked_by", out(issue_json(3))),
    )
    assert t.create_child("1", "M2", "body", blocked_by=["3"]) == "9"
    lines = gh.lines()
    assert "gh api repos/o/r/issues/1/sub_issues --method POST -F sub_issue_id=9009" in lines
    assert (
        "gh api repos/o/r/issues/9/dependencies/blocked_by --method POST -F issue_id=3003" in lines
    )
    # the blocker is resolved before anything is created
    assert lines.index("gh api repos/o/r/issues/3") < lines.index(
        "gh issue create -R o/r --title M2 --body-file - --label factory"
    )


def test_children_parent_blockers() -> None:
    closed = {**issue_json(2), "state": "closed"}
    t, _ = tracker(
        ("api repos/o/r/issues/1/sub_issues?per_page=100", out([issue_json(4), issue_json(5)])),
        ("api repos/o/r/issues/4/parent", out(issue_json(1))),
        (
            "api repos/o/r/issues/5/dependencies/blocked_by?per_page=100",
            out([{**issue_json(4), "state": "open"}, closed]),
        ),
    )
    assert t.children("1") == ["4", "5"]
    assert t.parent("4") == "1"
    assert t.blockers("5") == ["4"]


def test_parent_of_a_top_level_issue_is_none_and_of_a_missing_one_raises() -> None:
    not_found = RunResult(1, "", "gh: Not Found (HTTP 404)")
    t, _ = tracker(
        ("api repos/o/r/issues/1/parent", not_found),
        ("issue view 1", out(issue_json(1))),
        ("api repos/o/r/issues/2/parent", not_found),
        ("issue view 2", RunResult(1, "", "Could not resolve to an issue")),
    )
    assert t.parent("1") is None
    with pytest.raises(IssueNotFound):
        t.parent("2")


def test_claim_refuses_parked_and_skips_the_write_when_running() -> None:
    t, gh = tracker(("issue view", out(issue_json(labels=("factory:parked",)))))
    with pytest.raises(ClaimError):
        t.claim("7", "run-1")
    t, gh = tracker(("issue view", out(issue_json(labels=("factory:running",)))))
    t.claim("7", "run-1")
    assert len(gh.calls) == 1


def test_close_comments_labels_done_and_closes() -> None:
    t, gh = tracker(
        ("issue comment", out("")),
        ("issue view", out(issue_json())),
        ("label create", out("")),
        ("issue edit", out("")),
        ("issue close", out("")),
    )
    t.close("7", "shipped")
    assert [line.split(" -R")[0] for line in gh.lines()] == [
        "gh issue comment 7",
        "gh issue view 7",
        "gh label create factory:done --force",
        "gh issue edit 7",
        "gh issue close 7",
    ]


def test_reopen_reopens_the_closed_issue() -> None:
    t, gh = tracker(("issue reopen", out("")))
    t.reopen("7")
    assert gh.lines() == ["gh issue reopen 7 -R o/r"]


def test_list_ready_asks_for_open_ready_issues_and_drops_blocked_ones() -> None:
    t, gh = tracker(
        (
            "issue list",
            out([issue_json(10, ("factory:ready",)), issue_json(9, ("factory:ready",))]),
        ),
        ("api repos/o/r/issues/9/dependencies/blocked_by?per_page=100", out([])),
        (
            "api repos/o/r/issues/10/dependencies/blocked_by?per_page=100",
            out([{**issue_json(2), "state": "open"}]),
        ),
    )
    assert [i.id for i in t.list_ready()] == ["9"]
    assert gh.lines()[0] == (
        "gh issue list -R o/r --label factory:ready --state open --limit 200 "
        "--json number,title,body,state,labels,url"
    )


def test_repo_defaults_to_the_working_directory_repository() -> None:
    gh = FakeGh(
        ("repo view", out({"nameWithOwner": "me/here"})),
        ("issue view", out(issue_json())),
    )
    GitHubTracker(gh).get("7")
    assert gh.lines()[1].startswith("gh issue view 7 -R me/here")


def test_find_open_searches_open_issue_bodies_for_the_exact_text() -> None:
    t, gh = tracker(("issue list", out([{**issue_json(5), "body": "x\nfuzz-fingerprint: ab12"}])))
    assert [i.id for i in t.find_open("fuzz-fingerprint: ab12")] == ["5"]
    assert gh.lines()[0].startswith("gh issue list -R o/r --state open")
    assert '--search "fuzz-fingerprint: ab12" in:body' in gh.lines()[0].replace("'", "")


def test_a_question_is_an_issue_labelled_factory_and_question_that_links_the_run_issue() -> None:
    t, gh = tracker(
        ("label create", out("")), ("issue create", out("https://github.com/o/r/issues/12\n"))
    )
    assert t.ask("7", "Take M1 up again?", "the body") == "12"
    create = next(c for c in gh.calls if c[0][:3] == ["gh", "issue", "create"])
    assert create[0][-4:] == ["--label", "factory", "--label", "factory:question"]
    assert create[1] == "the body\n\nRun issue: o/r#7"
    assert "gh label create factory:question --force -R o/r" in gh.lines()


def test_the_status_comment_is_edited_in_place_when_it_exists() -> None:
    mark = "<!-- factory:status -->"
    rows = [{"id": 5, "body": "hi"}, {"id": 6, "body": f"{mark}\nold"}]
    t, gh = tracker(
        ("api repos/o/r/issues/7/comments?per_page=100", out(rows)),
        ("api --method PATCH repos/o/r/issues/comments/6", out({})),
    )
    t.upsert_status("7", "new")
    assert gh.calls[-1] == (
        ["gh", "api", "--method", "PATCH", "repos/o/r/issues/comments/6", "-F", "body=@-"],
        f"{mark}\nnew",
    )


def test_the_status_comment_is_created_once_when_none_exists() -> None:
    t, gh = tracker(
        ("api repos/o/r/issues/7/comments?per_page=100", out([])),
        ("issue comment 7", out("")),
    )
    t.upsert_status("7", "new")
    assert gh.calls[-1][1] == "<!-- factory:status -->\nnew"


def test_deciding_a_question_issue_comments_and_closes_it_without_touching_labels() -> None:
    t, gh = tracker(("issue comment 12", out("")), ("issue close 12", out("")))
    t.decided("7", "12", "Decided: Retry (by owner)")
    assert gh.lines() == [
        "gh issue comment 12 -R o/r --body-file -",
        "gh issue close 12 -R o/r",
    ]


def test_a_replaced_or_no_longer_asked_question_issue_gets_its_note_and_closes() -> None:
    for note in ("Replaced by #74", "No longer asked: the run moved on"):
        t, gh = tracker(("issue comment 12", out("")), ("issue close 12", out("")))
        t.decided("7", "12", note)
        assert gh.calls[0][0] == ["gh", "issue", "comment", "12", "-R", "o/r", "--body-file", "-"]
        assert note in (gh.calls[0][1] or "") and gh.lines()[-1] == "gh issue close 12 -R o/r"


def test_a_question_asked_on_the_run_issue_is_decided_there_without_closing_it() -> None:
    t, gh = tracker(("issue comment 7", out("")))
    t.decided("7", "7", "Decided: Retry (by owner)")
    assert gh.lines() == ["gh issue comment 7 -R o/r --body-file -"]


def test_set_state_leaves_the_question_label_alone() -> None:
    issue = issue_json(12, ("factory", "factory:question", "factory:running"))
    t, gh = tracker(
        ("issue view 12", out(issue)),
        ("label create", out("")),
        ("issue edit 12", out("")),
    )
    t.set_state("12", "blocked")
    assert gh.lines()[-1].endswith("--add-label factory:blocked --remove-label factory:running")


def test_set_title_and_add_label_use_gh_edit_with_the_label_described() -> None:
    t, gh = tracker(("issue edit", out("")), ("label create", out("")))
    t.set_title("7", "Nymphes editor v1 · run 3")
    t.add_label("7", "change:nymphes-editor-v1", "Every issue of the change")
    assert gh.lines() == [
        "gh issue edit 7 -R o/r --title Nymphes editor v1 · run 3",
        "gh label create change:nymphes-editor-v1 --force -R o/r "
        "--description Every issue of the change",
        "gh issue edit 7 -R o/r --add-label change:nymphes-editor-v1",
    ]


def test_close_after_a_native_close_still_labels_done() -> None:
    """The release PR's `Closes #7` closed it and left factory:running: close() clears it."""
    t, gh = tracker(
        ("issue view", out(issue_json(7, ("factory:running",), state="CLOSED"))),
        ("label create", out("")),
        ("issue edit", out("")),
    )
    t.set_state("7", "done")
    assert "gh issue edit 7 -R o/r --add-label factory:done --remove-label factory:running" in (
        gh.lines()
    )
