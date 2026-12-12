"""L7: preflight proves the toolchain in a fresh disposable checkout, on fixture repos."""

from __future__ import annotations

import socket
import subprocess
from pathlib import Path

import pytest

from factory_engine.stepkit.fake import FakeLegacy
from factory_engine.stepkit.kit import Kit
from factory_engine.stepkit.readiness import check_readiness
from factory_engine.stepkit.simple import preflight_run


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.email", "t@example.test")
    git(r, "config", "user.name", "t")
    (r / "README.md").write_text("fixture\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "base")
    return r


def kit_for(repo: Path) -> Kit:
    return Kit(legacy=FakeLegacy(), cwd=repo)  # the real shell: real git, real bash


def approved(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD").strip()


def port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def worktrees(repo: Path) -> int:
    return git(repo, "worktree", "list").count("\n")


def test_setup_start_and_test_all_pass_and_the_checkout_is_removed(repo: Path) -> None:
    p = port()
    res = check_readiness(
        kit_for(repo), approved(repo),
        setup="touch built.flag",
        start=f"python3 -m http.server {p} --bind 127.0.0.1",
        health=f"http://127.0.0.1:{p}/README.md",
        milestones=[{"tasks": [{"id": "T1", "check": "test -f built.flag"}]}],
    )  # fmt: skip
    assert res.ok, res.failures
    assert [n.split(":")[0] for n in res.notes] == ["setup ok", "app ok", "test ok"]
    assert worktrees(repo) == 1  # only the main checkout is left


def test_a_missing_tool_in_setup_is_named_on_one_line(repo: Path) -> None:
    res = check_readiness(kit_for(repo), approved(repo), setup="no-such-tool-xyz install")
    (line,) = res.failures
    assert line.startswith("setup: `no-such-tool-xyz install` exit 127")
    assert "missing tool: no-such-tool-xyz" in line and "\n" not in line
    assert worktrees(repo) == 1


def test_an_app_that_dies_names_its_command_and_output(repo: Path) -> None:
    res = check_readiness(
        kit_for(repo), approved(repo),
        start="echo boom; exit 3", health=f"http://127.0.0.1:{port()}/",
    )  # fmt: skip
    (line,) = res.failures
    assert line.startswith("start: `echo boom; exit 3` exit 3") and "boom" in line


def test_an_app_that_never_answers_fails_after_the_timeout(repo: Path) -> None:
    res = check_readiness(
        kit_for(repo), approved(repo),
        start="sleep 30", health=f"http://127.0.0.1:{port()}/", health_timeout=1.0,
    )  # fmt: skip
    assert "did not answer" in res.failures[0] and "`sleep 30`" in res.failures[0]


def test_a_failing_test_says_which_command_and_what_it_printed(repo: Path) -> None:
    (repo / ".factory").mkdir()
    (repo / ".factory" / "factory.yaml").write_text("checks:\n  - command: echo red-line; exit 1\n")
    res = check_readiness(kit_for(repo), approved(repo))
    (line,) = res.failures
    assert line.startswith("test: `echo red-line; exit 1` exit 1") and "red-line" in line


def test_an_empty_repo_skips_app_and_test_and_says_so(repo: Path) -> None:
    (repo / ".factory").mkdir()
    (repo / ".factory" / "factory.yaml").write_text("checks:\n  - command: exit 1\n")
    p = port()
    res = check_readiness(
        kit_for(repo), approved(repo),
        setup="if [ -f package.json ]; then touch installed; fi",  # the plan's own guard
        start="exit 9", health=f"http://127.0.0.1:{p}/",
    )  # fmt: skip
    assert res.ok and any("no toolchain" in n and "skipped" in n for n in res.notes)


def test_nothing_named_proves_nothing_and_makes_no_checkout(repo: Path) -> None:
    res = check_readiness(kit_for(repo), approved(repo))
    assert res.ok and "nothing to prove" in res.notes[0] and worktrees(repo) == 1


def test_a_checkout_that_cannot_be_made_is_a_failure_and_removes_nothing_else(repo: Path) -> None:
    res = check_readiness(kit_for(repo), "f" * 40, setup="true")
    assert res.failures[0].startswith("checkout: no fresh worktree of ffffffffffff")
    assert worktrees(repo) == 1 and (repo / "README.md").exists()


def test_preflight_fails_with_the_readiness_line_after_the_tool_checks_pass(repo: Path) -> None:
    doc = {"inputs": {"legacy": {"approved": approved(repo)}, "setup": "missing-tool-q"}}
    out = preflight_run(doc, kit_for(repo))
    assert out["output"]["status"] == "failed" and "missing tool: missing-tool-q" in out["log"]
