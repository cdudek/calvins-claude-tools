"""Holdout isolation by the filesystem (A1-7).

The store keeps the holdouts. A verifier visit gets a private copy in a per-visit folder under
`.factory/runs/<id>/holdout/`; the folder is deleted when the visit ends, also on an error. No
other step is ever given its path. The guard denies every other child the folder's name.

Known limit: the folder is only as hidden as the host filesystem makes it. A Claude child is kept
out by its profile and the guard. A Codex child in `--sandbox workspace-write` can still read
files outside its workspace (see the milestone notes), so for Codex the protection is that no
builder is given the path and that the folder exists only while the verifier runs.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


def mount_path(runs: Path, step: str, visit: int) -> Path:
    return runs / "holdout" / f"{step}-v{visit}"


@contextmanager
def mounted(src: Path | None, dest: Path) -> Iterator[Path | None]:
    """Copy `src` to `dest` for the length of the `with` block. No `src`: nothing is mounted."""
    if src is None:
        yield None
        return
    shutil.rmtree(dest, ignore_errors=True)  # a mount a crashed run left behind
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, dest)
        for root, dirs, files in os.walk(dest):
            for name in (*dirs, *files):
                p = Path(root) / name
                p.chmod(0o700 if p.is_dir() else 0o600)
        dest.chmod(0o700)
        yield dest
    finally:
        shutil.rmtree(dest, ignore_errors=True)
        try:
            dest.parent.rmdir()  # the `holdout/` folder too, once it is empty
        except OSError:
            pass


def sweep(runs: Path) -> None:
    """Remove every mount a crashed run left behind (called when a run starts or resumes)."""
    shutil.rmtree(runs / "holdout", ignore_errors=True)
