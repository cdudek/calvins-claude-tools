"""The ui-flow proof at Lauren's bar: one capture per (state, flag variant), read from the
builder's own transcript."""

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
STOP = (f"{AB} record stop", "ok")
RELOAD = (f"{AB} reload", "ok")
READ2 = (f"{AB} get text .greeting", "hello world")


def rec(d: Path, name: str = "a.webm") -> tuple[str, str]:
    (d / name).write_bytes(b"v")
    return (f"{AB} record start {d / name}", "recording")


def row(**kw: Any) -> dict[str, Any]:
    base = {"req": "req-1", "command": READ[0], "observed": "Saved: hello", "result": "PASS",
            "capture": "a.webm", "sideEffect": {"command": READ2[0], "observed": "hello world"}}  # fmt: skip
    return {**base, **kw}


def go(rows: list[dict[str, Any]], runs: list[tuple[str, str]], tmp: Path, tag: str = "",
       cfg: dict[str, Any] | None = None) -> proof.Fit:  # fmt: skip
    notes = light.parse(f"## Requirements\n- req-1 [ui-flow{tag}]: x\n")
    return strict(proof.check(notes, rows, runs, tmp, cfg=cfg or {}), "req-1")


def good(tmp: Path) -> list[tuple[str, str]]:
    return [DOCTOR, rec(tmp), CLICK, READ, RELOAD, READ2, STOP]


def test_a_full_capture_fits(tmp_path: Path) -> None:
    assert go([row()], good(tmp_path), tmp_path).ok


def test_end_state_read_before_the_trigger(tmp_path: Path) -> None:
    runs = [DOCTOR, rec(tmp_path), READ, CLICK, RELOAD, READ2, STOP]
    assert go([row()], runs, tmp_path).why == "the end state was read before the trigger"


def test_no_record_start_stop_or_video(tmp_path: Path) -> None:
    g = good(tmp_path)
    assert (
        "not a recording the submitting visit started" in go([row()], [g[0], *g[2:]], tmp_path).why
    )
    assert "record stop" in go([row()], g[:-1], tmp_path).why
    (tmp_path / "a.webm").unlink()
    assert "does not exist" in go([row()], g, tmp_path).why


def test_record_false_needs_a_screenshot_after_the_trigger(tmp_path: Path) -> None:
    cfg = {"record": False}
    png = tmp_path / "s.png"
    png.write_bytes(b"p")
    shot = (f"{AB} screenshot {png}", "saved")
    runs = [DOCTOR, CLICK, READ, shot, RELOAD, READ2]
    assert go([row()], runs, tmp_path, cfg=cfg).ok
    assert "screenshot" in go([row()], [DOCTOR, CLICK, READ, RELOAD, READ2], tmp_path, cfg=cfg).why


def test_side_effect_kinds(tmp_path: Path) -> None:
    g = good(tmp_path)
    no_se = {k: v for k, v in row().items() if k != "sideEffect"}
    assert "sideEffect" in go([no_se], g, tmp_path).why
    pixels = [DOCTOR, g[1], CLICK, READ, READ2, STOP]  # no reload before the read
    assert "pixels" in go([row()], pixels, tmp_path).why
    net = (f"{AB} network requests", "POST /greet 201")
    se = {"command": net[0], "observed": "201"}
    assert go([row(sideEffect=se)], [DOCTOR, g[1], CLICK, READ, net, STOP], tmp_path).ok
    curl = ("curl -s localhost:3001/greetings", "hello world")
    se = {"command": curl[0], "observed": "hello world"}
    assert go([row(sideEffect=se)], [DOCTOR, g[1], CLICK, READ, curl, STOP], tmp_path).ok
    post = ("curl -X POST localhost:3001/g", "hello world")
    se = {"command": post[0], "observed": "hello world"}
    assert not go([row(sideEffect=se)], [DOCTOR, g[1], CLICK, READ, post, STOP], tmp_path).ok
    cat = ("cat store.json", '{"g": "hello world"}')
    se = {"command": cat[0], "observed": "hello world"}
    assert go([row(sideEffect=se)], [DOCTOR, g[1], CLICK, READ, cat, STOP], tmp_path).ok


def test_doctor_line_must_precede_and_match_the_row_sha(tmp_path: Path) -> None:
    g = good(tmp_path)
    assert "DOCTOR OK" in go([row()], g[1:], tmp_path).why
    assert (
        go([row(sha=SHA[:12])], g, tmp_path).ok
        and go([row(sha="abc123def999")], g, tmp_path).ok is False
    )
    assert "not on the commit" in go([row(sha="ffff00001111")], g, tmp_path).why
    old = [("agent-browser doctor", "ok"), *g[1:]]  # the old regex rule no longer counts
    assert not go([row()], old, tmp_path).ok
    forged = [("echo 'DOCTOR OK abc123def456'", "DOCTOR OK abc123def456"), *g[1:]]
    assert not go([row()], forged, tmp_path).ok


FLAG = {"flag": "app-flag {name} {value}", "record": True}


def flagged(tmp: Path) -> tuple[list[tuple[str, str]], list[dict[str, Any]]]:
    on, off = ("app-flag beta on", "set"), ("app-flag beta off", "set")
    r = rec(tmp)
    read_off = (READ[0], "Saved: bye")
    runs = [DOCTOR, r, on, CLICK, READ, RELOAD, READ2, off, CLICK, read_off, RELOAD, READ2, STOP]
    rows = [row(flag={"name": "beta", "value": "on"}),
            row(flag={"name": "beta", "value": "off"}, observed="Saved: bye")]  # fmt: skip
    return runs, rows


def test_flags_need_on_and_off_each_with_the_flag_command_before_the_trigger(
    tmp_path: Path,
) -> None:
    runs, rows = flagged(tmp_path)
    tag = "; flags: beta"
    assert go(rows, runs, tmp_path, tag, FLAG).ok
    assert go(rows[:1], runs, tmp_path, tag, FLAG).why == "no proof with flag beta off"
    swapped = [r for r in runs if r[0] != "app-flag beta off"]
    assert "did not run" in go(rows, swapped, tmp_path, tag, FLAG).why


def test_flags_without_a_template_are_a_change_md_problem_and_a_gap(tmp_path: Path) -> None:
    notes = light.parse(
        "## Requirements\n- req-1 [ui-flow; flags: beta, gamma]: x\n## Files\n- `a`\n## Check\n`c`\n"
    )
    assert notes.flags == {"req-1": ["beta", "gamma"]} and notes.problems() == []
    notes.flag_cmd = ""
    assert "flag command" in notes.problems()[0]
    notes.flag_cmd = "x {name} {value}"
    assert notes.problems() == []
    runs, rows = flagged(tmp_path)
    assert "not set" in go(rows, runs, tmp_path, "; flags: beta", {}).why


def test_one_recording_covers_several_states_and_a_missing_one_is_named(tmp_path: Path) -> None:
    empty = (f"{AB} get text .list", "Nothing here yet")
    err = (f"{AB} get text .banner", "Could not load")
    late = (f"{AB} get text .after", "Saved after the click")
    runs = [
        DOCTOR,
        rec(tmp_path),
        empty,
        CLICK,
        READ,
        RELOAD,
        READ2,
        (f"{AB} network route /api --abort", "ok"),
        err,
        CLICK,
        late,
        READ,
        RELOAD,
        READ2,
        STOP,
    ]
    seen = lambda c: {"command": c[0], "observed": c[1]}  # noqa: E731
    rows = [row(state="empty", stateObserved=seen(empty)),
            row(state="error", stateObserved=seen(err))]  # fmt: skip
    tag = "; states: empty, error"
    assert go(rows, runs, tmp_path, tag).ok
    assert go(rows[:1], runs, tmp_path, tag).why == "no proof from state error"
    # any way of reaching the state counts, but the read must be there and run before the trigger
    bare = row(state="error")
    assert "no stateObserved" in go([rows[0], bare], runs, tmp_path, tag).why
    after = row(state="error", stateObserved={"command": late[0], "observed": late[1]})
    assert "start-state read" in go([rows[0], after], runs, tmp_path, tag).why


def test_the_gap_quotes_the_writer_state_and_states_apply_only_where_covers_overlap(
    tmp_path: Path,
) -> None:
    notes = light.parse("## Requirements\n- req-1 [ui-flow; ac: ac-1]: x\n- req-2 [ui-flow]: y\n")
    writer = [{"name": "error", "kind": "action", "covers": ["ac-1"], "from": "the list fails"},
              {"name": "gone", "kind": "observed", "covers": []}]  # fmt: skip
    runs = good(tmp_path)
    got = proof.check(notes, [row(), row(req="req-2")], runs, tmp_path, cfg={}, writer=writer)
    assert strict(got, "req-1").why == 'no proof from state error ("the list fails")'
    assert got.fits["req-2"].ok  # no ac link: the writer's states apply to none


def test_a_resumed_session_is_judged_as_one_visit(tmp_path: Path) -> None:
    g = good(tmp_path)
    visits = {"build-v1-i1-M1-gap2": g[:3], "build-v1-i1-M1-gap2-a2": g[3:]}
    notes = light.parse("## Requirements\n- req-1 [ui-flow]: x\n")
    r = row(log="build-v1-i1-M1-gap2-a2")
    got = proof.check(notes, [r], g, tmp_path, visits=visits, cfg={})
    assert strict(got, "req-1").ok
    alone = proof.check(notes, [r], g, tmp_path, visits={"build-v1-i1-M1-gap2-a2": g[3:]}, cfg={})
    assert not strict(alone, "req-1").ok


def test_other_kinds_are_unchanged(tmp_path: Path) -> None:
    def fit(kind: str, runs: list[tuple[str, str]], **ev: Any) -> bool:
        n = light.parse(f"## Requirements\n- req-1 [{kind}]: x\n")
        e = {"req": "req-1", "command": "curl /x", "observed": "ok", "result": "PASS", **ev}
        return strict(proof.check(n, [e], runs, tmp_path, cfg={}), "req-1").ok

    assert fit("api", [("curl /x", "ok")]) and fit("cli", [("curl /x", "ok")])
    assert not fit("api", [("curl /x", "")])
    assert fit("data", [("curl -X POST /i -d a=1", "201"), ("curl /i", "a=1")])
    assert fit("perf", [(f"{AB} vitals", "1s"), (f"{AB} vitals", "2s")])
    red, green = ("pytest t", "1 failed"), ("pytest t", "1 passed")
    assert fit("bugfix", [red, ("git commit -m f", "x"), green], command="pytest t")


def test_a_relative_capture_resolves_from_the_repo_above_the_checkout(tmp_path: Path) -> None:
    from factory_engine.stepkit.proof import resolve

    video = tmp_path / "changes/s/evidence/M1/a.webm"
    video.parent.mkdir(parents=True)
    video.write_text("v")
    wt = tmp_path / ".worktrees/s-release"
    wt.mkdir(parents=True)
    assert resolve(wt, "changes/s/evidence/M1/a.webm") == video
    assert not resolve(wt, "changes/s/evidence/M1/gone.webm").exists()


def test_a_row_without_a_capture_never_passes_so_every_passing_row_publishes_a_video(
    tmp_path: Path,
) -> None:
    why = go([row(capture=None)], good(tmp_path), tmp_path).why
    assert "no `capture`" in why


def test_a_multi_word_configured_driver_is_matched_as_a_command_prefix() -> None:
    drive = ("npx agent-browser",)
    assert proof._drv("npx agent-browser snapshot --json", drive) == ("snapshot", [])
    assert proof._drv("agent-browser snapshot", drive) is None


def test_an_end_state_read_without_a_recording_passes_the_gate_and_is_flagged(
    tmp_path: Path,
) -> None:
    notes = light.parse("## Requirements\n- req-1 [ui-flow]: x\n")
    runs = [DOCTOR, CLICK, READ]  # the read ran; no recording, no side effect
    seen = proof.check(notes, [row(capture=None, sideEffect=None)], runs, tmp_path, cfg={})
    assert seen.fits["req-1"].ok and not seen.gaps()
    assert "capture" in seen.flagged()["req-1"] or "recording" in seen.flagged()["req-1"]


def test_no_end_state_read_is_a_gap_and_a_proof_round(tmp_path: Path) -> None:
    notes = light.parse("## Requirements\n- req-1 [ui-flow]: x\n")
    runs = [DOCTOR, rec(tmp_path), CLICK, STOP]  # the row's read never ran
    seen = proof.check(notes, [row()], runs, tmp_path, cfg={})
    assert not seen.fits["req-1"].ok and "req-1" in seen.gaps() and not seen.flagged()
    assert "was not run in the submitting visit" in seen.gaps()["req-1"]
