"""The filesystem wall (A1-7): builders and reviewers get a sandbox that denies reads of the
holdout store, the per-visit mount and the private logs; the verifier does not."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from factory_engine.agents.port import plan
from factory_engine.config import Role
from factory_engine.context import RunContext
from factory_engine.ports import StepCall
from factory_engine.profiles import build_profile
from factory_engine.record import RunRecord
from factory_engine.repo_commands import browser_test_commands
from factory_engine.store import GitRefStore


def _profile(role: str, tmp: Path) -> dict:  # type: ignore[type-arg]
    return build_profile(
        role,
        worktree=tmp / "wt",
        repo=tmp,
        runs=tmp / "runs",
        record_ref=None,
        deny_read=[tmp / "store", tmp / "runs" / "holdout"],
    )


def test_builder_profile_denies_bash_reads_of_the_holdouts(tmp_path: Path) -> None:
    p = _profile("builder", tmp_path)
    sb = p["sandbox"]
    assert sb["enabled"] is True and sb["failIfUnavailable"] is True
    assert sb["allowUnsandboxedCommands"] is False
    assert str((tmp_path / "store").resolve()) in sb["filesystem"]["denyRead"]
    assert any(r.startswith("Read(//") and "store" in r for r in p["permissions"]["deny"])


def test_reviewer_gets_the_wall_and_the_verifier_does_not(tmp_path: Path) -> None:
    assert "sandbox" in _profile("security-claude", tmp_path)
    assert "sandbox" not in _profile("verifier", tmp_path)


def test_planned_builder_call_carries_the_wall(tmp_path: Path) -> None:
    store = tmp_path / "store"
    ctx = RunContext(
        repo=tmp_path, run_id="r", roles={"builder": Role()}, holdouts=store, worktree=tmp_path
    )
    call = StepCall("build", "run", "x.md", 1, 1, {}, role="builder")
    planned = plan(ctx, call, None, "prompt")
    assert planned.profile is not None
    deny = planned.profile["sandbox"]["filesystem"]["denyRead"]
    assert str(store.resolve()) in deny
    assert str((tmp_path / ".factory" / "runs" / "r" / "private-logs").resolve()) in deny


def test_a_milestones_builder_reads_no_private_log_of_any_other_run(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    plan_ms = {"milestones": [{"id": "M1"}, {"id": "M2"}]}
    GitRefStore(tmp_path, "r").init(RunRecord(run_id="r", flow="change", plan=plan_ms))
    runs, store = tmp_path / ".factory" / "runs", tmp_path / "store" / "slug"
    (runs / "plan-x" / "private-logs").mkdir(parents=True)  # another run's
    (runs / "r" / "wt" / "private-logs").mkdir(parents=True)  # a checkout's own folder
    # M2 and the release have not started: their folders are not there yet
    private = [runs / "r" / "private-logs", runs / "r" / "M2" / "private-logs",
               runs / "r" / "release" / "holdout", runs / "plan-x" / "private-logs",
               store, store.parent / "slug.results.jsonl"]  # fmt: skip
    ctx = RunContext(repo=tmp_path, run_id="r/M1", roles={"builder": Role()}, worktree=tmp_path,
                     holdouts=store)  # fmt: skip
    call = StepCall("build", "run", "x.md", 1, 1, {}, role="builder")
    planned = plan(ctx, call, None, "prompt")
    assert planned.profile is not None
    deny = planned.profile["sandbox"]["filesystem"]["denyRead"]
    assert {str(d.resolve()) for d in private} <= set(deny)
    assert not any("/wt/" in d for d in deny)
    rules = planned.profile["permissions"]["deny"]
    assert any(r.startswith("Read(") and r.endswith("/runs/*/*/private-logs/**)") for r in rules)


def test_wall_allows_only_registries_and_git_hosts(tmp_path: Path) -> None:
    hosts = _profile("builder", tmp_path)["sandbox"]["network"]["allowedDomains"]
    assert {
        "pypi.org",
        "registry.npmjs.org",
        "github.com",
        "index.crates.io",
        "static.crates.io",
    } <= set(hosts)
    assert "example.com" not in hosts


def test_builder_wall_lets_a_task_worktree_commit_into_the_main_git_dir(tmp_path: Path) -> None:
    fs = _profile("builder", tmp_path)["sandbox"]["filesystem"]
    assert fs["allowWrite"][0] == str((tmp_path / ".git").resolve())
    assert str((Path.home() / ".npm").resolve()) in fs["allowWrite"]  # the shared package caches
    assert "allowWrite" not in _profile("security-claude", tmp_path)["sandbox"]["filesystem"]


def test_parallel_task_visits_get_their_own_log_and_profile(tmp_path: Path) -> None:
    from factory_engine.context import call_name

    a = StepCall("build", "run", "x.md", 1, 1, {"task": {"id": "T1"}}, role="builder")
    b = StepCall("build", "run", "x.md", 1, 1, {"task": {"id": "T2"}}, role="builder")
    fix = StepCall("fix-gap", "run", "x.md", 1, 1, {"task": "T3"}, role="builder")
    assert call_name(a) != call_name(b) and call_name(fix) == "fix-gap-v1-i1-T3"
    ctx = RunContext(repo=tmp_path, run_id="r", roles={"builder": Role()}, worktree=tmp_path)
    assert plan(ctx, a, None, "p").profile_path != plan(ctx, b, None, "p").profile_path


def test_children_never_leave_a_pycache_in_a_checkout(tmp_path: Path) -> None:
    ctx = RunContext(repo=tmp_path, run_id="r", roles={"builder": Role()}, worktree=tmp_path)
    call = StepCall("verify", "run", "x.md", 1, 1, {}, role="verifier")
    assert ctx.child_env({"PATH": "/bin"}, call)["PYTHONDONTWRITEBYTECODE"] == "1"


def test_children_commit_as_the_factory(tmp_path: Path) -> None:
    ctx = RunContext(repo=tmp_path, run_id="r", roles={"builder": Role()}, worktree=tmp_path)
    call = StepCall("build", "run", "x.md", 1, 1, {}, role="builder")
    env = ctx.child_env({"GIT_AUTHOR_EMAIL": "me@x"}, call)
    for who in ("AUTHOR", "COMMITTER"):
        assert (env[f"GIT_{who}_NAME"], env[f"GIT_{who}_EMAIL"]) == ("factory", "factory@localhost")


def test_each_step_call_drives_its_own_browser_session(tmp_path: Path) -> None:
    # parallel runs shared agent-browser's default session and broke each other's hidden tests
    a = RunContext(
        repo=tmp_path, run_id="2026-12-12-a", roles={"builder": Role()}, worktree=tmp_path
    )
    b = RunContext(
        repo=tmp_path, run_id="2026-12-12-b", roles={"builder": Role()}, worktree=tmp_path
    )
    call = StepCall("hidden-tests", "run", "x.md", 1, 1, {}, role="builder")
    sa = a.child_env({"AGENT_BROWSER_SESSION": "shared"}, call)["AGENT_BROWSER_SESSION"]
    sb = b.child_env({}, call)["AGENT_BROWSER_SESSION"]
    assert sa != sb and sa != "shared"
    assert all(c.isalnum() or c in "-_" for c in sa + sb)


def test_the_browser_driver_gets_one_short_writable_socket_folder_per_run(tmp_path: Path) -> None:
    ctx = RunContext(repo=tmp_path, run_id="r1", roles={"builder": Role()}, worktree=tmp_path)
    other = RunContext(repo=tmp_path, run_id="r2", roles={"builder": Role()}, worktree=tmp_path)
    call = StepCall("build", "run", "x.md", 1, 1, {}, role="builder")
    env = ctx.child_env({}, call)
    assert env["AGENT_BROWSER_SOCKET_DIR"] == str(ctx.sockets) and ctx.sockets.is_dir()
    assert ctx.sockets != other.sockets and len(str(ctx.sockets)) < 30
    prof = build_profile(
        "builder", worktree=tmp_path, repo=tmp_path, runs=ctx.runs, record_ref=None,
        deny_read=[Path("/h/store")], sockets=ctx.sockets,
    )  # fmt: skip
    assert str(ctx.sockets.resolve()) in prof["sandbox"]["filesystem"]["allowWrite"]
    ctx.sockets.rmdir()


def test_a_builder_may_write_its_recordings_into_the_evidence_folder(tmp_path: Path) -> None:
    ev = tmp_path / "changes" / "s" / "evidence"  # w86: the sandbox refused it, the proof failed
    prof = build_profile(
        "builder", worktree=tmp_path, repo=tmp_path, runs=tmp_path / ".factory/runs/r",
        record_ref=None, deny_read=[Path("/h/store")], evidence=ev,
    )  # fmt: skip
    assert str(ev.resolve()) in prof["sandbox"]["filesystem"]["allowWrite"]


def test_no_role_gets_browser_args_added_the_builders_browser_keeps_chromes_own_sandbox(
    tmp_path: Path,
) -> None:
    # the driver is exempt from the OS sandbox, so Chrome's own sandbox starts and stays on
    ctx = RunContext(
        repo=tmp_path, run_id="r1", roles={"builder": Role(), "verifier": Role()}, worktree=tmp_path
    )
    build = StepCall("build", "run", "x.md", 1, 1, {}, role="builder")
    assert "AGENT_BROWSER_ARGS" not in ctx.child_env({}, build)
    check = StepCall("verify", "run", "x.md", 1, 1, {}, role="verifier")
    assert "AGENT_BROWSER_ARGS" not in ctx.child_env({}, check)  # not sandboxed: no need


def test_inherited_agent_browser_variables_never_reach_a_step(tmp_path: Path) -> None:
    ctx = RunContext(repo=tmp_path, run_id="r1", roles={"builder": Role()}, worktree=tmp_path)
    call = StepCall("build", "run", "x.md", 1, 1, {}, role="builder")
    env = ctx.child_env(
        {
            "AGENT_BROWSER_EXECUTABLE_PATH": "/x/evil",
            "AGENT_BROWSER_EXTENSIONS": "/x/ext",
            "AGENT_BROWSER_CONFIG": "/x/c.json",
            "AGENT_BROWSER_PROFILE": "/x/p",
        },
        call,
    )
    # only the two the engine sets itself survive
    assert {k for k in env if k.startswith("AGENT_BROWSER_")} == {
        "AGENT_BROWSER_SESSION", "AGENT_BROWSER_SOCKET_DIR",
    }  # fmt: skip


def test_a_parent_browser_args_no_sandbox_gives_a_builder_no_flag(tmp_path: Path) -> None:
    ctx = RunContext(repo=tmp_path, run_id="r1", roles={"builder": Role()}, worktree=tmp_path)
    call = StepCall("build", "run", "x.md", 1, 1, {}, role="builder")
    env = ctx.child_env({"AGENT_BROWSER_ARGS": "--no-sandbox"}, call)
    assert "AGENT_BROWSER_ARGS" not in env and "--no-sandbox" not in " ".join(env.values())


def _repo(tmp_path: Path, scripts: dict[str, str]) -> Path:
    (tmp_path / "package.json").write_text(json.dumps({"scripts": scripts}))
    (tmp_path / "pnpm-lock.yaml").write_text("")
    return tmp_path


def test_the_repos_browser_test_commands_leave_the_os_sandbox_and_nothing_else_does(
    tmp_path: Path,
) -> None:
    repo = _repo(
        tmp_path,
        {
            "test:e2e": "playwright test",
            "test:browser": "vitest run --browser.enabled",
            "db:seed:e2e": "tsx scripts/seed-e2e.ts",  # named e2e, launches no browser
            "test": "vitest run",
            "lint": "biome check",
            "typecheck": "tsc -p tsconfig.vitest.json",
            "lint:config": "eslint vitest.config.ts",
            "test:ui": "vitest --ui",
        },
    )
    cmds = browser_test_commands(repo)
    assert "pnpm run test:e2e" in cmds and "pnpm test:browser" in cmds
    assert "pnpm exec playwright test" in cmds
    assert {"pnpm test", "pnpm run test", "pnpm exec vitest run"} <= set(cmds)
    assert not any(w in c for c in cmds for w in ("seed", "lint", "typecheck", "test:ui"))
    assert "pnpm exec vitest" not in cmds
    prof = build_profile(
        "builder", worktree=repo, repo=repo, runs=repo / "r", record_ref=None,
        deny_read=[Path("/h/store")], browser_commands=cmds,
    )  # fmt: skip
    ex = prof["sandbox"]["excludedCommands"]
    assert {"agent-browser *", "pnpm run test:e2e *", "rtk pnpm run test:e2e"} <= set(ex)
    assert "pnpm exec vitest run *" in ex and not any("seed" in e or "lint" in e for e in ex)
    assert prof["sandbox"]["allowUnsandboxedCommands"] is False


def test_factory_yaml_names_the_browser_commands_too_and_a_reviewer_gets_none(
    tmp_path: Path,
) -> None:
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "factory.yaml").write_text(
        'e2e: "make browser-tests"\nchecks:\n  - {command: "cypress run --spec a"}\n'
        '  - {command: "ruff check ."}\n'
    )
    cmds = browser_test_commands(tmp_path)
    assert "make browser-tests" in cmds and "cypress run --spec a" in cmds
    assert "ruff check ." not in cmds
    prof = build_profile(
        "reviewer", worktree=tmp_path, repo=tmp_path, runs=tmp_path / "r", record_ref=None,
        deny_read=[Path("/h/store")], browser_commands=cmds,
    )  # fmt: skip
    assert prof["sandbox"].get("excludedCommands") is None


def test_a_builders_prompt_says_to_run_browser_tests_bare_and_others_do_not(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path, {"test:e2e": "playwright test"})
    call = StepCall("build", "run", "x.md", 1, 1, {}, role="builder")
    ctx = RunContext(repo=repo, run_id="r1", roles={"builder": Role()}, worktree=repo)
    text = plan(ctx, call, None, "base").stdin
    assert "no pipe, no `&&`" in text and "`pnpm run test:e2e`" in text
    (tmp_path / "x").mkdir()
    plain = RunContext(repo=tmp_path / "x", run_id="r2", roles={"builder": Role()})
    assert "## Browser tests" not in plan(plain, call, None, "base").stdin
