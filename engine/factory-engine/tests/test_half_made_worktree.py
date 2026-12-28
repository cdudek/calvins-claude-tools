"""A worktree whose creation never reported back and that git does not know is moved aside and
made again. Only the engine's own note of making it proves that; any other folder git does not
know is named and left as it is."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest

from factory_engine import gate_run, leftovers
from factory_engine.stepkit import kit, native
from factory_engine.stepkit.kit import RealShell
from tests.test_native import _adopted, _commit, _git, call
from tests.test_tasks import World, git

BREAKS = ["no record", "no .git", "killed in checkout"]


def _break(repo: Path, wt: Path, how: str) -> None:
    """Leave `wt` as an interrupted `git worktree add` or `remove` does."""
    record = Path(_git(wt, "rev-parse", "--absolute-git-dir"))
    if how == "no record":
        shutil.rmtree(record)
    elif how == "no .git":
        (wt / ".git").unlink()
    else:  # SIGKILL mid checkout: registered, locked, no index
        _git(repo, "worktree", "lock", "--reason", "initializing", str(wt))
        (record / "index").unlink()
    (wt / "stray.txt").write_text("could be work")


def _noted(repo: Path, wt: Path) -> Path:
    """The note an `add_worktree` that never reported back leaves."""
    note = repo / ".factory" / "state" / "making" / f"{wt.name}.json"
    note.parent.mkdir(parents=True, exist_ok=True)
    (note.parent / ".gitignore").write_text("*\n")
    note.write_text(json.dumps({"path": str(wt.resolve())}))
    return note


def _records(repo: Path) -> str:
    return _git(repo, "worktree", "list", "--porcelain")


def _files(folder: Path) -> dict[str, bytes]:
    return {str(f.relative_to(folder)): f.read_bytes() for f in folder.rglob("*") if f.is_file()}


def _kept(repo: Path, wt: Path) -> Path:
    return repo / ".factory" / "kept" / f"{wt.name}-half-made"


@pytest.mark.parametrize("how", BREAKS)
def test_a_half_made_milestone_checkout_is_moved_aside_and_made_again(
    tmp_path: Path, how: str, capsys: pytest.CaptureFixture[str]
) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    repo = e.ctx.repo
    wt = native.ensure_worktree(e, "x", "M7", "main")
    mine = _commit(wt, {"mine.txt": "m"}, "work")
    _break(repo, wt, how)
    note = _noted(repo, wt)
    assert native.ensure_worktree(e, "x", "M7", "main") == wt
    assert not note.exists()
    assert _git(wt, "rev-parse", "--show-toplevel") == str(wt.resolve())
    assert _git(wt, "merge-base", "--is-ancestor", mine, "HEAD") == ""
    assert (wt / "mine.txt").exists() and not (wt / "stray.txt").exists()
    assert (_kept(repo, wt) / "stray.txt").read_text() == "could be work"
    assert not (_kept(repo, wt) / ".git").exists()  # it would name the new worktree's record
    said = [ln for ln in capsys.readouterr().err.splitlines() if str(_kept(repo, wt)) in ln]
    assert len(said) == 1


def test_a_second_half_made_folder_never_overwrites_the_first(tmp_path: Path) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    repo = e.ctx.repo
    for _ in range(2):
        wt = native.ensure_worktree(e, "x", "M7", "main")
        _break(repo, wt, "no record")
        _noted(repo, wt)
    native.ensure_worktree(e, "x", "M7", "main")
    assert (_kept(repo, wt) / "stray.txt").exists()
    assert (_kept(repo, wt).with_name(f"{wt.name}-half-made.1") / "stray.txt").exists()


def test_a_dirty_healthy_checkout_is_left_alone(tmp_path: Path) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    wt = native.ensure_worktree(e, "x", "M7", "main")
    (wt / "wip.txt").write_text("w")
    assert native.ensure_worktree(e, "x", "M7", "main") == wt
    assert (wt / "wip.txt").exists() and not _kept(e.ctx.repo, wt).exists()


@pytest.mark.parametrize("how", [*BREAKS, "bad HEAD"])
@pytest.mark.parametrize("name", ["M7", "release"])
def test_a_folder_without_a_note_is_named_and_left_as_it_is(
    tmp_path: Path, how: str, name: str
) -> None:
    """A run an earlier engine version started has no note."""
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    repo = e.ctx.repo
    wt = native.ensure_worktree(e, "x", name, "main")
    if how == "bad HEAD":
        (Path(_git(wt, "rev-parse", "--absolute-git-dir")) / "HEAD").write_text("garbage")
    else:
        _break(repo, wt, how)
    before = _files(wt), _files(repo / ".git" / "worktrees")
    with pytest.raises(RuntimeError, match=f"git cannot run in {wt}: "):
        native.ensure_worktree(e, "x", name, "main")
    with pytest.raises(RuntimeError, match=f"git cannot run in {wt}: "):
        native.release_checkout(e, call("x"), "x", "" if name == "release" else name, "main")
    assert (_files(wt), _files(repo / ".git" / "worktrees")) == before
    assert not _kept(repo, wt).exists()


def test_a_task_checkout_without_a_note_is_refused_by_name(tmp_path: Path) -> None:
    w = World(tmp_path)
    assert w.t.target().ok
    wt = w.build("T1", {"src/a.ts": "a2\n"})
    _break(w.main, wt, "no record")
    out = w.t.start("T1")
    assert not out.ok and f"git cannot run in {wt}: " in out.text
    assert (wt / "stray.txt").exists() and not _kept(w.main, wt).exists()


def test_a_renamed_repository_keeps_its_work_and_every_record(tmp_path: Path) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    old = e.ctx.repo
    wt = native.ensure_worktree(e, "x", "M7", "main")
    (wt / "staged.txt").write_text("s")
    _git(wt, "add", "staged.txt")
    (wt / "b.txt").write_text("unstaged")
    _git(old, "worktree", "add", "-q", "--detach", str(old / ".worktrees" / "loose"), "main")
    lost = _commit(old / ".worktrees" / "loose", {"only.txt": "o"}, "held by no ref")
    records = _files(old / ".git" / "worktrees")
    repo = old.rename(old.with_name("renamed"))
    e.ctx = replace(e.ctx, repo=repo, worktree=repo)
    moved = repo / ".worktrees" / "x-M7"
    with pytest.raises(RuntimeError, match="git worktree repair"):
        native.ensure_worktree(e, "x", "M7", "main")
    assert (moved / "staged.txt").exists() and (moved / "b.txt").read_text() == "unstaged"
    assert _files(repo / ".git" / "worktrees") == records
    _git(repo, "worktree", "repair", str(moved), str(repo / ".worktrees" / "loose"))
    assert _git(repo / ".worktrees" / "loose", "rev-parse", "HEAD") == lost
    assert "A  staged.txt" in _git(moved, "status", "--porcelain")


def test_recovery_leaves_the_record_of_a_worktree_whose_disk_is_away(tmp_path: Path) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    repo = e.ctx.repo
    away = tmp_path / "disk" / "w"
    _git(repo, "worktree", "add", "-q", "--detach", str(away), "main")
    away.parent.rename(tmp_path / "unplugged")
    wt = native.ensure_worktree(e, "x", "M7", "main")
    for how in ("no record", "gone"):
        if how == "gone":
            shutil.rmtree(wt)
        else:
            _break(repo, wt, how)
            _noted(repo, wt)
        native.ensure_worktree(e, "x", "M7", "main")
        assert f"worktree {away.resolve()}" in _records(repo)


def test_nothing_moves_while_the_repositorys_git_does_not_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    repo = e.ctx.repo
    wt = native.ensure_worktree(e, "x", "M7", "main")
    (wt / "wip.txt").write_text("w")
    _noted(repo, wt)
    (repo / ".git").rename(repo / ".git-away")
    (tmp_path / "cwd").mkdir()
    monkeypatch.chdir(tmp_path / "cwd")
    before = _files(wt)
    with pytest.raises(RuntimeError, match=f"git cannot run in {repo}: "):
        native.ensure_worktree(e, "x", "M7", "main")
    assert _files(wt) == before and not list((tmp_path / "cwd").iterdir())


def test_a_note_taken_back_while_waiting_moves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    repo = e.ctx.repo
    wt = native.ensure_worktree(e, "x", "M7", "main")
    note = _noted(repo, wt)
    real = leftovers._locked

    @contextmanager
    def after_the_other(lock: Path, folder: Path) -> Iterator[int]:
        note.unlink()  # its git reported back while this one waited for the lock
        with real(lock, folder) as fd:
            yield fd

    monkeypatch.setattr(leftovers, "_locked", after_the_other)
    assert leftovers.check_worktree(repo, wt) is False
    assert wt.exists() and not _kept(repo, wt).exists()


def test_a_whole_baseline_whose_add_never_reported_back_gets_its_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    repo = e.ctx.repo
    wt = repo / ".worktrees" / "base"
    monkeypatch.setattr(gate_run, "baseline_path", lambda g: wt)
    g = gate_run.Gate.__new__(gate_run.Gate)
    g.top, g.plan = repo, {}
    assert gate_run.ensure_baseline(g, "main") == (wt, None)
    _noted(repo, wt)
    g.plan = {"setup": "touch setup-ran"}
    assert gate_run.ensure_baseline(g, "main") == (wt, None)
    assert (wt / "setup-ran").exists()


ENGINE = """
import sys
from pathlib import Path
from factory_engine import leftovers
repo, wt = Path(sys.argv[1]), Path(sys.argv[2])
leftovers.add_worktree(repo, wt, ["-b", "milestone/x-M7", str(wt), "main"], "main")
"""


def _engine_killed_mid_checkout(tmp_path: Path, repo: Path, wt: Path, sleep: int) -> None:
    """SIGKILL the engine alone: its git keeps checking out."""
    mark = tmp_path / "checking-out"
    _git(repo, "config", "filter.slow.smudge", f"touch {mark}; sleep {sleep}; cat")
    (repo / ".git" / "info" / "attributes").write_text("a.txt filter=slow\n")
    engine = subprocess.Popen(
        [sys.executable, "-c", ENGINE, str(repo), str(wt)],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
    )
    end = time.monotonic() + 30
    while not mark.exists() and time.monotonic() < end:
        time.sleep(0.05)
    engine.send_signal(signal.SIGKILL)
    engine.wait()
    assert mark.exists()


def test_a_resume_waits_for_the_git_that_is_still_checking_out(tmp_path: Path) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    repo = e.ctx.repo
    wt = repo / ".worktrees" / "x-M7"
    _engine_killed_mid_checkout(tmp_path, repo, wt, 4)
    assert native.ensure_worktree(e, "x", "M7", "main") == wt
    assert _git(wt, "status", "--porcelain") == "" and not _kept(repo, wt).exists()


def test_a_resume_moves_nothing_while_the_old_git_outlasts_the_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    repo = e.ctx.repo
    wt = repo / ".worktrees" / "x-M7"
    _engine_killed_mid_checkout(tmp_path, repo, wt, 5)
    monkeypatch.setattr(leftovers, "WAIT", 0.2)
    with pytest.raises(RuntimeError, match=f"git is still making {wt}"):
        native.ensure_worktree(e, "x", "M7", "main")
    assert wt.exists() and not _kept(repo, wt).exists()
    monkeypatch.setattr(leftovers, "WAIT", 30)
    native.ensure_worktree(e, "x", "M7", "main")


@pytest.mark.parametrize("who", ["milestone", "task", "baseline"])
def test_a_hanging_checkout_ends_at_the_time_limit_and_releases_sigterm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, who: str
) -> None:
    w = World(tmp_path)
    assert w.t.target().ok
    _git(w.main, "config", "filter.hang.smudge", "sleep 60; cat")
    (w.main / ".git" / "info" / "attributes").write_text("* filter=hang\n")
    monkeypatch.setattr(kit, "TIMEOUT", 2)
    began = time.monotonic()
    if who == "task":
        assert not w.t.start("T1").ok
    elif who == "baseline":
        monkeypatch.setattr(gate_run, "baseline_path", lambda g: w.main / ".worktrees" / "base")
        g = gate_run.Gate.__new__(gate_run.Gate)
        g.top, g.plan = w.main, {}
        assert gate_run.ensure_baseline(g, "main")[1]
    else:
        wt = w.main / ".worktrees" / "x"
        assert leftovers.add_worktree(w.main, wt, ["-b", "n", str(wt), "main"], "main")[0]
    assert time.monotonic() - began < 30
    assert signal.SIGTERM not in signal.pthread_sigmask(signal.SIG_BLOCK, [])


@pytest.mark.parametrize("how", BREAKS)
def test_a_half_made_task_checkout_is_made_again_on_start(tmp_path: Path, how: str) -> None:
    w = World(tmp_path)
    assert w.t.target().ok
    wt = w.build("T1", {"src/a.ts": "a2\n"})
    mine = git(wt, "rev-parse", "HEAD")
    _break(w.main, wt, how)
    _noted(w.main, wt)
    out = w.t.start("T1")
    assert out.ok and out.path == wt, out.text
    assert git(wt, "rev-parse", "HEAD") == mine
    assert (_kept(w.main, wt) / "stray.txt").exists()


def test_a_half_made_folder_is_never_removed_as_a_finished_worktree(tmp_path: Path) -> None:
    w = World(tmp_path)
    wt = w.build("T1", {"src/a.ts": "a2\n"})
    _break(w.main, wt, "no .git")
    w.t.release_worktree("T1")
    assert (wt / "stray.txt").exists()


@pytest.mark.parametrize("command", ["target", "start"])
def test_a_folder_git_cannot_run_in_is_named_not_the_integration_branch(
    tmp_path: Path, command: str
) -> None:
    w = World(tmp_path)
    _break(w.main, w.ms, "no record")
    out = w.t.target() if command == "target" else w.t.start("T1")
    assert not out.ok and f"git cannot run in {w.ms}: " in out.text
    assert "cannot resolve" not in out.text


@pytest.mark.parametrize("name", ["M1", "release"])
@pytest.mark.parametrize("how", BREAKS)
def test_the_release_does_not_run_in_a_half_made_checkout(
    tmp_path: Path, name: str, how: str
) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    repo = e.ctx.repo
    wt = native.ensure_worktree(e, "x", name, "main")
    _break(repo, wt, how)
    _noted(repo, wt)
    got = native.release_checkout(e, call("x"), "x", "M1" if name == "M1" else "", "main")
    assert got == repo / ".worktrees" / "x-release"
    assert _git(got, "rev-parse", "--show-toplevel") == str(got.resolve())
    assert (_kept(repo, wt) / "stray.txt").exists()


def test_a_half_made_baseline_is_made_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    repo = e.ctx.repo
    wt = repo / ".worktrees" / "base"
    monkeypatch.setattr(gate_run, "baseline_path", lambda g: wt)
    g = gate_run.Gate.__new__(gate_run.Gate)
    g.top, g.plan = repo, {}
    assert gate_run.ensure_baseline(g, "main") == (wt, None)
    _break(repo, wt, "no record")
    _noted(repo, wt)
    assert gate_run.ensure_baseline(g, "main") == (wt, None)
    assert _git(wt, "rev-parse", "--show-toplevel") == str(wt.resolve())


def test_sigterm_does_not_stop_a_worktree_being_made(tmp_path: Path) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    repo = e.ctx.repo
    # the checkout's filter signals the whole group of the `git worktree add`, as a stop does
    _git(repo, "config", "filter.stop.smudge", "kill -TERM 0; cat")
    (repo / ".git" / "info" / "attributes").write_text("* filter=stop\n")
    wt = native.ensure_worktree(e, "x", "M7", "main")
    assert _git(wt, "status", "--porcelain") == ""


def test_the_hold_on_sigterm_ends_with_the_block() -> None:
    term = ["sh", "-c", "kill -TERM $$; echo alive"]
    with leftovers.unstoppable():
        assert RealShell().run(term) == (0, "alive\n")
    assert RealShell().run(term)[0] != 0
