"""Owner decision 2026-12-24: with GitHub Actions off (pokbytes billing), CI runs on the owner's
machine. `ci: local` in factory.yaml, or Actions turned off on the repo, makes release-pr run the
repo's own CI command on the candidate, post the result on the PR and merge a milestone PR itself
(`--squash`, never `--auto`); a release PR stays open for the owner. Check rows on the PR, such as
runs that failed for billing, are ignored."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from factory_engine import ci_bootstrap as ci
from factory_engine.stepkit import kit
from tests.test_auto_merge import MS
from tests.test_ci_bootstrap import Gh as CiGh
from tests.test_publish import Gh, ship_it

BILLING = [{"name": "ci", "bucket": "fail", "link": "https://x/billing"}]


class LocalGh(Gh):
    """Actions is off on the repo; the CI command exits `rc`; a merge turns the PR MERGED."""

    def __init__(self, rc: int = 0, enabled: bool = False, **kw: Any) -> None:
        super().__init__(checks=BILLING, **{"anc": 0, **kw})  # anc 0: the candidate holds base
        self.rc, self.enabled = rc, enabled

    def run(self, argv: list[str], cwd: Any = None) -> tuple[int, str]:
        if argv[:2] == ["gh", "api"] and argv[2].endswith("actions/permissions"):
            self.calls.append(argv)
            return 0, json.dumps({"enabled": self.enabled})
        if argv[:2] == ["bash", "-c"]:
            self.calls.append(argv)
            return self.rc, "lint ok\nunit FAILED" if self.rc else "lint ok\nunit ok"
        if argv[:3] == ["gh", "pr", "merge"]:
            self.calls.append(argv)
            self.view = {**self.view, "state": "MERGED", "mergeCommit": {"oid": "m" * 40}}
            return 0, ""
        return super().run(argv, cwd)


@pytest.fixture(autouse=True)
def _settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    file = tmp_path / "factory.yaml"
    file.write_text('ci: {local: "make ci"}\n')
    monkeypatch.setenv("FACTORY_SETTINGS", str(file))
    monkeypatch.setenv("FACTORY_HEAVY_LOCK", str(tmp_path / "heavy.lock"))
    return file


def calls(sh: Gh, *head: str) -> list[list[str]]:
    return [c for c in sh.calls if c[: len(head)] == list(head)]


def test_a_milestone_pr_that_passes_local_ci_is_merged_here_never_armed() -> None:
    sh = LocalGh(view={"headRefName": "release/x"})
    out, leg = ship_it(sh, **MS)
    assert out["output"]["status"] == "handoff" and out["output"].get("merged") is True
    (merge,) = calls(sh, "gh", "pr", "merge")
    assert merge[3:5] == ["7", "--squash"] and "--auto" not in merge
    assert calls(sh, "bash", "-c") == [["bash", "-c", "make ci"]]
    assert not calls(sh, "gh", "pr", "checks")  # the billing-failed rows are never read
    (comment,) = calls(sh, "gh", "pr", "comment")
    assert "PASS" in comment[-1] and "make ci" in comment[-1]
    assert [r["t"] for r in leg.recs if r["t"] != "out"][-2:] == ["local-ci", "merged"]


def test_a_release_pr_that_passes_local_ci_stays_open_for_the_owner() -> None:
    sh = LocalGh()
    out, leg = ship_it(sh, ci={"tier": "ship"})  # the tier that arms auto-merge on GitHub CI
    assert out["output"]["status"] == "handoff" and not out["output"].get("merged")
    assert not calls(sh, "gh", "pr", "merge")
    assert calls(sh, "gh", "pr", "comment") and leg.recs[-1]["t"] == "handoff"


def test_red_local_ci_is_ci_red_with_the_failing_output_for_the_fix_round() -> None:
    sh = LocalGh(rc=1, view={"headRefName": "release/x"})
    out, _ = ship_it(sh, **MS)
    assert out["output"]["status"] == "ci-red" and "unit FAILED" in out["log"]
    assert not calls(sh, "gh", "pr", "merge")
    assert "FAIL (exit 1)" in calls(sh, "gh", "pr", "comment")[0][-1]


def test_a_pass_on_this_head_is_not_run_again() -> None:
    sh = LocalGh()
    _, leg = ship_it(sh)
    again = LocalGh()
    ship_it(again, recs=leg.recs)
    assert not calls(again, "bash", "-c") and not calls(again, "gh", "pr", "comment")


def test_local_ci_that_runs_out_of_time_is_not_red() -> None:
    class Slow(LocalGh):
        def run(self, argv: list[str], cwd: Any = None) -> tuple[int, str]:
            _, text = super().run(argv, cwd)
            if argv[:2] != ["bash", "-c"]:
                return _, text
            return 127, str(subprocess.TimeoutExpired(argv, kit.TIMEOUT))

    sh = Slow(view={"headRefName": "release/x"})
    out, leg = ship_it(sh, **MS)
    why = out["output"]["why"]
    assert out["output"]["status"] == "refused" and "could not be checked" in why  # no fix round
    assert not [r for r in leg.recs if r["t"] == "local-ci"] and not calls(sh, "gh", "pr", "merge")
    (comment,) = calls(sh, "gh", "pr", "comment")
    assert "NOT CHECKED, out of time" in comment[-1] and "FAIL" not in comment[-1]


def test_the_shell_says_when_it_ended_a_command(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(kit, "TIMEOUT", 0.2)
    for line, cut in (("sleep 5", True), ("echo timed out after 0.2 seconds; exit 127", False)):
        argv = ["bash", "-c", line]
        assert kit.cut_off(argv, *kit.RealShell().run(argv)) is cut


def test_a_candidate_without_the_base_tip_is_stale_before_local_ci_runs() -> None:
    sh = LocalGh(anc=1)
    out, _ = ship_it(sh)
    assert out["output"]["status"] == "stale" and not calls(sh, "bash", "-c")


def test_actions_off_with_no_setting_runs_scripts_ci_local(_settings: Path) -> None:
    _settings.write_text("engine: 2.x\n")
    sh = LocalGh()
    out, _ = ship_it(sh)  # the fake checkout has no scripts/ci-local
    assert out["output"]["status"] == "refused" and "scripts/ci-local" in out["output"]["why"]
    assert ci.local_ci(LocalGh(), Path(".")) == ci.LOCAL_CI


def test_actions_on_and_no_setting_keeps_github_ci(_settings: Path) -> None:
    _settings.write_text("engine: 2.x\n")
    sh = LocalGh(enabled=True)
    out, _ = ship_it(sh)
    assert out["output"]["status"] == "ci-red" and calls(sh, "gh", "pr", "checks")
    assert not calls(sh, "bash", "-c")


def test_ensure_sets_nothing_up_when_ci_is_local(tmp_path: Path) -> None:
    sh = CiGh()
    lines = ci.ensure(tmp_path, sh, out=lambda _: None)
    assert any("CI runs locally" in ln for ln in lines)
    assert not [c for c in sh.calls if c[:3] in (["gh", "pr", "create"], ["git", "push"])]
    assert not [c for c in sh.calls if c[:2] == ["gh", "api"] and "-X" in c]
