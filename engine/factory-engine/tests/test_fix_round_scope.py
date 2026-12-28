"""The owner's fix-round grant covers a milestone's UI/UX items and final-verify's majors too,
and leaves open what only the owner can close (a waived requirement's signing script, an icon)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_engine import ledger
from factory_engine.questions import (
    apply_answers,
    fixable,
    group_question,
    item_question,
    public_reason,
    record_answer,
    settle_fix_rounds,
    surfacer,
)
from factory_engine.record import RunRecord
from factory_engine.stepkit import simple
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.findings import advice
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker
from tests.test_fix_round import grant, landed
from tests.test_owner_questions import repo  # noqa: F401
from tests.test_stepkit import kit

PLAN = {
    "change": {"slug": "chg"},
    "milestones": [{"id": "M13", "covers": ["req-65"],
                    "tasks": [{"id": "T17", "covers": ["req-65"],
                               "files": ["scripts/build-signed.sh", "src-tauri/entitlements.plist"]}]}],
}  # fmt: skip
WAIVER = {"t": "grant", "kind": "waive", "reqs": ["req-65"], "why": "unsigned for now"}


def it(n: int, step: str, reason: str, **kw: Any) -> dict[str, Any]:
    return {"id": f"item-{n}", "step": step, "reason": reason, **kw}


ITEMS = [
    it(1, "M13/ux", "ux: design-fidelity: finding-2: all 7 slider sections render 0 px tall"),
    it(2, "M13/ux", "ux: design-fidelity: carried from the previous visit: finding-2: all 7 slider "
       "sections render 0 px tall"),
    it(3, "M13/ux", "ux: design-fidelity: finding-4: icon artwork is blank; needs an approved icon design"),
    it(4, "release/final-verify", "verify: major src/app/shortcuts.ts:13 finding-1: Cmd-Z left "
       "chord 4 at Major. Scenario-9 steps 5/7 expect Cmd-Z to undo. Uncertain: browser only."),
    it(5, "release/final-verify", "verify: major src/screens/panel/Panel.tsx:0 scenario-3 step 5 "
       "names a control the Panel does not have."),
    it(6, "release/security", "security: major scripts/build-signed.sh:32 verify-current-release: x"),
    it(7, "release/security", "security: major src-tauri/entitlements.plist:7 hardened-runtime: y"),
    it(8, "release/security", "security: major src/app/App.tsx:52 lock-offline-synth-actions: z"),
    it(9, "release/security", "security: major e2e/x.ts:1 something about req-65 (T17): w"),
]  # fmt: skip


def parked(repo: Path, items: list[dict[str, Any]] = ITEMS) -> GitRefStore:  # noqa: F811
    parent = GitRefStore(repo, "r")
    parent.init(RunRecord(run_id="r", flow="change", status="park", current="release",
                          reason="`release` -> parked: `triage` -> park: x", issue={"id": "1"},
                          plan=PLAN, items=[dict(i) for i in items]))  # fmt: skip
    GitRefStore(repo, "r/release").init(
        RunRecord(run_id="r/release", flow="release", status="park", current="triage",
                  plan={"milestone": {"id": "M13"}}, visits={"triage": 1, "fix-all": 1}))  # fmt: skip
    ledger.add(repo, "chg", WAIVER)
    t = FakeTracker(author="owner")
    t.create("run", "b")
    surfacer(parent, t)(parent.load())  # type: ignore[arg-type]
    return parent


def test_a_milestones_ux_items_get_the_fix_round_offer_too() -> None:
    assert fixable("M13/ux") and fixable("release/standards") and not fixable("M13/build")
    q = group_question("M13/ux", ITEMS[:3], "items-M13-ux")
    assert q["options"][0]["action"] == "fix-round" and q["options"][0]["recommended"]


def test_a_final_verify_finding_loses_its_hidden_scenario_sentences() -> None:
    got = public_reason(ITEMS[3]["reason"])
    assert "Scenario" not in got and "Cmd-Z left chord 4 at Major." in got
    assert "Uncertain: browser only." in got
    assert public_reason(ITEMS[4]["reason"]) == ""  # nothing public is left: it stays open


def stop_answer(parent: GitRefStore) -> RunRecord:
    """The owner takes the stop question's round (a recommended `a`): the whole release's."""
    rec = parent.load()
    assert rec is not None
    stop = next(q for q in rec.questions if q["kind"] == "stop" and q["status"] == "open")
    record_answer(parent, stop["id"], "a", stop["digest"])
    return apply_answers(parent)


def test_the_stops_grant_covers_ux_and_verify_items_and_leaves_the_owners_open(
    repo: Path,  # noqa: F811
) -> None:
    parent = parked(repo)
    after = stop_answer(parent)
    (g,) = [r for r in ledger.read(repo, "chg") if r.get("kind") == "fix-round"]
    assert [c["review"] for c in g["items"]] == ["ux", "verify", "security"]
    text = " ".join(c["reason"] for c in g["items"])
    assert "finding-2" in text and "shortcuts.ts:13" in text and "App.tsx:52" in text
    for left_out in ("icon", "Panel.tsx", "build-signed", "entitlements", "e2e/x.ts"):
        assert left_out not in text  # the owner's: an icon design, a scenario, signing, req-65
    by = {i["id"]: i for i in after.items}
    assert {n for n, i in by.items() if i.get("fixRound") == 1} == {"item-1", "item-4", "item-8"}  # fmt: skip
    assert by["item-2"]["closed"] == "Same finding as item-1"
    assert all("closed" not in by[n] for n in ("item-3", "item-5", "item-6", "item-7", "item-9"))
    assert "Scenario" not in str(g)
    # the park's other grouped questions are answered by the same round, the owner's items stay open
    sec = next(q for q in after.questions if q["id"] == "items-release-security")
    assert sec["status"] == "superseded" and sec["covers"] == next(
        q["id"] for q in after.questions if q["kind"] == "stop"
    )


def test_a_round_answered_on_a_group_covers_only_that_groups_items(repo: Path) -> None:  # noqa: F811
    parent = parked(repo)
    rec = parent.load()
    assert rec is not None
    ux = next(q for q in rec.questions if q["id"] == "items-M13-ux")
    assert ux["members"] == ["item-1", "item-3"]  # the carried copy is the same finding
    record_answer(parent, ux["id"], "a", ux["digest"])
    after = apply_answers(parent)
    (g,) = [r for r in ledger.read(repo, "chg") if r.get("kind") == "fix-round"]
    assert [c["review"] for c in g["items"]] == ["ux"] and "icon" not in str(g)
    by = {i["id"]: i for i in after.items}
    assert {n for n, i in by.items() if i.get("fixRound") == 1} == {"item-1"}
    sec = next(q for q in after.questions if q["id"] == "items-release-security")
    assert sec["status"] == "open"  # nobody answered it, the round does not cover it


def test_a_round_answered_on_one_item_covers_that_item_only_and_never_an_accepted_one(
    repo: Path,  # noqa: F811
) -> None:
    items = [it(30, "release/final-verify", "verify: major src/ipc/fake/core.ts:257 finding-1: x"),
             it(31, "release/final-verify", "verify: blocker src-tauri/Cargo.toml:1 finding-2: y"),
             it(32, "release/security", "security: major src/app/App.tsx:52 old-accepted: z"),
             it(33, "release/security", "security: major src/app/B.tsx:9 shipped: w")]  # fmt: skip
    parent = parked(repo, items)

    def earlier(r: RunRecord) -> None:  # the owner shipped what passes before: item-33 was settled
        r.questions.append({"id": "items-release-security-1", "kind": "item", "status": "answered",
                            "applied": True, "answer": "a", "members": ["item-32", "item-33"],
                            "step": "release/security", "ships": True,
                            "options": [{"key": "a", "action": "ship-passing"}]})  # fmt: skip

    parent.update(earlier)
    rec = parent.load()
    assert rec is not None
    parent.update(lambda r: r.questions.append({**item_question(items[0]), "split": True}))
    one = next(q for q in parent.load().questions if q["id"] == "item-30")  # type: ignore[union-attr]
    record_answer(parent, one["id"], "a", one["digest"])
    after = apply_answers(parent)
    (g,) = [r for r in ledger.read(repo, "chg") if r.get("kind") == "fix-round"]
    assert [c["reason"][:40] for c in g["items"]] == [items[0]["reason"][:40]]
    assert {i["id"] for i in after.items if i.get("fixRound") == 1} == {"item-30"}


def test_an_item_the_owner_accepted_earlier_is_not_reopened_by_the_grant(
    repo: Path,  # noqa: F811
) -> None:
    items = [*ITEMS[:1], it(20, "M12/ux", "ux: old: finding-1: a thing the owner accepted")]
    parent = parked(repo, items)

    def accepted(r: RunRecord) -> None:
        old = next(q for q in r.questions if q["id"] == "item-20")
        old.update(status="answered", answer="a", applied=True, by="owner")

    parent.update(accepted)
    rec = parent.load()
    assert rec is not None
    q = next(x for x in rec.questions if x["id"] == "item-1")
    record_answer(parent, q["id"], "a", q["digest"])
    apply_answers(parent)
    (g,) = [r for r in ledger.read(repo, "chg") if r.get("kind") == "fix-round"]
    assert [c["reason"][:20] for c in g["items"]] == ["ux: design-fidelity:"]


# ---- triage ----

COVERED = [{"review": "ux", "reason": "ux: design-fidelity: finding-2: 0 px tall"},
           {"review": "verify", "reason": "verify: major src/app/shortcuts.ts:13 Cmd-Z failed."},
           {"review": "security", "reason": "security: major src/app/App.tsx:52 x"}]  # fmt: skip
CLEAN = {"security": "passed", "verify": "passed", "standards": "clean", "architecture": "current"}


def triage(grants: list[dict[str, Any]], **ins: Any) -> dict[str, Any]:
    doc = {"inputs": {"milestone": {"id": "M13"}, **CLEAN, **ins}}
    return simple.triage_run(doc, kit(FakeChange(grants)))["output"]  # type: ignore[no-any-return]


def test_a_granted_round_runs_for_ux_and_verify_findings_although_no_review_fails() -> None:
    grants = [{**grant(1), "items": COVERED}]
    assert triage([], rounds=1)["status"] == "clean"  # no grant: as before
    got = triage(grants, rounds=1)
    assert got["status"] == "fix" and got["code"] is True
    assert "## ux\nux: design-fidelity: finding-2" in got["log"]
    assert "## verify\nverify: major src/app/shortcuts.ts:13 Cmd-Z failed." in got["log"]
    assert "## security\nsecurity: major src/app/App.tsx:52 x" in got["log"]
    assert got["recheck"] == {"security": True}  # final-verify always runs again; ux has no review
    assert triage(grants, rounds=2)["status"] == "clean"  # the grant is spent by that round


def test_a_granted_round_runs_for_a_major_the_engine_marked_as_advice() -> None:
    major = {"severity": "major", "file": "src/a.ts", "line": 3, "message": "x", "why": "no repro"}
    [item] = advice([major])  # the review passes with it, and the owner is still asked
    covered = {"id": "item-4", "review": "security", "reason": f"security: {item['reason']}"}
    got = triage([{**grant(1), "items": [covered]}], rounds=1)
    assert got["status"] == "fix" and "src/a.ts:3" in got["log"]
    assert got["recheck"] == {"security": True}
    fixed = {**covered, "reason": "security: major src/a.ts:3 x"}  # it blocked, and now passes
    assert triage([{**grant(1), "items": [fixed]}], rounds=1)["status"] == "clean"


def test_a_failing_final_verify_keeps_its_requirement_line_and_gets_the_findings_too() -> None:
    grants = [{**grant(1), "items": COVERED}]
    got = triage(grants, rounds=1, verify="gap", verifyLog="req-14 quotes scenario-3")
    verify = got["log"].split("## verify\n")[1].split("\n\n##")[0]
    assert verify.startswith("final verify: requirement") or "project's checks" in verify
    assert "scenario" not in got["log"] and "Cmd-Z failed" in verify


def test_a_failing_review_keeps_its_own_log_first_and_gets_the_granted_findings_after_it() -> None:
    grants = [{**grant(1), "items": COVERED}]
    got = triage(grants, rounds=1, security="findings", securityLog="blocker own log")
    assert "## security\nblocker own log\nsecurity: major src/app/App.tsx:52 x" in got["log"]


def test_ux_items_are_left_open_after_the_round_not_marked_fixed(repo: Path) -> None:  # noqa: F811
    parent = parked(repo)
    stop_answer(parent)
    GitRefStore(repo, "r/release").update(lambda c: (
        c.visits.update({"triage": 2, "fix-all": 2}),
        c.data.update({"triage": {"output": {"items": []}}}), landed(repo, c, "item-4")))  # fmt: skip
    settle_fix_rounds(parent)
    by = {i["id"]: i for i in parent.load().items}  # type: ignore[union-attr]
    assert "closed" not in by["item-1"] and by["item-1"]["worked"].startswith(
        "worked on in round 2"
    )
    assert by["item-4"]["closed"] == "Fixed in round 2"  # a release review re-ran: gone is fixed
    assert "fixRound" not in by["item-1"]


def test_a_finding_an_older_grant_covered_is_not_handed_to_the_builder_again() -> None:
    old = {"review": "verify", "reason": "verify: blocker src/old.ts:1 fixed in round 1"}
    grants = [{**grant(1), "items": [old]}, {**grant(2, park=2), "items": COVERED}]
    got = triage(grants, rounds=2)
    assert got["status"] == "fix" and "src/old.ts" not in got["log"]
    assert "Cmd-Z failed" in got["log"]


# ---- what the owner holds is not sent to a builder, by any path ----

SIGN = {
    "severity": "major",
    "file": "scripts/build-signed.sh",
    "line": 30,
    "message": "signs x",
    "reproCommand": "bash scripts/build-signed.sh",
}
CODE = {
    "severity": "major",
    "file": "src/app/App.tsx",
    "line": 52,
    "message": "lock it",
    "reproCommand": "bash scripts/build-signed.sh",
}


def failing_security(findings: list[dict[str, Any]], **ins: Any) -> dict[str, Any]:
    doc = {
        "inputs": {
            "milestone": {"id": "M13"},
            "milestones": PLAN["milestones"],
            **CLEAN,
            "security": "findings",
            "securityLog": "own log",
            "securityOut": {"findings": findings},
            **ins,
        }
    }
    changes = FakeChange([WAIVER, *ins.pop("recs", [])])
    return simple.triage_run(doc, kit(changes))["output"]  # type: ignore[no-any-return]


def test_a_review_that_fails_only_on_the_waived_requirements_files_no_longer_fails(
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr("factory_engine.stepkit.simple.blocks", lambda f: True)
    got = failing_security([SIGN])
    assert got["status"] == "done" and got["failing"] == []
    assert [i["review"] for i in got["items"]] == ["security"] and "build-signed.sh:30" in got[
        "items"
    ][0]["reason"]


def test_a_review_that_fails_on_more_keeps_its_log_without_the_waived_finding(
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr("factory_engine.stepkit.simple.blocks", lambda f: True)
    got = failing_security([SIGN, CODE])
    assert got["status"] == "fix" and got["failing"] == ["security"]
    assert "App.tsx:52" in got["log"] and "build-signed" not in got["log"]


# ---- what a final-verify finding may say, and the carried copy ----


ITEM_125 = (
    "verify: major src/screens/panel/Panel.tsx:1 finding-3: the Panel still has no previous/next "
    "preset (\u2039/\u203a) control, so scenario-3 step 5 fails (owner item-103 from earlier "
    "rounds). Evidence: every button label on the Panel listed; the only prev/next buttons are "
    "'Previous pattern'/'Next pattern'."
)
ITEM_123 = (
    "verify: major src/ui/patterns/AppHeader/AppHeader.tsx:21 finding-1: after \u2318S the header "
    "never shows 'Saved' for 2 s (req-20, ux.md 'Header (all) | saved'); it goes straight to the "
    "sound name, and only the Panel status line says 'Saved to My library'. Evidence: candidate "
    "eeb92e55, live :51968, header innerText 'Moth Choir|KEYS|Nymphes \u00b7 CH 1' right after "
    "Meta+s. (the fix touches src/app/App.tsx, src/screens/panel/Panel.tsx)"
)


def test_only_the_scenario_clause_is_withheld_the_defect_stays_readable() -> None:
    got = public_reason(ITEM_125)  # r3 item-125: the builder got "<value>/<value>" and no defect
    assert "no previous/next preset" in got and "scenario" not in got.lower()
    assert "'Previous pattern'/'Next pattern'" in got and "<value>" not in got


def test_a_long_finding_is_never_cut_and_keeps_the_files_its_fix_touches() -> None:
    got = public_reason(ITEM_123)  # r3 item-123: cut at 160 characters, so App.tsx was lost
    assert got.endswith("(the fix touches src/app/App.tsx, src/screens/panel/Panel.tsx)")
    assert "Meta+s." in got and len(got) > 160


def test_a_quote_in_a_sentence_that_says_what_is_expected_is_still_masked() -> None:
    got = public_reason(
        "verify: major src/a.ts:1 finding-1: the key stays. It should read 'Saved'."
    )
    assert "<value>" in got and "Saved" not in got and "the key stays." in got


def test_a_final_verify_finding_that_is_all_scenario_has_nothing_public() -> None:
    raw = "verify: major src/a.ts:1 hidden check 4 expects 'x'. (the fix touches src/b.ts)"
    assert public_reason(raw) == ""


def test_a_copy_that_is_all_scenario_text_hands_over_what_its_original_said(
    repo: Path,  # noqa: F811
) -> None:
    orig = it(
        10,
        "release/final-verify",
        "verify: major src/screens/panel/Panel.tsx:0 finding-1: "
        "scenario-3 step 5 names a control the Panel lacks. Opening a preset while Edited "
        "showed no confirmation in my probe.",
    )
    copy = it(
        11,
        "release/final-verify",
        "verify: major src/screens/panel/Panel.tsx:0 carried from "
        "previous round (finding-1 there): scenario-3 step 5 names a control.",
    )
    fixed = it(
        12,
        "release/final-verify",
        "verify: blocker src/screens/panel/Panel.tsx:0 finding-1: an older finding, fixed.",
        closed="Fixed in round 2",
    )  # same place, other finding
    parent = parked(repo, [fixed, orig, copy])
    q = next(x for x in parent.load().questions if x["status"] == "open")  # type: ignore[union-attr]
    record_answer(parent, q["id"], "a", q["digest"])
    apply_answers(parent)
    (g,) = [r for r in ledger.read(repo, "chg") if r.get("kind") == "fix-round"]
    assert len(g["items"]) == 1 and "Opening a preset while Edited" in g["items"][0]["reason"]
    assert "scenario" not in str(g).lower() and "older finding" not in str(g)


# ---- a release that does not exist yet ----


def test_an_answer_before_any_release_is_recorded_for_its_first_triage(
    repo: Path,  # noqa: F811
) -> None:
    parent = GitRefStore(repo, "r")
    parent.init(RunRecord(run_id="r", flow="change", status="running", current="milestones",
                          issue={"id": "1"}, plan=PLAN, items=[dict(ITEMS[0]), dict(ITEMS[2])]))  # fmt: skip
    t = FakeTracker(author="owner")
    t.create("run", "b")
    surfacer(parent, t)(parent.load())  # type: ignore[arg-type]
    q = next(x for x in parent.load().questions if x["status"] == "open")  # type: ignore[union-attr]
    record_answer(parent, q["id"], "a", q["digest"])
    apply_answers(parent)
    (g,) = [r for r in ledger.read(repo, "chg") if r.get("kind") == "fix-round"]
    assert g["rounds"] == 0 and [c["review"] for c in g["items"]] == ["ux"]
    assert triage([g], rounds=0)["status"] == "fix"  # the release's first triage runs the round


# ---- a grant after "ship what passes" (r3, 2.12.2) ----

SHIP = {"t": "grant", "kind": "ship", "reqs": ["req-65"], "q": "stop-19", "findings": ["old"]}
NEW = {"review": "verify", "reason": "verify: major src/ipc/fake/core.ts:257 finding-1: x"}


def shipped_triage(grants: list[dict[str, Any]], rounds: int) -> dict[str, Any]:
    doc = {"inputs": {"milestone": {"id": "M13"}, **CLEAN, "verify": "gap", "verifyLog": "req-20",
                      "rounds": rounds}}  # fmt: skip
    return simple.triage_run(doc, kit(FakeChange([SHIP, *grants])))["output"]  # type: ignore[no-any-return]


def test_a_fix_round_granted_after_ship_what_passes_runs_for_what_it_covers() -> None:
    assert shipped_triage([], 5)["status"] == "done"  # shipped: nothing is sent to a builder
    got = shipped_triage([{**grant(5), "items": [NEW]}], 5)
    assert got["status"] == "fix" and "core.ts:257" in got["log"] and "old" not in got["log"]
    assert shipped_triage([{**grant(5), "items": [NEW]}], 6)["status"] == "done"  # spent: shipped


def test_a_wide_grant_an_older_engine_recorded_is_narrowed_to_its_own_question(
    repo: Path,  # noqa: F811
) -> None:
    from factory_engine.questions import rescope_fix_rounds

    items = [it(30, "release/final-verify", "verify: major src/ipc/fake/core.ts:257 finding-1: x"),
             it(31, "release/security", "security: major src/app/App.tsx:52 lock-offline: old")]  # fmt: skip
    parent = parked(repo, items)
    parent.update(lambda r: r.questions.append({**item_question(items[0]), "split": True}))
    q = next(x for x in parent.load().questions if x["id"] == "item-30")  # type: ignore[union-attr]
    record_answer(parent, q["id"], "a", q["digest"])  # applied by the older engine, not this one
    parent.update(lambda r: [x.update(applied=True) for x in r.questions if x["id"] == "item-30"])
    wide = [
        {"review": "verify", "reason": items[0]["reason"]},
        {"review": "security", "reason": items[1]["reason"]},
    ]  # what 2.12.2 recorded
    ledger.append(repo, "chg", lambda recs: [
        {"t": "grant", "kind": "fix-round", "M": "M13", "park": 9, "rounds": 7, "items": wide,
         "why": "owner answered item-30"}])  # fmt: skip
    parent.update(lambda r: [i.update(fixRound=9) for i in r.items])
    assert rescope_fix_rounds(parent) == 1 and rescope_fix_rounds(parent) == 0
    got = simple.owed_rounds(kit(FakeChange(ledger.read(repo, "chg"))), {"id": "M13"})[1]
    assert [c["review"] for c in got] == ["verify"]  # the security finding is not in the round
    by = {i["id"]: i for i in parent.load().items}  # type: ignore[union-attr]
    assert by["item-30"].get("fixRound") == 9 and "fixRound" not in by["item-31"]
