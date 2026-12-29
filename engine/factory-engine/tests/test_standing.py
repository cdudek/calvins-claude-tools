"""One place decides where a requirement and a milestone stand (`stepkit/standing.py`)."""

from __future__ import annotations

from typing import Any

import pytest

from factory_engine.stepkit import publish, receipts, standing, verify
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.standing import (
    HANDED,
    HELD,
    HOLDS,
    MERGED,
    NOT_VERIFIED,
    OPEN,
    RED,
    REOPENED,
    SEEN,
    WAIVED,
)
from tests.test_publish import Gh
from tests.test_stepkit import M1, SHA, full_release_ledger, kit, release_doc

OLD = "b" * 40  # an earlier revision, with other code
GREEN = [{"name": "ci", "bucket": "pass"}]


def row(result: str = "PASS", **more: Any) -> dict[str, Any]:
    return {"t": "verify", "M": "M1", "req": "req-1", "codeSha": "c0de", "digest": "d1",
            "result": result, **more}  # fmt: skip


def rep(*rows: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {"testedRevision": SHA, "evaluated": True, "requirements": list(rows), **more}


def candidate(
    recs: list[dict[str, Any]], last: Any = None, changed: list[str] | None = None, **more: Any
) -> standing.Candidate:
    return standing.Candidate(
        recs, "c0de", "d1", last, lambda rev: {SHA: "c0de"}.get(rev, "0ld"), lambda rev: changed,
        **more,
    )  # fmt: skip


PASS = {"id": "req-1", "result": "PASS", "observed": "200"}
EARLIER = {**PASS, "passedAt": OLD}


@pytest.mark.parametrize(
    ("c", "state", "recorded"),
    [
        (candidate([]), NOT_VERIFIED, False),
        (candidate([row()]), SEEN, True),
        (candidate([row(), row("FAIL")]), NOT_VERIFIED, False),  # the newest look counts
        (candidate([row("FAIL"), row()]), SEEN, True),
        (candidate([row("UNVERIFIED")]), NOT_VERIFIED, False),
        (candidate([row(codeSha="0ther")]), NOT_VERIFIED, False),
        (candidate([row(digest="d0")]), NOT_VERIFIED, False),  # other hidden checks
        (candidate([row()], waived={"req-1"}), WAIVED, False),
        (candidate([row("FAIL")], red_on_base={"req-1"}), RED, False),
        (candidate([row()], red_on_base={"req-1"}), SEEN, True),
        (candidate([row()], rep(PASS)), SEEN, True),
        (candidate([row()], rep({"id": "req-2", "result": "PASS"})), SEEN, True),
        (candidate([row()], rep({**PASS, "command": standing.CHECK_RUN})), SEEN, True),
        # seen on earlier code: only what cannot reach it changed since, or it is looked at again
        (candidate([row()], rep(EARLIER), ["docs/a.md", "tests/test_a.py"]), HOLDS, True),
        (candidate([row()], rep(EARLIER), ["src/a.py"]), NOT_VERIFIED, True),
        (candidate([row()], rep(EARLIER), None), NOT_VERIFIED, True),  # Git gave no answer
        # the last final check did not see it, the ledger holds a pass for the same code
        (candidate([row()], rep({**PASS, "result": "UNVERIFIED"})), NOT_VERIFIED, True),
        # a report of an engine from before 2.25.25 does not say where a pass was seen
        (candidate([row()], rep(PASS, evaluated=None)), NOT_VERIFIED, True),
        (candidate([row()], rep(evaluated=None)), NOT_VERIFIED, True),
        (candidate([row()], rep({"id": "req-2", "result": "FAIL"}, evaluated=None)),
         NOT_VERIFIED, True),
        (candidate([row()], rep(PASS, evaluated=False)), SEEN, True),  # refused: it is no report
    ],
)
def test_where_a_requirement_stands(c: standing.Candidate, state: str, recorded: bool) -> None:
    now = standing.requirement(c, "req-1")
    assert (now.state, now.recorded) == (state, recorded), now
    assert now.proven is (state in (SEEN, HOLDS)) and now.why


MINE = {"t": "merged", "M": "M1", "kind": "milestone", "headSha": SHA}
BY_PR = {"t": "merged", "M": "M1", "kind": "pr", "sha": SHA}
OTHER = {**MINE, "M": "M2"}
RELEASE = {"t": "merged", "M": None, "kind": "release", "sha": SHA}
HANDOFF = {"t": "handoff", "M": "M1", "pr": "7"}
REOPEN = {"t": "reopen", "M": "M1", "why": "new work"}


@pytest.mark.parametrize(
    ("recs", "held", "state"),
    [
        ([], "", OPEN),
        ([OTHER], "", OPEN),
        ([REOPEN], "", OPEN),
        ([HANDOFF], "", HANDED),
        ([HANDOFF, REOPEN], "", OPEN),
        ([HANDOFF, MINE], "", MERGED),
        ([MINE, HANDOFF], "", MERGED),
        ([BY_PR], "", MERGED),
        ([RELEASE], "", OPEN),  # a partial release leaves milestones out and names none
        ([MINE, REOPEN], "", REOPENED),
        ([MINE, REOPEN, REOPEN], "", REOPENED),  # one row per task
        ([MINE, RELEASE], "", MERGED),
        ([MINE, REOPEN, HANDOFF], "", HANDED),
        ([MINE, REOPEN, MINE], "", MERGED),
        ([HANDOFF], "approve the pull request", HELD),
        ([MINE], "approve the pull request", MERGED),  # nothing is left to hold
    ],
)
def test_where_a_milestone_stands(recs: list[dict[str, Any]], held: str, state: str) -> None:
    now = standing.milestone(recs, "M1", held)
    assert now.state == state and now.why
    assert receipts.merged(recs, "M1") is (state == MERGED)  # the answer from before agrees
    if state == MERGED:
        assert now.at == SHA


def test_a_later_fail_takes_back_that_it_holds_without_a_change() -> None:
    """The old rule counted any verifier PASS of the milestone, also one a later look refuted."""
    built = [{"t": "nochange", "M": "M1", "T": t} for t in ("T1", "T2")]
    seen = [row(), row(req="req-2")]
    assert receipts.nothing_built([*built, *seen], M1) == []
    assert receipts.has_pass([*built, *seen, row("FAIL")], "M1", "req-1")
    assert receipts.nothing_built([*built, *seen, row("FAIL")], M1) == ["req-1"]
    assert receipts.nothing_built([*built, *seen, row("FAIL"), row()], M1) == []
    # the release's final check files its pass under the last milestone: it clears this one too
    late = row(M="M2", codeSha="0ther")
    assert receipts.nothing_built([*built, *seen, row("FAIL"), late], M1) == []
    # what an earlier milestone saw is no look of this one
    before = [row(M="M0"), {"t": "evidence", "M": "M1", "req": "req-1", "result": "INCONCLUSIVE"}]
    assert not standing.already_holds(before, "M1", "req-1").proven
    told = {"t": "evidence", "M": "M1", "req": "req-1", "result": "FAIL", "sha": SHA}
    assert receipts.nothing_built([*built, *seen, told], M1) == ["req-1"]
    # a builder that could not drive it says nothing against the verifier
    weak = {"t": "evidence", "M": "M1", "req": "req-1", "result": "INCONCLUSIVE", "sha": SHA}
    assert receipts.nothing_built([*built, *seen, weak], M1) == []


def test_a_refuted_pass_the_pull_request_names_as_unproven_does_not_stop_the_release() -> None:
    recs = [*full_release_ledger()]
    recs = [{**r, "t": "nochange"} if r["t"] == "accepted" else r for r in recs]
    recs.append(row("FAIL"))
    ask = (recs, [M1], ["req-1", "req-2"], "c0de", "d1", False)
    assert any(m.startswith("proof: M1") for m in receipts.release_missing(*ask))
    assert receipts.release_missing(*ask, unproven=["req-1"]) == []


def test_an_older_engines_report_that_leaves_a_hidden_check_out_is_checked_once() -> None:
    leg = FakeChange(recs=full_release_ledger(), holdout="d1", scenarios=["s1"])
    waived = {"t": "grant", "kind": "waive", "reqs": ["req-1", "req-2"], "why": "x"}
    leg.recs.append(waived)
    sh, old = Gh(checks=GREEN, anc=0), rep({**PASS, "result": "FAIL"}, evaluated=None)
    out = ship(leg, sh, verified=old, verifyVisits=5)
    assert out["status"] == "recheck" and "1 hidden check(s)" in out["why"]
    leg.withheld = {"s1"}
    assert ship(leg, sh, verified=old, verifyVisits=6)["status"] == "handoff"


def test_a_check_that_stopped_after_its_fail_is_not_overruled_by_an_older_pass() -> None:
    """Stopped between its rows and its report: the next visit still gets the report before it."""
    leg = FakeChange(recs=[row(), row("FAIL")])
    leg.hidden = [{"check": "s1", "codeSha": "c0de", "result": r} for r in ("PASS", "FAIL")]
    asked = [{"id": i, "inputHash": "h"} for i in ("req-1", "req-2")]
    exp = {"candidate": SHA, "holdoutDigest": "d1", "requirements": asked}
    rows = [{**PASS, "id": i, "inputHash": "h"} for i in ("req-1", "req-2")]
    seen = [{"id": i, "result": "PASS"} for i in ("s1.md", "s2.md")]
    before = {**rep(*rows, scenarios=seen, testedRevision=OLD), "holdoutDigest": "d1"}

    def carry(previous: Any, proves: frozenset[str] = frozenset()) -> tuple[list[str], list[str]]:
        left = verify.unrefuted(kit(leg), previous, SHA)
        got = verify.carry_over(left, exp, proves, lambda at, r: True)
        return got["recheck"], [str(i) for i in got["recheckScenarios"]]

    assert carry(before) == (["req-1"], ["s1.md"])
    assert carry(before, frozenset({"req-1"})) == (["req-1"], ["s1.md"])  # a check proves it: no
    assert carry({**before, "requirements": rows[1:]}, frozenset({"req-1"}))[0] == ["req-1"]
    leg.withheld = {"s1"}  # the owner ships without it: nobody is asked again
    leg.recs.append(row())  # and the newest word on req-1 is a pass
    assert carry(before) == ([], [])


def test_the_proof_lines_do_not_repeat_a_pass_the_pull_request_calls_unproven() -> None:
    lines = publish.proof_lines([row()], ["req-1"], "c0de")
    assert "final check PASS" in lines[0]
    lines = publish.proof_lines([row()], ["req-1"], "c0de", unproven=["req-1"])
    assert "final check unproven" in lines[0] and "PASS" not in lines[0]


def final(result: str) -> dict[str, Any]:
    rows = [{**PASS, "id": i, "result": result if i == "req-1" else "PASS"}
            for i in ("req-1", "req-2")]  # fmt: skip
    return rep(*rows, scenarios=[])


def ship(leg: FakeChange, sh: Gh, **ins: Any) -> dict[str, Any]:
    return publish.release_pr_run(release_doc(**ins), kit(leg, sh))["output"]


def test_a_pass_the_last_final_check_did_not_see_is_looked_at_once_more_and_then_ships(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The two rules differ here: the ledger's pass was enough before. The difference costs one
    final check, and it never leaves a stop nobody can clear."""
    leg, sh = FakeChange(recs=full_release_ledger(), holdout="d1"), Gh(checks=GREEN, anc=0)
    out = ship(leg, sh, verified=final("UNVERIFIED"), verifyVisits=5)
    assert out["status"] == "recheck" and "req-1" in out["why"] and "req-2" not in out["why"]
    said = capsys.readouterr()
    assert "standing differs: req-1: proven before, now not verified" in said.err
    assert said.out == ""  # the step's answer is what stands on stdout
    assert ship(leg, sh, verified=final("PASS"), verifyVisits=6)["status"] == "handoff"
    assert len([r for r in leg.recs if r["t"] == "recheck"]) == 1
    assert "standing differs" not in capsys.readouterr().err


def test_a_pass_that_check_did_not_see_either_is_the_owners_to_accept() -> None:
    leg, sh = FakeChange(recs=full_release_ledger(), holdout="d1"), Gh(checks=GREEN, anc=0)
    assert ship(leg, sh, verified=final("UNVERIFIED"), verifyVisits=5)["status"] == "recheck"
    left = ship(leg, sh, verified=final("UNVERIFIED"), verifyVisits=6, unverified=["req-1: no app"])
    assert left["status"] == "refused" and "Not verified" in left["why"]
    leg.recs.append({"t": "grant", "kind": "waive", "reqs": ["req-1"], "why": "no app"})
    assert ship(leg, sh, verified=final("UNVERIFIED"), verifyVisits=6)["status"] == "handoff"


def test_a_requirement_the_pull_request_names_as_unproven_is_not_asked_for() -> None:
    leg, sh = FakeChange(recs=full_release_ledger(), holdout="d1"), Gh(checks=GREEN, anc=0)
    named = [{"id": "req-1", "reason": "no app"}]
    out = ship(leg, sh, verified=final("UNVERIFIED"), verifyVisits=5, unproven=named)
    assert out["status"] == "handoff"


def test_a_difference_over_a_hidden_check_is_counted_and_never_named(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    leg, sh = FakeChange(recs=full_release_ledger(), holdout="d1"), Gh(checks=GREEN, anc=0)
    secret = [{"id": "secret-login", "result": "PASS", "observed": "the secret words"}]
    monkeypatch.setattr(publish.verify, "unshown", lambda *a: ([], ["secret-login"]))
    out = ship(leg, sh, verified={**final("PASS"), "scenarios": secret}, verifyVisits=5)
    assert out["status"] == "recheck"
    err = capsys.readouterr().err
    assert "standing differs: 1 hidden check(s)" in err and "secret" not in err
