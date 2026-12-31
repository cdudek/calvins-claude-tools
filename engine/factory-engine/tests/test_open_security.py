"""A security review that runs out of rounds leaves its blocking findings as open items and the
run goes on (1.x: a cap hit never stops the run, findings are never lost); the receipts accept an
open security item in place of a PASS, and the release PR lists the item for the owner."""

from __future__ import annotations

import pytest

from factory_engine import gate_run
from factory_engine.stepkit import gate, publish, receipts
from factory_engine.stepkit.fake import FakeChange, FakeShell

from .test_stepkit import M1, SHA, _FakeGate, doc, full_release_ledger, kit, plan_shell, release_doc

RISKY = {**M1, "risky": True}
FAIL = {"t": "verify", "M": "M1", "req": "security", "codeSha": "old", "result": "FAIL"}
PASS = {**FAIL, "result": "PASS", "codeSha": "c0de"}


def test_an_open_security_item_stands_in_for_a_pass_only_while_the_last_review_failed() -> None:
    assert receipts.security_open([FAIL], "M1")
    assert not receipts.security_open([FAIL, PASS], "M1")  # a later PASS closes it
    assert not receipts.security_open([FAIL], "M2") and not receipts.security_open([], "M1")


def test_the_gate_receipt_accepts_an_open_security_item_and_still_refuses_no_review(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gate_run.Gate, "from_doc", lambda d, k: _FakeGate())
    monkeypatch.setattr(gate_run, "evaluate", lambda g: gate_run.GateResult())
    monkeypatch.setattr(gate_run, "record_gate", lambda g, *a: {})
    suites = {"sha": "c0de", "code": 0, "pending": False}
    open_item = kit(FakeChange(recs=[FAIL]), plan_shell())
    out = gate.receipt_run(doc(milestone=RISKY, milestones=[RISKY], suites=suites), open_item)[
        "output"
    ]
    assert out["code"] == 0 and not out["problems"]
    never = kit(FakeChange(), plan_shell())
    out = gate.receipt_run(doc(milestone=RISKY, milestones=[RISKY], suites=suites), never)["output"]
    assert "no security PASS" in out["problems"][0]


def test_integrate_and_the_release_accept_the_open_item_too() -> None:
    built = [{"t": "accepted", "M": "M1", "T": "T1"}, {"t": "accepted", "M": "M1", "T": "T2"},
             {"t": "gate", "M": "M1", "codeSha": "c0de"}]  # fmt: skip
    # a milestone no longer needs security: it runs once, at the release
    assert not [m for m in receipts.milestone_missing(built, RISKY, "c0de", None, False)
                if m.startswith("security")]  # fmt: skip
    assert not [m for m in receipts.release_missing([*built, FAIL], [RISKY], [], "c0de", None, False)
                if m.startswith("security")]  # fmt: skip
    assert not [m for m in receipts.release_missing([*built, PASS], [RISKY], [], "c0de", None, False)
                if m.startswith("security")]  # fmt: skip
    assert any(m.startswith("security") for m in
               receipts.release_missing(built, [RISKY], [], "c0de", None, False))  # fmt: skip
    # an earlier milestone's risk counts: the review is recorded under the last milestone's id
    last = {**M1, "id": "M2"}
    assert any(m.startswith("security") for m in
               receipts.release_missing(built, [RISKY, last], [], "c0de", None, False))  # fmt: skip
    assert not [m for m in receipts.release_missing(
        [*built, {**PASS, "M": "M2"}], [RISKY, last], [], "c0de", None, False)
        if m.startswith("security")]  # fmt: skip
    assert not [m for m in receipts.release_missing(built, [M1], [], "c0de", None, False)
                if m.startswith("security")]  # fmt: skip  # nothing risky: no review needed


def test_the_release_pr_body_lists_the_open_items_for_the_owner() -> None:
    sh = FakeShell({"git rev-parse": (0, SHA), "gh pr": (0, "https://example.test/o/r/pull/7")})
    sh.replies["gh pr list"] = (1, "")
    leg = FakeChange(recs=full_release_ledger(), holdout="d1")
    item = "M1/security: major src/http.py:9 nosniff missing"
    publish.release_pr_run(release_doc(openItems=[item]), kit(leg, sh))
    create = next(c for c in sh.calls if c[:3] == ["gh", "pr", "create"])
    assert f"## Before merge\n- **Open item:** {item}" in create[create.index("--body") + 1]
    assert "Before merge" not in publish.pr_body("x", items=[])


def test_a_skipped_security_re_review_stands_on_the_last_verdict_and_never_on_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gate_run.Gate, "from_doc", lambda d, k: _FakeGate())
    monkeypatch.setattr(gate_run, "evaluate", lambda g: gate_run.GateResult())
    monkeypatch.setattr(gate_run, "record_gate", lambda g, *a: {})
    suites = {"sha": "c0de", "code": 0, "pending": False}
    old_pass = {**PASS, "codeSha": "0ld"}  # a pass on code before the fix round
    skipped = {"securityOutcome": "skipped"}
    ran = kit(FakeChange(recs=[old_pass]), plan_shell())
    out = gate.receipt_run(doc(milestone=RISKY, milestones=[RISKY], suites=suites, **skipped), ran)[
        "output"
    ]
    assert out["code"] == 0 and not out["problems"]
    # the same old pass without the batch rule's skip is for other code: refused
    out = gate.receipt_run(doc(milestone=RISKY, milestones=[RISKY], suites=suites), ran)["output"]
    assert "no security PASS" in out["problems"][0]
    # a skip with no security review ever recorded for the milestone is refused
    never = kit(FakeChange(), plan_shell())
    out = gate.receipt_run(
        doc(milestone=RISKY, milestones=[RISKY], suites=suites, **skipped), never
    )["output"]
    assert "no security PASS" in out["problems"][0]
    elsewhere = kit(FakeChange(recs=[{**old_pass, "M": "M2"}]), plan_shell())
    out = gate.receipt_run(
        doc(milestone=RISKY, milestones=[RISKY], suites=suites, **skipped), elsewhere
    )["output"]
    assert "no security PASS" in out["problems"][0]
    # the release's own receipts read the milestone's latest verdict and refuse none
    assert not [m for m in receipts.release_missing([old_pass], [RISKY], [], "c0de", None, False)
                if m.startswith("security")]  # fmt: skip
    assert any(m.startswith("security") for m in
               receipts.release_missing([], [RISKY], [], "c0de", None, False))  # fmt: skip
