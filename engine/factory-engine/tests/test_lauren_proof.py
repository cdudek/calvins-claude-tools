"""The ui-flow proof gate: one end-state read per requirement, read from the builder's own
transcript. Recordings, per-state and per-flag captures and style snapshots are no longer the
builder's (owner call 2026-12-15): nothing of them is asked, flagged or blocked here."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_engine import light
from factory_engine.stepkit import proof
from tests.test_ui_proof_helpers import strict

AB = "agent-browser"
SHA = "abc123def456"
DOCTOR = ("factory doctor --port 3001", f"DOCTOR OK {SHA}\n")
CLICK = (f"{AB} click @e3", "ok")
READ = (f"{AB} eval document.title", "Saved: hello")
GOOD = [DOCTOR, CLICK, READ]


def row(**kw: Any) -> dict[str, Any]:
    base = {"req": "req-1", "command": READ[0], "observed": "Saved: hello", "result": "PASS"}
    return {**base, **kw}


def go(rows: list[dict[str, Any]], runs: list[tuple[str, str]], tmp: Path) -> proof.Fit:
    notes = light.parse("## Requirements\n- req-1 [ui-flow]: x\n")
    return strict(proof.check(notes, rows, runs, tmp), "req-1")


def test_a_doctor_line_a_trigger_and_one_end_state_read_fit(tmp_path: Path) -> None:
    assert go([row()], GOOD, tmp_path).ok


def test_no_recording_capture_side_effect_or_state_read_is_asked_flagged_or_blocked(
    tmp_path: Path,
) -> None:
    notes = light.parse("## Requirements\n- req-1 [ui-flow; states: empty, error]: x\n")
    seen = proof.check(notes, [row()], GOOD, tmp_path)  # one default row, no capture, no state rows
    assert seen.fits["req-1"].ok and not seen.gaps() and not seen.flagged()


def test_doctor_line_must_precede_and_match_the_row_sha(tmp_path: Path) -> None:
    assert "DOCTOR OK" in go([row()], GOOD[1:], tmp_path).why
    assert go([row(sha=SHA[:12])], GOOD, tmp_path).ok
    assert go([row(sha="abc123def999")], GOOD, tmp_path).ok is False
    assert "not on the commit" in go([row(sha="ffff00001111")], GOOD, tmp_path).why
    old = [("agent-browser doctor", "ok"), *GOOD[1:]]  # the old regex rule no longer counts
    assert not go([row()], old, tmp_path).ok
    forged = [("echo 'DOCTOR OK abc123def456'", "DOCTOR OK abc123def456"), *GOOD[1:]]
    assert not go([row()], forged, tmp_path).ok


def test_a_resumed_session_is_judged_as_one_visit(tmp_path: Path) -> None:
    visits = {"build-v1-i1-M1-gap2": GOOD[:2], "build-v1-i1-M1-gap2-a2": GOOD[2:]}
    notes = light.parse("## Requirements\n- req-1 [ui-flow]: x\n")
    r = row(log="build-v1-i1-M1-gap2-a2")
    got = proof.check(notes, [r], GOOD, tmp_path, visits=visits)
    assert strict(got, "req-1").ok
    alone = proof.check(notes, [r], GOOD, tmp_path, visits={"build-v1-i1-M1-gap2-a2": GOOD[2:]})
    assert not strict(alone, "req-1").ok


def test_other_kinds_are_unchanged(tmp_path: Path) -> None:
    def fit(kind: str, runs: list[tuple[str, str]], **ev: Any) -> bool:
        n = light.parse(f"## Requirements\n- req-1 [{kind}]: x\n")
        e = {"req": "req-1", "command": "curl /x", "observed": "ok", "result": "PASS", **ev}
        return strict(proof.check(n, [e], runs, tmp_path), "req-1").ok

    assert fit("api", [("curl /x", "ok")]) and fit("cli", [("curl /x", "ok")])
    assert not fit("api", [("curl /x", "")])
    assert fit("data", [("curl -X POST /i -d a=1", "201"), ("curl /i", "a=1")])
    assert fit("perf", [(f"{AB} vitals", "2s"), ("git checkout b", ""), (f"{AB} vitals", "1s")])
    red, green = ("pytest t", "1 failed"), ("pytest t", "1 passed")
    assert fit("bugfix", [red, ("git commit -m f", "x"), green], command="pytest t")


def test_a_relative_capture_resolves_from_the_repo_above_the_checkout(tmp_path: Path) -> None:
    video = tmp_path / "changes/s/evidence/M1/a.webm"
    video.parent.mkdir(parents=True)
    video.write_text("v")
    wt = tmp_path / ".worktrees/s-release"
    wt.mkdir(parents=True)
    assert proof.resolve(wt, "changes/s/evidence/M1/a.webm") == video
    assert not proof.resolve(wt, "changes/s/evidence/M1/gone.webm").exists()


def test_a_multi_word_configured_driver_is_matched_as_a_command_prefix() -> None:
    drive = ("npx agent-browser",)
    assert proof._drv("npx agent-browser snapshot --json", drive) == ("snapshot", [])
    assert proof._drv("agent-browser snapshot", drive) is None


def test_no_end_state_read_is_a_gap_and_a_proof_round(tmp_path: Path) -> None:
    notes = light.parse("## Requirements\n- req-1 [ui-flow]: x\n")
    seen = proof.check(notes, [row()], [DOCTOR, CLICK], tmp_path)  # the row's read never ran
    assert not seen.fits["req-1"].ok and "req-1" in seen.gaps() and not seen.flagged()
    assert "was not run in the submitting visit" in seen.gaps()["req-1"]
