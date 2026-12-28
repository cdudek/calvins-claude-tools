"""The release step asks for the final check itself when its last report only carried a pass to this
candidate: a run an older engine left waiting at its PR gets a fresh check, with no new code."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from factory_engine.stepkit import publish, verify
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.kit import Kit, RealShell
from tests.test_flows import SHIPPED_OK, run
from tests.test_publish import Gh, git
from tests.test_stepkit import SHA, full_release_ledger, kit, release_doc
from tests.test_verdict_per_patch import commit, kit_of
from tests.test_verdict_per_patch import repo as repo

GREEN = [{"name": "ci", "bucket": "pass"}]


def rep(**more: Any) -> dict[str, Any]:
    """A final report of an engine that carried a pass over any change and did not say so."""
    rows = [{"id": i, "result": "PASS", "observed": "carried", "command": "carried from abc"}
            for i in ("req-1", "req-2")]  # fmt: skip
    return {"testedRevision": SHA, "requirements": rows, "scenarios": [], **more}


def ship(leg: FakeChange, sh: Gh, **ins: Any) -> dict[str, Any]:
    doc = release_doc(**{"verified": rep(), "verifyVisits": 5, **ins})
    return publish.release_pr_run(doc, kit(leg, sh))["output"]


@pytest.fixture
def leg() -> FakeChange:
    return FakeChange(recs=full_release_ledger(), holdout="d1")


def test_a_carried_pass_is_checked_on_this_candidate_before_anything_is_pushed(
    leg: FakeChange,
) -> None:
    sh = Gh(checks=GREEN, anc=0)
    out = ship(leg, sh)
    assert out["status"] == "recheck" and "req-1, req-2" in out["why"]
    assert not [c for c in sh.calls if c[:2] == ["git", "push"] or c[:3] == ["gh", "pr", "create"]]
    # stopped before the check ran: asked again. Once it ran, its report decides
    assert ship(leg, sh)["status"] == "recheck"
    assert ship(leg, sh, verifyVisits=6, verified=rep(evaluated=True))["status"] == "handoff"


def test_a_check_that_left_no_verdict_is_never_asked_for_in_a_loop(leg: FakeChange) -> None:
    sh = Gh(checks=GREEN, anc=0)
    ship(leg, sh)
    out = ship(leg, sh, verifyVisits=6)
    assert out["status"] == "refused" and out["reopenAt"] == "reviews"  # the owner's retry
    # the check stayed unverified: the question the release already asks for that
    left = ship(leg, sh, verifyVisits=6, unverified=["final check unverified: x"])
    assert left["status"] == "refused" and "Not verified" in left["why"]
    leg.code = "0ther"  # other code is another candidate
    leg.recs += [{**r, "codeSha": "0ther"} for r in full_release_ledger() if r.get("codeSha")]
    assert ship(leg, sh, verifyVisits=6)["status"] == "recheck"


def test_a_moved_base_is_merged_first_so_the_check_is_paid_once(leg: FakeChange) -> None:
    assert ship(leg, Gh(checks=GREEN, anc=1))["status"] == "stale"
    assert not [r for r in leg.recs if r["t"] == "recheck"]


def test_a_candidate_the_owner_already_merged_is_not_checked_again(leg: FakeChange) -> None:
    rows = json.dumps([{"number": 7, "headRefOid": SHA}])
    sh = Gh({"state": "MERGED", "mergeCommit": {"oid": "m" * 40}}, merged=(0, rows))
    assert ship(leg, sh)["merged"] is True


def test_a_merged_head_that_holds_the_candidate_and_more_shipped_it(repo: Path) -> None:
    head = git(repo, "rev-parse", "HEAD").strip()
    more = commit(repo, {"ci.yml": "x\n"})
    git(repo, "checkout", "-q", head)

    class Merged(RealShell):
        def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
            if argv[0] == "gh":
                return 0, json.dumps([{"number": 7, "headRefOid": more}])
            return super().run(argv, cwd)

    k = Kit(change=FakeChange(), cwd=repo, shell=Merged())
    assert publish.merged_pr(k, "integ", "main", head, "") == ("7", more)
    assert publish.merged_pr(k, "integ", "main", commit(repo, {"b": "y"}), "") == ("", "")


def test_a_proof_kept_over_a_product_change_is_named_whatever_engine_kept_it(repo: Path) -> None:
    """2.25.25 to 2.25.28 marked their reports and still kept a builder's proof over a small fix."""
    was = git(repo, "rev-parse", "HEAD").strip()
    commit(repo, {"src/a.py": "one line\n"})
    now = commit(repo, {"README.md": "words\n"})
    kept = {"id": "req-1", "result": "PASS", "label": "builder", "passedAt": was, "saw": "200"}
    seen = {"id": "req-2", "result": "PASS", "observed": "ok"}
    code = {"id": "req-3", "result": "PASS", "command": verify.CHECK_RUN}
    old = {"testedRevision": now, "evaluated": True, "requirements": [kept, seen, code],
           "scenarios": [{"id": "s1", "result": "PASS", "passedAt": was}]}  # fmt: skip
    assert verify.unshown(kit_of(repo), old, "HEAD") == ["req-1", "s1"]
    assert verify.unshown(kit_of(repo), old, "HEAD", {"req-1"}) == ["s1"]
    assert verify.unshown(kit_of(repo), None, "HEAD") == []


def test_the_release_goes_back_to_its_reviews_and_then_ships() -> None:
    out = {**SHIPPED_OK, "gate": ["passed"] * 2, "final-verify": ["passed"] * 2,
           "score": ["scored"] * 2, "delta": ["applied"] * 2, "ship": ["integrate"] * 2,
           "sync": ["current"] * 2, "release-pr": ["recheck", "handoff"]}  # fmt: skip
    rec, path = run("release", {"harden": ["clean"], **out})
    assert rec.status == "done", rec.reason
    assert path.count("final-verify") == 2 and path.count("suites") == 1
    assert path.count("standards") == 1  # the other reviews keep their verdict
