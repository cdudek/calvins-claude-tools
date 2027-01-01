"""CI and a protected default branch for every app repo the factory works in: the workflow is
derived from the repo's own files, shipped as its own PR, and the ruleset follows once CI ran."""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from factory_engine import ci_bootstrap as ci
from factory_engine import cli_go, cli_plan

GH = json.dumps({"nameWithOwner": "o/r", "defaultBranchRef": {"name": "main"}})
WF = ".github/workflows/ci.yml"


def jobs_of(text: str) -> dict[str, Any]:
    return dict(yaml.safe_load(text)["jobs"])


def js_cargo(root: Path) -> Path:
    (root / "package.json").write_text(
        json.dumps(
            {
                "packageManager": "pnpm@10.0.0",
                "scripts": {
                    "build": "vite build",
                    "test": "vitest run",
                    "lint": "eslint .",
                    "format:check": "prettier --check .",
                    "e2e": "playwright test",
                    "e2e:smoke": "playwright test --grep @smoke",
                },
                "devDependencies": {"@playwright/test": "1.0.0", "typescript": "5"},
            }
        )
    )
    (root / "tsconfig.json").write_text("{}")
    (root / "pnpm-lock.yaml").write_text("")
    (root / "Cargo.toml").write_text('[workspace]\nmembers = ["a"]\n')
    return root


def uv_only(root: Path) -> Path:
    (root / "pyproject.toml").write_text(
        "[tool.ruff]\nline-length = 100\n[tool.mypy]\nstrict = true\n"
    )
    (root / "uv.lock").write_text("")
    (root / "tests").mkdir()
    return root


# ---- the workflow ----


def test_a_pnpm_and_cargo_repo_gets_chained_jobs_cheapest_first(tmp_path: Path) -> None:
    text = ci.workflow_text(js_cargo(tmp_path), [])
    jobs = jobs_of(text)
    order = ["pr-title", "format", "lint", "unit", "build", "e2e-smoke", "release"]
    assert list(jobs) == order
    for prev, job in zip(order, order[1:], strict=False):
        assert jobs[job]["needs"] == prev
    assert {j["runs-on"] for j in jobs.values()} == {"ubuntu-latest"}
    lint = [s["run"] for s in jobs["lint"]["steps"] if "run" in s]
    assert "pnpm run lint" in lint and "pnpm exec tsc --noEmit" in lint  # tsconfig, no script
    assert any("clippy" in c for c in lint)
    uses = {s.get("uses", "") for j in jobs.values() for s in j["steps"]}
    assert {"pnpm/action-setup@v4", "Swatinem/rust-cache@v2", "actions/cache@v4"} <= uses
    smoke = [s["run"] for s in jobs["e2e-smoke"]["steps"] if "run" in s]
    assert "pnpm run e2e:smoke" in smoke  # the smoke subset, never the whole suite, in CI
    assert any("playwright install" in c for c in smoke)


def test_the_workflow_is_stack_agnostic_and_names_no_app(tmp_path: Path) -> None:
    text = ci.workflow_text(js_cargo(tmp_path), []).lower()
    assert "nymphes" not in text and "tauri" not in text


def test_pr_runs_cancel_and_a_push_to_the_default_branch_never_does(tmp_path: Path) -> None:
    doc = yaml.safe_load(ci.workflow_text(js_cargo(tmp_path), [], "trunk"))
    assert doc["concurrency"]["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"
    assert doc[True]["push"]["branches"] == ["trunk"]  # PyYAML reads `on` as True
    assert doc["jobs"]["release"]["if"] == "github.event_name == 'push'"


def test_releases_are_tag_only_with_no_commit_back(tmp_path: Path) -> None:
    rc = json.loads(ci.releaserc_text())
    names = [p if isinstance(p, str) else p[0] for p in rc["plugins"]]
    assert names == [
        "@semantic-release/commit-analyzer",
        "@semantic-release/release-notes-generator",
        "@semantic-release/github",
    ]  # no git or exec plugin: nothing is committed to the default branch
    release = jobs_of(ci.workflow_text(js_cargo(tmp_path), []))["release"]
    assert release["permissions"] == {"contents": "write"}
    assert any("semantic-release" in s.get("run", "") for s in release["steps"])


def test_a_uv_only_repo_gets_python_jobs_and_no_node(tmp_path: Path) -> None:
    jobs = jobs_of(ci.workflow_text(uv_only(tmp_path), []))
    assert list(jobs) == ["pr-title", "format", "lint", "unit", "release"]  # nothing to build
    runs = {j: [s["run"] for s in jobs[j]["steps"] if "run" in s] for j in jobs}
    assert "uv run ruff format --check ." in runs["format"]
    assert "uv run pytest" in runs["unit"] and "uv sync --frozen" in runs["unit"]
    uses = {s.get("uses", "") for j in ("format", "lint", "unit") for s in jobs[j]["steps"]}
    assert "astral-sh/setup-uv@v5" in uses and not any("setup-node" in u for u in uses)


def test_factory_yaml_checks_win_for_the_job_they_belong_to(tmp_path: Path) -> None:
    js_cargo(tmp_path)
    jobs = ci.job_commands(tmp_path, ["make lint", "make test", "scripts/ci-local --cheap"])
    assert jobs["lint"] == ["make lint"] and jobs["unit"] == ["make test"]
    assert jobs["format"] == ["pnpm run format:check", "cargo fmt --all --check"]  # filled in
    assert not any("ci-local" in c for cmds in jobs.values() for c in cmds)


def test_a_job_with_no_command_is_not_emitted_and_needs_skips_it(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"test": "vitest"}}))
    jobs = jobs_of(ci.workflow_text(tmp_path, []))
    assert list(jobs) == ["pr-title", "unit", "release"]
    assert jobs["unit"]["needs"] == "pr-title" and jobs["release"]["needs"] == "unit"


def test_a_command_with_a_colon_stays_valid_yaml(tmp_path: Path) -> None:
    jobs = jobs_of(ci.workflow_text(tmp_path, ['echo "a: b" && make test']))
    assert jobs["unit"]["steps"][-1]["run"] == 'echo "a: b" && make test'


# ---- the ruleset ----


def test_required_checks_are_the_pr_jobs_never_the_release(tmp_path: Path) -> None:
    text = ci.workflow_text(js_cargo(tmp_path), [])
    assert ci.required_contexts([text]) == [
        "pr-title", "format", "lint", "unit", "build", "e2e-smoke"
    ]  # fmt: skip
    push_only = "on: {push: {}}\njobs: {a: {runs-on: x}}\n"
    assert ci.required_contexts([push_only]) == []


def test_the_ruleset_requires_prs_squash_and_the_ci_jobs_and_forbids_force_and_delete() -> None:
    body = ci.ruleset_body(["pr-title", "unit"])
    rules = {r["type"]: r.get("parameters") for r in body["rules"]}
    assert set(rules) == {"deletion", "non_fast_forward", "pull_request", "required_status_checks"}
    assert rules["pull_request"]["allowed_merge_methods"] == ["squash"]
    checks = rules["required_status_checks"]["required_status_checks"]
    assert [c["context"] for c in checks] == ["pr-title", "unit"]
    assert body["conditions"]["ref_name"]["include"] == ["~DEFAULT_BRANCH"]
    assert body.get("bypass_actors", []) == []


# ---- ensure: what it asks GitHub and what it does ----


class Gh:
    """A scripted `git` and `gh`: the first handler whose prefix matches answers."""

    def __init__(self, **have: Any) -> None:
        self.calls: list[list[str]] = []
        self.have = have
        self.added: dict[str, str] = {}

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        self.calls.append(argv)
        h = self.have
        if argv[:2] == ["git", "remote"]:
            return (0, "git@github.com:o/r.git") if h.get("origin", True) else (2, "")
        if argv[:3] == ["gh", "repo", "view"]:
            return (0, GH) if h.get("gh", True) else (1, "not logged in")
        if argv[:2] == ["git", "ls-tree"]:
            return 0, h.get("tree", "")
        if argv[:2] == ["git", "show"]:
            return 0, h.get("workflow", "")
        if argv[:3] == ["gh", "run", "list"]:
            return 0, json.dumps([{"conclusion": "success"}] if h.get("ran") else [])
        if argv[:2] == ["gh", "api"] and "rules/branches" in argv[2]:
            return 0, json.dumps(h.get("rules", []))
        if argv[:2] == ["gh", "api"] and argv[2].endswith("/protection"):
            return (0, "{}") if h.get("classic") else (1, "Not Found")
        if argv[:2] == ["gh", "api"] and argv[2] == "-X":
            path, verb = argv[4], argv[3]
            body = (
                json.loads(Path(argv[argv.index("--input") + 1]).read_text())
                if "--input" in argv
                else {}
            )
            if "allow_auto_merge=true" in argv:  # the repo settings call, not protection
                self.have.setdefault("settings", []).append(path)
                return 0, "{}"
            self.have.setdefault("sent", []).append((verb, path, body))
            refused = h.get("refuse", ())
            return (1, "HTTP 403: upgrade") if verb in refused else (0, "{}")
        if argv[:3] == ["gh", "pr", "list"]:
            return 0, json.dumps(h.get("open", []))
        if argv[:2] == ["git", "rev-parse"]:  # the commit the factory made on its own branch
            return (0, "c" * 40 + "\n") if h.get("own", True) else (1, "")
        if argv[:3] == ["git", "worktree", "add"] and h.get("src"):  # the base's files
            shutil.copytree(h["src"], argv[-2], dirs_exist_ok=True)
        if argv[:2] == ["git", "add"] and cwd is not None:
            self.added = {f: (cwd / f).read_text() for f in argv[2:]}
        if argv[:3] == ["gh", "pr", "create"]:
            return 0, "https://github.com/o/r/pull/9\n"
        return 0, ""


def ran(sh: Gh, *prefix: str) -> list[list[str]]:
    return [c for c in sh.calls if c[: len(prefix)] == list(prefix)]


def test_no_origin_or_no_gh_is_one_line_and_nothing_else(tmp_path: Path) -> None:
    sh = Gh(origin=False)
    assert ci.ensure(tmp_path, sh, out=lambda _: None) == [
        "no origin remote: CI and branch protection not checked"
    ]
    sh = Gh(gh=False)
    (line,) = ci.ensure(tmp_path, sh, out=lambda _: None)
    assert "could not read the GitHub repo" in line and not ran(sh, "git", "push")


def test_no_workflow_opens_its_own_small_pr_from_the_default_branch(tmp_path: Path) -> None:
    sh = Gh(src=js_cargo(tmp_path))
    lines = ci.ensure(tmp_path, sh, out=lambda _: None)
    assert lines[0] == "no CI workflow on main" and "pull/9" in lines[1]
    (add,) = ran(sh, "git", "worktree", "add")
    assert add[-1] == "origin/main" and ci.BRANCH in add  # cut from the default branch's tip
    assert set(sh.added) == {WF, ci.RELEASERC}
    assert '"pnpm run lint"' in sh.added[WF]
    (pr,) = ran(sh, "gh", "pr", "create")
    assert pr[pr.index("--title") + 1].startswith("ci: ")  # a Conventional Commit title
    assert ran(sh, "git", "push") and ran(sh, "git", "worktree", "remove")
    assert not [
        c
        for c in ran(sh, "gh", "api")
        if "allow_auto_merge=true" not in c and not c[-1].endswith("actions/permissions")
    ]  # no ruleset yet


def test_a_bootstrap_pr_that_is_open_is_not_opened_twice(tmp_path: Path) -> None:
    sh = Gh(open=[{"url": "https://github.com/o/r/pull/4"}])
    lines = ci.ensure(tmp_path, sh, out=lambda _: None)
    assert "pull/4" in lines[1] and not ran(sh, "git", "push")


def test_a_workflow_that_has_not_run_gets_no_ruleset_yet(tmp_path: Path) -> None:
    sh = Gh(tree=WF, ran=False)
    (line,) = ci.ensure(tmp_path, sh, out=lambda _: None)
    assert "ruleset follows once CI has run" in line and "sent" not in sh.have


def test_after_the_first_run_the_ruleset_is_created_with_the_workflows_job_names(
    tmp_path: Path,
) -> None:
    wf = ci.workflow_text(js_cargo(tmp_path), [])
    sh = Gh(tree=WF, ran=True, workflow=wf)
    (line,) = ci.ensure(tmp_path, sh, out=lambda _: None)
    ((verb, path, body),) = sh.have["sent"]
    assert (verb, path) == ("POST", "repos/o/r/rulesets") and "ruleset" in line
    required = next(r for r in body["rules"] if r["type"] == "required_status_checks")
    names = [c["context"] for c in required["parameters"]["required_status_checks"]]
    assert names == ["pr-title", "format", "lint", "unit", "build", "e2e-smoke"]


def test_a_protected_branch_is_left_alone(tmp_path: Path) -> None:
    for sh in (Gh(tree=WF, ran=True, rules=[{"type": "pull_request"}]),
               Gh(tree=WF, ran=True, classic=True)):  # fmt: skip
        assert ci.ensure(tmp_path, sh, out=lambda _: None) == [] and "sent" not in sh.have


def test_refused_rulesets_fall_back_to_classic_protection_and_squash_only(tmp_path: Path) -> None:
    wf = ci.workflow_text(js_cargo(tmp_path), [])
    sh = Gh(tree=WF, ran=True, workflow=wf, refuse=("POST",))
    (line,) = ci.ensure(tmp_path, sh, out=lambda _: None)
    verbs = [(v, p) for v, p, _ in sh.have["sent"]]
    assert verbs == [
        ("POST", "repos/o/r/rulesets"),
        ("PUT", "repos/o/r/branches/main/protection"),
        ("PATCH", "repos/o/r"),  # squash only: a classic rule cannot say it
    ]
    assert "classic" in line
    classic = sh.have["sent"][1][2]
    assert classic["allow_force_pushes"] is False and classic["allow_deletions"] is False
    assert "release" not in classic["required_status_checks"]["contexts"]


def test_both_refused_is_reported_and_nothing_else_is_tried(tmp_path: Path) -> None:
    wf = ci.workflow_text(js_cargo(tmp_path), [])
    sh = Gh(tree=WF, ran=True, workflow=wf, refuse=("POST", "PUT"))
    (line,) = ci.ensure(tmp_path, sh, out=lambda _: None)
    assert "UNPROTECTED" in line and [v for v, _, _ in sh.have["sent"]] == ["POST", "PUT"]


# ---- where it runs ----


def test_init_checks_ci(tmp_path: Path) -> None:
    out: list[str] = []
    sh = Gh(origin=False)
    cli_go.init(tmp_path, "github", env={}, which=lambda _: "/x", out=out.append, shell=sh)
    assert "ci: no origin remote: CI and branch protection not checked" in out


def test_plan_and_go_check_ci_first_and_never_refuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    monkeypatch.setattr(ci, "ensure", lambda repo, *a, **k: seen.append("ensure") or [])
    monkeypatch.setattr(cli_plan, "plan_issue", lambda *a, **k: seen.append("plan") or 0)
    args = argparse.Namespace(cmd="plan", repo=str(tmp_path), issue="x", slug=None, base=None,
                              then_go=False, work_type=None)  # fmt: skip
    assert cli_plan.dispatch(args, {}) == 0 and seen == ["ensure", "plan"]
    seen.clear()
    monkeypatch.setattr(cli_go, "open_tracker", lambda repo: object())
    monkeypatch.setattr(cli_go, "go", lambda *a, **k: seen.append("go") or 0)
    monkeypatch.setattr(cli_go.checks, "missing", lambda repo: "")
    args = argparse.Namespace(cmd="go", repo=str(tmp_path), folder="changes/x", approved=None,
                              no_start=True)  # fmt: skip
    assert cli_go.dispatch(args, {}) == 0 and seen == ["ensure", "go"]
