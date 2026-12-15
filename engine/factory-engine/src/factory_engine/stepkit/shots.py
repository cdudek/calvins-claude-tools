"""Code-made UI captures (owner call 2026-12-15): builders no longer record proof videos, contact
sheets or style snapshots.

The hidden tests code runs on the release candidate put the app in each designed state; each saves
one screenshot of it into `FACTORY_SHOT_DIR` with the browser driver the repo already names
(best effort, a failed save never changes a verdict). Once they pass, code names the states with no
screenshot and builds one contact sheet; the PR publishes both. A gap only flags the PR for
sampling: it never blocks and never starts a proof round.

Wanted states: the testable rows of `ux.md` (`<screen>-<state>`), else one per browser test (the
test's own file stem).
"""

from __future__ import annotations

import re
from pathlib import Path

from factory_engine.stepkit import design, proof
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
