"""Code-made UI captures (owner call 2026-12-15): builders no longer record proof videos, contact
sheets or style snapshots.

The hidden tests code runs on the release candidate put the app in each designed state; each then
runs `FACTORY_SHOT <name>` (this module's `capture`: the browser driver the repo already names takes
the screenshot and the style snapshot of the open page; it never raises, hangs or fails, so it can
never change a verdict). Once they pass, code names the states with no screenshot and builds one
contact sheet; the PR publishes both. A gap only flags the PR for
sampling: it never blocks and never starts a proof round.

Wanted states: the testable rows of `ux.md` (`<screen>-<state>`), else one per browser test (the
test's own file stem).
"""

from __future__ import annotations

import argparse
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from factory_engine.basetip import change_doc
from factory_engine.stepkit import design, proof, style, uimeasure
from factory_engine.stepkit.kit import Shell, write_evidence

SHEET = "contact-sheet.png"
_PATH = re.compile(r"`[^`]*`")  # a path is no part of a name; a qualifier is: it tells states apart


def name(screen: str, state: str) -> str:
    """The file stem of a design state's screenshot: `Guestbook `/guestbook`` + `error (load)`
    is `guestbook-error-load`, never the same as `error (save)`."""
    words = re.findall(r"[a-z0-9]+", _PATH.sub(" ", f"{screen} {state}").lower())
    return "-".join(words)


def key(code: str | None) -> str:
    return (code or "nocode")[:12]


def folder(cwd: Path, slug: str, code: str | None) -> Path:
    """The screenshot folder of one candidate (a picture of an older candidate never counts),
    inside the change's evidence folder (git-excluded like every report); created."""
    write_evidence(cwd, f"changes/{slug}/evidence/.keep", "")
    out = proof.evidence_dir(cwd, slug) / "shots" / key(code)
    out.mkdir(parents=True, exist_ok=True)
    return out


def wanted(cwd: Path, slug: str, browser_tests: list[str], approved: Any = "") -> list[str]:
    """The screenshot names owed: the design's testable states, else one per browser test."""
    rows = design.ux_states(change_doc(cwd, slug, approved, "ux.md"))
    states = [name(str(r["screen"]), str(r["state"])) for r in rows if r["testable"]]
    return list(dict.fromkeys(states or browser_tests))


def missing(shots: Path, owed: list[str]) -> list[str]:
    return [n for n in owed if not (shots / f"{n}.png").is_file()]


def sheet_of(shots: Path) -> Path:
    """Where the contact sheet of a candidate's folder lives: beside it, never inside."""
    return shots.parent / f"{shots.name}-{SHEET}"


def sheet(shell: Shell, shots: Path) -> Path | None:
    """One image of every screenshot (3 per row, as many rows as there are), made with ffmpeg;
    None when there is nothing to show or ffmpeg is absent or fails (the PR still lists the
    screenshots)."""
    n = len(list(shots.glob("*.png")))
    if not n:
        return None
    out = sheet_of(shots)
    tile = ("scale=320:240:force_original_aspect_ratio=decrease,"
            f"pad=320:240:(ow-iw)/2:(oh-ih)/2,tile=3x{-(-n // 3)}")  # fmt: skip
    rc, _ = shell.run(["ffmpeg", "-v", "error", "-y", "-pattern_type", "glob", "-i",
                       str(shots / "*.png"), "-vf", tile, "-frames:v", "1", str(out)])  # fmt: skip
    return out if rc == 0 and out.is_file() else None


def flags(shots: Path, owed: list[str]) -> list[str]:
    """The PR's "Flagged for sampling" lines for what was not captured: the screenshot, and the
    style snapshot the UI baseline reads."""
    out = []
    for what, names in (("screenshot", missing(shots, owed)),
                        ("style snapshot", style.missing(shots, owed))):  # fmt: skip
        if names:  # one line for all the states
            many = len(names) != 1
            out.append(f"{len(names)} UI state{'s have' if many else ' has'} no {what}: "
                       f"{', '.join(names)}")  # fmt: skip
    return out


TIMEOUT = 15  # seconds per driver call; the test cuts a whole capture off at 45 s
ALLOWANCE = 60  # seconds a test may spend on captures beyond its own deadline


def command(cwd: Path, folder: Path, driver: str, ui_only: bool = False, sha: str = "") -> str:
    """The `FACTORY_SHOT` a test runs, with its name as the last word. `ui_only` (the run on the
    base) takes the robustness measurement alone: no screenshot, no style snapshot. `sha` is the
    commit the app runs, stamped into every measurement."""
    argv = [sys.executable, "-m", "factory_engine.stepkit.shots", "--cwd", str(cwd),
            "--dir", str(folder), "--driver", driver, *(["--ui-only"] * ui_only),
            *(["--sha", sha] * bool(sha))]  # fmt: skip
    return shlex.join(argv)


def capture(
    name: str, cwd: Path, folder: Path, driver: str, ui_only: bool = False, sha: str = ""
) -> str:
    """Screenshot, style snapshot and `<name>.ui.json` (axe, overflow, uncaught exceptions) of the
    page the driver has open, as `<name>`. Never raises: a missing driver, a hang or a bad page
    leaves no file, and the PR flags the gap. The measurement is the last step: at most 12 s
    (`uimeasure.BUDGET`) a state and `uimeasure.TOTAL` seconds a run."""
    done = []
    if ui_only:  # plus the style snapshot: its token and copy findings are what ui-check ratchets
        try:
            style.snapshot(cwd, 0, name, folder, drivers=(driver,))
        except Exception:  # noqa: BLE001 - a capture never fails the test that asked for it
            pass
        return f"{name}: " + uimeasure.snapshot(cwd, name, folder, driver, sha)
    try:
        shot = subprocess.run([*driver.split(), "screenshot", str(folder / f"{name}.png")],
                              capture_output=True, text=True, timeout=TIMEOUT, cwd=cwd)  # fmt: skip
        done.append(
            "screenshot" if shot.returncode == 0 else f"screenshot failed: {shot.stderr[:80]}"
        )
    except (OSError, subprocess.SubprocessError) as e:
        done.append(f"screenshot failed: {e}")
    try:
        done.append(style.snapshot(cwd, 0, name, folder, drivers=(driver,)))
    except Exception as e:  # noqa: BLE001 - a capture never fails the test that asked for it
        done.append(f"style failed: {e}")
    done.append(uimeasure.snapshot(cwd, name, folder, driver, sha))
    return f"{name}: " + "; ".join(done)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="shots")
    ap.add_argument("name")
    ap.add_argument("--cwd", required=True)
    ap.add_argument("--dir", required=True)
    ap.add_argument("--driver", required=True)
    ap.add_argument("--ui-only", action="store_true")
    ap.add_argument("--sha", default="")
    a = ap.parse_args(argv)
    start = time.monotonic()
    print(capture(a.name, Path(a.cwd), Path(a.dir), a.driver, a.ui_only, a.sha))
    uimeasure.book_time(time.monotonic() - start)  # the test's own clock does not run for this
    return 0  # always: the screenshot is for review, never a verdict


if __name__ == "__main__":
    raise SystemExit(main())
