"""The default flow's verification model: deterministic checks first, a finding blocks only with a
reproduction that code re-runs, the normal tier takes the light path, the PR says what was advice
and what did not run."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from factory_engine import config, risk
from factory_engine.loader import SHIPPED, load_flow
from factory_engine.stepkit import publish, review
from factory_engine.stepkit.fake import FakeChange, FakeShell
from tests.test_stepkit import SHA, doc, kit

PY = f"{sys.executable} -c"
FAILS = FakeShell({"git rev-parse": (0, SHA), PY: (1, "red")})
PASSES = FakeShell({"git rev-parse": (0, SHA), PY: (0, "")})
TIMES_OUT = FakeShell({"git rev-parse": (0, SHA), PY: (124, "timed out")})
XSS = {"severity": "blocker", "file": "a.py", "line": 3, "message": "xss", "rule": "xss"}


def _security(finding: dict[str, Any], shell: FakeShell) -> dict[str, Any]:
    clean = {"reviewer": "a", "sha": SHA, "findings": []}
    reviews = [clean, {**clean, "reviewer": "b", "findings": [finding]}]
    return review.security_eval(doc({"sha": SHA, "reviews": reviews}), kit(FakeChange(), shell))


# ---- 1: a reproduction is a command the reviewer ran itself (tests/test_proof.py) ----


def test_standards_findings_without_a_proven_repro_are_advice_but_a_broken_rule_still_blocks(
    tmp_path: Path,
) -> None:
    major = {
        "severity": "major",
        "file": "a.py",
        "message": "m",
    }
    rule = {"source": "AGENTS.md#1", "rule": "r", "verdict": "broken", "evidence": "a.py:1"}
    out = {"findings": [major], "report": "r"}
    got = review.standards_eval(doc(out), kit(FakeChange(), PASSES, tmp_path))
    assert got["outcome"] == "clean"
    out = {"findings": [], "rules": [rule], "report": "r"}
    got = review.standards_eval(doc(out), kit(FakeChange(), PASSES, tmp_path))
    assert got["outcome"] == "findings" and "broken rule" in got["log"]


# ---- 3: the light path by tier ----


def test_normal_skips_standards_and_high_runs_it() -> None:
    normal, high = (risk.stations_run(t, config.DEFAULT_RISK) for t in ("normal", "high"))
    assert not normal["standards"] and normal["architecture-check"]
    assert high["standards"] and high["architecture-check"]


def test_a_repo_can_turn_standards_on_for_normal(tmp_path: Path) -> None:
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "factory.yaml").write_text(
        "risk:\n  stations:\n    normal:\n      standards: on\n"
    )
    rules = config.load_risk(tmp_path)
    assert risk.stations_run("normal", rules)["standards"]


def test_the_release_flow_hands_the_reviews_to_the_pr() -> None:
    flow = load_flow(SHIPPED / "flows" / "release.yaml")
    step = next(s for s in flow.steps if s.id == "release-pr")
    assert step.with_["securityOut"] == "steps.security.output"
    assert step.with_["standardsOut"] == "steps.standards.output"


# ---- 4: the PR body says what was advice and what did not run ----


def test_the_pr_body_lists_advice_and_the_stations_the_tier_skipped() -> None:
    sec = {"reviews": [{"findings": [XSS, {**XSS, "message": "gone", "reproduced": True}]}]}
    std = {"findings": [{"severity": "major", "file": "b.py", "message": "style"}]}
    lines = publish.advice_lines(sec, std)
    assert lines == ["- a.py:3 xss", "- b.py style"]  # the reproduced one is a blocker, not advice
    release = risk.decide(risk.Signals(lines=150, files=2), config.DEFAULT_RISK)
    assert release["tier"] == "normal"
    body = publish.pr_body("x", None, release=release, advised=lines)
    assert "## Advice (not blocking)\n- a.py:3 xss\n- b.py style" in body
    assert "Not run on the normal tier: harden, standards, ux" in body
    quiet = publish.pr_body("x", None, release={"tier": "high", "run": {"standards": True}})
    assert "Advice" not in quiet and "Not run" not in quiet
