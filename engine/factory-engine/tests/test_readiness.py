"""L7: preflight proves the toolchain in a fresh disposable checkout, on fixture repos."""

from __future__ import annotations

import json
import socket
import subprocess
from pathlib import Path

import pytest

from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.kit import Kit
from factory_engine.stepkit.readiness import check_readiness, missing_config, plan_problem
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
    return Kit(change=FakeChange(), cwd=repo)  # the real shell: real git, real bash


def approved(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD").strip()


def port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


READY = {"setup": "true", "milestones": [{"id": "M1", "tasks": [{"id": "T1", "check": "true"}]}]}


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
    assert [n.split(":")[0] for n in res.notes] == ["setup ok", "test ok", "app ok"]
    assert worktrees(repo) == 1  # only the main checkout is left


def test_the_test_sees_the_approved_commit_not_what_the_app_wrote(repo: Path) -> None:
    # hello-v3 f11: `next dev` appended its agent rules to AGENTS.md, then `ci-local --cheap`
    # refused the dirty tree and the run blocked at preflight
    p = port()
    res = check_readiness(
        kit_for(repo), approved(repo),
        start=f"echo dirty >> README.md; python3 -m http.server {p} --bind 127.0.0.1",
        health=f"http://127.0.0.1:{p}/README.md",
        milestones=[{"tasks": [{"id": "T1", "check": "test -z \"$(git status --porcelain)\""}]}],
    )  # fmt: skip
    assert res.ok, res.failures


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
    doc = {"inputs": {**READY, "change": {"approved": approved(repo)}, "setup": "missing-tool-q"}}
    out = preflight_run(doc, kit_for(repo))
    assert out["output"]["status"] == "failed" and "missing tool: missing-tool-q" in out["log"]


# ---- the approved plan: reachable from the base or the plan branch (defect: run f2) ----


def commit_plan(repo: Path, block: dict[str, object] | None = None) -> str:
    plan = {"change": "x", "milestones": [], **(block or {})}
    (repo / "changes/x").mkdir(parents=True, exist_ok=True)
    (repo / "changes/x/plan.md").write_text(
        "# p\n\n```json factory\n" + json.dumps(plan) + "\n```\n"
    )
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "plan")
    return approved(repo)


def change_of(sha: str) -> dict[str, str]:
    return {"planPath": "changes/x/plan.md", "approved": sha, "slug": "x"}


def test_a_plan_on_the_plan_branch_is_usable_before_it_is_merged(repo: Path) -> None:
    git(repo, "checkout", "-q", "-b", "plan/x")  # what `factory plan` creates
    sha = commit_plan(repo)
    git(repo, "checkout", "-q", "main")  # the run starts from the base, which lacks the plan
    assert not (repo / "changes/x/plan.md").exists()
    assert plan_problem(kit_for(repo), change_of(sha), "main") == ""
    doc = {"inputs": {"change": change_of(sha), **READY}}
    out = preflight_run(doc, kit_for(repo))
    assert out["output"]["status"] == "passed", out  # f2: "PREFLIGHT FAIL the plan is on plan/..."


def test_a_plan_on_the_base_or_on_head_is_usable_too(repo: Path) -> None:
    sha = commit_plan(repo)
    assert plan_problem(kit_for(repo), change_of(sha), "main") == ""
    git(repo, "checkout", "-q", "-b", "elsewhere")
    git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "w",
    )
    assert plan_problem(kit_for(repo), change_of(sha), "main") == ""  # an ancestor of HEAD


def test_a_plan_on_any_other_branch_is_usable_from_another_checkout(repo: Path) -> None:
    git(repo, "checkout", "-q", "-b", "2026-12-19-other-r3")  # not plan/x, not the base
    sha = commit_plan(repo)
    git(repo, "checkout", "-q", "main")
    assert plan_problem(kit_for(repo), change_of(sha), "main") == ""


def test_a_plan_no_branch_can_reach_is_refused_with_why(repo: Path) -> None:
    git(repo, "checkout", "-q", "--detach")
    sha = commit_plan(repo)  # a commit nothing points at once HEAD moves on
    git(repo, "checkout", "-q", "main")
    why = plan_problem(kit_for(repo), change_of(sha), "main")
    assert "is on no branch this run can reach" in why and "plan/x" in why
    assert "not a commit" in plan_problem(kit_for(repo), change_of("f" * 40), "main")
    gone = {**change_of(approved(repo)), "planPath": "changes/x/missing.md"}
    assert "does not exist at approved" in plan_problem(kit_for(repo), gone, "main")
    out = preflight_run({"inputs": {"change": change_of(sha), **READY}}, kit_for(repo))
    assert out["output"]["status"] == "failed" and out["log"].startswith("PREFLIGHT FAIL")


def test_preflight_entries_stop_the_build_or_become_items(repo: Path) -> None:
    ok = {"preflight": ["true", {"cmd": 'test -n "$NOPE_SET"', "neededBy": ["verify"]}]}
    sha = commit_plan(repo, ok)
    out = preflight_run({"inputs": {"change": change_of(sha), **READY}}, kit_for(repo))
    # a credential only verify needs holds back verify, not the build: an item, the run goes on
    assert out["output"]["status"] == "passed"
    (item,) = out["items"]
    assert (
        item["kind"] == "credential"
        and item["neededBy"] == ["verify"]
        and "NOPE_SET" in item["reason"]
    )
    git(repo, "rm", "-q", "-f", "changes/x/plan.md")
    sha = commit_plan(repo, {"preflight": ["echo no key >&2; exit 4"]})
    out = preflight_run({"inputs": {"change": change_of(sha), **READY}}, kit_for(repo))
    assert out["output"]["status"] == "failed"
    assert "`echo no key >&2; exit 4` exit 4" in out["log"] and "no key" in out["log"]


# ---- what is missing is named before any agent runs ----

UI = [{"id": "M1", "ui": True, "tasks": [{"id": "T1", "check": "none: the builder names it"}]}]


def test_every_missing_item_is_one_line_naming_what_to_set(repo: Path) -> None:
    lines = missing_config(repo, "", "", "", UI)
    assert [ln.split(":")[0] for ln in lines] == ["setup", "check", "start", "health"]
    assert all(".factory/factory.yaml" in ln for ln in lines)


def test_a_lockfile_a_profile_or_an_opt_out_satisfies_each_item(repo: Path) -> None:
    (repo / "package-lock.json").write_text("{}")
    (repo / ".factory").mkdir()
    (repo / ".factory/factory.yaml").write_text(
        "checks: [{command: 'true'}]\nstart: 'serve $PORT'\nhealth: 'http://127.0.0.1:$PORT/'\n"
    )
    assert missing_config(repo, "", "", "", UI) == []
    assert [ln.split(":")[0] for ln in missing_config(repo, "", "none: no app", "", UI)] == []
    (repo / ".factory/factory.yaml").write_text("checks: []\nchecks_reason: docs only\n")
    assert [ln.split(":")[0] for ln in missing_config(repo, "", "", "", UI)] == ["start", "health"]
    assert missing_config(repo, "", "", "", []) == []


def test_preflight_refuses_with_those_lines_before_anything_runs(repo: Path) -> None:
    sha = commit_plan(repo)
    out = preflight_run({"inputs": {"change": change_of(sha), "milestones": UI}}, kit_for(repo))
    assert out["output"]["status"] == "failed"
    assert out["log"].count("\n") == 3 and out["log"].startswith("preflight: setup:")
