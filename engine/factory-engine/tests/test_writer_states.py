"""The writer's states: `statesNone` on an empty list, quotes from the issue, terminal states."""

from __future__ import annotations

from typing import Any

from factory_engine.stepkit import native


def test_statesNone_is_required_for_an_empty_states_list() -> None:
    out: dict[str, Any] = {
        "scenarios": [{"text": "s"}], "states": [],
        "tests": [{"requirement": "r", "surface": "http", "code": "x = 1", "covers": ["ac-1"]}],
    }  # fmt: skip
    assert "statesNone" in (native._writer_error(out, {"ac-1"}) or "")
    assert (
        native._writer_error({**out, "statesNone": "The issue names no state."}, {"ac-1"}) is None
    )
    gone = {k: v for k, v in out.items() if k != "states"}
    assert "statesNone" in (native._writer_error(gone, {"ac-1"}) or "")


ISSUE = "When the list fails to load, the page shows an error.\nA saved item appears. Export ends as completed."


def answer(**kw: Any) -> dict[str, Any]:
    t = {"requirement": "r", "surface": "http", "code": "x = 1", "covers": ["ac-1"],
         "transition": {"from": "error", "action": "save", "to": "saved"}}  # fmt: skip
    return {"scenarios": [{"text": "s"}], "mainAction": "save", "tests": [t], **kw}


def test_the_writers_quote_must_be_in_the_issue() -> None:
    ok = [{"name": "error", "from": "THE LIST fails  to load"}]
    assert native._writer_error(answer(states=ok), {"ac-1"}, ISSUE) is None
    fake = [{"name": "error", "from": "click #secret and expect 'x'"}]
    assert "not a quote" in str(native._writer_error(answer(states=fake), {"ac-1"}, ISSUE))
    bad = [{"name": "click #secret and expect x"}]
    assert "short label" in str(native._writer_error(answer(states=bad), {"ac-1"}, ISSUE))
    free = answer(states=[], statesNone='see "click #secret and expect x"')
    assert "statesNone" in str(native._writer_error(free, {"ac-1"}, ISSUE))
    long = answer(states=[], statesNone="x" * 300)
    assert "statesNone" in str(native._writer_error(long, {"ac-1"}, ISSUE))
    quoted = answer(states=[], statesNone='no state: "A saved item appears"')
    assert native._writer_error(quoted, {"ac-1"}, ISSUE) is None


def test_a_terminal_state_names_its_acceptance_ids() -> None:
    out = answer(states=[{"name": "completed", "observedOnly": True, "covers": ["ac-1"]}])
    assert native._writer_error(out, {"ac-1"}, ISSUE) is None
    assert "ac-9" in str(
        native._writer_error(
            answer(states=[{"name": "done", "observedOnly": True, "covers": ["ac-9"]}]), {"ac-1"}
        )
    )


def test_terminal_is_a_chart_note_and_never_exempts_a_required_test() -> None:
    out = answer(states=[{"name": "saved", "terminal": True}])
    out["mainAction"] = "save"
    assert (
        "state saved: no test takes the main action"
        in str(native._writer_error(out, {"ac-1"}, ISSUE))
    )  # an issue that says "retry" keeps its retry test: marking the failed save terminal skips nothing
    out["tests"][0]["transition"] = {"from": "saved", "action": "save", "to": "list"}
    assert native._writer_error(out, {"ac-1"}, ISSUE) is None


HELLO = (
    "The page shows exactly one of: loading (`role=status`), empty (`role=status`), the list, "
    "or an error (`role=alert`, with a button that loads the list again)."
)  # the w98 issue's sentence, kept here so the test needs no file outside the repo


def w98(**over: Any) -> dict[str, Any]:
    """What run w98's writer answered: only `empty`, with an empty `from`."""
    test = {"requirement": "r", "surface": "browser", "code": "x = 1", "covers": ["ac-2"],
            "transition": {"from": "empty", "action": "add", "to": "list"}}  # fmt: skip
    return {"scenarios": [{"text": "s"}], "mainAction": "add", "tests": [test],
            "states": [{"name": "empty", "covers": ["ac-2"], "from": ""}], **over}  # fmt: skip


def test_an_empty_from_is_refused_like_a_non_quote() -> None:
    assert "not a quote" in (native._writer_error(w98(), {"ac-2"}, HELLO) or "")
    blank = w98(states=[{"name": "empty", "from": "  "}])
    assert "not a quote" in (native._writer_error(blank, {"ac-2"}, HELLO) or "")


def test_a_state_the_issue_names_but_the_writer_omits_is_required() -> None:
    quoted = w98(states=[{"name": "empty", "from": "empty (`role=status`)"}])
    assert native._writer_error(quoted, {"ac-2"}, HELLO) is None  # w98 passed with only `empty`
    seen = {**quoted, "issueStates": [{"name": "empty", "from": "empty"},
                                      {"name": "error", "from": "or an error"}]}  # fmt: skip
    assert "state error: no test takes the main action" in (
        native._writer_error(seen, {"ac-2"}, HELLO) or ""
    )
    union = native.with_issue_states(seen, HELLO)
    assert [s["name"] for s in union["states"]] == ["empty", "error"]
    # the writer settles it by listing the state itself, or by a test from it
    why = {**seen, "states": [*quoted["states"],
                              {"name": "error", "mainActionUnavailable": "the issue says so"}]}  # fmt: skip
    assert native._writer_error(why, {"ac-2"}, HELLO) is None
    fake = {"name": "ghost", "from": "never in the issue"}
    assert len(native.with_issue_states({**seen, "issueStates": [fake]}, HELLO)["states"]) == 1


def test_the_writer_is_told_a_driver_read_that_does_not_decode_is_retried_then_a_fail() -> None:
    from factory_engine.loader import SHIPPED

    hold = (SHIPPED / "steps" / "holdout-write" / "prompt.md").read_text()
    helpers = (SHIPPED / "stepkit" / "hidden_helpers" / "factory_test.py").read_text()
    assert "import factory_test as ft" in hold and "decodes the nested JSON with retries" in hold
    assert "the page state could not be read" in helpers  # the helper owns the failure protocol
    assert "raise, never print" not in hold
