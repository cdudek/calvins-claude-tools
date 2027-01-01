"""Owner decision 2026-12-20: every PR the factory opens merges itself once CI is green, except a
release PR (merging it publishes a release, so the owner reviews it). `autoMerge: false` restores
the owner-merges behaviour for all of them."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from factory_engine import ci_bootstrap as ci
from factory_engine import cli_go, config, ledger, progress
from factory_engine.record import RunRecord
from factory_engine.stepkit import publish
from tests.test_ci_bootstrap import WF, js_cargo
from tests.test_ci_bootstrap import Gh as CiGh
from tests.test_decisions_1213 import BOUND, armed
from tests.test_progress import SLUG, World
from tests.test_publish import Gh, ship_it

GREEN = [{"name": "ci", "bucket": "pass"}]
MS = {"scope": "milestone", "shipping": {"spend": "release-pr", "base": "main"}}
ASK = {"tier": "ask", "docsOnly": False, "jobs": ["x"], **BOUND}
VETOES: list[dict[str, Any]] = [
    {"plannedTier": "high"},
    {"noAutoMerge": True},
    {"holdoutNote": "the hidden-check writer failed"},
    {"unverified": ["final check inconclusive"]},
    {"unproven": [{"id": "req-2", "reason": "no proof"}]},
    {"triageItems": [{"finding": True, "reason": "blocking"}]},
    {"uiUnasked": ["a button moved"]},
]


def milestone(sh: Gh, **extra: Any) -> tuple[Any, Any]:
    return ship_it(sh, **{**MS, "ci": ASK, **extra})


def test_a_milestone_pr_at_the_ask_tier_is_armed_once_ci_is_green() -> None:
    sh = Gh(view={"headRefName": "release/x"}, checks=GREEN)
    out, _ = milestone(sh)
    assert out["output"]["status"] == "handoff" and armed(sh)
    merge = next(c for c in sh.calls if c[:3] == ["gh", "pr", "merge"])
    assert merge[3:6] == ["7", "--squash", "--auto"]


def test_a_milestone_pr_with_red_ci_is_never_armed() -> None:
    sh = Gh(view={"headRefName": "release/x"}, checks=[{"name": "ci", "bucket": "fail"}], anc=0)
    out, _ = milestone(sh)
    assert out["output"]["status"] == "ci-red" and not armed(sh)


@pytest.mark.parametrize("veto", VETOES)
def test_no_veto_withholds_a_milestone_pr(veto: dict[str, Any]) -> None:
    sh = Gh(view={"headRefName": "release/x"}, checks=GREEN)
    out, _ = milestone(sh, **veto)
    assert out["output"]["status"] == "handoff" and armed(sh)


def test_auto_merge_false_restores_the_owner_merge_for_a_milestone_pr() -> None:
    sh = Gh(view={"headRefName": "release/x"}, checks=GREEN)
    out, _ = milestone(sh, autoMerge=False)
    assert out["output"]["status"] == "handoff" and not armed(sh)


@pytest.mark.parametrize("veto", [{}, {"plannedTier": "high"}])
def test_a_release_pr_is_never_changed_by_auto_merge(veto: dict[str, Any]) -> None:
    sh = Gh(checks=GREEN)
    out, _ = ship_it(sh, ci=ASK, autoMerge=True, **veto)  # final: no scope=milestone
    assert out["output"]["status"] == "handoff" and not armed(sh)
    ship = Gh(checks=GREEN)
    ship_it(ship, ci={**ASK, "tier": "ship"}, autoMerge=True, **veto)
    assert armed(ship) is (not veto)  # the tier rules decide it, as before this change


def test_the_milestone_pr_body_does_not_say_never_auto_merged_when_it_is_armed() -> None:
    def body(**extra: Any) -> str:
        sh = Gh(view={"headRefName": "release/x"}, checks=GREEN)
        milestone(sh, plannedTier="high", noAutoMerge=True, **extra)
        edit = next(c for c in sh.calls if c[:3] == ["gh", "pr", "edit"] and "--body" in c)
        return str(edit[edit.index("--body") + 1])

    assert "never auto-merged" not in body()
    assert "never auto-merged" in body(autoMerge=False)


def test_a_plan_carries_auto_merge_and_only_the_milestone_flow_hands_it_on() -> None:
    block = {"milestones": [{"id": "M1"}]}
    assert cli_go.engine_plan(block, {})["autoMerge"] is True
    assert cli_go.engine_plan(block, {}, auto_merge=False)["autoMerge"] is False
    flows = Path(publish.__file__).parent.parent / "flows"
    steps = yaml.safe_load((flows / "milestone.yaml").read_text())["steps"]
    assert next(s for s in steps if s["id"] == "handoff")["with"]["autoMerge"] == "plan.autoMerge"
    rel = yaml.safe_load((flows / "release.yaml").read_text())["steps"]
    assert "autoMerge" not in next(s for s in rel if s["id"] == "release-pr")["with"]


def test_factory_yaml_auto_merge_is_true_unless_set_false(tmp_path: Path) -> None:
    assert config.load_auto_merge(tmp_path) is True
    (tmp_path / ".factory").mkdir()
    file = tmp_path / ".factory" / "factory.yaml"
    for text, want in (
        ("autoMerge: false\n", False),
        ("autoMerge: true\n", True),
        ("x: 1\n", True),
    ):
        file.write_text(text)
        assert config.load_auto_merge(tmp_path) is want
    file.write_text("autoMerge: nope\n")
    with pytest.raises(config.SchemaError):
        config.load_auto_merge(tmp_path)


# ---- the repo, CI on push, the bootstrap PR ----


def off(tmp_path: Path) -> None:
    (tmp_path / ".factory").mkdir(exist_ok=True)
    (tmp_path / ".factory" / "factory.yaml").write_text("autoMerge: false\n")


def settings(sh: CiGh) -> list[list[str]]:
    return [c for c in sh.calls if "allow_auto_merge=true" in c]


def merges(sh: CiGh) -> list[list[str]]:
    return [c for c in sh.calls if c[:3] == ["gh", "pr", "merge"]]


def test_the_generated_workflow_runs_on_pull_requests_and_on_push_to_the_default_branch(
    tmp_path: Path,
) -> None:
    on = yaml.safe_load(ci.workflow_text(js_cargo(tmp_path), [], "trunk"))[True]
    assert "pull_request" in on and on["push"]["branches"] == ["trunk"]


def test_ensure_turns_on_auto_merge_and_branch_deletion_on_the_repo(tmp_path: Path) -> None:
    sh = CiGh(tree=WF, ran=True, rules=[{"type": "pull_request"}])
    ci.ensure(tmp_path, sh, out=lambda _: None)
    (call,) = settings(sh)
    assert call[4] == "repos/o/r" and "allow_auto_merge=true" in call
    assert "delete_branch_on_merge=true" in call


def test_auto_merge_false_leaves_the_repo_settings_alone(tmp_path: Path) -> None:
    off(tmp_path)
    sh = CiGh(tree=WF, ran=True, rules=[{"type": "pull_request"}])
    ci.ensure(tmp_path, sh, out=lambda _: None)
    assert not settings(sh)


def test_the_bootstrap_pr_is_armed_for_auto_merge(tmp_path: Path) -> None:
    sh = CiGh(src=js_cargo(tmp_path))
    lines = ci.ensure(tmp_path, sh, out=lambda _: None)
    assert merges(sh) == [
        ["gh", "pr", "merge", "https://github.com/o/r/pull/9", "--squash", "--auto",
         "--match-head-commit", "c" * 40]
    ]  # fmt: skip
    assert "merging when CI is green" in lines[-1]


def test_an_open_bootstrap_pr_is_armed_too_and_false_leaves_it(tmp_path: Path) -> None:
    sh = CiGh(open=[{"url": "https://github.com/o/r/pull/4"}])
    assert "merging when CI is green" in ci.ensure(tmp_path, sh, out=lambda _: None)[-1]
    assert merges(sh)[0][-2:] == ["--match-head-commit", "c" * 40]
    assert ["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{ci.BRANCH}^{{commit}}"] in (
        sh.calls
    )
    sh = CiGh(open=[{"url": "https://github.com/o/r/pull/4"}], own=False)  # not this clone's work
    assert "merge it" in ci.ensure(tmp_path, sh, out=lambda _: None)[-1] and not merges(sh)
    off(tmp_path)
    sh = CiGh(open=[{"url": "https://github.com/o/r/pull/4"}])
    assert "merge it" in ci.ensure(tmp_path, sh, out=lambda _: None)[-1] and not merges(sh)


# ---- what the owner reads ----


def test_a_milestone_pr_that_merges_itself_is_not_something_the_owner_waits_for(
    tmp_path: Path,
) -> None:
    w = World(tmp_path)
    w.child("M1", "running", "handoff")
    ledger.add(tmp_path, SLUG, {"t": "handoff", "final": False, "M": "M1", "pr": "4"})
    text = w.refresh()
    assert "M1: First screen (PR #4 merging when CI is green)" in text
    assert "**Needs you**\n- nothing" in text
    ledger.add(tmp_path, SLUG, {"t": "merged", "kind": "pr", "M": "M1", "pr": "4"})
    assert "merging when CI is green" not in w.refresh()


def test_a_release_pr_is_still_listed_for_the_owner() -> None:
    line = progress.release_line(RunRecord(run_id="r", flow="change"), None, None, "22")
    assert "waiting for you to merge it" in line


def test_a_cancelled_run_the_next_push_replaced_is_not_red() -> None:
    """Both runs of a push show up in `gh pr checks`; the cancelled one repeats in the live run."""
    rows = [
        {"name": "unit", "bucket": "pending"},
        {"name": "build", "bucket": "cancel"},
    ]
    out, _ = milestone(Gh(view={"headRefName": "release/x"}, checks=rows))
    assert out["output"]["status"] == "waiting"
    rows = [{"name": "build", "bucket": "pass"}, {"name": "build", "bucket": "cancel"}]
    sh = Gh(view={"headRefName": "release/x"}, checks=rows)
    assert milestone(sh)[0]["output"]["status"] == "handoff"
    lone = Gh(
        view={"headRefName": "release/x"}, checks=[{"name": "build", "bucket": "cancel"}], anc=0
    )
    assert milestone(lone)[0]["output"]["status"] == "ci-red"  # a cancel nothing replaced is red
