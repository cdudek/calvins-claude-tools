"""A stop does not cut a `git worktree add` off. A folder git does not know all the same stops
the run with what a person can do; the engine moves and deletes nothing in it."""

from __future__ import annotations

import shutil
import signal
import time
from dataclasses import replace
from pathlib import Path

import pytest

from factory_engine import gate_run, leftovers
from factory_engine.stepkit import kit, native
from tests.test_native import _adopted, _git, call
from tests.test_tasks import World

BREAKS = ["no record", "no .git", "killed in checkout", "bad HEAD"]


def _break(repo: Path, wt: Path, how: str) -> None:
    """Leave `wt` as an interrupted `git worktree add` or `remove` does."""
    record = Path(_git(wt, "rev-parse", "--absolute-git-dir"))
    if how == "no record":
        shutil.rmtree(record)
    elif how == "no .git":
        (wt / ".git").unlink()
    elif how == "bad HEAD":
        (record / "HEAD").write_text("garbage")
    else:  # SIGKILL mid checkout: registered, locked, no index
        leftovers.worktree_git(repo, "unlock", str(wt))  # a milestone checkout: the run's lock
        _git(repo, "worktree", "lock", "--reason", "initializing", str(wt))
        (record / "index").unlink()
    (wt / "stray.txt").write_text("could be work")


def _files(folder: Path) -> dict[str, bytes]:
    return {str(f.relative_to(folder)): f.read_bytes() for f in folder.rglob("*") if f.is_file()}


def _refusal(wt: Path) -> str:
    return f"git cannot run in {wt}: .*git worktree remove {wt}"


@pytest.mark.parametrize("how", BREAKS)
@pytest.mark.parametrize("name", ["M7", "release"])
def test_a_half_made_checkout_stops_the_run_and_is_untouched(
    tmp_path: Path, how: str, name: str
) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    repo = e.ctx.repo
    wt = native.ensure_worktree(e, "x", name, "main")
    _break(repo, wt, how)
    before = _files(wt), _files(repo / ".git" / "worktrees")
    with pytest.raises(RuntimeError, match=_refusal(wt)):
        native.ensure_worktree(e, "x", name, "main")
    with pytest.raises(RuntimeError, match=_refusal(wt)):
        native.release_checkout(e, call("x"), "x", "" if name == "release" else name, "main")
    assert (_files(wt), _files(repo / ".git" / "worktrees")) == before


@pytest.mark.parametrize("how", ["no record", "killed in checkout"])
def test_following_the_message_lets_the_run_go_on(tmp_path: Path, how: str) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    repo = e.ctx.repo
    wt = native.ensure_worktree(e, "x", "M7", "main")
    _break(repo, wt, how)
    wt.rename(tmp_path / "aside")
    if how == "killed in checkout":
        _git(repo, "worktree", "remove", "-f", "-f", str(wt))
    assert native.ensure_worktree(e, "x", "M7", "main") == wt
    assert _git(wt, "status", "--porcelain") == ""


@pytest.mark.parametrize("how", BREAKS)
def test_a_half_made_task_or_baseline_checkout_is_refused_and_kept(
    tmp_path: Path, how: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = World(tmp_path)
    assert w.t.target().ok
    wt = w.build("T1", {"src/a.ts": "a2\n"})
    _break(w.main, wt, how)
    out = w.t.start("T1")
    assert not out.ok and f"git cannot run in {wt}: " in out.text
    monkeypatch.setattr(gate_run, "baseline_path", lambda g: wt)
    g = gate_run.Gate.__new__(gate_run.Gate)
    g.top, g.plan = w.main, {}
    assert "git cannot run in" in str(gate_run.ensure_baseline(g, "main")[1])
    w.t.release_worktree("T1")
    assert (wt / "stray.txt").exists()


@pytest.mark.parametrize("command", ["target", "start"])
def test_a_milestone_checkout_git_cannot_run_in_is_named_not_the_integration_branch(
    tmp_path: Path, command: str
) -> None:
    w = World(tmp_path)
    _break(w.main, w.ms, "no record")
    out = w.t.target() if command == "target" else w.t.start("T1")
    assert not out.ok and f"git cannot run in {w.ms}: " in out.text
    assert "cannot resolve" not in out.text


def test_a_healthy_checkout_in_a_renamed_repository_is_untouched(tmp_path: Path) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    old = e.ctx.repo
    wt = native.ensure_worktree(e, "x", "M7", "main")
    (wt / "staged.txt").write_text("s")
    _git(wt, "add", "staged.txt")
    records = _files(old / ".git" / "worktrees")
    repo = old.rename(old.with_name("renamed"))
    e.ctx = replace(e.ctx, repo=repo, worktree=repo)
    moved = repo / ".worktrees" / "x-M7"
    with pytest.raises(RuntimeError, match="git worktree repair"):
        native.ensure_worktree(e, "x", "M7", "main")
    assert _files(repo / ".git" / "worktrees") == records
    _git(repo, "worktree", "repair", str(moved))
    assert native.ensure_worktree(e, "x", "M7", "main") == moved
    assert "A  staged.txt" in _git(moved, "status", "--porcelain")


def test_a_checkout_typed_in_another_letter_case_is_healthy(tmp_path: Path) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    wt = native.ensure_worktree(e, "x", "M7", "main")
    typed = wt.parent.parent.with_name(e.ctx.repo.name.upper()) / ".worktrees" / wt.name
    if not typed.exists():
        pytest.skip("case-sensitive file system")
    assert leftovers.why_no_git(typed) == ""


def test_a_stop_during_creation_ends_with_a_whole_worktree(tmp_path: Path) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    repo = e.ctx.repo
    # the checkout's filter signals the whole group of the `git worktree add`, as a stop does
    _git(repo, "config", "filter.stop.smudge", "kill -TERM 0; cat")
    (repo / ".git" / "info" / "attributes").write_text("* filter=stop\n")
    wt = native.ensure_worktree(e, "x", "M7", "main")
    assert native.ensure_worktree(e, "x", "M7", "main") == wt
    assert _git(wt, "status", "--porcelain") == ""
    assert signal.SIGTERM not in signal.pthread_sigmask(signal.SIG_BLOCK, [])


@pytest.mark.parametrize("who", ["milestone", "task", "baseline"])
def test_a_hanging_checkout_ends_at_the_time_limit(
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
        wt = str(w.main / ".worktrees" / "x")
        assert leftovers.worktree_git(w.main, "add", "-b", "n", wt, "main")[0]
    assert time.monotonic() - began < 30
    assert signal.SIGTERM not in signal.pthread_sigmask(signal.SIG_BLOCK, [])
