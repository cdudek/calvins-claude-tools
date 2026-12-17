from __future__ import annotations

import subprocess
from pathlib import Path

from factory_engine import integrate
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.kit import Kit, RealShell

ID = ["-c", "user.name=t", "-c", "user.email=t@t"]


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *ID, *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def commit(cwd: Path, name: str) -> str:
    (cwd / name).write_text(name)
    git(cwd, "add", name)
    git(cwd, "commit", "-qm", name)
    return git(cwd, "rev-parse", "HEAD")


def setup(tmp_path: Path) -> tuple[Path, Path, Kit]:
    origin, work = tmp_path / "origin", tmp_path / "work"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "master")
    commit(origin, "a")
    git(tmp_path, "clone", "-q", str(origin), str(work))
    git(work, "update-ref", integrate.local_ref("s"), "HEAD")  # GO froze the base here
    git(work, "checkout", "-q", "-b", "ms")
    commit(work, "built")
    return origin, work, Kit(change=FakeChange(), cwd=work, shell=RealShell(), now=lambda: 1.0)


SHIP = {"base": "master", "integration": "integration/s"}


def test_a_fix_on_the_base_reaches_the_milestone_through_the_local_integration_ref(
    tmp_path: Path,
) -> None:
    origin, work, kit = setup(tmp_path)
    fix = commit(origin, "fix")
    ok, _ = integrate.update(kit, SHIP, "s", "plan.md")
    assert ok
    assert git(work, "rev-parse", integrate.local_ref("s")) == fix
    git(work, "merge-base", "--is-ancestor", fix, "HEAD")


def test_a_local_integration_ref_with_its_own_commits_is_not_moved(tmp_path: Path) -> None:
    origin, work, kit = setup(tmp_path)
    commit(origin, "fix")
    git(work, "checkout", "-q", "--detach", integrate.local_ref("s"))
    own = commit(work, "merged-milestone")
    git(work, "update-ref", integrate.local_ref("s"), own)
    git(work, "checkout", "-q", "ms")
    assert not integrate.advance_local(kit, SHIP, "s")
    assert git(work, "rev-parse", integrate.local_ref("s")) == own
