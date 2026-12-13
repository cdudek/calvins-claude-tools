"""A second standards or security pass that checks only
the earlier findings and the fix range (F)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_engine.stepkit import review
from factory_engine.stepkit.fake import FakeChange, FakeShell
from factory_engine.stepkit.kit import Kit
from tests.test_flows import MAJOR_STD

# ---- F: a later visit re-checks the earlier findings and the fix range only ----

NEW = "b" * 40
OLD = "a" * 40
SEC = {
    "severity": "major",
    "file": "api.py",
    "message": "idor",
    "rule": "authz",
    "reproCommand": "curl",
    "reproduction": {"exit": 1, "tail": "red"},
}


def _kit(diff: str = "api.py\n") -> Kit:
    shell = FakeShell({"git rev-parse": (0, NEW + "\n"), "git diff": (0, diff)})
    return Kit(change=FakeChange(), cwd=Path("."), shell=shell, now=lambda: 1.0)


def _doc(**ins: Any) -> dict[str, Any]:
    return {"inputs": {"change": {"slug": "x"}, "milestone": {"id": "M1"}, **ins}, "output": None}


def test_security_first_visit_is_unchanged_and_a_later_one_gets_findings_and_range() -> None:
    first = review.security_prepare(_doc(previous=None), _kit())
    assert first["output"]["inputs"] == {"previous": None}
    prev = {"sha": OLD, "reviews": [], "findings": [SEC, {**SEC, "severity": "nit"}]}
    got = review.security_prepare(_doc(previous=prev), _kit())["output"]["inputs"]
    assert got["previous"] is None
    assert got["recheck"] == {"findings": [SEC], "range": f"{OLD}..{NEW}"}
    clean = {"sha": OLD, "reviews": [], "findings": []}  # nothing to re-check: a full review
    assert review.security_prepare(_doc(previous=clean), _kit())["output"]["inputs"] == {
        "previous": None
    }


RULE_A = {"source": "CLAUDE.md", "rule": "use types"}
RULE_B = {"source": "CLAUDE.md", "rule": "no globals"}
RULE_C = {"source": "CLAUDE.md", "rule": "docs"}
RULE_D = {"source": "CLAUDE.md", "rule": "owned by no task"}
MS = [{"id": "M1", "tasks": [
    {"id": "T1", "files": ["src/a.py"], "rules": [RULE_A, RULE_B]},
    {"id": "T2", "files": ["src/b.py"], "rules": [RULE_A]},
    {"id": "T3", "files": ["docs/"], "rules": [RULE_C]},
]}]  # fmt: skip
PREV_STD = {
    "findings": [MAJOR_STD],
    "report": f"Reviewed revision: {OLD}\n",
    "rules": [
        {**RULE_A, "verdict": "met", "evidence": "other.py:3"},
        {**RULE_B, "verdict": "met", "evidence": "a.ts:8"},
        {**RULE_C, "verdict": "not-applicable", "evidence": "no docs touched"},
        {**RULE_D, "verdict": "met", "evidence": "x.py:1"},
    ],
}


def _carried(diff: str) -> tuple[list[str], list[str]]:
    kit = _kit(diff)
    got = review.standards_prepare(_doc(milestones=MS, previous=PREV_STD), kit)["output"]["inputs"]
    assert got["recheck"] == {"findings": [MAJOR_STD], "range": f"{OLD}..{NEW}"}
    assert "--no-renames" in kit.shell.calls[-1]  # both sides of a rename are listed
    return [r["rule"] for r in got["rules"]], [v["rule"] for v in got["carried"]]


def test_standards_first_visit_judges_every_rule() -> None:
    first = review.standards_prepare(_doc(milestones=MS), _kit())["output"]["inputs"]
    assert first["rules"] == [RULE_A, RULE_B, RULE_C] and "recheck" not in first


def test_standards_carry_only_when_no_task_of_the_rule_is_touched() -> None:
    # the fix touched b.py: A is judged again though its verdict cited a.py or other.py; D has no task
    todo, carried = _carried("src/b.py\n")
    assert todo == ["use types"] and carried == ["no globals", "docs"]
    assert "owned by no task" not in carried
    # a file under a task's folder counts; the old name of a rename is a path too
    assert "docs" in _carried("docs/x.md\n")[0]
    assert "no globals" in _carried("src/a.py\n")[0]


def test_standards_eval_counts_a_carried_rule_as_judged_and_files_it_in_the_report(
    tmp_path: Path,
) -> None:
    kit = Kit(change=FakeChange(), cwd=tmp_path, shell=_kit().shell, now=lambda: 1.0)
    carried = [{**RULE_A, "verdict": "met", "evidence": "carried from the previous review: x.py:3"}]
    out = {"findings": [], "rules": [{**RULE_B, "verdict": "met", "evidence": "a.ts:8"}],
           "report": "r"}  # fmt: skip
    ins = {"rules": [RULE_B], "carried": carried}
    res = review.standards_eval(_doc(**ins) | {"output": out}, kit)
    assert res["outcome"] == "clean"
    report = next(tmp_path.rglob("*standards*")).read_text()
    assert "carried | CLAUDE.md | use types | carried from the previous review" in report
