"""beans adapter: the `## Log` codec, and argv shape against a scripted `beans`."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest

from factory_engine.trackers._cli import RunResult
from factory_engine.trackers.beans import (
    BeansTracker,
    _escape,
    _unescape,
    parse_log,
    split_body,
)
from factory_engine.trackers.port import ClaimError, IssueNotFound, TrackerError


class Script:
    """Each call must start with the next expected argv prefix (after `beans`)."""

    def __init__(self, *steps: tuple[str, RunResult]) -> None:
        self.steps = list(steps)
        self.calls: list[tuple[list[str], str | None]] = []

    def __call__(self, argv: Sequence[str], stdin: str | None = None) -> RunResult:
        self.calls.append((list(argv), stdin))
        line = " ".join(argv)
        assert self.steps, f"unexpected extra call: {line}"
        prefix, reply = self.steps.pop(0)
        assert line.startswith(prefix), f"expected `{prefix}`, got `{line}`"
        return reply

    def lines(self) -> list[str]:
        return [" ".join(argv) for argv, _ in self.calls]


def out(data: Any) -> RunResult:
    return RunResult(0, data if isinstance(data, str) else json.dumps(data), "")


def bean(
    id_: str = "p-1",
    tags: tuple[str, ...] = (),
    body: str = "\nB",
    status: str = "todo",
    **extra: Any,
) -> dict[str, Any]:
    return {
        "id": id_,
        "title": "T",
        "status": status,
        "type": "task",
        "tags": list(tags),
        "body": body,
        "etag": "e1",
        "created_at": "2026-01-01T00:00:00Z",
        **extra,
    }


def conflict() -> RunResult:
    return RunResult(1, '{"success": false, "code": "CONFLICT", "error": "etag mismatch"}', "")


# the log codec ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "plain",
        "# heading",
        "## Log",
        "### 2026-01-01T00:00:00Z · x",
        "\\# already",
        "a\n\n## Log\nb",
    ],
)
def test_escape_roundtrips_and_never_leaves_a_heading_at_line_start(text: str) -> None:
    assert _unescape(_escape(text)) == text
    assert not any(line.startswith("#") for line in _escape(text).split("\n"))


def test_split_and_parse() -> None:
    body = (
        "intro\n\n## Notes\nkeep\n\n## Log\n\n"
        "### 2026-01-01T00:00:00Z · ann\nfirst\n\nstill first\n\n"
        "### 2026-01-02T10:00:00Z · bob\n\\## Log\n"
    )
    content, log = split_body(body)
    assert content == "intro\n\n## Notes\nkeep"
    got = parse_log(log)
    assert [(c.author, c.at, c.body) for c in got] == [
        ("ann", "2026-01-01T00:00:00Z", "first\n\nstill first"),
        ("bob", "2026-01-02T10:00:00Z", "## Log"),
    ]
    assert split_body("no log here\n") == ("no log here", "")


# argv shape -------------------------------------------------------------------------------


def test_get_hides_the_log_and_trims_the_stored_leading_newline() -> None:
    raw = bean(tags=("factory:ready",), body="\nB\n\n## Log\n\n### 2026-01-01T00:00:00Z · a\nx\n")
    t = BeansTracker(Script(("beans show p-1 --json", out(raw))))
    issue = t.get("p-1")
    assert (issue.body, issue.state, issue.closed) == ("B", "ready", False)


def test_missing_and_malformed_ids() -> None:
    miss = RunResult(1, '{"success": false, "code": "NOT_FOUND"}', "")
    with pytest.raises(IssueNotFound):
        BeansTracker(Script(("beans show x-1 --json", miss))).get("x-1")
    with pytest.raises(IssueNotFound):
        BeansTracker(Script()).get("--help")


def test_set_state_writes_under_the_etag_with_tags_and_status() -> None:
    s = Script(
        ("beans show p-1", out(bean(tags=("keep", "factory:ready")))),
        ("beans update p-1", out({"success": True})),
    )
    BeansTracker(s).set_state("p-1", "running")
    assert s.lines()[1] == (
        "beans update p-1 --tag factory:running --remove-tag factory:ready "
        "--status in-progress --if-match e1 --json"
    )


def test_reopen_sets_the_bean_todo_under_the_etag() -> None:
    s = Script(
        ("beans show p-1", out(bean(tags=("factory:done",)))),
        ("beans update p-1", out({"success": True})),
    )
    BeansTracker(s).reopen("p-1")
    assert s.lines()[1] == "beans update p-1 --status todo --if-match e1 --json"


def test_a_lost_race_is_replanned_from_a_fresh_read() -> None:
    s = Script(
        ("beans show p-1", out(bean(tags=("factory:ready",)))),
        ("beans update p-1", conflict()),
        (
            "beans show p-1",
            out({**bean(tags=("factory:ready",)), "etag": "e2"}),
        ),  # moved: a real race
        ("beans show p-1", out({**bean(tags=("factory:ready",)), "etag": "e2"})),
        ("beans update p-1", out({"success": True})),
    )
    BeansTracker(s).set_state("p-1", "blocked")
    assert s.lines()[4].endswith("--if-match e2 --json")


def test_an_unrewritten_file_is_rewritten_once_then_retried() -> None:
    s = Script(
        ("beans show p-1", out(bean())),
        ("beans update p-1", conflict()),
        ("beans show p-1", out(bean())),  # same etag: nobody wrote, beans disagrees with itself
        ("beans update p-1 --priority normal --json", out({"success": True})),
        ("beans show p-1", out({**bean(), "etag": "e9"})),
        ("beans update p-1", out({"success": True})),
    )
    BeansTracker(s).set_state("p-1", "ready")
    assert s.lines()[5].endswith("--if-match e9 --json")


def test_endless_conflicts_end_in_an_error() -> None:
    steps: list[tuple[str, RunResult]] = []
    for n in range(5):
        steps += [
            ("beans show", out({**bean(), "etag": f"e{n}"})),
            ("beans update p-1", conflict()),
            ("beans show", out({**bean(), "etag": f"moved{n}"})),
        ]
    with pytest.raises(TrackerError, match="repeated edit conflicts"):
        BeansTracker(Script(*steps)).set_state("p-1", "ready")


def test_claim_is_refused_for_parked_and_done_states() -> None:
    for tag in ("factory:parked", "factory:done"):
        s = Script(("beans show p-1", out(bean(tags=(tag,)))))
        with pytest.raises(ClaimError):
            BeansTracker(s).claim("p-1", "run-1")
        assert len(s.calls) == 1  # no write


def test_comment_appends_an_escaped_entry_under_the_log_heading() -> None:
    s = Script(
        ("beans show p-1", out(bean(body="\nBody text"))),
        ("beans update p-1 --body - --if-match e1 --json", out({"success": True})),
    )
    t = BeansTracker(s, author="Ann Q\nPublic")
    t.comment("p-1", "line\n## Log")
    written = s.calls[1][1]
    assert written is not None
    assert written.startswith("Body text\n\n## Log\n\n### ")
    assert " · Ann Q Public\nline\n\\## Log\n" in written
    # a second comment lands under the same heading, after the first
    s2 = Script(
        ("beans show p-1", out(bean(body="\n" + written))),
        ("beans update p-1", out({"success": True})),
    )
    t2 = BeansTracker(s2, author="Bob")
    t2.comment("p-1", "again")
    again = s2.calls[1][1]
    assert again is not None and again.count("## Log") == 2  # one heading, one escaped line
    assert [c.body for c in parse_log(split_body(again)[1])] == ["line\n## Log", "again"]


def test_set_body_keeps_the_log_and_refuses_a_forged_heading() -> None:
    log = "## Log\n\n### 2026-01-01T00:00:00Z · a\nkept"
    s = Script(
        ("beans show p-1", out(bean(body=f"\nold\n\n{log}"))),
        ("beans update p-1 --body - --if-match e1 --json", out({"success": True})),
    )
    t = BeansTracker(s)
    t.set_body("p-1", "new")
    assert s.calls[1][1] == f"new\n\n{log}\n"
    with pytest.raises(TrackerError, match="## Log"):
        t.set_body("p-1", "x\n## Log\ny")


def test_create_child_uses_parent_blocked_by_and_a_terminator_before_the_title() -> None:
    s = Script(
        ("beans show b-1", out(bean("b-1"))),
        ("beans show p-1", out(bean("p-1"))),
        ("beans list --parent p-1 --json", out(None)),
        ("beans create", out({"bean": {"id": "p-2"}})),
    )
    assert BeansTracker(s).create_child("p-1", "-odd", "body", blocked_by=["b-1"]) == "p-2"
    assert s.calls[3] == (
        [
            "beans", "create", "--json", "--body", "-", "--type", "task", "--parent", "p-1",
            "--blocked-by", "b-1", "--", "-odd",
        ],
        "body",
    )  # fmt: skip


def test_blockers_skip_closed_ones() -> None:
    s = Script(
        ("beans show p-2", out(bean("p-2", blocked_by=["p-1", "p-3"]))),
        ("beans show p-1", out(bean("p-1", status="completed"))),
        ("beans show p-3", out(bean("p-3"))),
    )
    assert BeansTracker(s).blockers("p-2") == ["p-3"]


def test_list_ready_filters_by_tag_and_drops_blocked() -> None:
    s = Script(
        ("beans list --tag factory:ready", out([bean("p-10", ("factory:ready",)), bean("p-9")])),
        ("beans show p-9", out(bean("p-9", blocked_by=[]))),
        ("beans show p-10", out(bean("p-10", blocked_by=["p-1"]))),
        ("beans show p-1", out(bean("p-1"))),
    )
    assert [i.id for i in BeansTracker(s).list_ready()] == ["p-9"]
    assert "--no-status completed --no-status scrapped --full --json" in s.lines()[0]


def test_find_open_keeps_open_beans_whose_body_holds_the_text() -> None:
    s = Script(("beans list", out([bean("p-1"), bean("p-2", body="\nx\nfuzz-fingerprint: ab12")])))
    assert [i.id for i in BeansTracker(s).find_open("fuzz-fingerprint: ab12")] == ["p-2"]
    assert "--no-status completed --no-status scrapped" in s.lines()[0]


def test_a_title_is_written_without_trailing_whitespace() -> None:
    s = Script(
        ("beans create", out({"bean": {"id": "p-1"}})),
        ("beans show p-1", out(bean())),
        ("beans update p-1", out({"success": True})),
    )
    t = BeansTracker(s)
    t.create("Slug ", "b")
    t.set_title("p-1", "Slug \n")
    assert s.calls[0][0][-1] == "Slug"
    assert s.calls[2][0][s.calls[2][0].index("--title") + 1] == "Slug"
