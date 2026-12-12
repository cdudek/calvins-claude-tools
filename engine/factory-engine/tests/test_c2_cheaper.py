"""C2: the hardener skips honestly with no agent call, and the run-scorer is opt-in."""

from __future__ import annotations

from pathlib import Path

from factory_engine.config import score_enabled
from factory_engine.stepkit import review
from factory_engine.stepkit.fake import FakeLegacy

from .test_stepkit import doc, kit


def test_no_mutation_command_skips_the_hardener_with_a_reason_and_no_agent(tmp_path: Path) -> None:
    prep = review.hardener_prepare(doc(commands=[]), kit(FakeLegacy(), tmp=tmp_path))
    assert prep["skip"] is True and prep["outcome"] == "skipped"
    assert prep["output"]["ran"] is False and "no mutation tool" in prep["output"]["why"]
    leg = FakeLegacy()
    res = review.hardener_eval(doc(prep["output"]), kit(leg, tmp=tmp_path))
    assert res["outcome"] == "skipped"
    assert [(r["t"], r["result"], r["why"]) for r in leg.recs] == [
        ("hardener", "skipped", prep["output"]["why"])
    ]


def test_a_configured_but_missing_tool_skips_too_and_an_installed_one_runs(tmp_path: Path) -> None:
    gone = review.hardener_prepare(
        doc(commands=["no-such-mutator-xyz run"]), kit(FakeLegacy(), tmp=tmp_path)
    )
    assert gone["skip"] is True and "no-such-mutator-xyz" in gone["output"]["why"]
    here = review.hardener_prepare(doc(commands=["git status"]), kit(FakeLegacy(), tmp=tmp_path))
    assert "skip" not in here


def test_the_scorer_is_off_unless_the_repo_says_score_true(tmp_path: Path) -> None:
    assert not score_enabled(tmp_path)
    off = review.scorer_prepare(doc(), kit(FakeLegacy(), tmp=tmp_path))
    assert off["skip"] is True and off["outcome"] == "skipped"
    leg = FakeLegacy()
    assert review.scorer_eval(doc(off["output"]), kit(leg, tmp=tmp_path))["outcome"] == "skipped"
    assert leg.calls == [] and not list(tmp_path.glob("changes/**/scores.md"))  # nothing recorded
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "factory.yaml").write_text("score: true\n")
    assert score_enabled(tmp_path)
    assert "skip" not in review.scorer_prepare(doc(), kit(FakeLegacy(), tmp=tmp_path))


def test_score_must_be_the_boolean_true(tmp_path: Path) -> None:
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "factory.yaml").write_text("score: 'yes'\n")
    assert not score_enabled(tmp_path)
