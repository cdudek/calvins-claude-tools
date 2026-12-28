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

import hashlib
import os
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from factory_engine import ledger

STORE = "scenarios"  # the store folder's name, kept out of plain source as 1.x does


def store_dir(repo: Path, slug: str) -> Path:
    """This change's folder in the holdout store: ~/.factory/<store>/<main checkout>/<slug>.
    The main checkout's name, also when `repo` is one of its worktrees (as 1.x names it). OSError
    when git cannot say: a worktree's own name would lead to an empty store."""
    return Path.home() / ".factory" / STORE / _main_checkout(repo).name / slug


def _main_checkout(repo: Path) -> Path:
    for _ in range(3):
        p = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True, text=True,
        )  # fmt: skip
        if p.returncode == 0 and p.stdout.strip():
            return Path(p.stdout.strip()).parent
        if not any((d / ".git").exists() for d in (repo, *repo.resolve().parents)):
            return repo  # no repository at all
    raise OSError(f"cannot find the hidden tests of {repo}: {p.stderr.strip()[-200:]}")


def digest(folder: Path) -> str | None:
    """The one digest of a change's hidden tests (names and contents); None when there are none.
    The verifier repeats it, the receipts compare it. The whole folder, not only the files a
    verifier selected by `covers`: a change to any hidden test asks for a fresh verification."""
    files = sorted(p for p in folder.rglob("*") if p.is_file()) if folder.is_dir() else []
    if not files:
        return None
    parts = [f"{p.relative_to(folder)}:{hashlib.sha1(p.read_bytes()).hexdigest()}" for p in files]
    return ledger.digest(*parts)


def ids(folder: Path) -> list[str]:
    """The id of each hidden scenario in the folder: its file name without the extension. The
    runnable tests (`tests/`) are run by code, never answered by an agent: they are not listed."""
    return sorted(p.stem for p in folder.glob("*") if p.is_file()) if folder.is_dir() else []


def tests(folder: Path) -> list[Path]:
    """The runnable hidden tests the writer stored in `folder/tests/`, in order."""
    return sorted((folder / "tests").glob("test-*.py")) if folder.is_dir() else []


def results_file(repo: Path, slug: str) -> Path:
    """Where the verifier's per-check results are kept: beside the store, never in the repo or the
    shared ledger a builder reads. Outside the folder `digest` covers."""
    return store_dir(repo, slug).parent / f"{slug}.results.jsonl"


def withheld_file(repo: Path, slug: str) -> Path:
    """The hidden checks the owner shipped without (`ship what passes`), by id: private like the
    results, because the shared ledger a builder reads must not say which check fails."""
    return store_dir(repo, slug).parent / f"{slug}.withheld.json"


def setup_file(repo: Path, slug: str) -> Path:
    """The tests that got past their setup on the base commit (ids), beside the results: a later
    SETUP failure of such a test is a product regression, not a broken test."""
    return store_dir(repo, slug).parent / f"{slug}.setup.json"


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
