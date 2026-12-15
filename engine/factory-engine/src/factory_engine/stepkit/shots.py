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
from pathlib import Path

from factory_engine.stepkit import design, proof, style
from factory_engine.stepkit.kit import Shell, write_evidence

SHEET = "contact-sheet.png"
_LABEL_NOISE = re.compile(r"`[^`]*`|\([^)]*\)")  # a path and a qualifier are no part of a name


def name(screen: str, state: str) -> str:
    """The file stem of a design state's screenshot: `Guestbook `/guestbook`` + `empty (list)`
    is `guestbook-empty`."""
    words = re.findall(r"[a-z0-9]+", _LABEL_NOISE.sub(" ", f"{screen} {state}").lower())
    return "-".join(words)


def folder(cwd: Path, slug: str) -> Path:
    """The change's screenshot folder, inside its evidence folder (git-excluded like every
    report); created."""
    write_evidence(cwd, f"changes/{slug}/evidence/.keep", "")
    out = proof.evidence_dir(cwd, slug) / "shots"
    out.mkdir(exist_ok=True)
    return out


def wanted(cwd: Path, slug: str, browser_tests: list[str]) -> list[str]:
    """The screenshot names owed: the design's testable states, else one per browser test."""
    ux = cwd / "changes" / slug / "ux.md"
    rows = design.ux_states(ux.read_text()) if ux.is_file() else []
    states = [name(str(r["screen"]), str(r["state"])) for r in rows if r["testable"]]
    return list(dict.fromkeys(states or browser_tests))


def missing(shots: Path, owed: list[str]) -> list[str]:
    return [n for n in owed if not (shots / f"{n}.png").is_file()]


def sheet(shell: Shell, shots: Path) -> Path | None:
    """One image of every screenshot (3 per row), made with ffmpeg; None when there is nothing to
    show or ffmpeg is absent or fails (the PR still lists the screenshots)."""
    if not any(shots.glob("*.png")):
        return None
    out = shots.parent / SHEET  # beside the folder, so the glob below never reads it
    tile = ("scale=320:240:force_original_aspect_ratio=decrease,"
            "pad=320:240:(ow-iw)/2:(oh-ih)/2,tile=3x3")  # fmt: skip
    rc, _ = shell.run(["ffmpeg", "-v", "error", "-y", "-pattern_type", "glob", "-i",
                       str(shots / "*.png"), "-vf", tile, "-frames:v", "1", str(out)])  # fmt: skip
    return out if rc == 0 and out.is_file() else None


def flags(shots: Path, owed: list[str]) -> list[str]:
    """The PR's "Flagged for sampling" lines for what was not captured."""
    return [f"UI state {n}: no screenshot was captured" for n in missing(shots, owed)]


TIMEOUT = 30  # seconds per driver call


def command(cwd: Path, folder: Path, driver: str) -> str:
    """The `FACTORY_SHOT` a test runs, with its name as the last word."""
    argv = [sys.executable, "-m", "factory_engine.stepkit.shots", "--cwd", str(cwd),
            "--dir", str(folder), "--driver", driver]  # fmt: skip
    return shlex.join(argv)


def capture(name: str, cwd: Path, folder: Path, driver: str) -> str:
    """Screenshot and style snapshot of the page the driver has open, as `<name>`. Never raises:
    a missing driver, a hang or a bad page leaves no file, and the PR flags the gap."""
    done = []
    try:
        shot = subprocess.run([*driver.split(), "screenshot", str(folder / f"{name}.png")],
                              capture_output=True, text=True, timeout=TIMEOUT, cwd=cwd)  # fmt: skip
        done.append(
            "screenshot" if shot.returncode == 0 else f"screenshot failed: {shot.stderr[:80]}"
        )
    except (OSError, subprocess.SubprocessError) as e:
        done.append(f"screenshot failed: {e}")
    try:
        done.append(style.snapshot(cwd, 0, name, folder.parent, drivers=(driver,)))
    except Exception as e:  # noqa: BLE001 - a capture never fails the test that asked for it
        done.append(f"style failed: {e}")
    return f"{name}: " + "; ".join(done)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="shots")
    ap.add_argument("name")
    ap.add_argument("--cwd", required=True)
    ap.add_argument("--dir", required=True)
    ap.add_argument("--driver", required=True)
    a = ap.parse_args(argv)
    print(capture(a.name, Path(a.cwd), Path(a.dir), a.driver))
    return 0  # always: the screenshot is for review, never a verdict


if __name__ == "__main__":
    raise SystemExit(main())
