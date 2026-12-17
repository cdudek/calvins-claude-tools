"""A plan with no recorded tier whose diff is high-tier: the run stops with one tier-approval
item; the owner's accept records the tier high for the run and the release is never auto-merged."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine import questions
from factory_engine.record import RunRecord
from factory_engine.stepkit import publish
from factory_engine.stepkit import risk as risk_step
from factory_engine.store import MemoryStore
from tests.test_decisions_1213 import BOUND, SHIP, armed, kit_for
from tests.test_publish import Gh, ship_it
from tests.test_stepkit import release_doc

HIGH = ".github/workflows/deploy.yml"
INS = {"shipping": SHIP}


def parent(answer: str | None = None) -> RunRecord:
    item = {"id": "item-1", "step": "M2b/handoff", "kind": "tier-approval", "tier": "high",
            "paths": [HIGH], "reason": "The change edits a workflow"}  # fmt: skip
    rec = RunRecord(
        run_id="r", flow="change", items=[item], questions=[questions.item_question(item)]
    )
    if answer:
        rec.questions[0]["status"], rec.questions[0]["answer"] = "answered", answer
    return rec


def test_no_tier_and_high_paths_refuse_with_one_tier_approval_item(tmp_path: Path) -> None:
    why, items = risk_step.scope_stop(kit_for(tmp_path, f"3\t1\t{HIGH}\n"), INS, parent())
    assert "No tier was recorded" in why and HIGH in why
    assert len(items) == 1 and items[0]["kind"] == "tier-approval" and items[0]["tier"] == "high"
    assert (
        items[0]["paths"] == [HIGH] and "you review and merge the release PR" in items[0]["reason"]
    )


def test_an_accepted_answer_passes_the_scope(tmp_path: Path) -> None:
    k = kit_for(tmp_path, f"3\t1\t{HIGH}\n")
    assert risk_step.scope_stop(k, INS, parent("a")) == ("", [])
    assert risk_step.scope_problem(k, INS, parent("b")) != ""  # block: still refused


def test_the_question_and_the_answer_record_tier_high_and_reopen_the_run() -> None:
    q = questions.item_question(parent().items[0])
    assert q["text"] == "Ship this change at high tier?"
    assert [(o["key"], o["label"], o["action"]) for o in q["options"]] == [
        ("a", "Yes, high tier: I merge", "accept"), ("b", "Block the run here", "block"),
    ]  # fmt: skip
    assert "never merges itself" in q["options"][0]["leads"]
    rec = parent("a")
    rec.status, rec.reason, rec.recent = "park", "refused", [["x", "y"]]
    store = MemoryStore()
    store.init(rec)
    out = questions.apply_answers(store)
    assert out.status == "running" and out.recent == [] and out.plan["plannedTier"] == "high"
    assert risk_step.approved_tier(out) == "high"  # every later milestone and the release see it


def test_a_high_tier_release_is_never_auto_merged(monkeypatch: pytest.MonkeyPatch) -> None:
    ci: dict[str, Any] = {"tier": "ship", "docsOnly": False, "jobs": ["static"], **BOUND}
    checks = [{"name": "ci", "bucket": "pass"}]
    sh = Gh(checks=checks)
    ship_it(sh, ci=ci, plannedTier="normal")
    assert armed(sh)  # the same release at normal tier arms
    high = Gh(checks=checks)
    out, _ = ship_it(high, ci=ci, plannedTier="high")
    assert out["output"]["status"] == "handoff" and not armed(high)
    # no recorded tier on the release itself: the parent's accepted answer makes it high
    monkeypatch.setattr(publish, "parent_record", lambda kit, run: parent("a"))
    via = Gh(checks=checks)
    out, _ = ship_it(via, ci=ci)
    assert out["output"]["status"] == "handoff" and not armed(via)
    assert publish.vetoed({"plannedTier": "high"}) and not publish.vetoed({"plannedTier": "low"})
    assert release_doc()  # the doc builder is unchanged
