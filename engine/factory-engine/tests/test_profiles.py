from __future__ import annotations

import json
from pathlib import Path

from factory_engine.guards import scenarios
from factory_engine.profiles import build_profile, guard_command

REPO = Path("/r")
WT = Path("/r/.worktrees/t1")
RUNS = REPO / ".factory/runs/r1"
REF = "refs/factory/x/run"


def profile(role: str | None, **kw):  # type: ignore[no-untyped-def]
    return build_profile(role, worktree=WT, repo=REPO, runs=RUNS, record_ref=REF, **kw)


def test_builder_writes_only_inside_its_worktree() -> None:
    p = profile("builder")["permissions"]
    assert (
        "Edit(//r/.worktrees/t1/**)" in p["allow"] and "Write(//r/.worktrees/t1/**)" in p["allow"]
    )
    assert "Read(//r/.worktrees/t1/**)" in p["allow"]
    assert not any(a in ("Edit", "Write", "Read", "Bash") for a in p["allow"])  # nothing unscoped
    for protected in ("Edit(.factory/**)", "Write(.github/**)", "Edit(changes/*/plan.md)"):
        assert protected in p["deny"]
    assert "Read(//r/.factory/runs/r1/private-logs/**)" in p["deny"]
    assert "Bash(git *)" in p["allow"] and "Bash(python3 *)" in p["allow"]


def test_the_plans_protected_globs_are_denied_too() -> None:
    p = profile("builder", protected=["vite.config.*"])["permissions"]
    assert "Edit(vite.config.*)" in p["deny"]


def test_reviewers_are_read_only_plus_their_declared_commands() -> None:
    for role in ("verifier", "security", "standards", "scorer", None, "something-new"):
        p = profile(role, commands=["pytest -q", "git diff *"])["permissions"]
        assert {"Edit", "Write", "NotebookEdit"} <= set(p["deny"]), role
        assert "Edit(//r/.worktrees/t1/**)" not in p["allow"], role
        assert "Bash(pytest -q)" in p["allow"] and "Bash(git diff *)" in p["allow"]
        assert "Bash(git *)" not in p["allow"]  # a reviewer gets no builder commands


def test_only_the_verifier_may_read_its_mount() -> None:
    mount = RUNS / "holdout/verify-v1"
    assert (
        f"Read(//{str(mount).lstrip('/')}/**)"
        in profile("verifier", mount=mount)["permissions"]["allow"]
    )
    assert str(mount) not in json.dumps(profile("builder", mount=mount))
    assert str(mount) not in json.dumps(profile("standards", mount=mount))


def test_no_profile_allows_bypass_or_another_agent() -> None:
    for role in ("builder", "verifier", None):
        p = profile(role)["permissions"]
        assert p["defaultMode"] == "default"
        assert p["disableBypassPermissionsMode"] == "disable"
        assert {"Bash(claude *)", "Bash(codex *)", "Bash(*--dangerously-*)"} <= set(p["deny"])
        assert "bypassPermissions" not in p["defaultMode"]


def test_the_guard_is_a_pretooluse_hook_by_absolute_path_and_holds_no_secret() -> None:
    hooks = profile("builder")["hooks"]["PreToolUse"]
    assert hooks[0]["matcher"] == scenarios.MATCHER
    cmd = hooks[0]["hooks"][0]["command"]
    assert str(Path(scenarios.__file__).resolve()) in cmd and f"--ref {REF}" in cmd
    assert "FACTORY_TOKEN" not in json.dumps(profile("verifier"))
    assert guard_command(REPO, None).count("--ref") == 0
