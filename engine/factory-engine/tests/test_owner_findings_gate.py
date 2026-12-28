"""The owner's own findings (`factory finding`) reach the release fixed or said (2.13.5, r3).

r3 shipped PR #139 with 3 of 9 owner findings still open: a later fix round granted only the
final-verify findings, the owner items left the scope of every round and of the final verify, and
release-pr's receipts never asked about them. Nothing here is specific to one app: ids, files and
texts are made up."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine import ledger
from factory_engine.executor import add_item
from factory_engine.questions import (
    apply_answers,
    record_answer,
    round_items,
    settle_fix_rounds,
    stop_question,
    surfacer,
)
from factory_engine.record import RunRecord
from factory_engine.stepkit import publish, receipts, simple, verify
from factory_engine.stepkit.fake import FakeChange
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker
from tests.test_fix_round import landed
from tests.test_owner_questions import repo  # noqa: F401
from tests.test_stepkit import M1, FakeShell, full_release_ledger, kit, release_doc

OWN = ("item-100", "item-101", "item-102")


def owner_item(n: int) -> dict[str, str]:
    return {"id": f"item-{n}", "review": "owner",
            "reason": f"owner: blocker src/app/Shell.tsx finding {n} is missing"}  # fmt: skip


def verify_item(n: int) -> dict[str, str]:
    return {"id": f"item-{n}", "review": "verify",
            "reason": f"verify: major src/app/Shell.tsx:{n} finding {n} still fails"}  # fmt: skip


def fix_grant(rounds: int, items: list[dict[str, str]], **kw: Any) -> dict[str, Any]:
    return {"t": "grant", "kind": "fix-round", "M": "M13", "rounds": rounds, "park": rounds,
            "items": items, "scoped": True, **kw}  # fmt: skip


# r3's ledger: round 5 granted the owner's three findings, round 6 only a final-verify finding
R3 = [fix_grant(5, [owner_item(100), owner_item(101), owner_item(102)], itemsOnly=True),
      fix_grant(6, [verify_item(109)])]  # fmt: skip


def covered_ids(recs: list[dict[str, Any]]) -> list[str]:
    return [str(c["id"]) for c in simple.owed_rounds(kit(FakeChange(recs)), {"id": "M13"})[1]]


# ---- scope: a later grant does not drop the owner's findings ----


def test_a_later_grant_of_final_verify_findings_keeps_the_owner_findings_in_scope() -> None:
    assert covered_ids(R3) == ["item-109", "item-100", "item-101", "item-102"]


def test_an_owner_finding_leaves_the_scope_only_on_a_pass_or_the_owners_word() -> None:
    passed = {"t": "owner-check", "id": "item-100", "result": "PASS"}
    failed = {"t": "owner-check", "id": "item-101", "result": "FAIL"}
    assert covered_ids([*R3, passed, failed]) == ["item-109", "item-101", "item-102"]
    accepted = {"t": "answer", "q": "items-x", "act": "accept", "members": ["item-101"]}
    waived = {"t": "grant", "kind": "waive", "reqs": [], "items": ["item-102"]}
    assert covered_ids([*R3, passed, accepted, waived]) == ["item-109"]
    later_fail = {"t": "owner-check", "id": "item-100", "result": "FAIL"}
    assert "item-100" in covered_ids([*R3, passed, later_fail])  # the latest check counts


def test_the_final_verify_asks_for_every_owner_finding_until_it_passes_one() -> None:
    def asked(*extra: dict[str, Any]) -> list[str]:
        k = kit(FakeChange([*R3, *extra]))
        return [x["id"] for x in verify.owner_findings({"inputs": {"milestone": M1}}, k)]

    assert asked() == list(OWN)
    assert asked({"t": "owner-check", "id": "item-101", "result": "PASS"}) == [OWN[0], OWN[2]]
    # a finding filed but never granted (r3: item-108) is asked about too
    filed = {"t": "owner-finding", "id": "item-108", "finding": "blocker src/x.tsx a modal"}
    assert asked(filed) == [*OWN, "item-108"]


def test_the_verifiers_owner_rows_are_written_to_the_ledger_by_id() -> None:
    fake = FakeChange([])
    ins = {
        "ownerFindings": [{"id": "item-100", "finding": "a"}, {"id": "item-101", "finding": "b"}]
    }
    rep = {"owner": [{"id": "item-100", "result": "PASS"}, {"id": "item-101", "result": "FAIL"},
                     {"id": "item-999", "result": "PASS"}, {"id": "item-100", "result": "MAYBE"}]}  # fmt: skip
    verify.record_owner_checks(kit(fake), "M13", ins, rep, "c0de")
    assert [(r["id"], r["result"]) for r in fake.recs] == [
        ("item-100", "PASS"),
        ("item-101", "FAIL"),
    ]
    assert receipts.owner_passed(fake.recs) == {"item-100"}  # never an unasked id, never a `req`
    assert not any(r.get("req") for r in fake.recs)


# ---- the release gate ----


def parent_with(repo: Path, items: list[dict[str, Any]], **rec: Any) -> GitRefStore:  # noqa: F811
    store = GitRefStore(repo, "r")
    store.init(RunRecord(run_id="r", flow="change", status="running", current="release",
                         issue={"id": "1"}, plan={"change": {"slug": "x"}}, items=items, **rec))  # fmt: skip
    return store


def owned(*ids: str, **kw: Any) -> list[dict[str, Any]]:
    return [{"id": i, "step": "release/owner", "reason": f"owner: blocker a.tsx {i} is missing",
             **kw} for i in ids]  # fmt: skip


def release(repo: Path, recs: list[dict[str, Any]]) -> dict[str, Any]:  # noqa: F811
    change = FakeChange(recs=[*full_release_ledger(), *recs], holdout="d1")
    change.repo = repo  # type: ignore[attr-defined]
    k = kit(change, FakeShell(), repo)
    d = release_doc(milestone={"id": "M1"})
    d["run"] = "r/release"
    return publish.release_pr_run(d, k)["output"]  # type: ignore[no-any-return]


def test_the_release_refuses_with_an_owner_finding_nothing_proved_fixed(repo: Path) -> None:  # noqa: F811
    parent_with(repo, owned("item-102", "item-104", "item-108"))
    out = release(repo, [])
    assert out["status"] == "refused" and out["reopenAt"] == "reviews"
    assert out["missing"] == ["verify: no verifier PASS for owner finding(s) "
                              "item-102, item-104, item-108"]  # fmt: skip


def test_a_finding_the_ledger_knows_but_the_record_lost_still_blocks(repo: Path) -> None:  # noqa: F811
    parent_with(repo, [])
    out = release(repo, R3)
    assert out["status"] == "refused" and "item-100, item-101, item-102" in out["missing"][0]


def test_a_pass_the_owners_word_or_a_shipped_finding_clears_the_gate(repo: Path) -> None:  # noqa: F811
    ids = ("item-102", "item-104", "item-108")
    parent_with(repo, owned(*ids))
    settle = [
        {"t": "owner-check", "id": "item-102", "result": "PASS", "codeSha": "c0de"},
        {"t": "grant", "kind": "accept", "items": ["item-104"]},
        {"t": "grant", "kind": "waive", "reqs": [], "items": ["item-108"]},
    ]
    assert release(repo, settle[:2])["missing"] == [
        "verify: no verifier PASS for owner finding(s) item-108"
    ]
    assert "missing" not in release(repo, settle)
    ship = {"t": "grant", "kind": "ship", "reqs": [], "items": 3, "owner": list(ids)}
    assert "missing" not in release(repo, [ship])
    early = {"t": "grant", "kind": "ship", "reqs": [], "items": 1, "owner": ["item-102"]}
    assert (
        "item-104, item-108" in release(repo, [early])["missing"][0]
    )  # filed after it: still owed


def test_the_run_record_settles_a_finding_it_closed_as_fixed_or_accepted(repo: Path) -> None:  # noqa: F811
    items = [*owned("item-102", closed="Fixed in round 7"), *owned("item-104"),
             *owned("item-108")]  # fmt: skip
    store = parent_with(repo, items)
    store.update(lambda r: r.questions.append({
        "id": "item-104", "kind": "item", "status": "answered", "answer": "b", "applied": True,
        "options": [{"key": "b", "action": "accept"}]}))  # fmt: skip
    assert release(repo, [])["missing"] == [
        "verify: no verifier PASS for owner finding(s) item-108"
    ]


def test_a_run_without_owner_findings_releases_as_before(repo: Path) -> None:  # noqa: F811
    parent_with(repo, [])
    assert "missing" not in release(repo, [])


# ---- the refusal's options ----


def parked_on(repo: Path, ids: tuple[str, ...]) -> GitRefStore:  # noqa: F811
    reason = (
        "`release` -> parked: `release-pr` -> refused: verify: no verifier PASS for owner "
        f"finding(s) {', '.join(ids)}"
    )
    store = parent_with(repo, owned(*ids), reason=reason)
    store.update(lambda r: setattr(r, "status", "park"))
    t = FakeTracker(author="owner")
    t.create("run", "b")
    surfacer(store, t)(store.load())  # type: ignore[arg-type]
    return store


def stop_of(store: GitRefStore) -> dict[str, Any]:
    rec = store.load()
    assert rec is not None
    return next(q for q in rec.questions if q["kind"] == "stop" and q["status"] == "open")


def test_the_refusal_offers_fix_accept_waive_and_ship_naming_the_ids(
    repo: Path,  # noqa: F811
) -> None:
    ids = ("item-102", "item-104")
    q = stop_of(parked_on(repo, ids))
    actions = {o["action"]: o for o in q["options"]}
    assert {"fix-round", "accept-owner", "waive", "ship-passing", "retry", "park"} <= set(actions)
    assert q["waive"] == q["owner"] == list(ids)
    assert "item-102, item-104" in actions["waive"]["label"]
    assert not any(o["recommended"] and o["action"] in ("waive", "accept-owner", "ship-passing")
                   for o in q["options"])  # fmt: skip
    assert "owner" not in stop_question(RunRecord(run_id="r", flow="c", status="park",
                                                  current="release", reason="x"), 1)  # fmt: skip


def answer(store: GitRefStore, action: str) -> None:
    q = stop_of(store)
    key = next(o["key"] for o in q["options"] if o["action"] == action)
    record_answer(store, q["id"], key, q["digest"])
    after = apply_answers(store)
    assert after.status == "running"


@pytest.mark.parametrize(("action", "kind"), [("accept-owner", "accept"), ("waive", "waive")])
def test_each_answer_leaves_a_ledger_record_the_receipts_read(
    repo: Path,  # noqa: F811
    action: str,
    kind: str,
) -> None:
    ids = ("item-102", "item-104")
    store = parked_on(repo, ids)
    answer(store, action)
    grants = [g for g in ledger.read(repo, "x") if g.get("t") == "grant"]
    assert [(g["kind"], g["items"]) for g in grants] == [(kind, list(ids))]
    assert receipts.owner_open(ledger.read(repo, "x"), ids) == []


def test_shipping_what_passes_names_the_owner_findings_it_ships(repo: Path) -> None:  # noqa: F811
    ids = ("item-102", "item-104")
    store = parked_on(repo, ids)
    answer(store, "ship-passing")
    recs = ledger.read(repo, "x")
    ship = next(g for g in recs if g.get("kind") == "ship")
    assert ship["owner"] == list(ids)
    assert receipts.owner_open(recs, ids) == []


# ---- an owner finding is filed in the ledger, and is never the owner's to close ----


def test_filing_a_finding_writes_it_to_the_ledger(repo: Path) -> None:  # noqa: F811
    from factory_engine.questions import note_owner_findings

    store = parent_with(repo, owned("item-5"))
    note_owner_findings(store, ["item-5"])
    note_owner_findings(store, ["item-5"])  # once
    rows = [r for r in ledger.read(repo, "x") if r.get("t") == "owner-finding"]
    assert [(r["id"], r["finding"]) for r in rows] == [
        ("item-5", "blocker a.tsx item-5 is missing")
    ]


def test_an_owner_finding_on_a_waived_requirements_file_still_reaches_a_builder() -> None:
    plan = {"change": {"slug": "x"}, "milestones": [{"id": "M13", "covers": ["req-9"], "tasks": [
        {"id": "T1", "covers": ["req-9"], "files": ["src/screens/Connect.tsx"]}]}]}  # fmt: skip
    item = {"id": "item-8", "step": "release/owner",
            "reason": "owner: blocker src/screens/Connect.tsx Connect is a modal",
            "finding": {"file": "src/screens/Connect.tsx"}}  # fmt: skip
    r = RunRecord(run_id="r", flow="c", status="park", plan=plan, items=[item])
    q = {"id": "item-8", "kind": "item", "status": "open", "options": []}
    held, _, owners, left = round_items(r, q, [{"t": "grant", "kind": "waive", "reqs": ["req-9"]}])
    assert [i["id"] for i in held] == ["item-8"] and not owners and not left


# ---- duplicates: a final-verify finding that repeats an owner finding settles with it ----


def test_a_final_verify_finding_naming_an_owner_item_links_to_it() -> None:
    r = RunRecord(run_id="r", flow="c", items=owned("item-100", "item-102"))
    add_item(r, {"step": "release/final-verify",
                 "reason": "verify: blocker src/app/App.tsx:70 finding-2 (owner item-100/102): "
                           "no frame"})  # fmt: skip
    add_item(r, {"step": "release/final-verify", "reason": "verify: major a.ts:1 owner item-7 x"})
    add_item(r, {"step": "release/security", "reason": "security: major a.ts:1 owner item-100 x"})
    assert [i.get("of") for i in r.items[2:]] == [["item-100", "item-102"], None, None]
    assert receipts.owner_refs("same as Owner items 100 and 102", {"item-100", "item-102"}) == [
        "item-100", "item-102"]  # fmt: skip


def test_a_granted_duplicate_brings_its_owner_finding_into_the_round() -> None:
    items = [*owned("item-100"),
             {"id": "item-110", "step": "release/final-verify", "of": ["item-100"],
              "reason": "verify: blocker src/app/App.tsx:70 finding-2 (owner item-100): no frame"}]  # fmt: skip
    r = RunRecord(run_id="r", flow="c", status="park", items=items)
    q = {"id": "item-110", "kind": "item", "status": "open", "options": []}
    held, covered, _, _ = round_items(r, q, [])
    assert sorted(i["id"] for i in held) == ["item-100", "item-110"]
    assert {c["id"]: c["review"] for c in covered} == {"item-100": "owner", "item-110": "verify"}


def settled(repo: Path, owner_rows: list[dict[str, Any]], left: list[str]) -> RunRecord:  # noqa: F811
    items = [*owned("item-100", fixRound=1),
             {"id": "item-110", "step": "release/final-verify", "of": ["item-100"], "fixRound": 1,
              "reason": "verify: blocker src/app/App.tsx:70 finding-2 (owner item-100): no frame"}]  # fmt: skip
    store = parent_with(repo, items)
    child = RunRecord(run_id="r/release", flow="release", status="park", current="release-pr",
                      visits={"triage": 2, "fix-all": 1},
                      data={"final-verify": {"output": {"owner": owner_rows}},
                            "triage": {"output": {"items": [{"reason": x} for x in left]}}})  # fmt: skip
    ledger.add(repo, "x", {"t": "grant", "kind": "fix-round", "park": 1, "items": [
        {"id": "item-100", "review": "owner"}, {"id": "item-110", "review": "verify"}]})  # fmt: skip
    landed(repo, child, "item-110", slug="x")
    GitRefStore(repo, "r/release").init(child)
    settle_fix_rounds(store)
    rec = store.load()
    assert rec is not None
    return rec


def test_the_pair_stays_open_until_the_owner_finding_passes(repo: Path) -> None:  # noqa: F811
    rec = settled(repo, [{"id": "item-100", "result": "FAIL"}], [])  # triage no longer lists it
    by = {i["id"]: i for i in rec.items}
    assert not by["item-100"].get("closed") and not by["item-110"].get("closed")


def test_the_pair_closes_together_on_a_pass_and_the_pass_reaches_the_ledger(
    repo: Path,  # noqa: F811
) -> None:
    rec = settled(repo, [{"id": "item-100", "result": "PASS"}], [])
    by = {i["id"]: i for i in rec.items}
    assert by["item-100"]["closed"] == by["item-110"]["closed"] == "Fixed in round 1"
    assert receipts.owner_passed(ledger.read(repo, "x")) == {"item-100", "item-110"}


def test_a_duplicate_still_failing_keeps_its_owner_finding_open_despite_a_pass(
    repo: Path,  # noqa: F811
) -> None:
    left = ["verify: blocker src/app/App.tsx:70 finding-2 (owner item-100): no frame"]
    rec = settled(repo, [{"id": "item-100", "result": "PASS"}], left)
    assert not {i["id"]: i for i in rec.items}["item-100"].get("closed")
