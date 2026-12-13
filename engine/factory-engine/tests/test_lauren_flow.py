"""The default flow's verification model: deterministic checks first, a finding blocks only with a
reproduction that code re-runs, the normal tier takes the light path, the PR says what was advice
and what did not run."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

from factory_engine import config, risk
from factory_engine.loader import SHIPPED, load_flow
from factory_engine.stepkit import checks, publish, review
from factory_engine.stepkit.fake import FakeChange, FakeShell
from factory_engine.stepkit.findings import advice, blocks
from factory_engine.stepkit.kit import Kit, RealShell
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


# ---- 1: a reproduction is a command code re-runs ----


def test_a_finding_with_a_failing_repro_command_blocks_and_records_what_ran() -> None:
    res = _security({**XSS, "reproCommand": "curl --fail /?q=x"}, FAILS)
    assert res["outcome"] == "findings" and "blocker a.py:3 xss" in res["log"]
    got = res["output"]["reviews"][1]["findings"][0]
    assert got["reproduction"] == {"exit": 1, "tail": "red"} and blocks(got)


def test_a_command_that_exits_zero_times_out_or_is_prose_only_is_advice() -> None:
    for finding, shell, why in (
        ({**XSS, "reproCommand": "true"}, PASSES, "reproCommand passed"),
        ({**XSS, "reproCommand": "sleep 99"}, TIMES_OUT, "reproCommand timed out"),
        ({**XSS, "repro": "Read-only source check: git show showed it"}, FAILS, "no reproCommand"),
    ):
        res = _security(finding, shell)
        assert res["outcome"] == "passed", why
        assert [i["reason"] for i in res["items"]] == [
            f"security: blocker a.py:3 xss ({why}: advice)"
        ]


def test_standards_findings_need_a_failing_command_but_a_broken_rule_still_blocks(
    tmp_path: Path,
) -> None:
    major = {
        "severity": "major",
        "file": "a.py",
        "message": "m",
        "reproCommand": "! grep -n x a.py",
    }
    rule = {"source": "AGENTS.md#1", "rule": "r", "verdict": "broken", "evidence": "a.py:1"}
    for shell, outcome in ((FAILS, "findings"), (PASSES, "clean")):
        out = {"findings": [major], "report": "r"}
        got = review.standards_eval(doc(out), kit(FakeChange(), shell, tmp_path))
        assert got["outcome"] == outcome
    out = {"findings": [], "rules": [rule], "report": "r"}
    got = review.standards_eval(doc(out), kit(FakeChange(), PASSES, tmp_path))
    assert got["outcome"] == "findings" and "broken rule" in got["log"]


def test_at_most_five_commands_run_per_review() -> None:
    fs = [{**XSS, "file": f"f{i}.py", "reproCommand": f"c{i}"} for i in range(7)]
    checks.reproduce(kit(FakeChange(), FAILS), SHA, fs)
    assert [blocks(f) for f in fs] == [True] * 5 + [False] * 2
    assert "more than 5" in fs[6]["reproduction"]["skipped"]
    assert len(advice(fs)) == 2


def test_the_command_runs_in_a_clean_worktree_of_the_candidate_with_a_timeout(
    tmp_path: Path, monkeypatch: Any
) -> None:
    def git(*a: str) -> None:
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=tmp_path,
                       check=True, capture_output=True)  # fmt: skip

    git("init", "-q")
    (tmp_path / "a.txt").write_text("bad\n")
    git("add", ".")
    git("commit", "-qm", "c")
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, capture_output=True,
                         text=True).stdout.strip()  # fmt: skip
    (tmp_path / "a.txt").write_text("fixed in the working tree only\n")  # not the candidate
    real = Kit(change=FakeChange(), cwd=tmp_path, shell=RealShell())
    hit = {**XSS, "reproCommand": "! grep -n bad a.txt"}
    ok = {**XSS, "reproCommand": "grep -q fixed a.txt"}  # true only in the working tree
    checks.reproduce(real, sha, [hit, ok])
    assert blocks(ok)  # the candidate still says "bad": the edited working tree is not read
    assert hit["reproduction"]["exit"] == 1 and "1:bad" in hit["reproduction"]["tail"]
    monkeypatch.setattr(checks, "REPRO_TIMEOUT", 1)
    slow = {**XSS, "reproCommand": "sleep 5"}
    checks.reproduce(real, sha, [slow])
    assert slow["reproduction"]["timeout"] is True and not blocks(slow)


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
    sec = {
        "reviews": [{"findings": [XSS, {**XSS, "message": "gone", "reproduction": {"exit": 1}}]}]
    }
    std = {"findings": [{"severity": "major", "file": "b.py", "message": "style"}]}
    lines = publish.advice_lines(sec, std)
    assert lines == ["- a.py:3 xss", "- b.py style"]  # the reproduced one is a blocker, not advice
    release = risk.decide(risk.Signals(lines=150, files=2), config.DEFAULT_RISK)
    assert release["tier"] == "normal"
    body = publish.pr_body("x", None, release=release, advised=lines)
    assert "## Advice (not blocking)\n- a.py:3 xss\n- b.py style" in body
    assert "Not run on the normal tier: standards (merged PRs are sampled later)." in body
    quiet = publish.pr_body("x", None, release={"tier": "high", "run": {"standards": True}})
    assert "Advice" not in quiet and "Not run" not in quiet
