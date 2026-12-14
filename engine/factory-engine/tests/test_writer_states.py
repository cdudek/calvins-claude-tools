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


def test_a_non_default_state_needs_a_setup_command_before_the_trigger(tmp_path: Path) -> None:
    r = rec(tmp_path)
    rows = [row(), row(state="error")]
    assert go(ERR, [DOCTOR, r, ROUTE, CLICK, READ, RELOAD, READ2, STOP], rows, tmp_path).ok
    bare = [DOCTOR, r, CLICK, READ, RELOAD, READ2, STOP]
    assert "puts the app in state error" in go(ERR, bare, rows, tmp_path).why
    assert go(ERR, bare, [row()], tmp_path).why == "no proof from state error"


def test_observed_only_needs_no_setup_and_other_requirements_are_skipped(tmp_path: Path) -> None:
    runs = [DOCTOR, rec(tmp_path), CLICK, READ, RELOAD, READ2, STOP]
    seen = [{"name": "done", "kind": "observed", "covers": []}]
    assert go(seen, runs, [row(), row(state="done")], tmp_path).ok
    elsewhere = [{"name": "error", "kind": "action", "covers": ["ac-9"]}]
    assert go(elsewhere, runs, [row()], tmp_path).ok  # covers no ac of req-1
    unlinked = [{"name": "error", "kind": "unavailable", "covers": []}]  # no link: applies
    assert go(unlinked, runs, [row()], tmp_path).why == "no proof from state error"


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
    out = {"states": ["error", {"name": "Done", "observedOnly": True}]}
    tests = [{"transition": {"from": "error", "action": "add", "to": "list"}, "covers": ["ac-4"],
              "code": "SECRET"}]  # fmt: skip
    assert native.writer_state_names(out, tests) == [
        {"name": "error", "kind": "action", "covers": ["ac-4"]},
        {"name": "done", "kind": "observed", "covers": []},
    ]
