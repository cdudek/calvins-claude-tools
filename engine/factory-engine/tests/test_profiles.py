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
    for protected in ("Edit(.factory/**)", "Edit(.github/**)", "Edit(changes/*/plan.md)"):
        assert protected in p["deny"]
    assert "Read(//r/.factory/runs/r1/private-logs/**)" in p["deny"]
    assert "Bash(git *)" in p["allow"] and "Bash(python3 *)" in p["allow"]


def test_the_plans_protected_globs_are_denied_too() -> None:
    p = profile("builder", protected=["vite.config.*"])["permissions"]
    assert "Edit(vite.config.*)" in p["deny"]


def test_reviewers_are_read_only_plus_their_declared_commands() -> None:
    for role in ("security", "standards", "scorer", None, "something-new"):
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


def test_the_architecture_builder_edits_only_the_architecture_files() -> None:  # D12
    from factory_engine.profiles import ARCHITECTURE_EDITS, is_architecture_path

    p = profile("builder", edit_only=list(ARCHITECTURE_EDITS))
    allow, deny = p["permissions"]["allow"], p["permissions"]["deny"]
    assert "Edit(//r/.worktrees/t1/ARCHITECTURE.md)" in allow
    assert "Write(//r/.worktrees/t1/docs/adr/**)" in allow
    assert "Edit(//r/.worktrees/t1/**)" not in allow and "Write(//r/.worktrees/t1/**)" not in allow
    assert not any(
        a.startswith("Bash(")
        and a
        not in ("Bash(git diff *)", "Bash(git log *)", "Bash(git show *)", "Bash(git status *)")
        for a in allow
    )  # no python3, sed, npm: a shell write would get round the Edit list
    assert "Edit(.github/**)" in deny and "Read(//r/.factory/runs/r1/private-logs/**)" in deny
    assert "writable" not in json.dumps(p) and "allowWrite" not in json.dumps(
        profile("builder", edit_only=["ARCHITECTURE.md"], deny_read=[Path("/r/h")])
    )  # the sandbox gets no write to .git: the engine commits
    assert is_architecture_path("docs/adr/0001-x.md") and is_architecture_path("ARCHITECTURE.md")
    assert not is_architecture_path("src/ARCHITECTURE.md") and not is_architecture_path("docs/x.md")
    # a reviewer never gets the narrow edit rights, whatever it is handed
    r = profile("standards", edit_only=["ARCHITECTURE.md"])["permissions"]
    assert {"Edit", "Write"} <= set(r["deny"]) and not any("ARCHITECTURE" in a for a in r["allow"])


def test_a_protected_glob_stays_editable_for_the_task_that_owns_a_file_under_it() -> None:
    plain = profile("builder")["permissions"]["deny"]
    mine = profile("builder", owned=[".github/workflows/ci.yml"])["permissions"]["deny"]
    assert "Edit(.github/**)" in plain and "Edit(.github/**)" not in mine
    assert "Edit(changes/*/plan.md)" in mine
    # a reviewer is never handed ownership
    assert "Edit" in profile("standards", owned=[".github/x.yml"])["permissions"]["deny"]


def test_a_claude_child_never_loads_the_owners_user_settings() -> None:
    from factory_engine.agents.claude import build_argv
    from factory_engine.config import Role

    argv = build_argv(Role(), Path("/p.json"))
    assert argv[argv.index("--setting-sources") + 1] == "project,local"


def test_a_verifying_role_may_run_the_app_but_never_edit() -> None:
    for role in ("verifier", "ux-verifier"):
        p = profile(role)["permissions"]
        assert "Bash(pnpm *)" in p["allow"] and "Bash(curl *)" in p["allow"], role
        assert {"Edit", "Write"} <= set(p["deny"]), role
    assert "Bash(pnpm *)" not in profile("standards-reviewer")["permissions"]["allow"]


def test_roles_that_run_the_app_get_no_os_sandbox_but_keep_the_read_wall() -> None:
    """The OS sandbox refuses a local port and a browser launch (f5: EPERM on the dev server), so
    the UX verifier runs like the verifier: Read denies and the guard hook keep holdouts out."""
    wall = [Path("/h/store")]
    ux = profile("ux-verifier", deny_read=wall)
    assert "sandbox" not in ux and "Read(//h/store/**)" in ux["permissions"]["deny"]
    assert "Bash(agent-browser *)" in ux["permissions"]["allow"]
    assert profile("builder", deny_read=wall)["sandbox"]["enabled"]
    assert profile("hardener", deny_read=wall)["sandbox"]["enabled"]


def test_only_a_builder_with_the_app_to_run_gets_localhost_and_the_browser_outside_the_sandbox() -> (
    None
):
    wall = [Path("/h/store")]
    b = profile("builder", deny_read=wall)
    assert b["sandbox"]["network"]["allowLocalBinding"] is True
    assert b["sandbox"]["excludedCommands"] == ["agent-browser *"]  # Chrome cannot start inside it
    assert b["sandbox"]["enabled"] and b["sandbox"]["allowUnsandboxedCommands"] is False
    assert {"Bash(agent-browser *)", "Bash(curl *)"} <= set(b["permissions"]["allow"])
    assert "Bash(factory style *)" in b["permissions"]["allow"]  # every segment of the style pipe
    for role in ("hardener", "builder"):
        kw = {"edit_only": ["ARCHITECTURE.md"]} if role == "builder" else {}
        sb = profile(role, deny_read=wall, **kw)["sandbox"]
        assert "allowLocalBinding" not in sb["network"] and "excludedCommands" not in sb


def test_a_builder_may_read_and_list_but_the_store_stays_closed_to_cat() -> None:
    """The read-only shell commands are allowed; the walls that keep the hidden-test store out of
    a Bash child do not depend on the allow list."""
    store = Path("/h/store")
    p = profile("builder", deny_read=[store, Path("/r/.factory/runs/r1/holdout")])
    for c in ("cat", "ls", "grep", "sed -n", "echo", "mkdir", "test", "wc", "head", "tail"):
        assert f"Bash({c} *)" in p["permissions"]["allow"], c
    assert "Read(//h/store/**)" in p["permissions"]["deny"]
    assert p["sandbox"]["filesystem"]["denyRead"] == ["/h/store", "/r/.factory/runs/r1/holdout"]
    marker = "scen" + "arios"  # the guard's own word for the hidden folder
    event = {
        "tool_name": "Bash",
        "cwd": "/r",
        "tool_input": {"command": f"cat /u/.factory/{marker}/x/a.md"},
    }
    assert scenarios.guard(event, {}, {}) is not None  # still denied for a builder


def test_builders_and_verifiers_may_look_a_command_up_but_never_run_any_command() -> None:
    """A refused `command -v agent-browser` made a builder skip its browser proof."""
    for role in ("builder", "verifier"):
        allow = profile(role)["permissions"]["allow"]
        assert {"Bash(command -v *)", "Bash(which *)"} <= set(allow), role
        assert "Bash(command *)" not in allow, role


def test_a_builder_may_run_the_program_of_every_command_the_plan_makes_it_run() -> None:
    """r3: the task check ran `cargo test`, the profile allowed only pnpm; the headless builder
    was refused and returned `blocked`. The first word is granted, whatever the stack."""
    from factory_engine.profiles import program_rules

    got = program_rules([
        "pnpm tsc --noEmit && cargo test --test session_edit",
        "test ! -f package.json || (pnpm install && pnpm exec playwright install chromium)",
        "RUST_LOG=debug cargo fmt --check | tail -5; scripts/ci-local",
        "echo $(cargo --version)",
    ])  # fmt: skip
    assert {"cargo", "cargo *", "scripts/ci-local", "./scripts/ci-local *"} <= set(got)
    assert not {"pnpm", "pnpm *", "test", "test *", "tail", "echo"} & set(got)  # already allowed
    allow = profile("builder", programs=["cargo test && uv run pytest"])["permissions"]["allow"]
    assert "Bash(cargo *)" in allow and "Bash(cargo)" in allow
    assert "Bash(cargo *)" not in profile("builder")["permissions"]["allow"]
