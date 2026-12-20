"""A plan base that is a commit (`factory plan --base <sha>`) is a commit, never `origin/<sha>`."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine import integrate
from factory_engine.basetip import cut_ref, is_sha, ship_branch
from factory_engine.stepkit import simple
from factory_engine.stepkit.kit import Kit, RealShell
from tests.test_stepkit import CHANGE, TreeChange, _git, _repos

SHA = "f7da2db2090de9ebc1284119a9acd94a56138b73"


def test_cut_ref_names_a_commit_or_origins_branch() -> None:
    assert cut_ref(SHA) == SHA
    assert cut_ref(SHA[:9]) == SHA[:9]
    assert cut_ref("main") == "refs/remotes/origin/main"
    assert cut_ref("release/x") == "refs/remotes/origin/release/x"
    assert is_sha("deadbeef") and not is_sha("feature") and not is_sha("abc")


def test_ship_branch_of_a_commit_is_the_default_branch(tmp_path: Path) -> None:
    _, work = _repos(tmp_path)
    sh = RealShell()
    assert ship_branch(sh, work, SHA) == "main"
    assert ship_branch(sh, work, "release/x") == "release/x"
    _git(work, "remote", "set-head", "origin", "-d")  # no origin/HEAD: fall back to main
    assert ship_branch(sh, work, SHA) == "main"


def _sync(work: Path, base: str) -> dict[str, Any]:
    k = Kit(change=TreeChange(), cwd=work, shell=RealShell())
    out = simple.sync_run({"inputs": {"shipping": {"base": base}, "change": CHANGE}}, k)
    return dict(out["output"])


@pytest.mark.parametrize("short", [False, True])
def test_sync_with_a_commit_base_is_current_then_takes_the_merged_default_branch(
    tmp_path: Path, short: bool
) -> None:
    seed, work = _repos(tmp_path)
    sha = _git(work, "rev-parse", "HEAD^")  # the commit the candidate was cut from
    base = sha[:9] if short else sha
    assert _sync(work, base)["status"] == "current"  # not "refs/remotes/origin/<sha> conflicts"
    with (seed / "lib.py").open("w") as f:  # the candidate's base merges to main, main moves on
        f.write("y = 1\n")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-qm", "main moved")
    _git(seed, "push", "-q", "origin", "HEAD:main")
    assert _sync(work, base)["status"] == "merged"
    assert (work / "lib.py").exists()


def test_integrate_update_cuts_from_a_commit_and_from_a_branch(tmp_path: Path) -> None:
    seed, work = _repos(tmp_path)
    sha = _git(work, "rev-parse", "HEAD^")
    k = Kit(change=TreeChange(), cwd=work, shell=RealShell())
    assert integrate.tip_ref(k, {"base": sha}, "x") == sha
    assert integrate.tip_ref(k, {"base": "main"}, "x") == "refs/remotes/origin/main"
    ok, text = integrate.update(k, {"base": sha}, "x", "changes/x/plan.md")
    assert ok and sha in text
    ok, text = integrate.update(k, {"base": "main"}, "x", "changes/x/plan.md")
    assert ok and "refs/remotes/origin/main" in text
