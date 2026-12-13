"""One recheck round per triage (E) and a second standards or security pass that checks only
the earlier findings and the fix range (F)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from factory_engine.loader import SHIPPED, load_merged
from factory_engine.refs import evaluate, parse_predicate
from factory_engine.stepkit import review
from factory_engine.stepkit.fake import FakeChange, FakeShell
from factory_engine.stepkit.kit import Kit
from tests.test_flows import MAJOR_STD, SHIPPED_OK, STD_FOUND, run

# ---- E: a pass that comes from the gate, the suites or CI does not review again ----


def test_a_gate_fix_after_the_recheck_round_does_not_run_standards_a_third_time() -> None:
    out = {
        **{k: v * 3 for k, v in SHIPPED_OK.items() if k not in ("sync", "release-pr")},
        "harden": ["clean"], "gate": ["passed", "failed", "passed", "passed"], "fix-gate": ["done"], "sync": ["current"],
        "standards": [STD_FOUND, "clean"], "fix-all": ["done"], "release-pr": ["handoff"],
    }  # fmt: skip
    rec, path = run("release", out)
    assert rec.status == "done", rec.reason
    # round 1 finds, the triage fix round runs it again once, the gate fix does not
    assert path.count("standards") == 2, path
    after = path[path.index("fix-gate") :]
    assert "standards(skipped)" in after and "standards" not in after
    assert "final-verify" in after  # the final candidate is always verified


def _rec(**kw: Any) -> SimpleNamespace:
    base: dict[str, Any] = {"visits": {}, "rejections": {}, "outcomes": {}, "data": {},
                            "plan": {"risky": True}, "issue": {}}  # fmt: skip
    return SimpleNamespace(**{**base, **kw})


def _runs(step: str, rec: SimpleNamespace) -> bool:
    flow = load_merged(SHIPPED / "flows" / "release.yaml")[0]
    skip = flow.by_id()[step].skip_unless
    assert skip is not None
    return evaluate(parse_predicate(skip), rec)


def test_a_base_merge_after_the_recheck_round_runs_the_flagged_reviews_again() -> None:
    data = {"triage": {"output": {"recheck": {"standards": True}}},
            "risk": {"output": {"run": {"standards": True}}}}  # fmt: skip
    assert _runs("standards", _rec(visits={"triage": 1, "standards": 1}, data=data))  # the recheck
    done = _rec(visits={"triage": 1, "standards": 2}, data=data)
    assert not _runs("standards", done)  # a gate, suites or CI fix does not review again
    merged = _rec(visits=done.visits, rejections={"sync": 1}, data=data)
    assert _runs("standards", merged)  # new base code came in: today's behaviour


# ---- F: a later visit re-checks the earlier findings and the fix range only ----

NEW = "b" * 40
OLD = "a" * 40
SEC = {"severity": "major", "file": "api.py", "message": "idor", "rule": "authz", "repro": "curl"}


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
MS = [{"id": "M1", "tasks": [{"id": "T1", "rules": [RULE_A, RULE_B, RULE_C]}]}]
PREV_STD = {
    "findings": [MAJOR_STD],
    "report": f"Reviewed revision: {OLD}\n",
    "rules": [
        {**RULE_A, "verdict": "met", "evidence": "other.py:3"},
        {**RULE_B, "verdict": "met", "evidence": "a.ts:8"},
        {**RULE_C, "verdict": "not-applicable", "evidence": "no docs touched"},
    ],
}


def test_standards_later_visit_carries_rules_the_fix_range_does_not_touch(tmp_path: Path) -> None:
    kit = _kit("a.ts\n")  # the fix touched a.ts only
    first = review.standards_prepare(_doc(milestones=MS), kit)["output"]["inputs"]
    assert first["rules"] == [RULE_A, RULE_B, RULE_C] and "recheck" not in first
    got = review.standards_prepare(_doc(milestones=MS, previous=PREV_STD), kit)["output"]["inputs"]
    assert [r["rule"] for r in got["rules"]] == ["no globals", "docs"]  # A is carried by code
    assert got["carried"][0]["evidence"] == "carried from the previous review: other.py:3"
    assert got["recheck"] == {"findings": [MAJOR_STD], "range": f"{OLD}..{NEW}"}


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
