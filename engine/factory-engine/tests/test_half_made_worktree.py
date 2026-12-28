"""A worktree the engine was stopped in while git made or removed it: the folder is there, git
does not know it. It is moved aside and made again; any other git failure names the folder."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from factory_engine import gate_run, leftovers
from factory_engine.stepkit import native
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
    assert native.ensure_worktree(e, "x", "M7", "main") == wt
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
    native.ensure_worktree(e, "x", "M7", "main")
    assert (_kept(repo, wt) / "stray.txt").exists()
    assert (_kept(repo, wt).with_name(f"{wt.name}-half-made.1") / "stray.txt").exists()


def test_a_dirty_healthy_checkout_is_left_alone(tmp_path: Path) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    wt = native.ensure_worktree(e, "x", "M7", "main")
    (wt / "wip.txt").write_text("w")
    assert native.ensure_worktree(e, "x", "M7", "main") == wt
    assert (wt / "wip.txt").exists() and not _kept(e.ctx.repo, wt).exists()


def test_another_git_failure_names_the_folder_and_moves_nothing(tmp_path: Path) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    wt = native.ensure_worktree(e, "x", "M7", "main")
    record = Path(_git(wt, "rev-parse", "--absolute-git-dir"))
    (record / "HEAD").write_text("garbage")
    with pytest.raises(RuntimeError, match=f"git cannot run in {wt}: "):
        native.ensure_worktree(e, "x", "M7", "main")
    assert (wt / ".git").exists() and not _kept(e.ctx.repo, wt).exists()


def test_a_task_checkout_git_cannot_read_is_refused_by_name(tmp_path: Path) -> None:
    w = World(tmp_path)
    assert w.t.target().ok
    wt = w.build("T1", {"src/a.ts": "a2\n"})
    (Path(git(wt, "rev-parse", "--absolute-git-dir")) / "HEAD").write_text("garbage")
    out = w.t.start("T1")
    assert not out.ok and f"git cannot run in {wt}: " in out.text
    assert (wt / ".git").exists()


@pytest.mark.parametrize("how", BREAKS)
def test_a_half_made_task_checkout_is_made_again_on_start(tmp_path: Path, how: str) -> None:
    w = World(tmp_path)
    assert w.t.target().ok
    wt = w.build("T1", {"src/a.ts": "a2\n"})
    mine = git(wt, "rev-parse", "HEAD")
    _break(w.main, wt, how)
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
