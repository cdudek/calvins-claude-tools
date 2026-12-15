"""Builder speed (eval e3, w178-w183): a resumed second session costs 9-10 s, and four of five
builds paid it for a proof row the gate refuses. The prompt must head those off, and one read may
serve several requirements."""

from __future__ import annotations

from pathlib import Path

from factory_engine import light
from factory_engine.loader import SHIPPED
from factory_engine.stepkit import proof
from tests.test_ui_proof_helpers import strict

PROMPT = (SHIPPED / "steps" / "build-tasks" / "prompt.md").read_text()
SHA = "abc123def456"
DOCTOR = ("factory doctor --port 3001", f"DOCTOR OK {SHA}\n")
EVAL = "agent-browser eval 'JSON.stringify(state)'"
SEEN = '{"topic":"idea","links":4}'


def test_the_prompt_says_a_curl_never_proves_a_ui_flow() -> None:
    assert "a `curl` of the page never counts for a `ui-flow`" in PROMPT


def test_a_data_requirement_is_proved_with_a_per_test_reporter_and_a_pass_row() -> None:
    assert "--reporter=verbose" in PROMPT and "pytest -v" in PROMPT
    assert "never INCONCLUSIVE" in PROMPT


def test_the_prompt_says_one_read_may_serve_several_requirements_and_not_to_probe_first() -> None:
    assert "give each of those rows that same `command`" in PROMPT
    assert "a `curl` may check the app is up" in PROMPT


def test_two_ui_flow_rows_may_share_one_driver_read(tmp_path: Path) -> None:
    notes = light.parse("## Requirements\n- req-1 [ui-flow]: a\n- req-2 [ui-flow]: b\n")
    runs = [DOCTOR, (EVAL, SEEN)]
    rows = [
        {"req": "req-1", "command": EVAL, "observed": '"topic":"idea"', "result": "PASS"},
        {"req": "req-2", "command": EVAL, "observed": '"links":4', "result": "PASS"},
    ]
    seen = proof.check(notes, rows, runs, tmp_path)
    assert strict(seen, "req-1").ok and strict(seen, "req-2").ok


def test_a_ui_flow_row_read_by_curl_is_refused(tmp_path: Path) -> None:
    notes = light.parse("## Requirements\n- req-1 [ui-flow]: a\n")
    cmd = "curl -s http://127.0.0.1:3001/guestbook"
    row = {"req": "req-1", "command": cmd, "observed": "Topics", "result": "PASS"}
    assert not proof.check(notes, [row], [DOCTOR, (cmd, "Topics")], tmp_path).fits["req-1"].ok


def test_the_resumed_ask_for_a_data_row_names_the_per_test_reporter() -> None:
    from factory_engine.stepkit import native

    assert "--reporter=verbose" in native.DATA_PROOF and "PASS" in native.DATA_PROOF
