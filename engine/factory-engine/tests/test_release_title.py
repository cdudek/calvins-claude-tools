"""2.13.6: every PR the factory opens has a Conventional Commit title, because app repos release on
each squash-merge and semantic-release reads the PR title. The release PR's type is worked out in
code from the delta, the work type and the plan; `releaseType:` overrides it."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import Any

import pytest

from factory_engine import ci_paths, naming, plancheck, release_type
from factory_engine.stepkit import publish
from factory_engine.stepkit.fake import FakeChange, FakeShell
from tests.test_stepkit import SHA, full_release_ledger, kit, release_doc

SLUG = "2026-12-19-nymphes-editor-v1-r3"
ADDED = "## ADDED\n- req-1: a new thing\n"
MODIFIED = "## MODIFIED\n- req-1: (was) old (now) new\n"
REMOVED = "## REMOVED\n- req-1: old\n"
CONVENTIONAL = re.compile(r"^(feat|fix|perf|refactor|docs|chore|test|build|ci|style)!?: \S.*$")


def test_the_release_pr_title_for_r3() -> None:
    assert naming.pr_title(SLUG, "feat") == "feat: Nymphes editor v1, run 3"
    assert naming.pr_title("x", "fix", True) == "fix!: X, run 1"


def test_a_long_name_gives_way_to_the_tag_then_is_cut_to_72() -> None:
    long = "2026-12-19-" + "-".join(["payments"] * 12) + "-v2-r12"
    title = naming.pr_title(long, "feat", True, tail=", M12")
    assert len(title) <= 72 and CONVENTIONAL.match(title) and title.endswith(", run 12, M12")
    mid = "2026-12-19-calendar-sync-scheduling-webhooks-retries-dashboard-reporting-exports-v3-r2"
    title = naming.pr_title(mid, "feat")
    assert len(title) <= 72 and CONVENTIONAL.match(title) and title.endswith(", run 2")
    assert title == "feat: Calendar sync v3, run 2"  # the long name gave way to the tag


def test_a_delta_that_adds_a_requirement_is_a_feat() -> None:
    assert release_type.release_type(ADDED + MODIFIED) == ("feat", False)


def test_a_delta_that_only_modifies_is_a_fix() -> None:
    assert release_type.release_type(MODIFIED) == ("fix", False)
    assert release_type.release_type(REMOVED) == ("fix", False)  # not marked breaking


def test_a_bug_is_a_fix_whatever_the_delta_adds() -> None:
    assert release_type.release_type(ADDED, work_type="bug") == ("fix", False)


def test_no_delta_is_a_feat_unless_it_is_a_bug() -> None:
    assert release_type.release_type("") == ("feat", False)
    assert release_type.release_type("", work_type="bug") == ("fix", False)


def test_a_docs_only_diff_ships_no_behaviour() -> None:
    assert release_type.release_type(ADDED, docs_only=True) == ("docs", False)


def test_a_removed_or_modified_requirement_marked_breaking_is_a_major_feat() -> None:
    gone = "## REMOVED\n- req-4: the v1 export endpoint [breaking]\n"
    assert release_type.release_type(gone) == ("feat", True)
    changed = "## MODIFIED\n- req-2: (was) returns a list (now) returns an object [breaking]\n"
    assert release_type.release_type(changed, work_type="bug") == ("feat", True)
    assert release_type.breaking_entries(ADDED + gone) == ["req-4"]
    assert (
        release_type.breaking_entries("## ADDED\n- req-1: x [breaking]\n") == []
    )  # adds break nothing


def test_the_plans_breaking_flag_makes_it_major() -> None:
    assert release_type.release_type(MODIFIED, breaking=True) == ("feat", True)


def test_releasetype_in_the_plan_overrides_the_type_and_keeps_the_breaking_bang() -> None:
    assert release_type.release_type(ADDED, given="refactor") == ("refactor", False)
    assert release_type.release_type(ADDED, given="chore", docs_only=True) == ("chore", False)
    assert release_type.release_type(MODIFIED, given="fix", breaking=True) == ("fix", True)


def test_the_plan_check_refuses_a_bad_releasetype_or_breaking() -> None:
    assert release_type.errors({"releaseType": "feat", "breaking": True}) == []
    assert release_type.errors({"releaseType": "release"})
    assert release_type.errors({"breaking": "yes"})
    errs = plancheck._keys_errs({"milestones": [], "releaseType": "wip"})
    assert any("releaseType" in e for e in errs)


def test_the_flow_schema_knows_the_new_plan_fields() -> None:
    from factory_engine.validator import DEFAULT_PLAN_SCHEMA

    assert DEFAULT_PLAN_SCHEMA["releaseType"] == "str" and DEFAULT_PLAN_SCHEMA["breaking"] == "bool"


# ---- the release-pr step opens the PR with that title ----


class Gh(FakeShell):
    def __init__(self) -> None:
        super().__init__(
            {"git rev-parse": (0, SHA), "gh pr": (0, "https://example.test/o/r/pull/7")}
        )
        self.replies["gh pr list"] = (1, "")


def open_pr(
    delta: str | None, monkeypatch: pytest.MonkeyPatch | None = None, **extra: Any
) -> tuple[str, str]:
    """(title, body) of the PR `release-pr` creates for a change whose delta.md holds `delta`."""
    sh, tmp = Gh(), Path(tempfile.mkdtemp())
    if delta is not None:
        (tmp / "changes" / SLUG).mkdir(parents=True)
        (tmp / "changes" / SLUG / "delta.md").write_text(delta)
    leg = FakeChange(recs=full_release_ledger(), holdout="d1")
    change = {"planPath": f"changes/{SLUG}/plan.md", "approved": "b" * 40, "slug": SLUG}
    publish.release_pr_run(release_doc(change=change, **extra), kit(leg, sh, tmp))
    create = next(c for c in sh.calls if c[:3] == ["gh", "pr", "create"])
    return create[create.index("--title") + 1], create[create.index("--body") + 1]


def test_the_release_pr_of_r3_gets_a_feat_title_when_the_delta_adds() -> None:
    title, body = open_pr(ADDED)
    assert title == "feat: Nymphes editor v1, run 3" and "BREAKING CHANGE" not in body


def test_the_release_pr_is_a_fix_for_a_bug_and_for_a_modify_only_delta() -> None:
    assert open_pr(ADDED, workType="bug")[0] == "fix: Nymphes editor v1, run 3"
    assert open_pr(MODIFIED)[0] == "fix: Nymphes editor v1, run 3"


def test_a_breaking_release_has_the_bang_and_the_footer_last() -> None:
    gone = "## REMOVED\n- req-4: the v1 export endpoint [breaking]\n"
    title, body = open_pr(gone)
    assert title == "feat!: Nymphes editor v1, run 3"
    assert (
        body.rstrip()
        .splitlines()[-1]
        .startswith("BREAKING CHANGE: Nymphes editor v1 changes req-4")
    )
    title, body = open_pr(MODIFIED, breaking=True)
    assert title.startswith("feat!: ") and "\nBREAKING CHANGE: " in body


def test_releasetype_in_the_plan_wins_on_the_real_pr() -> None:
    assert open_pr(ADDED, releaseType="refactor")[0] == "refactor: Nymphes editor v1, run 3"


def test_a_docs_only_candidate_is_a_docs_pr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        ci_paths, "current", lambda *a, **k: {"docsOnly": True, "tier": "ship", "jobs": []}
    )
    assert open_pr(ADDED)[0] == "docs: Nymphes editor v1, run 3"


def test_every_title_the_factory_opens_is_conventional() -> None:
    for kind, major in (("feat", False), ("fix", True), ("docs", False)):
        assert CONVENTIONAL.match(naming.pr_title(SLUG, kind, major))
    from factory_engine.stepkit import verify_skill

    src = Path(verify_skill.__file__).read_text()
    assert '"factory: refresh the verify skill"' not in src
    assert '"chore: refresh the verify skill"' in src
