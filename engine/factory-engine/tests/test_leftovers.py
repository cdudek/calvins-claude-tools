"""When a task or milestone ends, what was started inside its worktree stops, the folder goes, and
nothing outside it is touched or lost."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from factory_engine import leftovers
from tests.test_tasks import World, git

SLEEP = "import time; time.sleep(60)"
ENGINE = {**os.environ, leftovers.MARK: "1"}  # as the engine's own children carry it


@pytest.fixture
def procs() -> Iterator[list[subprocess.Popen[bytes]]]:
    out: list[subprocess.Popen[bytes]] = []
    yield out
    for p in out:
        p.kill()
        p.wait()


def sleeper(procs: list, cwd: Path, *args: str) -> subprocess.Popen[bytes]:
    p = subprocess.Popen([sys.executable, "-c", SLEEP, *args], cwd=cwd, start_new_session=True,
                         stdin=subprocess.DEVNULL, env=ENGINE)  # fmt: skip
    procs.append(p)
    return p


def test_a_finished_task_leaves_no_process_and_no_folder(tmp_path: Path, procs: list) -> None:
    w = World(tmp_path)
    assert w.t.target().ok
    wt = w.build("T1", {"src/a.ts": "mine\n"})
    sibling = wt.parent / f"{wt.name}0"  # the same prefix, another folder
    sibling.mkdir()
    inside = sleeper(procs, wt / "src")
    outside = [sleeper(procs, sibling), sleeper(procs, tmp_path, str(wt / "src/a.ts"))]
    (wt / "notes.txt").write_text("never added\n")

    assert w.t.finish("T1").ok

    assert inside.wait(timeout=10) is not None
    assert [p.poll() for p in outside] == [None, None]
    assert not wt.exists()
    assert (w.main / ".factory/kept" / wt.name / "notes.txt").read_text() == "never added\n"
    assert git(w.main, "status", "--porcelain", "--untracked-files=all", "--", ".factory/kept") == ""


def test_changed_tracked_files_keep_the_worktree(tmp_path: Path) -> None:
    w = World(tmp_path)
    wt = w.build("T1", {"src/a.ts": "mine\n"})
    (wt / "src/a.ts").write_text("not committed\n")
    assert not w.t.remove("T1", wt)
    assert (wt / "src/a.ts").read_text() == "not committed\n"


def test_the_checkout_itself_is_never_swept(tmp_path: Path, procs: list) -> None:
    here = sleeper(procs, tmp_path)
    leftovers.stop_in_worktree(tmp_path, tmp_path)
    assert here.poll() is None


def test_a_checkout_that_is_itself_a_worktree_is_never_swept(tmp_path: Path, procs: list) -> None:
    repo = tmp_path / ".worktrees" / "plan"
    repo.mkdir(parents=True)
    here = sleeper(procs, repo)
    leftovers.stop_in_worktree(repo, repo)
    assert here.poll() is None


def test_kept_files_outlive_the_milestone_checkout_and_never_overwrite(tmp_path: Path) -> None:
    w = World(tmp_path)
    for text in ("first\n", "second\n"):
        wt = w.build("T1", {"src/a.ts": text})
        (wt / "notes.txt").write_text(text)
        assert w.t.remove("T1", wt)
        git(w.ms, "branch", "-q", "-D", w.t.name("T1"))
    kept = w.main / ".factory" / "kept"
    assert sorted(p.read_text() for p in kept.glob("*/notes.txt*")) == ["first\n", "second\n"]
