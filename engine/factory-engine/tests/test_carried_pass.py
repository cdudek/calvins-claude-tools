"""A PASS from an earlier candidate counts on a new one only when nothing that changed can reach it.
Everything else is looked at again on the new candidate."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine.stepkit import verify
from tests.test_ship_passing import SHIP, WAIVER, triage
from tests.test_stepkit import M1, _aged, _final, _previous, doc, good_report

OK = "#!/usr/bin/env bash\ntrue\n"


def seen_before(**row: Any) -> dict[str, Any]:
    """Both requirements and both hidden checks passed; `row` changes req-2."""
    prev = _previous()
    prev["requirements"][1].update(row)
    prev["scenarios"] = [{"id": "s1", "result": "PASS"}, {"id": "s2", "result": "PASS"}]
    return prev


def after(tmp: Path, prev: dict[str, Any], changed: str) -> tuple[Any, Any, dict[str, Any]]:
    """The final check of the candidate on which `changed` changed since `prev`."""
    k, leg, _, _ = _final(tmp, OK)
    _aged(k.cwd, prev, changed)
    return k, leg, verify.prepare(doc(milestones=[M1], scope="final", previous=prev), k)


def answer(exp: dict[str, Any], results: dict[str, str]) -> dict[str, Any]:
    """The agent's report: a row for every id in `results`."""
    rows = {r["id"]: r for r in good_report(exp)["requirements"]}
    return {
        "testedRevision": exp["candidate"], "holdoutDigest": "d1", "findings": [],
        "requirements": [{**rows[i], "candidate": exp["candidate"], "result": v}
                         for i, v in results.items() if i in rows],
        "scenarios": [{"id": i, "result": v} for i, v in results.items() if i not in rows],
    }  # fmt: skip


def judge(k: Any, exp: dict[str, Any], rep: dict[str, Any]) -> dict[str, Any]:
    return verify.evaluate(doc(rep, expected=exp, milestones=[M1], scope="final"), k)


def test_a_pass_is_not_carried_over_a_product_change(tmp_path: Path) -> None:
    k, _, out = after(tmp_path, seen_before(result="FAIL"), "src/app.py")
    assert not out.get("skip")
    exp = out["output"]["inputs"]["expected"]
    assert exp["carried"] == [] and exp["recheck"] == ["req-2"]
    assert [a["id"] for a in exp["again"]] == ["req-1"]
    assert [a["id"] for a in exp["againScenarios"]] == ["s1", "s2"]
    # nothing fails and a row was not looked at: no verdict, whatever it said before
    for left_out in ("req-1", "s2"):
        said = {i: "PASS" for i in ("req-1", "req-2", "s1", "s2") if i != left_out}
        res = judge(k, exp, answer(exp, said))
        assert res["outcome"] == "unverified" and res["retry"] and left_out in res["log"], res
    res = judge(k, exp, answer(exp, dict.fromkeys(("req-1", "req-2", "s1", "s2"), "PASS")))
    assert res["outcome"] == "passed", res


def test_an_all_pass_report_does_not_skip_the_look_at_new_product_code(tmp_path: Path) -> None:
    _, _, out = after(tmp_path, seen_before(), "src/app.py")
    assert not out.get("skip")
    exp = out["output"]["inputs"]["expected"]
    assert exp["recheck"] == [] and [a["id"] for a in exp["again"]] == ["req-1", "req-2"]


@pytest.mark.parametrize("changed", ["README.md", "tests/test_app.py", "src/app.test.ts"])
def test_a_change_the_product_does_not_run_carries_every_pass(tmp_path: Path, changed: str) -> None:
    _, _, out = after(tmp_path, seen_before(), changed)
    assert out["skip"] is True and "carried 2 requirement(s)" in out["log"]


def test_a_pass_that_names_the_changed_file_is_looked_at_again(tmp_path: Path) -> None:
    prev = seen_before(command="pytest tests/test_app.py")
    exp = after(tmp_path, prev, "tests/test_app.py")[2]["output"]["inputs"]["expected"]
    assert [a["id"] for a in exp["again"]] == ["req-2"]
    assert [c["id"] for c in exp["carried"]] == ["req-1"]


def test_a_look_that_stops_at_a_failure_never_records_a_pass_for_the_rest(tmp_path: Path) -> None:
    prev = seen_before(result="FAIL")
    k, leg, out = after(tmp_path, prev, "src/app.py")
    first = prev["testedRevision"]
    exp = out["output"]["inputs"]["expected"]
    res = judge(k, exp, answer(exp, {"req-2": "FAIL"}))
    assert res["outcome"] == "bug", res
    rows = {r["id"]: r for r in res["output"]["requirements"]}
    assert rows["req-1"]["result"] == "UNVERIFIED" and rows["req-1"]["passedAt"] == first
    assert not [r for r in leg.recs if r.get("t") == "verify" and r.get("req") == "req-1"]
    assert {s["id"]: s["result"] for s in res["output"]["scenarios"]} == {
        "s1": "UNVERIFIED", "s2": "UNVERIFIED"}  # fmt: skip
    # a documentation change later the rest is still owed: it was never seen on this code
    _aged(k.cwd, dict(res["output"]), "NOTES.md")
    nxt = verify.prepare(doc(milestones=[M1], scope="final", previous=res["output"]), k)
    exp = nxt["output"]["inputs"]["expected"]
    assert exp["recheck"] == ["req-2"] and [a["id"] for a in exp["again"]] == ["req-1"]
    assert exp["again"][0]["revision"] == first


def test_a_carried_pass_is_compared_with_the_code_it_was_seen_on(tmp_path: Path) -> None:
    prev = seen_before()
    k, _, out = after(tmp_path, prev, "README.md")
    first = prev["testedRevision"]
    exp = verify.expected_for(doc(milestones=[M1], scope="final"), k)
    exp.update(verify.carry_over(prev, exp, frozenset(), lambda at, row: True))
    res = judge(k, exp, out["output"])
    assert res["outcome"] == "passed" and res["output"]["requirements"][0]["passedAt"] == first
    _aged(k.cwd, dict(res["output"]), "src/app.py")
    nxt = verify.prepare(doc(milestones=[M1], scope="final", previous=res["output"]), k)
    again = nxt["output"]["inputs"]["expected"]["again"]
    assert [(a["id"], a["revision"]) for a in again] == [("req-1", first), ("req-2", first)]


@pytest.mark.parametrize("row", [{"label": "carried"}, {"observed": "Carried"}])
def test_a_pass_an_older_engine_carried_is_looked_at(tmp_path: Path, row: dict[str, Any]) -> None:
    exp = after(tmp_path, seen_before(**row), "README.md")[2]["output"]["inputs"]["expected"]
    assert [a["id"] for a in exp["again"]] == ["req-2"]


def test_the_agent_cannot_say_where_a_row_passed(tmp_path: Path) -> None:
    k, _, out = after(tmp_path, seen_before(result="FAIL"), "src/app.py")
    exp = out["output"]["inputs"]["expected"]
    rep = answer(exp, {"req-1": "UNVERIFIED", "req-2": "FAIL"})
    rep["requirements"][0]["passedAt"] = exp["candidate"]
    rows = {r["id"]: r for r in judge(k, exp, rep)["output"]["requirements"]}
    assert "passedAt" not in rows["req-1"]


def test_the_same_candidate_is_asked_only_what_the_stopped_look_left(tmp_path: Path) -> None:
    k, _, out = after(tmp_path, seen_before(result="FAIL"), "src/app.py")
    exp = out["output"]["inputs"]["expected"]
    stopped = judge(k, exp, answer(exp, {"req-2": "FAIL", "s1": "PASS"}))["output"]
    nxt = verify.prepare(doc(milestones=[M1], scope="final", previous=stopped), k)
    exp = nxt["output"]["inputs"]["expected"]
    assert exp["recheck"] == ["req-2"] and [a["id"] for a in exp["again"]] == ["req-1"]
    assert [s["id"] for s in exp["carriedScenarios"]] == ["s1"]
    assert [s["id"] for s in exp["againScenarios"]] == ["s2"]
    # a complete report of the same candidate is no base: a second visit asks everything
    whole = {**stopped, "requirements": good_report(exp)["requirements"], "scenarios": []}
    whole["testedRevision"] = exp["candidate"]
    nxt = verify.prepare(doc(milestones=[M1], scope="final", previous=whole), k)
    assert "carried" not in nxt["output"]["inputs"]["expected"]


def test_shipping_without_the_failure_first_looks_at_the_rest() -> None:
    left = {"requirements": [{"id": "req-1", "result": "UNVERIFIED", "passedAt": "a" * 40}]}
    out, ev = triage([WAIVER, SHIP], verifyOut=left)
    assert out["status"] == "recheck" and ev["outcome"] == "recheck", out
    out, _ = triage([WAIVER, SHIP], verifyOut=left, previous={"status": "recheck"})
    assert out["status"] == "done"  # asked once: the receipts of the release PR judge the rest


def test_an_unreadable_diff_shows_nothing(tmp_path: Path) -> None:
    k, _, _, _ = _final(tmp_path, OK)
    assert not verify.unreached(k, "9" * 40, verify.head_rev(k), {})
