"""The owner grants the release one more fix round: the engine records the grant once per park,
triage allows the round although its budget is spent, and the question offers it first."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_engine import ledger
from factory_engine.questions import (
    apply_answers,
    group_question,
    item_question,
    record_answer,
    refresh_fix_offer,
    settle_fix_rounds,
    start_fix_round,
    stop_question,
    surfacer,
    take_default,
)
from factory_engine.record import RunRecord
from factory_engine.replies import parse_reply
from factory_engine.stepkit import simple
from factory_engine.stepkit.fake import FakeChange
from factory_engine.store import GitRefStore
from factory_engine.tasks import since_retry
from factory_engine.trackers import FakeTracker
from tests.test_owner_questions import repo  # noqa: F401
from tests.test_stepkit import kit
from tests.test_tasks import git

VERIFY = {"security": "passed", "verify": "gap", "verifyLog": "req-14 fails", "standards": "clean"}


def triage(grants: list[dict[str, Any]] | None = None, **ins: Any) -> dict[str, Any]:
    doc = {"inputs": {"milestone": {"id": "M13"}, **VERIFY, **ins}}
    return simple.triage_run(doc, kit(FakeChange(grants or [])))["output"]  # type: ignore[no-any-return]


def grant(rounds: int, ms: str = "M13", park: int = 1) -> dict[str, Any]:
    return {"t": "grant", "kind": "fix-round", "M": ms, "rounds": rounds, "park": park}


def test_a_spent_round_parks_without_a_grant_and_runs_with_one() -> None:
    assert triage(rounds=2)["status"] == "park"
    assert triage(rounds=1, fixed="exhausted")["status"] == "park"  # the r3 case
    for spent in ({"rounds": 2}, {"rounds": 1, "fixed": "exhausted"}):
        got = triage(
            [grant(spent["rounds"])], security="findings", securityLog="blocker x", **spent
        )
        assert (
            got["status"] == "fix"
            and "## verify" in got["log"]
            and "## security\nblocker x" in got["log"]
        )


def test_a_grant_is_spent_by_the_round_after_it_and_two_grants_allow_two() -> None:
    assert triage([grant(2)], rounds=3)["status"] == "park"  # the granted round already ran
    both = [grant(2), grant(2, park=2)]
    assert triage(both, rounds=2)["status"] == "fix"
    assert triage(both, rounds=3)["status"] == "fix"
    assert triage(both, rounds=4)["status"] == "park"
    # the release's milestone id moves as milestones join it: a grant made at M12 still holds
    assert triage([grant(2, ms="M12")], rounds=2)["status"] == "fix"


def test_findings_that_are_not_requirements_get_the_granted_round_too() -> None:
    sec = {"security": "findings", "securityLog": "major a.ts:1", "verify": "passed"}
    assert triage(rounds=1, **sec)["status"] in ("done", "park")  # spent: left open as items
    assert triage([grant(1)], rounds=1, **sec)["status"] == "fix"


# ---- the question ----


def release_items() -> list[dict[str, Any]]:
    return [{"id": f"item-{n}", "step": "release/final-verify", "reason": f"verify: r{n}"}
            for n in (1, 2)]  # fmt: skip


def test_the_grouped_and_stop_questions_offer_the_round_first_and_never_by_default() -> None:
    q = group_question("release/final-verify", release_items(), "items-release-final-verify")
    first = q["options"][0]
    assert (first["key"], first["action"], first["recommended"]) == ("a", "fix-round", True)
    assert first["label"] == "Let a builder fix them (one more round)"
    assert q["never"] and parse_reply("1", q["options"]) == "a"  # a plain "1"
    rec = RunRecord(run_id="r", flow="change", status="park", current="release",
                    reason="`release` -> parked: `triage` -> park: final-verify still fails")  # fmt: skip
    stop = stop_question(rec, 10)
    assert [o["action"] for o in stop["options"]] == ["fix-round", "retry", "park"]
    assert [o["recommended"] for o in stop["options"]] == [True, False, False]
    assert not take_default(rec, stop) and stop["status"] == "open"
    rec.questions = [stop]
    assert not take_default(rec, stop)
    plain = RunRecord(run_id="r", flow="change", status="park", current="build", reason="x")
    assert [o["action"] for o in stop_question(plain, 1)["options"]] == ["retry", "park"]


# ---- the answer ----


def parked_release(repo: Path) -> tuple[GitRefStore, list[dict[str, Any]]]:  # noqa: F811
    items = release_items() + [{"id": "item-3", "step": "release/security", "reason": "sec: s"},
                               {"id": "item-4", "step": "release/security", "reason": "sec: t"}]  # fmt: skip
    parent = GitRefStore(repo, "r")
    parent.init(RunRecord(run_id="r", flow="change", status="park", current="release",
                          reason="`release` -> parked: `triage` -> park: x", issue={"id": "1"},
                          plan={"change": {"slug": "chg"}}, items=items))  # fmt: skip
    child = GitRefStore(repo, "r/release")
    child.init(RunRecord(run_id="r/release", flow="release", status="park", current="triage",
                         plan={"milestone": {"id": "M13"}},
                         visits={"triage": 1, "fix-all": 1}))  # fmt: skip
    t = FakeTracker(author="owner")
    t.create("run", "b")
    surfacer(parent, t)(parent.load())  # type: ignore[arg-type]
    return parent, items


def test_the_answer_records_one_grant_for_the_park_and_resumes_the_release(
    repo: Path,  # noqa: F811
) -> None:
    parent, _ = parked_release(repo)
    rec = parent.load()
    assert rec is not None
    ledger.append(
        repo,
        "chg",
        lambda recs: [  # the release's review attempts are spent
            {"t": "attempt", "kind": "review", "M": "M13", "what": "spent"} for _ in range(3)
        ],
    )
    groups = [q for q in rec.questions if q["id"].startswith("items-")]
    assert [q["id"] for q in groups] == ["items-release-final-verify", "items-release-security"]
    for q in groups:  # a plain "1" on each of the park's grouped questions
        key = parse_reply("1", q["options"])
        assert key is not None
        record_answer(parent, q["id"], key, q["digest"])
    after = apply_answers(parent)
    assert after.status == "running" and after.reopened is True
    every = [r for r in ledger.read(repo, "chg") if r.get("kind") == "fix-round"]
    grants = [r for r in every if not r.get("itemsOnly")]  # the second answer only adds its items
    assert len(grants) == 1 and grants[0]["M"] == "M13" and grants[0]["rounds"] == 1
    assert (
        len(every) == 2
        and every[1]["itemsOnly"]
        and every[1]["why"] == "owner answered items-release-security"
    )
    # the grant also resets the builder's attempt budget, or fix-all stops at once as spent
    recs = ledger.read(repo, "chg")
    assert any(r.get("t") == "retry" and r.get("M") == "M13" for r in recs)
    assert not [r for r in since_retry(recs, "M13") if r.get("t") == "attempt"]
    assert {i["id"] for i in after.items if i.get("fixRound") == 1} == {"item-1", "item-2",
                                                                          "item-3", "item-4"}  # fmt: skip
    # a later park gets its own grant
    child = GitRefStore(repo, "r/release")
    child.update(lambda c: c.visits.update({"triage": 2, "fix-all": 2}))
    parent.update(lambda r: setattr(r, "status", "park"))
    parent.update(
        lambda r: r.questions.append(
            item_question({"id": "item-9", "step": "release/standards", "reason": "std: z"})
        )
    )
    parent.update(lambda r: r.items.append({"id": "item-9", "step": "release/standards",
                                            "reason": "std: z"}))  # fmt: skip
    q9 = parent.load().questions[-1]  # type: ignore[union-attr]
    record_answer(parent, "item-9", "a", q9["digest"])
    apply_answers(parent)
    rounds = [r["rounds"] for r in ledger.read(repo, "chg")
              if r.get("kind") == "fix-round" and not r.get("itemsOnly")]  # fmt: skip
    assert rounds == [1, 2]


def landed(repo: Path, c: RunRecord, *passed: str, slug: str = "chg") -> None:  # noqa: F811
    """The round's builder landed a commit, every review looked at it, and the final check saw the
    findings `passed` fixed."""
    git(repo, "commit", "-q", "--allow-empty", "-m", "fix")
    sha = git(repo, "rev-parse", "HEAD")
    for rec in (
        {"t": "grant", "kind": "gap", "M": "M13", "T": "M13-gap1", "why": "review: x"},
        {"t": "accepted", "M": "M13", "T": "M13-gap1", "merged": sha},
        *({"t": "owner-check", "id": i, "result": "PASS"} for i in passed),
    ):
        ledger.add(repo, slug, rec)
    both = [{"sha": sha, "findings": []}] * 2
    c.data["security"] = {"output": {"sha": sha, "reviews": both, "findings": []}}
    c.data["standards"] = {"output": {"reviewedAt": sha, "findings": []}}


def test_the_round_settles_items_fixed_closed_and_still_failing_asked_again(
    repo: Path,  # noqa: F811
) -> None:
    parent, _ = parked_release(repo)
    q = next(x for x in parent.load().questions if x["id"] == "items-release-final-verify")  # type: ignore[union-attr]
    record_answer(parent, q["id"], "a", q["digest"])
    apply_answers(parent)
    GitRefStore(repo, "r/release").update(lambda c: (
        c.visits.update({"triage": 2, "fix-all": 2}),
        c.data.update({"triage": {"output": {"items": [{"reason": "verify: r2"}]}}}),
        landed(repo, c, "item-1", "item-2")))  # fmt: skip
    settle_fix_rounds(parent)
    rec = parent.load()
    assert rec is not None
    by = {i["id"]: i for i in rec.items}
    assert by["item-1"]["closed"] == "Fixed in round 2" and "fixRound" not in by["item-1"]
    assert "closed" not in by["item-2"] and "fixRound" not in by["item-2"]
    assert next(x for x in rec.questions if x["id"] == q["id"])["members"] == ["item-1"]
    again = surfacer(parent, FakeTracker(author="owner"))(rec)
    asked = [
        x
        for x in again.questions
        if x["status"] == "open" and "item-2" in (x.get("members") or [x["id"]])
    ]
    assert len(asked) == 1  # item-2 is asked again, item-1 is not


def test_an_open_question_of_an_older_engine_is_asked_again_with_the_offer(
    repo: Path,  # noqa: F811
) -> None:
    parent, _ = parked_release(repo)

    def old(r: RunRecord) -> None:  # what engine 2.9.5 asked: no fix-round option
        for q in r.questions:
            if q["id"].startswith("items-"):
                q["options"] = [o for o in q["options"] if o["action"] != "fix-round"]
                for k, o in zip("abc", q["options"], strict=True):
                    o["key"] = k
                q["digest"] = "old"

    parent.update(old)
    assert refresh_fix_offer(parent) == 2 and refresh_fix_offer(parent) == 0
    rec = parent.load()
    assert rec is not None
    live = [q for q in rec.questions if q["status"] == "open" and q["id"].startswith("items-")]
    assert [q["id"] for q in live] == ["items-release-final-verify", "items-release-security"]
    assert all(q["options"][0]["action"] == "fix-round" for q in live)


def test_a_granted_round_hands_the_builder_the_findings_the_grant_covers() -> None:
    held = {"review": "security", "reason": "security: blocker a.ts:1 export path"}
    got = triage([{**grant(2), "items": [held]}], rounds=2, security="skipped")
    assert "## security\nsecurity: blocker a.ts:1 export path" in got["log"]
    assert got["recheck"].get("security") is True  # the fix is checked by the review it answers
    assert "## security" not in triage(rounds=1, security="skipped")["log"]  # an ordinary round


def test_a_round_granted_while_the_release_pr_waits_goes_back_to_the_reviews_once(
    repo: Path,  # noqa: F811
) -> None:
    parent, _ = parked_release(repo)
    child = GitRefStore(repo, "r/release")
    child.update(lambda c: setattr(c, "current", "release-pr"))
    assert start_fix_round(parent) is False  # nothing granted
    ledger.append(repo, "chg", lambda recs: [grant(1)])
    assert start_fix_round(parent) is True
    now = child.load()
    assert now is not None and now.reopened and now.pending is None
    assert now.data["release-pr"]["output"]["reopenAt"] == "reviews"
    child.update(lambda c: c.visits.update({"triage": 2, "fix-all": 2}))  # the round ran
    assert start_fix_round(parent) is False
