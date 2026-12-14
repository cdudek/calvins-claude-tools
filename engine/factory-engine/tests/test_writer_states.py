"""req-3 and req-9: writer states in the proof check, and `statesNone` on an empty list."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_engine import light
from factory_engine.stepkit import native, proof
from tests.test_lauren_proof import AB, CLICK, DOCTOR, READ, READ2, RELOAD, STOP, rec, row

ROUTE = (f"{AB} network route http://x/api --abort", "ok")
ERR = [{"name": "error", "kind": "action", "covers": ["ac-1"]}]


def go(writer: list[dict[str, Any]], runs: list[tuple[str, str]], rows: list[dict[str, Any]],
       tmp: Path) -> proof.Fit:  # fmt: skip
    notes = light.parse("## Requirements\n- req-1 [ui-flow; ac: ac-1]: x\n")
    return proof.check(notes, rows, runs, tmp, cfg={}, writer=writer).fits["req-1"]


def test_a_non_default_state_needs_a_start_state_read_before_the_trigger(tmp_path: Path) -> None:
    r = rec(tmp_path)
    shown = (f"{AB} get text .banner", "Could not load")
    so = {"command": shown[0], "observed": shown[1]}
    rows = [row(), row(state="error", stateObserved=so)]
    for reach in (ROUTE, (f"{AB} click @e9", "ok")):  # a route abort or a UI action: both count
        runs = [DOCTOR, r, reach, shown, CLICK, READ, RELOAD, READ2, STOP]
        assert go(ERR, runs, rows, tmp_path).ok
    bare = [DOCTOR, r, ROUTE, CLICK, READ, RELOAD, READ2, STOP]  # a route alone is not enough
    assert "no stateObserved" in go(ERR, bare, [row(), row(state="error")], tmp_path).why
    assert "start-state read" in go(ERR, bare, rows, tmp_path).why
    assert go(ERR, bare, [row()], tmp_path).why == "no proof from state error"
    quoted = [{**ERR[0], "from": "the list fails to load"}]
    assert go(quoted, bare, [row()], tmp_path).why == (
        'no proof from state error ("the list fails to load")'
    )


def test_observed_only_needs_no_start_read_and_unlinked_states_apply_to_none(
    tmp_path: Path,
) -> None:
    runs = [DOCTOR, rec(tmp_path), CLICK, READ, RELOAD, READ2, STOP]
    seen = [{"name": "done", "kind": "observed", "covers": ["ac-1"]}]
    assert go(seen, runs, [row(), row(state="done")], tmp_path).ok
    elsewhere = [{"name": "error", "kind": "action", "covers": ["ac-9"]}]
    assert go(elsewhere, runs, [row()], tmp_path).ok  # covers no ac of req-1
    unlinked = [{"name": "error", "kind": "unavailable", "covers": []}]  # no link: applies to none
    assert go(unlinked, runs, [row()], tmp_path).ok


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


def test_writer_state_names_hold_names_kinds_and_covers_only() -> None:
    out = {"states": ["error", {"name": "Done", "observedOnly": True, "from": "it is final"}]}
    tests = [{"transition": {"from": "error", "action": "add", "to": "list"}, "covers": ["ac-4"],
              "code": "SECRET"}]  # fmt: skip
    assert native.writer_state_names(out, tests, "Done: it is final.") == [
        {"name": "error", "kind": "action", "covers": ["ac-4"], "from": ""},
        {"name": "done", "kind": "observed", "covers": [], "from": "it is final"},
    ]


def test_the_recorder_start_is_not_a_start_state_read(tmp_path: Path) -> None:
    r = rec(tmp_path)
    so = {"command": r[0], "observed": r[1]}  # the `record start` command and its own output
    runs = [DOCTOR, r, ROUTE, CLICK, READ, RELOAD, READ2, STOP]
    rows = [row(), row(state="error", stateObserved=so)]
    assert "start-state read" in go(ERR, runs, rows, tmp_path).why


def test_two_states_ending_in_the_same_read_are_each_checked_in_their_own_recording(
    tmp_path: Path,
) -> None:
    a, b = rec(tmp_path, "a.webm"), rec(tmp_path, "b.webm")
    one = [DOCTOR, a, CLICK, READ, RELOAD, READ2, STOP]
    shown = (f"{AB} get text .banner", "Could not load")
    so = {"command": shown[0], "observed": shown[1]}
    runs = [*one, b, ROUTE, shown, CLICK, READ, RELOAD, READ2, STOP]
    ca, cb = a[0].split()[-1], b[0].split()[-1]
    ok = [row(capture=ca), row(state="error", stateObserved=so, capture=cb)]
    assert go(ERR, runs, ok, tmp_path).ok
    # the error row names the first recording: its start-state read ran outside it
    wrong = [row(capture=ca), row(state="error", stateObserved=so, capture=ca)]
    assert not go(ERR, runs, wrong, tmp_path).ok
    lost = [row(capture=str(tmp_path / "other.webm"))]
    assert "not a recording" in go(ERR, runs, lost, tmp_path).why


def test_prompts_carry_no_one_app_workflow_and_style_is_required_for_design_only() -> None:
    from factory_engine.loader import SHIPPED

    steps = SHIPPED / "steps"
    hold = (steps / "holdout-write" / "prompt.md").read_text()
    assert "network route" not in hold and "unroute" not in hold
    for name in ("build-tasks", "builder-fix"):
        text = (steps / name / "prompt.md").read_text()
        assert "`ui-flow` or design capture, run `factory style" not in text
        assert "of a `design` capture" in text and "network unroute" not in text


ISSUE = "When the list fails to load, the page shows an error.\nA saved item appears. Export ends as completed."


def answer(**kw: Any) -> dict[str, Any]:
    t = {"requirement": "r", "surface": "http", "code": "x = 1", "covers": ["ac-1"],
         "transition": {"from": "error", "action": "save", "to": "saved"}}  # fmt: skip
    return {"scenarios": [{"text": "s"}], "mainAction": "save", "tests": [t], **kw}


def test_the_writers_quote_must_be_in_the_issue_and_is_shown_as_the_issues_words() -> None:
    ok = [{"name": "error", "from": "THE LIST fails  to load"}]
    assert native._writer_error(answer(states=ok), {"ac-1"}, ISSUE) is None
    got = native.writer_state_names(answer(states=ok), answer()["tests"], ISSUE)
    assert got[0]["from"] == "the list fails to load"  # the issue's text, not the writer's string
    fake = [{"name": "error", "from": "click #secret and expect 'x'"}]
    assert "not a quote" in str(native._writer_error(answer(states=fake), {"ac-1"}, ISSUE))
    assert native.writer_state_names(answer(states=fake), [], ISSUE)[0]["from"] == ""
    bad = [{"name": "click #secret and expect x"}]
    assert "short label" in str(native._writer_error(answer(states=bad), {"ac-1"}, ISSUE))
    free = answer(states=[], statesNone='see "click #secret and expect x"')
    assert "statesNone" in str(native._writer_error(free, {"ac-1"}, ISSUE))
    long = answer(states=[], statesNone="x" * 300)
    assert "statesNone" in str(native._writer_error(long, {"ac-1"}, ISSUE))
    quoted = answer(states=[], statesNone='no state: "A saved item appears"')
    assert native._writer_error(quoted, {"ac-1"}, ISSUE) is None


def test_a_terminal_state_names_its_acceptance_ids_and_applies_to_the_requirement(
    tmp_path: Path,
) -> None:
    out = answer(states=[{"name": "completed", "observedOnly": True, "covers": ["ac-1"]}])
    assert native._writer_error(out, {"ac-1"}, ISSUE) is None
    assert "ac-9" in str(
        native._writer_error(
            answer(states=[{"name": "done", "observedOnly": True, "covers": ["ac-9"]}]), {"ac-1"}
        )
    )
    names = native.writer_state_names(out, [])  # no transition test starts in `completed`
    assert names[0]["covers"] == ["ac-1"]
    runs = [DOCTOR, rec(tmp_path), CLICK, READ, RELOAD, READ2, STOP]
    assert not go(names, runs, [row()], tmp_path).ok  # applies: needs its own end-state capture
    assert go(names, runs, [row(), row(state="completed")], tmp_path).ok
