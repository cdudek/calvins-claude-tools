"""The owner ships without a requirement only they can prove (req-65, the signed app): a waiver
the ledger holds, read by final-verify, the delta and the receipts, listed in the release PR."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_engine import ledger
from factory_engine.questions import (
    apply_answers,
    record_answer,
    refresh_fix_offer,
    stop_question,
    surfacer,
    take_default,
)
from factory_engine.record import RunRecord
from factory_engine.stepkit import delta, publish, receipts, verify
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.kit import Kit, RealShell
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker
from tests.test_owner_questions import repo  # noqa: F401
from tests.test_stepkit import CHANGE, _git, accepted, kit

UNPROVEN = (
    "`release` -> parked: `final-verify` -> unproven: final verify: req-65 UNVERIFIED at "
    "68f9790f8f1f: build-signed.sh stops at preflight 'APPLE_SIGNING_IDENTITY not set'"
)
WAIVER = {"t": "grant", "kind": "waive", "reqs": ["req-65"], "why": "shipped unsigned for now"}


def parked(**kw: Any) -> RunRecord:
    return RunRecord(run_id="r", flow="change", status="park", current="release",
                     reason=UNPROVEN, issue={"id": "1"}, plan={"change": {"slug": "chg"}},
                     **kw)  # fmt: skip


def test_a_park_on_an_unproven_requirement_offers_to_ship_without_it_never_by_default() -> None:
    q = stop_question(parked(), 17)
    waive = next(o for o in q["options"] if o["action"] == "waive")
    assert waive["label"] == "Ship without req-65 for now (listed as open)"
    assert not waive["recommended"] and q["waive"] == ["req-65"]
    rec = parked()
    rec.questions = [q]
    assert not any(o["recommended"] and o["action"] == "waive" for o in q["options"])
    other = RunRecord(run_id="r", flow="change", status="park", current="release", reason="x")
    assert "waive" not in [o["action"] for o in stop_question(other, 1)["options"]]
    more = parked()
    more.reason = "`final-verify` -> unproven: final verify: req-65, req-66 UNVERIFIED at 1: x"
    two = stop_question(more, 2)
    assert two["waive"] == ["req-65", "req-66"]
    assert not take_default(rec, q) or q["answer"] != next(
        o["key"] for o in q["options"] if o["action"] == "waive"
    )


def parent(repo: Path) -> GitRefStore:  # noqa: F811
    store = GitRefStore(repo, "r")
    store.init(parked())
    t = FakeTracker(author="owner")
    t.create("run", "b")
    surfacer(store, t)(store.load())  # type: ignore[arg-type]
    return store


def test_the_answer_records_one_waiver_in_the_ledger_and_the_run_goes_on(
    repo: Path,  # noqa: F811
) -> None:
    store = parent(repo)
    rec = store.load()
    assert rec is not None
    q = next(x for x in rec.questions if x["kind"] == "stop" and x["status"] == "open")
    key = next(o["key"] for o in q["options"] if o["action"] == "waive")
    record_answer(store, q["id"], key, q["digest"])
    after = apply_answers(store)
    assert after.status == "running" and after.reopened is True
    grants = [r for r in ledger.read(repo, "chg") if r.get("kind") == "waive"]
    assert [(g["reqs"], g["by"]) for g in grants] == [(["req-65"], "owner")]
    assert receipts.waived(ledger.read(repo, "chg")).keys() == {"req-65"}
    # an older stop question without the option is asked again with it
    assert refresh_fix_offer(store) == 0


def test_an_old_stop_question_is_asked_again_with_the_waive_option(repo: Path) -> None:  # noqa: F811
    store = parent(repo)

    def old(r: RunRecord) -> None:  # what 2.10 asked
        q = next(x for x in r.questions if x["kind"] == "stop")
        q["options"] = [o for o in q["options"] if o["action"] not in ("waive", "ship-passing")]
        for k, o in zip("abc", q["options"], strict=True):
            o["key"] = k
        q["digest"] = "old"

    store.update(old)
    assert refresh_fix_offer(store) == 1 and refresh_fix_offer(store) == 0
    rec = store.load()
    assert rec is not None
    live = next(x for x in rec.questions if x["kind"] == "stop" and x["status"] == "open")
    assert "waive" in [o["action"] for o in live["options"]] and live["id"] == "stop-1"


# ---- what reads the waiver ----

MS = {"id": "M13", "covers": ["req-64", "req-65"],
      "tasks": [{"id": "T1", "covers": ["req-64", "req-65"]}]}  # fmt: skip


def test_a_waived_requirement_is_not_a_kept_one_and_the_final_check_does_not_ask_for_it() -> None:
    recs = [accepted("M13", "T1")]
    assert receipts.kept_requirements(recs, MS) == ["req-64", "req-65"]
    assert receipts.kept_requirements([*recs, WAIVER], MS) == ["req-64"]
    doc = {"inputs": {"milestone": MS, "milestones": [MS], "scope": "final", "change": CHANGE}}
    fake = FakeChange(recs=[*recs, WAIVER], holdout="d1")
    want = verify.expected_for(doc, kit(fake))["requirements"]
    assert [r["id"] for r in want] == ["req-64"]


def test_the_receipts_excuse_a_waived_requirement() -> None:
    built = [accepted("M13", "T1"), {"t": "gate", "M": "M13", "codeSha": "c0de"},
             {"t": "verify", "req": "req-64", "codeSha": "c0de", "result": "PASS", "digest": "d"}]  # fmt: skip
    ask = ["req-64", "req-65"]
    gaps = receipts.release_missing(built, [MS], ask, "c0de", "d", False)
    assert any("req-65" in m for m in gaps)
    assert receipts.release_missing([*built, WAIVER], [MS], ask, "c0de", "d", False) == []


def test_the_delta_applies_what_was_proved_and_leaves_the_waived_entry_out(
    tmp_path: Path,
) -> None:
    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "specs").mkdir()
    (tmp_path / "specs/a.md").write_text("- req-9: old\n")
    (tmp_path / "changes/x").mkdir(parents=True)
    (tmp_path / "changes/x/delta.md").write_text(
        "## specs/a.md\n### ADDED Requirements\n- req-64: When a, the system shall b\n"
        "- req-65: When signing, the system shall sign\n"
    )
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "plan")
    change = {**CHANGE, "approved": _git(tmp_path, "rev-parse", "HEAD")}
    fake = FakeChange(code="c0de", holdout="d1")
    fake.recs = [accepted("M13", "T1"), WAIVER,
                 {"t": "verify", "req": "req-64", "codeSha": "c0de", "result": "PASS", "digest": "d1"}]  # fmt: skip
    ins = {"change": change, "milestones": [MS], "requirements": ["req-64", "req-65"]}
    out = delta.run({"inputs": ins}, Kit(change=fake, cwd=tmp_path, shell=RealShell()))["output"]
    assert out["status"] == "applied", out
    text = (tmp_path / "specs/a.md").read_text()
    assert "req-64: When a" in text and "req-65" not in text


def test_the_release_pr_lists_the_waived_requirement_under_withheld_with_the_reason() -> None:
    gone = receipts.waived([WAIVER])
    assert publish.withheld_line({"withheld": ["req-65"]}, gone) == [
        "- **Withheld:** req-65 (waived by the owner: shipped unsigned for now): not in this PR; "
        "it stays an open item"
    ]
    both = {"withheld": ["req-2", "req-65"], "withheldMilestones": {"M2": "park"}}
    assert publish.withheld_line(both, gone)[0].endswith("(req-2) are not in this PR and ship "
                                                         "with the run that delivers them")  # fmt: skip


def test_the_waiver_states_the_cause_and_the_engine_does_not_retry_over_the_choice(
    repo: Path,  # noqa: F811
) -> None:
    from factory_engine.cli_owner import retry_on_new_engine
    from tests.test_defaults import log_engine

    store = parent(repo)
    rec = store.load()
    assert rec is not None
    log_engine(repo, "0.0.1")  # parked on an older engine: the new engine is not a reason to retry
    assert retry_on_new_engine(repo, "r", store, rec) == ""
    q = next(x for x in rec.questions if x["kind"] == "stop" and x["status"] == "open")
    key = next(o["key"] for o in q["options"] if o["action"] == "waive")
    record_answer(store, q["id"], key, q["digest"])
    apply_answers(store)
    (why,) = receipts.waived(ledger.read(repo, "chg")).values()
    assert why.startswith("build-signed.sh stops at preflight") and "owner answered stop-1" in why


# ---- the release PR refused: no verifier PASS (r3, req-63) ----

NO_PASS = (
    "`release` -> parked: `release-pr` -> refused: verify: no verifier PASS at the release "
    "candidate for req-63"
)


def refused(reason: str = NO_PASS) -> RunRecord:
    rec = parked()
    rec.reason = reason
    return rec


def test_a_release_pr_refusal_for_a_missing_pass_offers_the_waiver_naming_the_requirements() -> (
    None
):
    q = stop_question(refused(), 3)
    waive = next(o for o in q["options"] if o["action"] == "waive")
    assert waive["label"] == "Ship without req-63 for now (listed as open)"
    assert "Withheld" in waive["leads"] and q["waive"] == ["req-63"]
    assert "ship-passing" in [o["action"] for o in q["options"]]  # scenarios + follow-up
    assert not any(
        o["recommended"] and o["action"] in ("waive", "ship-passing") for o in q["options"]
    )
    two = refused(NO_PASS + ", req-64; gate: x")
    assert stop_question(two, 4)["waive"] == ["req-63", "req-64"]
    gate = refused("`release` -> parked: `release-pr` -> refused: gate: no gate receipt for M1")
    assert "waive" not in [o["action"] for o in stop_question(gate, 5)["options"]]


def test_the_waiver_answer_lets_release_pr_pass_and_is_never_taken_by_default(
    repo: Path,  # noqa: F811
) -> None:
    """Replay on a scratch clone: refusal -> owner waives -> the same receipts check passes."""
    ms = {"id": "M13", "covers": ["req-62", "req-63"],
          "tasks": [{"id": "T1", "covers": ["req-62", "req-63"]}]}  # fmt: skip
    built = [accepted("M13", "T1"), {"t": "gate", "M": "M13", "codeSha": "c0de"},
             {"t": "verify", "req": "req-62", "codeSha": "c0de", "result": "PASS", "digest": "d"}]  # fmt: skip
    ask = ["req-62", "req-63"]
    store = GitRefStore(repo, "r")
    store.init(refused())
    t = FakeTracker(author="owner")
    t.create("run", "b")
    surfacer(store, t)(store.load())  # type: ignore[arg-type]
    rec = store.load()
    assert rec is not None
    q = next(x for x in rec.questions if x["kind"] == "stop" and x["status"] == "open")
    assert not take_default(rec, q) or q["answer"] not in {
        o["key"] for o in q["options"] if o["action"] in ("waive", "ship-passing")
    }
    assert receipts.release_missing(built, [ms], ask, "c0de", "d", False) == [
        "verify: no verifier PASS at the release candidate for req-63"
    ]
    key = next(o["key"] for o in q["options"] if o["action"] == "waive")
    record_answer(store, q["id"], key, q["digest"])
    after = apply_answers(store)
    assert after.status == "running" and after.reopened is True
    recs = ledger.read(repo, "chg")
    (why,) = receipts.waived(recs).values()
    assert why.startswith("no verifier PASS at the release candidate") and "stop-1" in why
    assert receipts.release_missing([*built, *recs], [ms], ask, "c0de", "d", False) == []
