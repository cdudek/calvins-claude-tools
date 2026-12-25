from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from factory_engine.agents.port import AgentRouter, plan
from factory_engine.config import Role, parse_roles
from factory_engine.context import RunContext, token_hash
from factory_engine.holdouts import mount_path, mounted, sweep
from factory_engine.ports import StepCall
from factory_engine.schema import SchemaError

FAKE = Path(__file__).with_name("fake_cli.py")
HID = "scen" + "arios"
BYPASS = (
    "--dangerously-bypass-approvals-and-sandbox",
    "--dangerously-skip-permissions",
    "--allow-dangerously-skip-permissions",
    "bypassPermissions",
)


class Env:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        for name in ("claude", "codex"):
            exe = self.bin / name
            exe.write_text(f"#!{sys.executable}\n" + FAKE.read_text())
            exe.chmod(0o755)
        self.rec = tmp_path / "rec"
        self.rec.mkdir()
        self.repo = tmp_path / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.store = tmp_path / "home" / ".factory" / HID / "app" / "chg"
        self.store.mkdir(parents=True)
        (self.store / "a.md").write_text("hidden scenario")
        self.steps = tmp_path / "steps"
        self.steps.mkdir()
        (self.steps / "p.md").write_text("Do the step.")
        self.base: dict[str, str] = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "FAKE_RECORD": str(self.rec),
            # a parent environment that carries the identity must not reach a builder
            "FACTORY_ROLE": "verifier",
            "FACTORY_TOKEN": "ambient",
        }
        self.extra = self.base  # tests add to it, also after a context was made

    def ctx(self, roles: dict[str, Role] | None = None, **kw: Any) -> RunContext:
        return RunContext(
            repo=self.repo, run_id="r1", roles=roles or {}, step_dirs=(self.steps,),
            holdouts=self.store, record_ref="refs/factory/x/run", base_env=self.base, **kw,
        )  # fmt: skip

    def calls(self) -> list[dict[str, Any]]:
        return [json.loads(p.read_text()) for p in sorted(self.rec.glob("*.json"))]


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def call(role: str | None, **kw: Any) -> StepCall:
    base: dict[str, Any] = dict(step="s", phase="run", name="p.md", visit=1, iteration=1,
                                inputs={"milestone": "M1"}, role=role)  # fmt: skip
    return StepCall(**{**base, **kw})


def test_claude_call_end_to_end(env: Env) -> None:
    ctx = env.ctx({"builder": Role(model="m1", effort="high")})
    env.extra["FAKE_REPLY"] = (
        'Done.\n<result>{"outcome": "done", "commits": ["abc"], "n": 1}</result>'
    )
    res = AgentRouter(ctx).run(call("builder"))
    assert res.output == {"outcome": "done", "commits": ["abc"], "n": 1}
    assert res.outcome is None and res.commits == ["abc"]  # the agent cannot set the outcome
    assert res.session == "sess-0" and res.model == "fake" and res.tokens == 7 and res.cost == 0.01
    (c,) = env.calls()
    argv = c["argv"]
    assert argv[:2] == ["-p", "--output-format"] and "--verbose" in argv
    assert argv[argv.index("--model") + 1] == "m1" and argv[argv.index("--effort") + 1] == "high"
    assert "Do the step." in c["stdin"] and '"milestone": "M1"' in c["stdin"]
    assert "<result>" in c["stdin"]
    assert Path(c["cwd"]).resolve() == env.repo.resolve()
    assert (env.repo / ".factory/runs/r1/logs/s-v1-i1-run.log").is_file()
    assert (env.repo / ".factory/runs/r1/profiles/s-v1-i1-profile.json").is_file()


@pytest.mark.parametrize("exit_code", ["0", "1"])
def test_every_visit_gets_its_own_temp_folder_that_is_deleted_after_it(
    env: Env, exit_code: str
) -> None:  # builders copied whole checkouts into one shared folder: 57 GB in a few days
    env.extra["FAKE_EXIT"] = exit_code
    router = AgentRouter(env.ctx())
    router.run(call("builder"))
    router.run(call("verifier"))
    one, two = (Path(c["env"]["CLAUDE_CODE_TMPDIR"]) for c in env.calls())
    assert one != two and one.parent == two.parent == Path("/tmp")
    assert not one.exists() and not two.exists()


def test_plain_text_is_not_accepted(env: Env) -> None:
    env.extra["FAKE_REPLY"] = "verdict: passed"
    res = AgentRouter(env.ctx()).run(call("builder"))
    assert res.output is None and res.outcome is None and "envelope" in res.log


def test_a_failed_child_gives_no_output(env: Env) -> None:
    env.extra["FAKE_EXIT"] = "1"
    env.extra["FAKE_REPLY"] = '<result>{"outcome": "done"}</result>'
    res = AgentRouter(env.ctx()).run(call("builder"))
    assert res.session == "sess-0"  # still reported, so a retry can find it
    assert res.output is None and "exit 1" in res.log  # a non-zero exit is never an answer


def test_missing_prompt_names_the_file(env: Env) -> None:
    res = AgentRouter(env.ctx()).run(call("builder", name="nope.md"))
    assert res.output is None and "nope.md" in res.log


# ---- resume rules ----


def test_only_a_builder_retry_resumes(env: Env) -> None:
    router = AgentRouter(env.ctx())
    router.run(call("builder", session="sid-b", feedback="tests failed"))
    for role in ("verifier", "security", "standards", "scorer", None):
        router.run(call(role, session="sid-r", correction="bad json"))
    builder, *others = env.calls()
    assert builder["argv"][builder["argv"].index("--resume") + 1] == "sid-b"
    assert "tests failed" in builder["stdin"] and "Do the step." not in builder["stdin"]
    assert len(others) == 5
    for c in others:
        assert "--resume" not in c["argv"]
        assert "Do the step." in c["stdin"] and "bad json" in c["stdin"]  # the whole prompt again


def test_codex_resume_and_sandbox_by_role(env: Env) -> None:
    roles = {r: Role(kind="codex", model="g") for r in ("builder", "verifier", "security")}
    router = AgentRouter(env.ctx(roles))
    router.run(call("builder"))
    router.run(call("builder", session="thr-1"))
    router.run(call("security", session="thr-1"))
    fresh, resumed, review = env.calls()
    assert fresh["argv"][:3] == ["exec", "--json", "--sandbox"]
    assert fresh["argv"][3] == "workspace-write" and fresh["argv"][-1] == "-"
    assert resumed["argv"][:3] == ["exec", "resume", "thr-1"]
    assert 'sandbox_mode="workspace-write"' in resumed["argv"]
    assert review["argv"][3] == "read-only" and "resume" not in review["argv"]
    assert "Do the step." in review["stdin"]


# ---- profile per role, as the child saw it ----


def test_the_profile_each_role_was_started_with(env: Env) -> None:
    router = AgentRouter(env.ctx())
    router.run(call("builder"))
    router.run(call("standards", inputs={"commands": ["git diff *"]}))
    builder, reviewer = (json.loads(c["settings"]) for c in env.calls())
    assert any(a.startswith("Edit(//") for a in builder["permissions"]["allow"])
    assert "Edit" in reviewer["permissions"]["deny"]
    assert "Bash(git diff *)" in reviewer["permissions"]["allow"]
    for p in (builder, reviewer):
        assert p["permissions"]["disableBypassPermissionsMode"] == "disable"
        assert p["hooks"]["PreToolUse"][0]["hooks"][0]["type"] == "command"


# ---- A1-7: no builder invocation is ever given the holdouts, the identity or a bypass ----


def blob(c: dict[str, Any]) -> str:
    """What a builder could be told or read. The wall itself (the sandbox's denyRead and the
    Read denies in the settings file) names the holdout paths: the OS enforces it, and the model
    is never shown the file, so it is left out here."""
    settings = json.loads(c["settings"]) if c["settings"] else {}
    settings.pop("sandbox", None)
    settings.get("permissions", {}).pop("deny", None)
    return json.dumps([c["argv"], c["env"], c["stdin"], settings, c["cwd"]])


@pytest.mark.parametrize("kind", ["claude", "codex"])
def test_builder_invocations_never_see_holdouts_identity_or_bypass(env: Env, kind: str) -> None:
    roles = {r: Role(kind=kind) for r in ("builder", "verifier", "security")}
    ctx = env.ctx(roles, token="run-secret-token")
    router = AgentRouter(ctx)
    visit_mount = str(mount_path(ctx.runs, "s", 1))
    (env.rec / "probe.txt").write_text(visit_mount)
    router.run(call("builder"))
    router.run(call("builder", session="sid", feedback="again"))
    router.run(call("security"))
    router.run(call("verifier"))
    router.run(call("builder", visit=2))
    *first, verifier, last = env.calls()
    secrets = (visit_mount, str(env.store), str(env.store.parent), "run-secret-token", "ambient")
    for c in (*first, last):
        text = blob(c)
        for s in secrets:
            assert s not in text, (kind, s)
        assert "FACTORY_ROLE" not in c["env"] and "FACTORY_TOKEN" not in c["env"]
        assert not any(b in json.dumps([c["argv"], c["env"], c["stdin"]]) for b in BYPASS)
        perms = json.loads(c["settings"])["permissions"] if c["settings"] else {}
        assert not any(b in json.dumps(perms.get("allow", [])) for b in BYPASS)
        assert perms.get("defaultMode", "default") == "default"
        assert not any(c["probe"].values())  # no mount existed while a non-verifier ran
    # the verifier alone is given the mount, the role and this run's token
    assert verifier["env"]["FACTORY_ROLE"] == "verifier"
    assert verifier["env"]["FACTORY_TOKEN"] == "run-secret-token"
    assert visit_mount in verifier["stdin"] and verifier["probe"] == {visit_mount: True}
    assert not any(b in json.dumps([verifier["argv"], verifier["env"]]) for b in BYPASS)
    assert not mount_path(ctx.runs, "s", 1).exists()  # deleted afterwards


def test_verifier_logs_and_profile_go_where_builders_are_denied(env: Env) -> None:
    router = AgentRouter(env.ctx())
    router.run(call("verifier"))
    router.run(call("builder"))
    runs = env.repo / ".factory/runs/r1"
    assert (runs / "private-logs/s-v1-i1-run.log").is_file()
    assert (runs / "private-logs/s-v1-i1-profile.json").is_file()
    assert (runs / "logs/s-v1-i1-run.log").is_file()  # the builder's own
    builder = json.loads(env.calls()[1]["settings"])
    assert "Read(//" + str(runs).lstrip("/") + "/private-logs/**)" in builder["permissions"]["deny"]


def test_the_verifier_token_is_checked_by_hash(env: Env) -> None:
    ctx = env.ctx(token="abc")
    assert token_hash("abc") != "abc" and len(token_hash("abc")) == 64
    assert "abc" not in json.dumps(plan(ctx, call("verifier"), None, "x").profile)


# ---- mount lifecycle ----


def test_mount_exists_only_during_the_block_and_is_a_private_copy(tmp_path: Path) -> None:
    src = tmp_path / "store"
    (src / "d").mkdir(parents=True)
    (src / "d" / "a.md").write_text("x")
    dest = tmp_path / "runs" / "holdout" / "v-v1"
    with mounted(src, dest) as m:
        assert m == dest and (dest / "d" / "a.md").read_text() == "x"
        assert oct(dest.stat().st_mode & 0o777) == "0o700"
        (dest / "d" / "a.md").write_text("changed")  # the store stays as it was
    assert not dest.exists() and (src / "d" / "a.md").read_text() == "x"


def test_mount_is_deleted_when_the_visit_raises(tmp_path: Path) -> None:
    src = tmp_path / "store"
    src.mkdir()
    (src / "a.md").write_text("x")
    dest = tmp_path / "holdout" / "v-v1"
    with pytest.raises(RuntimeError), mounted(src, dest):
        assert dest.exists()
        raise RuntimeError("boom")
    assert not dest.exists()


def test_mount_is_deleted_when_the_child_fails_or_times_out(env: Env) -> None:
    ctx = env.ctx({"verifier": Role(idle_timeout=0.5, deadline=5)})
    env.extra["FAKE_EXIT"] = "1"
    AgentRouter(ctx).run(call("verifier"))
    assert not mount_path(ctx.runs, "s", 1).exists()
    env.extra["FAKE_SLEEP"] = "30"
    res = AgentRouter(ctx).run(call("verifier", visit=2))
    assert res.output is None and "timeout" in res.log
    assert not mount_path(ctx.runs, "s", 2).exists()


def test_a_missing_store_is_an_error_result_not_a_leak(env: Env) -> None:
    ctx = env.ctx()
    ctx.holdouts = env.tmp / "nowhere"
    res = AgentRouter(ctx).run(call("verifier"))
    assert res.output is None and "cannot prepare" in res.log and not env.calls()


def test_no_holdouts_configured_means_no_mount(env: Env) -> None:
    ctx = env.ctx()
    ctx.holdouts = None
    AgentRouter(ctx).run(call("verifier"))
    assert "holdouts" not in env.calls()[0]["stdin"].lower()


def test_sweep_removes_leftover_mounts(tmp_path: Path) -> None:
    left = tmp_path / "holdout" / "x-v1"
    left.mkdir(parents=True)
    sweep(tmp_path)
    assert not (tmp_path / "holdout").exists()


def test_the_timeout_kills_the_agent_and_its_children(env: Env) -> None:
    env.extra["FAKE_SLEEP"] = "30"
    res = AgentRouter(env.ctx({"builder": Role(idle_timeout=0.5, deadline=5)})).run(call("builder"))
    assert res.output is None and "idle timeout" in res.log


def test_fast_mode_is_in_the_settings_for_an_opus_role_only(env: Env) -> None:
    import json

    from factory_engine.config import parse_roles

    roles = parse_roles(
        {
            "roles": {
                "builder": {"model": "opus", "fast": True},
                "verifier": {"model": "sonnet", "fast": True},
            }
        }
    )
    env.extra["FAKE_REPLY"] = '<result>{"n": 1}</result>'
    ctx = env.ctx(roles)
    AgentRouter(ctx).run(call("builder"))
    AgentRouter(ctx).run(call("verifier", step="v"))
    prof = lambda name: json.loads(  # noqa: E731
        (env.repo / f".factory/runs/r1/{name}").read_text()
    )
    assert prof("profiles/s-v1-i1-profile.json").get("fastMode") is True
    assert "fastMode" not in prof("private-logs/v-v1-i1-profile.json")
    said = (env.repo / ".factory/runs/r1/run.log").read_text()
    assert said.count("fast mode needs an opus or fable model") == 1
    c1, c2 = env.calls()
    assert c1["argv"].count("--settings") == 1 and c2["argv"].count("--settings") == 1


def test_a_fix_visit_owns_what_its_brief_lists() -> None:
    from factory_engine.agents.port import _owned

    assert _owned({"task": "M2-gap1", "owned": ["next.config.ts"]}) == ["next.config.ts"]
    assert _owned({"task": {"id": "T1", "files": ["a.ts"]}, "owned": ["b.ts"]}) == ["a.ts"]


def test_factory_yaml_tests_key_is_checked_where_the_file_is_loaded(tmp_path: Path) -> None:
    from factory_engine.config import load_roles
    from factory_engine.schema import SchemaError

    f = tmp_path / ".factory" / "factory.yaml"
    f.parent.mkdir()
    for ok in (
        "",
        "tests: {namesRequirement: true}\n",
        "tests:\n  namesRequirement: false\n",
        "tests: {names: true, timeout: 30}\n",
    ):  # another key under `tests` is someone else's
        f.write_text(ok + "roles: {builder: {model: sonnet}}\n")
        assert load_roles(tmp_path)["builder"].model == "sonnet"
    for bad, why in (("tests: true", "must be a mapping"),
                     ("tests: {namesRequirement: yes please}", "true or false")):  # fmt: skip
        f.write_text(bad + "\n")
        with pytest.raises(SchemaError, match=why):
            load_roles(tmp_path)


def test_the_engine_ships_the_references_the_prompts_name_and_every_role_may_read_them() -> None:
    from factory_engine.agents import port

    assert port._references() == [port.REFERENCES]
    for name in ("scorers.md", "hardener.md", "slop-checks.md", "review-policy.md"):
        assert (port.REFERENCES / name).is_file(), name


def test_the_skill_copy_of_the_review_policy_matches_the_engine_copy() -> None:
    from factory_engine.agents import port

    skill = Path(__file__).resolve().parents[3] / "plugins/factory/skills/run/references"
    if not skill.is_dir():
        pytest.skip("the plugin is not next to the engine")
    assert (skill / "review-policy.md").read_text() == (
        port.REFERENCES / "review-policy.md"
    ).read_text()


def test_a_usage_limit_or_logout_marks_the_agent_unavailable() -> None:
    from factory_engine.agents.parse import AgentRun
    from factory_engine.agents.port import _result

    limit = AgentRun(error="claude reported success: You've hit your 5-hour limit · resets 9am")
    assert _result(limit, 1, "").unavailable.startswith("hit your 5-hour limit")
    assert _result(AgentRun(error="Not logged in · Please run /login"), 1, "").unavailable
    # w90 fix-proof-v4: access cut mid-session, which a proof round counted as `unchanged`
    off = "Your organization has disabled Claude subscription access for Claude Code · Use a key"
    assert _result(AgentRun(error=off), 1, "").unavailable.startswith("organization has disabled")
    assert _result(AgentRun(error="claude reported error_max_turns: x"), 1, "").unavailable == ""


def test_a_builder_profile_allows_any_program_the_plan_runs_and_denies_the_publishing_ones(
    env: Env,
) -> None:
    task = {"id": "T1", "check": "cargo test --test x && pnpm vitest run", "setup": "uv sync"}
    ins = {"milestone": {"id": "M1", "tasks": [task]}, "task": task, "setup": "cargo fetch"}
    perms = plan(env.ctx(), call("builder", inputs=ins), None, "x").profile["permissions"]
    assert "Bash(*)" in perms["allow"] and "Bash(git push *)" in perms["deny"]
    session = {**ins, "task": None, "tasks": [{"id": "T9", "check": "go test ./..."}]}
    assert (
        "Bash(*)"
        in plan(env.ctx(), call("builder", inputs=session), None, "x").profile["permissions"][
            "allow"
        ]
    )
    other = plan(env.ctx(), call("reviewer", inputs=ins), None, "x").profile["permissions"]["allow"]
    assert "Bash(*)" not in other and "Bash(cargo *)" not in other  # only a builder gets broad Bash


def test_the_verifiers_may_run_the_programs_the_plan_and_the_repo_checks_name(env: Env) -> None:
    """r3 final-verify: `cargo test --test settings_store` was refused by the permission gate, so
    eleven requirements stayed UNVERIFIED. The final verifier sees the milestones, not one task."""
    task = {"id": "T1", "check": "cargo test --test x && pnpm vitest run"}
    ins = {
        "milestone": {"id": "M2"},
        "milestones": [{"id": "M1", "tasks": [task]}],
        "setup": "go mod download",
    }
    for role in ("verifier", "ux-verifier"):
        allow = plan(env.ctx(), call(role, inputs=ins), None, "x").profile["permissions"]["allow"]
        assert {"Bash(cargo *)", "Bash(cargo)", "Bash(go *)"} <= set(allow), role
    perms = plan(env.ctx(), call("verifier", inputs=ins), None, "x").profile["permissions"]
    assert {"Edit", "Write"} <= set(perms["deny"]) and not any(
        r.startswith(("Edit(", "Write(")) for r in perms["allow"]
    )  # still read-only
    other = plan(env.ctx(), call("reviewer", inputs=ins), None, "x").profile["permissions"]["allow"]
    assert "Bash(cargo *)" not in other


def test_a_builder_may_read_the_plan_folder_that_is_not_in_its_worktree(env: Env) -> None:
    """A normal plan is not on the base a task worktree is cut from (nymphes-desktop-v1, run 140):
    the builder was refused every `cd`/`grep` into the run repo and parked the run."""
    ins = {"task": {"id": "T1"}, "planDir": "/run/repo/changes/x"}
    allow = plan(env.ctx(), call("builder", inputs=ins), None, "x").profile["permissions"]["allow"]
    assert "Read(//run/repo/changes/x/**)" in allow
    assert not any(a.startswith(("Edit(//run", "Write(//run")) for a in allow)  # read-only
    assert "Bash(*)" in allow


def test_the_brief_names_the_run_repos_change_folder() -> None:
    from types import SimpleNamespace

    from factory_engine.stepkit.native import plan_dir

    env = SimpleNamespace(plan={"change": {"slug": "x"}}, ctx=SimpleNamespace(repo=Path("/r")))
    assert plan_dir(env) == "/r/changes/x"  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("yaml_builder", "inputs", "model"),
    [
        ({"kind": "claude"}, {"task": {"id": "T1", "model": "opus"}}, "opus"),
        ({"model": "claude-opus-5-6"}, {"task": {"id": "T1", "model": "haiku"}}, "claude-opus-5-6"),
        ({}, {"task": {"id": "T1"}}, "sonnet"),
        ({}, {"tasks": [{"id": "T1"}, {"id": "T2", "model": "haiku"}]}, "sonnet"),
        ({}, {"tasks": [{"id": "T1"}, {"id": "T2", "model": "opus"}]}, "opus"),
        ({}, {"task": "M1-gap1"}, "sonnet"),
    ],
)
def test_the_builder_runs_on_the_tasks_model_unless_factory_yaml_names_one(
    env: Env, yaml_builder: dict[str, str], inputs: dict[str, Any], model: str
) -> None:
    ctx = env.ctx(parse_roles({"roles": {"builder": yaml_builder}}))
    argv = plan(ctx, call("builder", inputs=inputs), None, "Do it.").argv
    assert argv[argv.index("--model") + 1] == model


def test_max_parallel_is_a_positive_builder_setting() -> None:
    assert parse_roles({"roles": {"builder": {"maxParallel": 6}}})["builder"].max_parallel == 6
    for roles in ({"builder": {"maxParallel": 0}}, {"verifier": {"maxParallel": 2}}):
        with pytest.raises(SchemaError):
            parse_roles({"roles": roles})
