"""release-pr never hands the PR to the owner until the PR's own CI is green: every check the PR
shows counts, not only the ones a ruleset requires (a repo with no protection requires none)."""

from __future__ import annotations

import json
from typing import Any

from tests.test_publish import Gh, ship_it


class Ci(Gh):
    """`gh pr checks` answers by whether `--required` was asked; git lists the candidate's tree."""

    def __init__(
        self,
        all_checks: Any,
        required: Any = "no required checks reported on the branch",
        tree: str = "",
        **kw: Any,
    ) -> None:
        super().__init__(**kw)
        self.all_checks, self.required, self.tree = all_checks, required, tree

    def run(self, argv: list[str], cwd: Any = None) -> tuple[int, str]:
        if argv[:3] == ["gh", "pr", "checks"]:
            self.calls.append(argv)
            rows = self.required if "--required" in argv else self.all_checks
            return 1, rows if isinstance(rows, str) else json.dumps(rows)
        if argv[:2] == ["git", "ls-tree"]:
            self.calls.append(argv)
            return 0, self.tree
        return super().run(argv, cwd)


def test_a_red_check_nobody_requires_is_ci_red_not_a_handoff() -> None:
    red = [{"name": "unit", "bucket": "fail", "link": "https://x/runs/9"}]
    out, leg = ship_it(Ci(red, anc=0))
    assert out["output"]["status"] == "ci-red"
    assert "unit" in out["log"] and "https://x/runs/9" in out["log"]  # fix-ci reads this log
    assert not [r for r in leg.recs if r.get("t") == "handoff"]


def test_a_check_still_running_that_nobody_requires_waits() -> None:
    out, _ = ship_it(Ci([{"name": "e2e-smoke", "bucket": "pending"}]))
    assert out["output"]["status"] == "waiting"


def test_a_workflow_that_has_not_reported_yet_waits_never_hands_off() -> None:
    out, _ = ship_it(Ci([], tree=".github/workflows/ci.yml\n"))
    assert out["output"]["status"] == "waiting"


def test_no_workflow_and_no_checks_is_still_a_handoff() -> None:
    out, _ = ship_it(Ci([], tree=""))
    assert out["output"]["status"] == "handoff"


def test_green_and_skipped_checks_hand_off() -> None:
    rows = [{"name": "unit", "bucket": "pass"}, {"name": "release", "bucket": "skipping"}]
    out, _ = ship_it(Ci(rows, tree=".github/workflows/ci.yml\n"))
    assert out["output"]["status"] == "handoff"


SHIP_TIER = {
    "baseRef": "origin/main",
    "base": "a" * 40,
    "head": "a" * 40,
    "tier": "ship",
    "jobs": ["unit"],
}


def test_auto_merge_is_armed_only_after_the_checks_are_green() -> None:
    red = Ci([{"name": "unit", "bucket": "fail"}])
    ship_it(red, ci=SHIP_TIER)
    assert not [c for c in red.calls if c[:3] == ["gh", "pr", "merge"]]
    green = Ci([{"name": "unit", "bucket": "pass"}])
    out, _ = ship_it(green, ci=SHIP_TIER)
    assert out["output"]["status"] == "handoff"
    assert [c for c in green.calls if c[:3] == ["gh", "pr", "merge"]]
