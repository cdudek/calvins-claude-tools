"""The release step asks for the final check itself when its last report only carried a pass to this
candidate: a run an older engine left waiting at its PR gets a fresh check, with no new code."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from factory_engine.stepkit import publish, verify
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.kit import Kit, RealShell
from tests.test_carried_pass import OK, answer, judge
from tests.test_flows import SHIPPED_OK, run
from tests.test_publish import Gh, git
from tests.test_stepkit import SHA, _final, full_release_ledger, kit, release_doc
from tests.test_verdict_per_patch import commit, kit_of
from tests.test_verdict_per_patch import repo as repo

GREEN = [{"name": "ci", "bucket": "pass"}]


def rep(**more: Any) -> dict[str, Any]:
    """A final report of an engine that carried a pass over any change and did not say so."""
    rows = [{"id": i, "result": "PASS", "observed": "carried", "command": "carried from abc"}
            for i in ("req-1", "req-2")]  # fmt: skip
    return {"testedRevision": SHA, "requirements": rows, "scenarios": [], **more}


def unseen(repo: Path, rep: Any, *waived: str) -> tuple[list[str], list[str]]:
    """What the release would have looked at once more at HEAD, with every pass in the ledger."""
    k, ids = kit_of(repo, holdout="d1"), ["req-1", "req-2", "req-3"]
    code = str(k.change.code_sha("HEAD", repo))
    for i in ids:
        k.change.add({"t": "verify", "M": "M1", "req": i, "codeSha": code, "digest": "d1",
                      "result": "PASS"})  # fmt: skip
    return publish.unseen(k, {"requirements": ids}, rep, code, waived, ())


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
    assert "x; nobody saw req-1, req-2 pass" in left["why"]  # what the owner would accept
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
    assert unseen(repo, old) == (["req-1"], ["s1"])
    assert unseen(repo, old, "req-1") == ([], ["s1"])
    assert unseen(repo, None) == ([], [])


def test_a_report_this_engine_judged_is_never_asked_for_again(tmp_path: Path) -> None:
    k, _, _, out = _final(tmp_path, OK, previous=None)
    exp = out["output"]["inputs"]["expected"]
    ids = ("req-1", "req-2", "s1", "s2")
    good = judge(k, exp, answer(exp, dict.fromkeys(ids, "PASS")))
    assert good["outcome"] == "passed"
    half = judge(k, exp, answer(exp, dict.fromkeys(ids[:1], "PASS")))
    assert half["outcome"] == "unverified" and half["output"]["evaluated"] is False
    commit(k.cwd, {"changes/x/delta.md": "folded\n", "README.md": "words\n"})  # what a release adds
    for res in (good, half):  # a refused report is the release's "Not verified", not a carried pass
        assert unseen(k.cwd, res["output"]) == ([], [])
    commit(k.cwd, {"src/app.py": "new\n"})
    left = unseen(k.cwd, good["output"])
    assert left == (["req-1", "req-2"], ["s1", "s2"])


def test_the_open_pr_cannot_merge_itself_while_the_check_runs(leg: FakeChange) -> None:
    sh = Gh({"autoMergeRequest": {"enabledAt": "x"}}, checks=GREEN, anc=0)
    assert ship(leg, sh)["status"] == "recheck"
    assert ["gh", "pr", "merge", "7", "--disable-auto"] in sh.calls


def test_a_base_that_cannot_be_read_is_not_up_to_date(leg: FakeChange) -> None:
    out = ship(leg, Gh(checks=GREEN, anc=128))
    assert out["status"] == "refused" and "cannot read main" in out["why"]
    assert not [r for r in leg.recs if r["t"] == "recheck"]


def test_a_flow_that_binds_no_visit_count_is_asked_once(leg: FakeChange) -> None:
    sh = Gh(checks=GREEN, anc=0)
    assert ship(leg, sh, verifyVisits=None)["status"] == "recheck"
    assert ship(leg, sh, verifyVisits=None)["status"] == "refused"


def test_hidden_checks_are_counted_and_never_named_in_the_ledger(leg: FakeChange) -> None:
    left = rep(
        scenarios=[{"id": "secret-login", "result": "PASS"}, {"id": "req-1.md", "result": "PASS"}]
    )
    leg.withheld = {"req-1"}  # the hidden check of that name, not the requirement
    ship(leg, Gh(checks=GREEN, anc=0), verified=left)
    (asked,) = [r for r in leg.recs if r["t"] == "recheck"]
    assert "req-1, req-2 and 1 hidden check(s)" in asked["why"] and "secret" not in str(asked)


def test_a_report_that_lists_nothing_is_an_older_engines_and_checked(leg: FakeChange) -> None:
    empty = {"testedRevision": SHA, "requirements": [], "scenarios": []}
    assert ship(leg, Gh(checks=GREEN, anc=0), verified=empty)["status"] == "recheck"
    ran = {**empty, "evaluated": True}
    assert ship(leg, Gh(checks=GREEN, anc=0), verified=ran)["status"] == "handoff"


@pytest.mark.parametrize("left", [rep(evaluated=False), None])
@pytest.mark.parametrize("unverified", [[], ["All 9 carried requirements stay PASS"]])
def test_a_recheck_without_a_verdict_still_names_what_nobody_saw(
    leg: FakeChange, left: Any, unverified: list[str]
) -> None:
    sh = Gh(checks=GREEN, anc=0)
    assert ship(leg, sh)["status"] == "recheck"
    out = ship(leg, sh, verified=left, verifyVisits=6, unverified=unverified)
    assert out["status"] == "refused" and "nobody saw req-1, req-2 pass" in out["why"]
    assert not [c for c in sh.calls if c[:2] == ["git", "push"]]


def test_a_new_reason_after_a_yes_is_a_new_question_and_its_yes_counts() -> None:
    from factory_engine.executor import add_item
    from factory_engine.questions import item_questions
    from factory_engine.record import RunRecord

    r = RunRecord(run_id="r", flow="change")
    for gone in (["scenario 2 " + "long " * 200], ["nobody saw req-1 pass"]):
        assert not publish._shipped_anyway(r, gone)
        why = f"Not verified: {'; '.join(gone)}. The release PR would claim a proof nobody ran."
        add_item(
            r, {"kind": publish.UNVERIFIED_RELEASE, "step": "release/release-pr", "reason": why}
        )
        (q,) = item_questions(r)  # asked, also after the first yes
        yes = next(o["key"] for o in q["options"] if o["action"] == "accept")
        r.questions.append({**q, "status": "answered", "answer": yes})
        assert publish._shipped_anyway(r, gone)


def test_an_owners_yes_covers_only_what_the_question_named() -> None:
    item = {"id": "item-1", "kind": publish.UNVERIFIED_RELEASE,
            "reason": "Not verified: scenario 2; the final check ran 0 tests in 3 s. Accept"}  # fmt: skip
    yes = {"id": "item-1", "status": "answered", "answer": "a",
           "options": [{"key": "a", "action": "accept"}]}  # fmt: skip
    parent = SimpleNamespace(items=[item], questions=[yes])
    assert publish._shipped_anyway(parent, ["scenario 2"])
    assert publish._shipped_anyway(parent, ["scenario 2", "the final check ran 0 tests in 4.1 s"])
    assert not publish._shipped_anyway(parent, ["scenario 2", "nobody saw req-1 pass"])


def test_no_answer_from_github_is_not_a_reason_to_pay_for_a_check(leg: FakeChange) -> None:
    out = ship(leg, Gh(checks=GREEN, anc=0, merged=(1, "HTTP 401")))
    assert out["status"] == "refused" and "merged" in out["why"]
    assert not [r for r in leg.recs if r["t"] == "recheck"]


def test_a_candidate_merged_with_a_commit_on_top_ends_the_run(leg: FakeChange) -> None:
    rows = json.dumps([{"number": 7, "headRefOid": "e" * 40}])
    view = {"state": "MERGED", "mergeCommit": {"oid": "m" * 40}, "headRefOid": "e" * 40}
    sh = Gh(view, merged=(0, rows), same=1, anc=0)
    res = publish.release_pr_run(release_doc(verified=rep(), verifyVisits=5), kit(leg, sh))
    assert res["output"]["merged"] is True and "never saw" in res["log"]
    assert not [c for c in sh.calls if c[:2] == ["git", "push"] or c[:3] == ["gh", "pr", "create"]]


def test_a_base_that_moved_before_any_pr_goes_through_the_merge_and_the_checks() -> None:
    out = {**SHIPPED_OK, "suites": ["passed"] * 2, "gate": ["passed"] * 2,
           "final-verify": ["passed"] * 2, "score": ["scored"] * 2, "delta": ["applied"] * 2,
           "ship": ["integrate"] * 2, "sync": ["current", "merged", "current"],
           "release-pr": ["stale", "handoff"]}  # fmt: skip
    rec, path = run("release", {"harden": ["clean"], **out})
    assert rec.status == "done", rec.reason
    assert path.count("final-verify") == 2 and path.count("suites") == 2


def test_the_release_goes_back_to_its_reviews_and_then_ships() -> None:
    out = {**SHIPPED_OK, "gate": ["passed"] * 2, "final-verify": ["passed"] * 2,
           "score": ["scored"] * 2, "delta": ["applied"] * 2, "ship": ["integrate"] * 2,
           "sync": ["current"] * 2, "release-pr": ["recheck", "handoff"]}  # fmt: skip
    rec, path = run("release", {"harden": ["clean"], **out})
    assert rec.status == "done", rec.reason
    assert path.count("final-verify") == 2 and path.count("suites") == 1
    assert path.count("standards") == 1  # the other reviews keep their verdict
