"""Speed pass, recordings move to code (owner call 2026-12-15): builders record nothing; after the
hidden tests pass code names the designed states with no screenshot, builds a contact sheet and the
PR publishes them. A gap only flags the PR."""

from __future__ import annotations

import shutil
import struct
import zlib
from pathlib import Path
from typing import Any

import pytest

from factory_engine import holdouts, light
from factory_engine.loader import SHIPPED
from factory_engine.stepkit import hidden, publish, shots
from factory_engine.stepkit.fake import FakeChange, FakeShell
from factory_engine.stepkit.kit import Kit, RealShell
from tests.test_evidence_back import BRIEF, CALL, Redoer, row, world
from tests.test_ui_proof import _GhLess, git, kit

UX = """## States

| Screen | State | Shown when | Copy | Covers |
|---|---|---|---|---|
| Guestbook `/guestbook` | empty | no entries | "No entries yet." | ac-1 |
| Guestbook `/guestbook` | loading | the request is pending | "Loading..." | ac-1 |
| Guestbook `/guestbook` | error (form) | the API refuses | "Try again." | ac-2 |
"""


def _png() -> bytes:
    """A valid 1x1 png, built with the standard library."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    head = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head)
            + chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00")) + chunk(b"IEND", b""))  # fmt: skip


PNG = _png()


def test_a_state_is_named_by_its_screen_and_state_without_path_or_qualifier() -> None:
    assert shots.name("Guestbook `/guestbook`", "error (form)") == "guestbook-error"
    assert shots.name("", "Empty list") == "empty-list"


def test_the_designed_testable_states_are_owed_else_one_per_browser_test(tmp_path: Path) -> None:
    assert shots.wanted(tmp_path, "x", ["test-2"]) == ["test-2"]  # no design
    (tmp_path / "changes" / "x").mkdir(parents=True)
    (tmp_path / "changes" / "x" / "ux.md").write_text(UX)
    assert shots.wanted(tmp_path, "x", ["test-2"]) == ["guestbook-empty", "guestbook-error"]


def test_a_missing_screenshot_is_a_flag_never_more(tmp_path: Path) -> None:
    (tmp_path / "guestbook-empty.png").write_bytes(PNG)
    owed = ["guestbook-empty", "guestbook-error"]
    assert shots.missing(tmp_path, owed) == ["guestbook-error"]
    assert shots.flags(tmp_path, owed) == ["UI state guestbook-error: no screenshot was captured"]


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg builds the sheet")
def test_the_contact_sheet_tiles_every_screenshot_beside_the_folder(tmp_path: Path) -> None:
    folder = tmp_path / "shots"
    folder.mkdir()
    for n in ("a", "b"):
        (folder / f"{n}.png").write_bytes(PNG)
    assert shots.sheet(RealShell(), folder) == tmp_path / shots.SHEET
    assert (tmp_path / shots.SHEET).is_file()
    assert shots.sheet(RealShell(), tmp_path / "nothing") is None


def test_tests_get_the_shot_command_at_release_only(tmp_path: Path) -> None:
    running = {"app": {"url": "http://127.0.0.1:41234/", "port": 41234}}
    env = hidden.environment(running, {}, tmp_path, tmp_path / "s")
    assert "factory_engine.stepkit.shots" in env["FACTORY_SHOT"]
    assert env["FACTORY_SHOT"].count("agent-browser") == 1
    assert "FACTORY_SHOT" not in hidden.environment(running, {}, tmp_path)  # the base run


def test_a_capture_never_raises_whatever_the_driver_does(tmp_path: Path) -> None:
    folder = shots.folder(tmp_path, "x")
    said = shots.capture("guestbook-empty", tmp_path, folder, "no-such-driver-xyz")
    assert "screenshot failed" in said and "style failed" in said
    assert shots.main(["a", "--cwd", str(tmp_path), "--dir", str(folder), "--driver", "nope"]) == 0
    assert not (folder / "guestbook-empty.png").exists()  # a gap, which the PR flags


def test_a_capture_saves_the_screenshot_and_the_style_snapshot(tmp_path: Path) -> None:
    driver = tmp_path / "fakedriver"
    driver.write_text(
        '#!/bin/sh\nif [ "$1" = screenshot ]; then echo png > "$2"; else echo \'[]\'; fi\n'
    )
    driver.chmod(0o755)
    folder = shots.folder(tmp_path, "x")
    said = shots.capture("guestbook-empty", tmp_path, folder, str(driver))
    assert (folder / "guestbook-empty.png").is_file() and "style failed" not in said
    assert (folder.parent / "guestbook-empty.style.json").is_file()


def release_step(tmp_path: Path, *, shot: bool) -> dict[str, Any]:
    (tmp_path / "changes" / "x").mkdir(parents=True)
    (tmp_path / "changes" / "x" / "ux.md").write_text(UX)
    folder = shots.folder(tmp_path, "x")
    if shot:
        (folder / "guestbook-empty.png").write_bytes(PNG)
    dest = tmp_path / "store"
    light.write_hidden(dest, ["s"], [{"requirement": "r", "surface": "http",
                                      "code": "import sys\nsys.exit(0)\n"}])  # fmt: skip
    k = Kit(change=FakeChange(tests=holdouts.tests(dest)), cwd=tmp_path, shell=FakeShell())
    doc = {"inputs": {"milestone": {"id": "M1"}, "change": {"slug": "x"}, "start": "none: no app"}}
    return hidden.run(doc, k)["output"]  # type: ignore[no-any-return]


def test_passing_tests_flag_a_designed_state_with_no_screenshot_and_still_pass(
    tmp_path: Path,
) -> None:
    out = release_step(tmp_path, shot=True)
    assert out["status"] == "passed"  # a capture gap never blocks
    assert out["flagged"] == ["UI state guestbook-error: no screenshot was captured"]


def test_nothing_is_flagged_when_every_designed_state_has_its_screenshot(tmp_path: Path) -> None:
    (tmp_path / "changes" / "x").mkdir(parents=True)
    ux = "\n".join(ln for ln in UX.splitlines() if "error" not in ln)
    (tmp_path / "changes" / "x" / "ux.md").write_text(ux + "\n")
    (shots.folder(tmp_path, "x") / "guestbook-empty.png").write_bytes(PNG)
    dest = tmp_path / "store"
    light.write_hidden(dest, ["s"], [{"requirement": "r", "surface": "http",
                                      "code": "import sys\nsys.exit(0)\n"}])  # fmt: skip
    k = Kit(change=FakeChange(tests=holdouts.tests(dest)), cwd=tmp_path, shell=FakeShell())
    doc = {"inputs": {"milestone": {"id": "M1"}, "change": {"slug": "x"}, "start": "none: no app"}}
    out = hidden.run(doc, k)["output"]
    assert out["status"] == "passed" and out["flagged"] == []


def test_the_pr_publishes_the_screenshots_and_the_contact_sheet(tmp_path: Path) -> None:
    origin, repo = tmp_path / "o.git", tmp_path / "r"
    git(tmp_path, "init", "-q", "--bare", str(origin))
    git(tmp_path, "init", "-q", "-b", "main", str(repo))
    git(repo, "remote", "add", "origin", str(origin))
    git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "i",
    )
    folder = shots.folder(repo, "x")
    (folder / "guestbook-empty.png").write_bytes(PNG)
    (folder.parent / shots.SHEET).write_bytes(PNG)
    k = kit(FakeChange(), None, repo)
    k.shell = _GhLess(RealShell())
    proof: list[str] = []
    rows = publish.publish_gallery(k, "x", [], "c0de", proof)
    sha = git(origin, "rev-parse", "factory/evidence/x").strip()
    assert sorted(git(origin, "ls-tree", "--name-only", sha).split()) == [
        "01-app-guestbook-empty.png", "contact-sheet.png"]  # fmt: skip
    assert "guestbook-empty" in rows[2] and "![app](" in rows[2]
    assert proof == [
        f"- **UI states:** ![contact sheet](https://github.com/o/r/blob/{sha}/contact-sheet.png?raw=true)"
    ]


# ---- the builder side: no recording, no style snapshot, no resume for a missing capture ----


def test_the_builder_prompts_ask_for_no_recording_contact_sheet_or_style_snapshot() -> None:
    for name in ("build-tasks", "builder-fix"):
        text = (SHIPPED / "steps" / name / "prompt.md").read_text()
        for gone in ("record start", "record stop", "--contact-sheet", "factory style --script",
                     "stateObserved", "sideEffect"):  # fmt: skip
            assert gone not in text, (name, gone)
        assert "Never record video" in text and "one end-state read" in text
    hold = (SHIPPED / "steps" / "holdout-write" / "prompt.md").read_text()
    assert "except Exception" in hold and "timeout=60" in hold  # a screenshot never fails a test


def test_a_ui_flow_row_with_no_recording_is_never_sent_back(tmp_path: Path) -> None:
    from dataclasses import replace

    from factory_engine.stepkit import native

    e, wt, said = world(tmp_path, lambda ctx: Redoer(ctx, [], {}))
    (wt / "changes" / "x" / "change.md").write_text(
        "## Requirements\n- req-1 [ui-flow; states: empty, error]: x\n## Files\n- `a.py`\n"
        "## Check\n`true`\n"
    )
    log = e.ctx.log_path(replace(CALL, inputs={"task": {"id": "T1"}}))
    from tests.test_ui_proof_helpers import log_of

    log.write_text(log_of([("factory doctor --port 1", "DOCTOR OK abc123def456\n"),
                           ("agent-browser click @e1", "ok"),
                           ("agent-browser eval 1", "done")]))  # fmt: skip
    ev = {**row("req-1", "done", "agent-browser eval 1"), "sha": "abc123def456"}
    said = replace(said, output={"evidence": [ev]})
    out = native.checked_visit(CALL, e, {"id": "M1"}, wt, "build-tasks/prompt.md", BRIEF, said)
    assert e.agent.calls == [] and out.output is not None  # type: ignore[attr-defined]
