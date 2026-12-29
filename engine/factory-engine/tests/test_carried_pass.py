"""A PASS from an earlier candidate counts on a new one only when nothing that changed can reach it.
Everything else is looked at again on the new candidate."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine.stepkit import report, verify
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.kit import Kit, RealShell
from tests.test_ship_passing import SHIP, WAIVER, triage
from tests.test_stepkit import (
    M1,
    _aged,
    _check_repo,
    _final,
    _previous,
    accepted,
    doc,
    good_report,
)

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


def test_markdown_inside_the_product_is_product(tmp_path: Path) -> None:
    exp = after(tmp_path, seen_before(), "src/prompts/x.md")[2]["output"]["inputs"]["expected"]
    assert len(exp["again"]) == 2 and exp["carried"] == []


@pytest.mark.parametrize("changed", ["README.md", "docs/adr/1.md", "tests/a.py", "src/a.test.ts"])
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
    _aged(k.cwd, {"requirements": []}, "NOTES.md")
    nxt = verify.prepare(doc(milestones=[M1], scope="final", previous=res["output"]), k)
    exp = nxt["output"]["inputs"]["expected"]
    assert exp["recheck"] == ["req-2"] and [a["id"] for a in exp["again"]] == ["req-1"]
    assert exp["again"][0]["revision"] == first


def test_a_carried_pass_is_compared_with_the_code_it_was_seen_on(tmp_path: Path) -> None:
    prev = seen_before(command="pytest tests/test_app.py")
    k, _, out = after(tmp_path, prev, "README.md")
    first = prev["testedRevision"]
    # no agent looked: the executor hands evaluate the report prepare wrote, and no request
    res = verify.evaluate(doc(out["output"], milestones=[M1], scope="final"), k)
    assert res["outcome"] == "passed" and res["output"]["requirements"][0]["passedAt"] == first
    _aged(k.cwd, {"requirements": []}, "tests/test_app.py")
    nxt = verify.prepare(doc(milestones=[M1], scope="final", previous=res["output"]), k)
    exp = nxt["output"]["inputs"]["expected"]  # the carried row still knows what it rested on
    assert [(a["id"], a["revision"]) for a in exp["again"]] == [("req-2", first)]
    assert [(c["id"], c["revision"]) for c in exp["carried"]] == [("req-1", first)]
    _aged(k.cwd, {"requirements": []}, "src/app.py")
    nxt = verify.prepare(doc(milestones=[M1], scope="final", previous=res["output"]), k)
    again = nxt["output"]["inputs"]["expected"]["again"]
    assert [(a["id"], a["revision"]) for a in again] == [("req-1", first), ("req-2", first)]


def test_a_report_nobody_evaluated_is_looked_at_again(tmp_path: Path) -> None:
    """An older engine's, or one a failed project check stopped before its rows were judged."""
    prev = seen_before(result="FAIL", passedAt="a" * 40)
    k, _, _ = after(tmp_path, prev, "README.md")
    del prev["evaluated"]
    out = verify.prepare(doc(milestones=[M1], scope="final", previous=prev), k)
    exp = out["output"]["inputs"]["expected"]
    assert exp["carried"] == [] and exp["carriedScenarios"] == []
    assert exp["recheck"] == ["req-2"]  # a FAIL stays one, whatever else the row says
    assert [a["id"] for a in exp["again"]] == ["req-1"] and len(exp["againScenarios"]) == 2


def test_a_failure_beside_a_pass_of_the_same_hidden_check_stands(tmp_path: Path) -> None:
    exp = {"carriedScenarios": [{"id": "s1", "result": "PASS"}]}
    rows = [{"id": "s1", "result": "FAIL"}, {"id": "path/s1.md", "result": "PASS"}]
    assert [s["result"] for s in verify.with_scenarios(rows, exp)] == ["FAIL"]
    # and in the report a later candidate builds on: the check is owed, not carried
    prev = {**seen_before(), "scenarios": rows}
    out = after(tmp_path, prev, "README.md")[2]["output"]["inputs"]["expected"]
    assert out["recheckScenarios"] == ["s1"] and out["carriedScenarios"] == []


def test_the_agent_cannot_pass_a_hidden_test_code_did_not_run_here() -> None:
    exp = {"carriedScenarios": [{"id": "s1", "result": "UNVERIFIED"}]}
    said = verify.with_scenarios([{"id": "s1", "result": "PASS"}, "odd"], exp)
    assert said == [{"id": "s1", "result": "UNVERIFIED"}, "odd"]


def test_a_report_stopped_by_a_check_is_not_marked_as_judged(tmp_path: Path) -> None:
    k, _, _, _ = _final(tmp_path, "#!/usr/bin/env bash\nexit 1\n")
    exp = verify.expected_for(doc(milestones=[M1], scope="final"), k)
    rep = {**answer(exp, {"req-1": "PASS", "req-2": "PASS"}), "evaluated": True}
    res = judge(k, exp, rep)
    assert res["outcome"] == "bug" and res["output"]["evaluated"] is False


def test_hidden_tests_of_another_candidate_prove_nothing(tmp_path: Path) -> None:
    k, leg, _, _ = _final(tmp_path, OK)
    sha = leg.code_sha("HEAD", k.cwd)
    ran = {"tests": [{"id": "test-1", "covers": [], "result": "PASS"}]}
    evidence = [{"t": "evidence", "M": "M1", "T": "T1", "req": r, "result": "PASS", "sha": sha,
                 "command": "c", "observed": "o"} for r in ("req-1", "req-2")]  # fmt: skip
    leg.recs += evidence
    said = {}
    for at in (sha, "0ther"):
        ins = {"milestones": [M1], "scope": "final", "tier": "low", "hidden": {**ran, "sha": at}}
        out = verify.prepare(doc(**ins), k)
        assert out["skip"] is True, out
        said[at] = verify.evaluate(doc(out["output"], **ins), k)["outcome"]
    assert said == {sha: "passed", "0ther": "unverified"}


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
    unsure = {"requirements": [], "scenarios": [{"id": "s2", "result": "UNVERIFIED"}]}
    assert triage([WAIVER, SHIP], verifyOut=unsure)[0]["status"] == "recheck"
    out, _ = triage([WAIVER, SHIP], verifyOut=left, previous={"status": "recheck"})
    assert out["status"] == "park"  # asked once; what is still not seen is the owner's


def test_the_shipping_word_does_not_cover_a_failure_found_after_it() -> None:
    seen = {"requirements": [], "scenarios": ["odd", {"id": "s1", "result": "FAIL"}]}
    out, _ = triage([WAIVER, SHIP], verifyOut=seen, previous={"status": "recheck"})
    assert out["status"] == "park", out
    seen = {"requirements": [{"id": "req-64", "result": "FAIL"}], "scenarios": []}
    assert triage([WAIVER, SHIP], verifyOut=seen)[0]["status"] == "done"


def test_an_unreadable_diff_shows_nothing(tmp_path: Path) -> None:
    prev = seen_before()
    k, _, _ = after(tmp_path, prev, "README.md")
    prev["testedRevision"] = "9" * 40  # a commit git no longer has
    out = verify.prepare(doc(milestones=[M1], scope="final", previous=prev), k)
    assert len(out["output"]["inputs"]["expected"]["again"]) == 2


def test_a_fail_whose_report_was_lost_in_a_stop_is_not_replaced_by_an_older_pass(
    tmp_path: Path,
) -> None:
    """Stopped between its rows and its report: the next visit still gets the report before it."""
    k, leg, prev = *_final(tmp_path, OK)[:2], seen_before()
    _aged(k.cwd, prev, "README.md")  # nothing of the product changed: every pass is carried
    ask = doc(milestones=[M1], scope="final", previous=prev)
    assert verify.prepare(ask, k)["skip"] is True
    row = {"t": "verify", "M": "M1", "req": "req-2", "codeSha": leg.code, "result": "FAIL"}
    leg.recs.append(row)
    leg.hidden.append({"check": "s1", "codeSha": leg.code, "result": "FAIL"})
    out = verify.prepare(ask, k)
    assert not out.get("skip"), out
    exp = out["output"]["inputs"]["expected"]
    assert exp["recheck"] == ["req-2"] and exp["recheckScenarios"] == ["s1"]
    # the checker may write the hidden check with its folder and ending: that is its answer too
    said = answer(exp, dict.fromkeys(("req-1", "req-2", "x/s1.md", "s2"), "PASS"))
    assert not [p for p in report.check(said, exp).problems if "failed before" in p]
    leg.withheld = {"s1"}  # the owner ships without it
    leg.recs.append({**row, "result": "PASS"})  # and the newest look saw req-2 pass
    assert verify.prepare(ask, k)["skip"] is True


def test_a_project_check_does_not_outweigh_a_fail_nobody_looked_at_again(tmp_path: Path) -> None:
    root, _ = _check_repo(
        tmp_path, OK, "checks:\n  - command: scripts/ci-local\n    proves: [req-2]\n"
    )
    leg = FakeChange(recs=[accepted("M1", "T1"), accepted("M1", "T2")], holdout="d1")
    k = Kit(change=leg, cwd=root, shell=RealShell())
    out = verify.prepare(doc(milestones=[M1], scope="final", previous=None), k)
    exp, ids = out["output"]["inputs"]["expected"], ("req-1", "req-2", "s1", "s2")

    def says(result: str) -> str:
        rep = answer(exp, {**dict.fromkeys(ids, "PASS"), "req-2": result})
        rows = judge(k, exp, rep)["output"]["requirements"]
        return next(r["result"] for r in rows if r["id"] == "req-2")

    assert says("UNVERIFIED") == "PASS"  # the check proves what the checker could not look at
    leg.recs.append({"t": "verify", "M": "M1", "req": "req-2", "codeSha": leg.code,
                     "result": "FAIL"})  # fmt: skip
    assert says("UNVERIFIED") == "UNVERIFIED"
    assert says("PASS") == "PASS"  # a new look clears it
