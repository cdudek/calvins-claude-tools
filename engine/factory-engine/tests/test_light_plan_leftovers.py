"""What a plan branch that is there already means, and the exact command to go on with."""

from __future__ import annotations

from pathlib import Path

from factory_engine import cli_plan
from tests.test_native import _commit, _git


def _branch(tmp_path: Path, plan: str | None) -> Path:
    repo = tmp_path / "My App"  # a path with a space
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _commit(repo, {"a.txt": "1"}, "first")
    _git(repo, "tag", "plan/x")  # a tag of the same name is not the branch
    _git(repo, "checkout", "-q", "-b", "plan/x")
    if plan is not None:
        _commit(repo, {"changes/x/plan.md": plan}, "plan")
    _git(repo, "checkout", "-q", "main")
    return repo


def test_a_light_plan_goes_on_with_go_from_where_it_was_planned(tmp_path: Path) -> None:
    repo = _branch(tmp_path, '```json\n{"light": true}\n```\n')
    _git(repo, "worktree", "add", "-q", str(tmp_path / "there"), "plan/x")
    said = cli_plan._left_behind(repo, "x")
    sha = _git(repo, "rev-parse", "refs/heads/plan/x")
    there = (tmp_path / "there").resolve()
    assert said.splitlines()[-1] == f"factory go changes/x --repo {there} --approved {sha}"


def test_another_plan_may_lack_its_hidden_scenarios(tmp_path: Path) -> None:
    said = cli_plan._left_behind(_branch(tmp_path, "# plan\n"), "x")
    assert "factory go changes/x" in said and "may lack hidden scenarios" in said
    assert f"git -C '{(tmp_path / 'My App')}' branch -D plan/x" in said


def test_a_branch_without_a_plan_is_deleted(tmp_path: Path) -> None:
    said = cli_plan._left_behind(_branch(tmp_path, None), "x")
    assert "it holds no plan" in said and "factory go" not in said
