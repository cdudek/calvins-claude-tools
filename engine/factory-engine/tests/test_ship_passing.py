"""Ship what passes (2.12.0): when the release's fix rounds stop converging the owner may ship
what passes. What still fails is waived, the failing hidden checks are withheld, the open findings
stay open, and ONE follow-up issue carries it all; the release goes on past triage."""

# ruff: noqa: F811
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from factory_engine import holdouts, ledger
from factory_engine.questions import (
    apply_answers,
    group_question,
    item_questions,
    record_answer,
    refresh_fix_offer,
    stop_question,
    surfacer,
    take_default,
)
from factory_engine.record import RunRecord
from factory_engine.ship import failing_requirements, file_followup
from factory_engine.stepkit import publish, receipts, report, simple, verify
from factory_engine.stepkit.fake import FakeChange
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker
from tests.test_owner_questions import repo  # noqa: F401
from tests.test_stepkit import accepted, doc, good_report, kit, request

SLUG = "chg"
STUCK = "`release` -> parked: `triage` -> park: final-verify still fails a requirement after {} fix round(s): why"
PLAN = {
    "change": {"slug": SLUG},
    "requirements": ["req-1", "req-2", "req-64"],
    "milestones": [{"id": "M1", "covers": ["req-1", "req-2", "req-64"],
                    "tasks": [{"id": "T1", "covers": ["req-1", "req-2", "req-64"]}]}],
}  # fmt: skip


def stuck(rounds: int = 2, **kw: Any) -> RunRecord:
    return RunRecord(run_id="r", flow="change", status="park", current="release",
                     reason=STUCK.format(rounds), issue={"id": "1"}, plan=PLAN, **kw)  # fmt: skip


def actions(q: dict[str, Any]) -> list[str]:
    return [o["action"] for o in q["options"]]


def it(n: int, step: str, reason: str) -> dict[str, Any]:
    return {"id": f"item-{n}", "step": step, "reason": reason}


ITEMS = [
    it(1, "release/security", "security: major src/a.ts:1 lock-it: the lock is missing"),
    it(2, "release/security", "security: minor src/b.ts:2 path: a name can leave the folder"),
    it(
        3,
        "release/final-verify",
        "verify: major src/c.ts:3 finding-1: redo drops the chord. "
        "Scenario-9 step 5 expects it back.",
    ),
]


# ---- the option ----


def test_it_is_offered_after_a_non_converging_park_and_not_before_any_fix_round() -> None:
    q = stop_question(stuck(2), 1)
    ship = next(o for o in q["options"] if o["action"] == "ship-passing")
    assert ship["label"] == "Ship what passes; the rest becomes a follow-up change"
    assert not ship["recommended"] and "follow-up" in ship["leads"]
    assert len({o["key"] for o in q["options"]}) == len(q["options"])  # a key for every option
    assert "ship-passing" not in actions(stop_question(stuck(0), 1))  # no fix round yet
    other = RunRecord(run_id="r", flow="change", status="park", current="release", reason="x")
    assert "ship-passing" not in actions(stop_question(other, 1))
    unproven = stuck()
    unproven.reason = "`final-verify` -> unproven: final verify: req-65 UNVERIFIED at 1: signing"
    assert "ship-passing" in actions(stop_question(unproven, 1))  # an unproven park, no round


def test_it_is_never_taken_by_default() -> None:
    rec = stuck()
    q = stop_question(rec, 1)
    rec.questions = [q]
    assert not any(o["recommended"] and o["action"] == "ship-passing" for o in q["options"])
    assert not take_default(rec, q) or q["answer"] != next(
        o["key"] for o in q["options"] if o["action"] == "ship-passing"
    )


def test_the_item_questions_of_the_release_offer_it_while_it_is_stopped() -> None:
    rec = stuck(items=[dict(i) for i in ITEMS])
    by_step = {q["step"]: q for q in item_questions(rec)}
    assert "ship-passing" in actions(by_step["release/final-verify"])
    assert "ship-passing" in actions(by_step["release/security"])
    assert "ship-passing" not in actions(group_question("release/security", ITEMS[:2], "g"))
    rec.reason = STUCK.format(0)  # before any fix round: nothing to ship
    assert not any("ship-passing" in actions(q) for q in item_questions(rec))
    ux = it(4, "M13/ux", "ux: x: y")  # a milestone's UI item is not the release's
    assert "ship-passing" not in actions(item_questions(stuck(items=[ux]))[0])


# ---- the effect ----


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    return h


def results(repo: Path, rows: list[tuple[str, str]]) -> None:
    file = holdouts.results_file(repo, SLUG)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("".join(json.dumps({"M": "M1", "check": c, "codeSha": "s", "result": r}) + "\n"
                            for c, r in rows))  # fmt: skip


def parked(repo: Path) -> tuple[GitRefStore, FakeTracker]:
    for rec in (accepted("M1", "T1"),
                {"t": "verify", "M": "M1", "req": "req-1", "codeSha": "c", "result": "PASS"},
                {"t": "verify", "M": "M1", "req": "req-2", "codeSha": "c", "result": "PASS"},
                {"t": "verify", "M": "M1", "req": "req-64", "codeSha": "c", "result": "FAIL",
                 "observed": "no native app, no menu bar. Scenario-4 step 1 cannot be done."}):  # fmt: skip
        ledger.add(repo, SLUG, rec)
    results(repo, [("scenario-1", "PASS"), ("scenario-1", "UNVERIFIED"),  # carried, not failing
                   ("scenario-2", "PASS"), ("scenario-4", "FAIL"), ("scenario-5", "UNVERIFIED"),
                   ("scenario-9", "FAIL"), ("scenario-9", "FAIL")])  # fmt: skip
    parent = GitRefStore(repo, "r")
    parent.init(stuck(items=[dict(i) for i in ITEMS]))
    GitRefStore(repo, "r/release").init(
        RunRecord(run_id="r/release", flow="release", status="park", current="triage",
                  plan={"milestone": {"id": "M1"}}, visits={"triage": 3, "fix-all": 2}))  # fmt: skip
    t = FakeTracker(author="owner")
    t.create("run", "b")
    t.separate_questions = True
    surfacer(parent, t)(parent.load())  # type: ignore[arg-type]
    return parent, t


def answer_ship(parent: GitRefStore, qid: str | None = None) -> dict[str, Any]:
    rec = parent.load()
    assert rec is not None
    q = next(x for x in rec.questions if x["status"] == "open" and (qid is None or x["id"] == qid)
             and "ship-passing" in actions(x))  # fmt: skip
    key = next(o["key"] for o in q["options"] if o["action"] == "ship-passing")
    return record_answer(parent, q["id"], key, q["digest"])


def followups(t: FakeTracker) -> list[Any]:
    return [r for r in t._rows.values() if "factory:followup" in r.labels]


def test_the_answer_waives_withholds_accepts_and_files_one_follow_up(
    repo: Path,
    home: Path,
) -> None:
    parent, t = parked(repo)
    rec = parent.load()
    assert rec is not None
    open_before = [q["id"] for q in rec.questions if q["status"] == "open"]
    assert len(open_before) == 3 and all("ship-passing" in actions(q) for q in rec.questions)
    answered = answer_ship(parent, "items-release-security")
    after = apply_answers(parent, t)
    assert after.status == "running" and after.reopened is True
    # the failing requirement is waived with the finding, in public words only
    recs = ledger.read(repo, SLUG)
    gone = receipts.waived(recs)
    assert list(gone) == ["req-64"] and "no native app" in gone["req-64"]
    assert "Scenario" not in gone["req-64"] and "owner shipped what passes" in gone["req-64"]
    assert receipts.shipped(recs)["items"] == 3  # type: ignore[index]
    # the failing or never-passed checks are withheld, privately; the carried one is not
    assert holdouts.withheld_file(repo, SLUG).is_file()
    assert json.loads(holdouts.withheld_file(repo, SLUG).read_text()) == [
        "scenario-4",
        "scenario-5",
        "scenario-9",
    ]
    assert not any("scenario" in json.dumps(g) for g in recs if g.get("t") == "grant")
    # every question of the park is settled by the one answer
    rec = parent.load()
    assert rec is not None
    others = [q for q in rec.questions if q["id"] != answered["id"]]
    assert all(q["status"] == "superseded" and q["covers"] == answered["id"] for q in others)
    # ONE follow-up, labelled, with sanitized scenario references and the open findings
    (fu,) = followups(t)
    assert fu.title == "[Chg] - [Follow-up] - [R1-F1] - 4 open requirements and findings"
    assert "- **req-64:** no native app, no menu bar" in fu.body
    assert "**Checks:** 4, 5, 9 (numbers only" in fu.body
    assert "Scenario" not in fu.body and "step 1 cannot" not in fu.body and "step 5" not in fu.body
    assert "### Open findings of release/security (2)" in fu.body
    assert "the lock is missing" in fu.body and "redo drops the chord" in fu.body
    assert "used its" not in fu.body  # the engine's own note is not a finding
    assert "factory:ready" not in fu.labels
    assert receipts.followup(recs) == fu.id
    assert after.issue["followup"] == fu.id
    # each settled question hears it, and closes
    asked = [r for r in t._rows.values() if "[Question]" in r.title]
    assert asked and all(r.closed for r in asked)
    assert all(any(c.body == f"Follow-up filed: #{fu.id}" for c in r.comments) for r in asked)


def test_what_the_stop_calls_unproven_is_left_out_whatever_pass_is_on_record(
    repo: Path, home: Path
) -> None:  # fmt: skip
    """The final check did not see req-1 again, the ledger holds its earlier pass: without a waiver
    the owner's answer led to the same stop."""
    parent, _ = parked(repo)
    r = parent.load()
    assert r is not None and list(failing_requirements(parent, r)) == ["req-64"]
    r.reason = "`final-verify` -> unproven: final verify: req-1 UNVERIFIED at 1: no app"
    left = failing_requirements(parent, r)
    assert set(left) == {"req-1", "req-64"} and left["req-1"] == "no app"


def test_a_second_answer_or_resume_never_files_a_second_follow_up(
    repo: Path,
    home: Path,
) -> None:
    parent, t = parked(repo)
    answer_ship(parent)
    apply_answers(parent, t)
    apply_answers(parent, t)
    assert file_followup(parent, t) == file_followup(parent, t)
    assert len(followups(t)) == 1
    assert len([g for g in ledger.read(repo, SLUG) if g.get("kind") == "ship"]) == 1
    rec = parent.load()
    assert rec is not None
    late = next(q for q in rec.questions if q["status"] == "superseded")
    with pytest.raises(Exception, match="no longer asked"):
        record_answer(parent, late["id"], "a", late["digest"])


def test_a_second_word_covers_what_failed_after_the_first(repo: Path, home: Path) -> None:
    parent, t = parked(repo)
    answer_ship(parent)
    apply_answers(parent, t)
    # the look the first word asked for found another failure, and the run parked again
    ledger.add(repo, SLUG, {"t": "verify", "M": "M1", "req": "req-2", "codeSha": "c",
                            "result": "FAIL", "observed": "the list is empty"})  # fmt: skip
    results(repo, [("scenario-2", "PASS"), ("scenario-2", "FAIL")])
    later = stuck()
    parent.update(lambda r: (setattr(r, "status", "park"), setattr(r, "current", later.current),
                             setattr(r, "reason", later.reason)))  # fmt: skip
    surfacer(parent, t)(parent.load())  # type: ignore[arg-type]
    answer_ship(parent)
    apply_answers(parent, t)
    apply_answers(parent, t)
    recs = ledger.read(repo, SLUG)
    assert set(receipts.waived(recs)) == {"req-64", "req-2"} and len(receipts.ships(recs)) == 2
    assert "scenario-2" in json.loads(holdouts.withheld_file(repo, SLUG).read_text())
    (fu,) = followups(t)  # still one, and it hears of the addition once
    more = [c.body for c in t.comments(fu.id) if "Also left out" in c.body]
    assert len(more) == 1 and "- **req-2:** the list is empty" in more[0]


def test_a_tracker_that_fails_leaves_the_follow_up_owed_until_the_next_call(
    repo: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from factory_engine.trackers import TrackerError

    parent, t = parked(repo)
    answer_ship(parent)
    real = t.create

    def down(*a: Any, **k: Any) -> str:
        raise TrackerError("down")

    monkeypatch.setattr(t, "create", down)
    apply_answers(parent, t)
    assert not followups(t) and parent.load().issue.get("followupDraft")  # type: ignore[union-attr]
    monkeypatch.setattr(t, "create", real)
    assert file_followup(parent, t) and len(followups(t)) == 1


def test_old_open_questions_are_asked_again_with_the_option(repo: Path, home: Path) -> None:
    parent, t = parked(repo)

    def old(r: RunRecord) -> None:  # what 2.11 asked: no ship option, other digest
        for q in r.questions:
            q["options"] = [o for o in q["options"] if o["action"] != "ship-passing"]
            for k, o in zip("abcdef", q["options"], strict=False):
                o["key"] = k
            q["digest"] = "old"

    parent.update(old)
    assert refresh_fix_offer(parent) == 3 and refresh_fix_offer(parent) == 0
    rec = parent.load()
    assert rec is not None
    live = [q for q in rec.questions if q["status"] == "open"]
    assert len(live) == 3 and all("ship-passing" in actions(q) for q in live)
    assert {q["id"] for q in live} >= {"stop-1", "items-release-security"}


# ---- what reads the grant ----

SHIP = {"t": "grant", "kind": "ship", "q": "stop-1", "reqs": ["req-64"], "items": 3}
WAIVER = {"t": "grant", "kind": "waive", "reqs": ["req-64"], "why": "no native app"}


def triage(recs: list[dict[str, Any]], **ins: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    d = {
        "inputs": {
            "milestone": {"id": "M1"},
            "security": "findings",
            "securityLog": "x",
            "securityOut": {
                "findings": [
                    {
                        "severity": "major",
                        "file": "a.ts",
                        "line": 1,
                        "message": "lock",
                        "reproduced": True,
                    }
                ]
            },
            "verify": "bug",
            "verifyLog": "req-64 fails; Scenario-4 fails",
            "rounds": 5,
            "standards": "clean",
            **ins,
        }
    }
    k = kit(FakeChange(recs))
    out = simple.triage_run(d, k)["output"]
    return out, simple.triage_eval({"output": out}, k)


def test_triage_parks_without_the_grant_and_goes_on_with_it() -> None:
    parked_out, _ = triage([])
    assert parked_out["status"] == "park"
    out, ev = triage([WAIVER, SHIP])
    assert out["status"] == "done" and "shipped what passes" in out["note"]
    assert [i["reason"].split(":")[0] for i in out["items"]] == ["security"]  # the open finding
    assert ev["outcome"] == "done" and ev["items"] == []  # the owner answered them already
    # what the owner's answer accepted rides along once, whatever the reviews say this visit
    held = {
        **SHIP,
        "findings": [
            "security: major a.ts:1 lock: the lock is missing",
            "verify: major c.ts:3 finding-1: redo drops the chord",
        ],
    }
    both, _ = triage([WAIVER, held])
    assert [i["reason"][:14] for i in both["items"]] == ["security: majo", "verify: major "]
    assert len(both["items"]) == 2  # the security finding of this visit is the same finding


def test_a_withheld_hidden_check_cannot_fail_the_final_verify(tmp_path: Path) -> None:
    exp = request()
    exp["carriedScenarios"] = []
    exp["recheckScenarios"] = ["s9"]
    rep = {**good_report(exp), "scenarios": [{"id": "s1", "result": "PASS"},
                                              {"id": "s9", "result": "FAIL"}]}  # fmt: skip
    plain = FakeChange(code="c0de")
    assert verify.evaluate(doc(rep, expected=exp), kit(plain, tmp=tmp_path))["outcome"] == "bug"
    leg = FakeChange(code="c0de")
    leg.withheld = {"s9"}
    res = verify.evaluate(doc(rep, expected=exp), kit(leg, tmp=tmp_path))
    assert res["outcome"] == "passed", res
    assert [r["result"] for r in leg.recs if r.get("req") == "*report*"] == ["PASS"]
    # nothing is owed for it any more: the agent need not answer it
    exp2, rep2 = verify.withhold(exp, rep, {"s9"})
    assert exp2["recheckScenarios"] == [] and [s["id"] for s in rep2["scenarios"]] == ["s1"]
    assert report.check(rep2, exp2, ["s1"]).ok  # the withheld check is not owed


def test_the_release_pr_lists_what_was_withheld_and_the_follow_up() -> None:
    gone = receipts.waived([WAIVER])
    lines = publish.withheld_line({"withheld": ["req-64"]}, gone, {"scenario-4", "scenario-9"}, "7")
    assert lines == [
        "- **Withheld:** req-64 (waived by the owner: no native app): not in this PR; it stays "
        "an open item",
        "- **Withheld:** hidden checks 4, 9: not part of this release's verdict (numbers only, "
        "their text stays hidden)",
        "- **Follow-up:** #7 carries what is left open",
    ]
    assert publish.withheld_line({}, {}, set(), "") == []
