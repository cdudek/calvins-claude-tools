"""hidden-tests: the light path's final check, run by code (owner 2026-12-13)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from factory_engine import holdouts, light
from factory_engine.loader import SHIPPED, load_stepdefs
from factory_engine.stepkit import hidden, verify
from factory_engine.stepkit.fake import FakeChange, FakeShell
from factory_engine.stepkit.kit import Kit

DEFS = load_stepdefs(SHIPPED / "steps")
PASSING = "import sys\nsys.exit(0)\n"
FAILING = (
    "print('FACTORY-OBSERVED: GET /x answered 404, expected \"secret\"')\nraise SystemExit(1)\n"
)


def store(tmp_path: Path, *codes: str) -> list[Path]:
    """A private store written the way the writer's answer is: `light.write_hidden`."""
    dest = tmp_path / "store"
    tests = [{"requirement": f"requirement {n}", "surface": "http", "code": c}
             for n, c in enumerate(codes, 1)]  # fmt: skip
    light.write_hidden(dest, ["a story"], tests)
    return holdouts.tests(dest)


def step(
    tmp_path: Path, files: list[Path], previous: Any = None, code: str = "c1",
    shell: FakeShell | None = None,
) -> dict[str, Any]:  # fmt: skip
    kit = Kit(change=FakeChange(tests=files, code=code), cwd=tmp_path, shell=shell or FakeShell())
    doc = {"inputs": {"milestone": {"id": "M1"}, "change": {"slug": "x"}, "start": "none: no app",
                      "previous": previous}}  # fmt: skip
    out = hidden.run(doc, kit)
    assert hidden.evaluate({"output": out["output"]}, kit)["outcome"] == out["output"]["status"]
    return out["output"]  # type: ignore[no-any-return]


def test_the_writers_store_keeps_scenarios_apart_from_the_runnable_tests(tmp_path: Path) -> None:
    files = store(tmp_path, PASSING, FAILING)
    assert [f.name for f in files] == ["test-1.py", "test-2.py"]
    assert holdouts.ids(tmp_path / "store") == ["scenario-1"]  # no agent answers a test
    assert files[0].read_text().startswith("# requirement: requirement 1\n# surface: http\n")


def test_every_test_passing_is_passed_with_a_row_per_test(tmp_path: Path) -> None:
    out = step(tmp_path, store(tmp_path, PASSING, PASSING))
    assert out["status"] == "passed" and out["ran"] == 2
    assert [t["result"] for t in out["tests"]] == ["PASS", "PASS"]


def test_a_failure_is_told_by_requirement_and_a_sanitized_observation_never_the_test(
    tmp_path: Path,
) -> None:
    out = step(tmp_path, store(tmp_path, PASSING, FAILING))
    assert out["status"] == "failed"
    assert out["failed"] == [{"id": "test-2", "requirement": "requirement 2",
                              "observed": "GET /x answered 404, expected <value>"}]  # fmt: skip
    assert "requirement 2" in out["feedback"] and "secret" not in out["feedback"]
    assert "print(" not in out["feedback"] and "test-2" not in out["feedback"]


def test_after_a_fix_only_the_failed_test_runs_again_and_two_stalled_rounds_stop_the_line(
    tmp_path: Path,
) -> None:
    files = store(tmp_path, PASSING, FAILING)
    first = step(tmp_path, files)
    files[1].write_text("# requirement: requirement 2\nimport sys\nsys.exit(0)\n")  # the fix landed
    again = step(tmp_path, files, previous=first, code="c2")
    assert again["status"] == "passed" and again["ran"] == 2  # test-2 re-run, test-1 re-checked
    assert {t["sha"] for t in again["tests"]} == {
        "c2"
    }  # no pass is credited to a sha it never ran on
    assert again["history"] == [{"round": 1, "failing": 0, "progress": 1}]
    files[1].write_text(FAILING)
    one = step(tmp_path, files, previous=first, code="c2")  # round 1 gained nothing
    assert one["status"] == "failed" and one["stalled"] == 1
    two = step(tmp_path, files, previous=one, code="c3")  # round 2 gained nothing: stop the line
    assert two["status"] == "unfixed" and "404" in two["feedback"]


def test_a_fix_that_left_the_code_unchanged_runs_nothing_again(tmp_path: Path) -> None:
    files = store(tmp_path, PASSING, FAILING)
    first = step(tmp_path, files)
    files[1].write_text("# requirement: requirement 2\nimport sys\nsys.exit(0)\n")  # would pass
    same = step(tmp_path, files, previous=first)  # the same code sha: not run, so still failing
    assert same["status"] == "failed" and same["stalled"] == 1 and same["failed"] == first["failed"]
    assert same["history"] == [{"round": 1, "failing": 1, "progress": 0}]
    assert (
        step(tmp_path, files, previous=same)["status"] == "unfixed"
    )  # the stall rule still ends it


@pytest.mark.parametrize(
    "code", ["def broken(:\n", "raise RuntimeError('a test bug')\n"], ids=["syntax", "traceback"]
)
def test_a_test_that_cannot_run_is_a_writer_error_that_never_blocks(
    code: str, tmp_path: Path
) -> None:
    out = step(tmp_path, store(tmp_path, PASSING, code))
    assert out["status"] == "writer-error" and out["failed"] == []
    assert "could not run" in out["note"] and "test-2" in out["note"]
    assert out["flagged"] == [out["note"]] and out["note"].startswith(
        "hidden test test-2 could not"
    )


def test_no_test_in_the_store_is_none(tmp_path: Path) -> None:
    assert step(tmp_path, [])["status"] == "none"


def test_a_candidate_that_does_not_start_fails_the_run_with_a_public_line(tmp_path: Path) -> None:
    files = store(tmp_path, PASSING)
    kit = Kit(change=FakeChange(tests=files), cwd=tmp_path, shell=FakeShell())
    doc = {"inputs": {"milestone": {"id": "M1"}, "change": {"slug": "x"},
                      "start": "exit 3", "health": "http://127.0.0.1:$PORT/"}}  # fmt: skip
    out = hidden.run(doc, kit)["output"]
    assert out["status"] == "failed" and "starts" in out["failed"][0]["requirement"]


def test_the_step_declares_the_output_it_produces(tmp_path: Path) -> None:
    import jsonschema

    out = step(tmp_path, store(tmp_path, PASSING))
    jsonschema.validate(out, DEFS["hidden-tests"].output)
    assert out["status"] in DEFS["hidden-tests"].outcomes


# ---- the final check's requirement receipts, no agent ----

REQS = [{"id": "req-1", "inputHash": "h1"}, {"id": "req-2", "inputHash": "h2"}]
EXP = {"candidate": "abc1234", "holdoutDigest": "d", "requirements": REQS}
LIVE = [{"req": "req-1", "result": "PASS", "sha": "s", "observed": "ok", "command": "c"}]


def test_hidden_tests_credit_a_requirement_only_when_every_ac_it_names_is_covered() -> None:
    """Intended change (spec req-3): the old rule credited every unproved requirement as soon as
    all hidden tests passed; now only a requirement whose every `ac` a passing test covers."""
    tests = {"tests": [{"id": "test-1", "covers": ["ac-1", "ac-2"], "result": "PASS"},
                       {"id": "test-2", "covers": ["ac-3"], "result": "FAIL"}]}  # fmt: skip
    exp = {**EXP, "requirements": [*REQS, {"id": "req-3", "inputHash": "h3"},
                                   {"id": "req-4", "inputHash": "h4"},
                                   {"id": "req-5", "inputHash": "h5"}]}  # fmt: skip
    acs = {"req-2": ["ac-1", "ac-2"], "req-3": ["ac-3"], "req-4": ["ac-9"], "req-5": []}
    got = verify.light_carry({}, exp, LIVE, hidden=tests, acs=acs)
    assert {c["id"]: c["label"] for c in got["carried"]} == {"req-1": "builder",
                                                           "req-2": "hidden-tests"}  # fmt: skip
    assert got["recheck"] == ["req-3", "req-4", "req-5"]  # ac-3 failed; ac-9 nobody covers; no ac
    assert "ac-1, ac-2" in got["carried"][1]["observed"]
    assert got["carriedScenarios"] == [{"id": "test-1", "result": "PASS"},
                                       {"id": "test-2", "result": "FAIL"}]  # fmt: skip


def test_an_errored_test_is_not_a_scenario_row_and_covers_nothing() -> None:
    tests = {"tests": [{"id": "test-1", "covers": ["ac-1"], "result": "ERROR"}]}
    got = verify.light_carry({}, EXP, [], hidden=tests, acs={"req-1": ["ac-1"]})
    assert got["recheck"] == ["req-1", "req-2"] and got["carriedScenarios"] == []


def test_a_failing_test_or_a_builder_fail_or_a_board_carries_nothing_by_the_tests() -> None:
    ok = {"tests": [{"id": "test-1", "covers": ["ac-1"], "result": "PASS"}]}
    bad = {"tests": [{"id": "test-1", "covers": ["ac-1"], "result": "FAIL"}]}
    acs = {"req-2": ["ac-1"]}
    assert verify.light_carry({}, EXP, LIVE, hidden=bad, acs=acs)["recheck"] == ["req-2"]
    refuted = [{"req": "req-2", "result": "FAIL", "sha": "s", "observed": "o", "command": "c"}]
    assert verify.light_carry({}, EXP, LIVE + refuted, hidden=ok, acs=acs)["recheck"] == ["req-2"]
    boards = frozenset({"req-2"})
    assert verify.light_carry({}, EXP, LIVE, hidden=ok, boards=boards, acs=acs)["recheck"] == [
        "req-2"
    ]


def test_a_requirement_nobody_carried_is_an_unverified_row_for_the_receipts() -> None:
    exp = {**EXP, **verify.light_carry({}, EXP, LIVE)}
    rep = verify.carried_report(exp)
    assert [r["result"] for r in rep["requirements"]] == ["PASS", "UNVERIFIED"]


def test_a_hidden_test_does_not_carry_a_ui_flow_requirement_with_a_proof_gap() -> None:
    ok = {"tests": [{"id": "test-1", "covers": ["ac-1"], "result": "PASS"}]}
    acs = {"req-2": ["ac-1"]}
    assert verify.light_carry({}, EXP, LIVE, hidden=ok, acs=acs)["recheck"] == []
    got = verify.light_carry({}, EXP, LIVE, hidden=ok, acs=acs, gaps=frozenset({"req-2"}))
    assert got["recheck"] == ["req-2"]


def test_one_fresh_row_never_carries_a_requirement_whose_other_state_row_is_stale() -> None:
    rows = [{**LIVE[0], "sha": "new", "state": "default"},
            {**LIVE[0], "sha": "old", "state": "error"}]  # fmt: skip
    got = verify.light_carry({}, EXP, rows, fresh=lambda row: row["sha"] == "new")
    assert "req-1" not in {c["id"] for c in got["carried"]}
    got = verify.light_carry({}, EXP, rows[:1], fresh=lambda row: row["sha"] == "new")
    assert "req-1" in {c["id"] for c in got["carried"]}


@pytest.mark.parametrize(("label", "kept"), [("builder", False), (None, True)])
def test_the_last_reports_builder_row_falls_with_the_builders_stale_proof(
    label: str | None, kept: bool
) -> None:
    """That report kept one of the builder's rows. What somebody else saw stands on its own."""
    old = {"requirements": [{"id": "req-1", "result": "PASS", "label": label}]}
    carry = {"carried": [{"id": "req-1", "revision": "r", "observed": "o", "saw": "s"}]}
    got = verify.light_carry(carry, EXP, [{**LIVE[0], "sha": "old"}], old, fresh=lambda row: False)
    assert ("req-1" in {c["id"] for c in got["carried"]}) is kept


# ---- w111: broken tests are the factory's fault and never park the run ----

CRASH = "import json\njson.loads('')\n"


def test_w111_three_errors_one_fail_two_pass_goes_to_fix_hidden_for_the_fail_only(
    tmp_path: Path,
) -> None:
    files = store(tmp_path, CRASH, PASSING, CRASH, FAILING, CRASH, PASSING)
    first = step(tmp_path, files)
    assert first["status"] == "failed"  # fix-hidden, not a park
    assert [f["id"] for f in first["failed"]] == ["test-4"]
    assert "requirement 4" in first["feedback"] and "requirement 1" not in first["feedback"]
    assert [e["id"] for e in first["errors"]] == ["test-1", "test-3", "test-5"]
    assert len(first["flagged"]) == 3 and first["flagged"][0].startswith(
        "hidden test test-1 could not run: exit 1, no observation: "
    )
    files[3].write_text(PASSING)  # the builder's fix landed
    done = step(tmp_path, files, previous=first, code="c2")
    assert done["status"] == "writer-error" and done["failed"] == []  # errors never block
    assert done["flagged"] == first["flagged"] and done["history"][-1]["progress"] == 1


def test_a_test_that_crashes_on_the_base_commit_is_found_and_the_rest_are_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_engine.stepkit import app

    monkeypatch.setattr(app, "begin", lambda ins, cwd: {"app": {"url": "http://x/", "port": 1}})
    monkeypatch.setattr(app, "end", lambda ins, cwd: None)
    files = store(tmp_path, CRASH, PASSING, FAILING)  # a crash, an existing behaviour, a clean FAIL
    found = hidden.broken_at_base(files, {"start": "x"}, tmp_path)
    assert list(found) == ["test-1"] and "JSONDecodeError" in found["test-1"]


def test_tests_failing_with_one_identical_observation_at_base_are_reported_not_broken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_engine.stepkit import app

    monkeypatch.setattr(app, "begin", lambda ins, cwd: {"app": {"url": "http://x/", "port": 1}})
    monkeypatch.setattr(app, "end", lambda ins, cwd: None)
    other = "print('FACTORY-OBSERVED: no form on the page')\nraise SystemExit(1)\n"
    files = store(tmp_path, FAILING, FAILING, other, PASSING)
    same: dict[str, str] = {}
    assert hidden.broken_at_base(files, {"start": "x"}, tmp_path, same) == {}
    assert list(same) == ["test-1", "test-2"] and "404" in same["test-1"]
    alone: dict[str, str] = {}
    hidden.broken_at_base(store(tmp_path, FAILING), {"start": "x"}, tmp_path, alone)
    assert alone == {}


def test_an_app_that_does_not_start_checks_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_engine.stepkit import app

    monkeypatch.setattr(app, "begin", lambda ins, cwd: {"appError": "no start"})
    monkeypatch.setattr(app, "end", lambda ins, cwd: None)
    assert hidden.broken_at_base(store(tmp_path, CRASH), {}, tmp_path) == {}


def test_a_flagged_hidden_test_is_a_sampling_line_and_no_veto() -> None:
    from factory_engine.stepkit import publish

    line = "hidden test test-2 could not run: exit 1, no observation: JSONDecodeError"
    assert not publish.vetoed({"hiddenFlagged": [line]})
    body = publish.pr_body("x", flagged=[line])
    assert f"- **Flagged for sampling:** {line}" in body and "## Before merge" not in body


# ---- FACTORY-SETUP: a broken test, never a product failure ----

SETUP_400 = "print('FACTORY-SETUP: POST /items answered 400')\nraise SystemExit(1)\n"
SETUP_NOPAGE = "print('FACTORY-SETUP: the form was not found on any page')\nraise SystemExit(1)\n"


def test_a_setup_line_is_a_writer_error_never_a_failure_and_asks_for_one_repair(
    tmp_path: Path,
) -> None:
    files = store(tmp_path, PASSING, SETUP_400, FAILING)
    out = step(tmp_path, files)
    assert [f["id"] for f in out["failed"]] == ["test-3"]  # the SETUP test is not a failure
    assert out["errors"][0]["id"] == "test-2" and out["errors"][0]["setup"] is True
    assert "test-2" not in out["feedback"] and "400" not in out["feedback"]  # never the builder's
    assert out["status"] == "repair" and out["pending"] == [{"id": "test-2"}]
    files[1].write_text(SETUP_400)  # the writer's turn left it broken
    again = step(tmp_path, files, previous=out)
    assert again["status"] == "failed" and again["repaired"] == ["test-2"]  # flagged, no 2nd turn
    assert again["flagged"] and again["pending"] == [] and again["history"] == []
    only = step(tmp_path, store(tmp_path, PASSING, SETUP_400), previous=again)
    assert only["status"] == "writer-error"  # still SETUP: flagged for sampling, never a park


def test_a_repaired_setup_test_runs_again_and_counts_as_no_fix_round(tmp_path: Path) -> None:
    files = store(tmp_path, SETUP_400, FAILING)
    first = step(tmp_path, files)
    assert first["status"] == "repair"
    files[0].write_text(PASSING)  # the writer's repair
    back = step(tmp_path, files, previous=first)
    assert {t["id"]: t["result"] for t in back["tests"]} == {"test-1": "PASS", "test-2": "FAIL"}
    assert back["status"] == "failed" and back["stalled"] == 0 and back["history"] == []


def test_at_base_only_a_setup_that_made_data_goes_back_to_the_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_engine.stepkit import app

    monkeypatch.setattr(app, "begin", lambda ins, cwd: {"app": {"url": "http://x/", "port": 1}})
    monkeypatch.setattr(app, "end", lambda ins, cwd: None)
    files = store(
        tmp_path,
        SETUP_400,
        SETUP_NOPAGE,
        "print('FACTORY-SETUP: GET /new answered 404')\nraise SystemExit(1)\n",
    )
    assert list(hidden.broken_at_base(files, {"start": "x"}, tmp_path)) == ["test-1"]


# ---- dispute: a refuted failure is not a stall ----

REFUTED = {"refuted": [{"finding": "requirement 2", "reason": "the page shows it", "req": "req-1"}],
           "evidence": [{"req": "req-1", "command": "agent-browser eval x", "observed": "shown",
                         "result": "PASS"}]}  # fmt: skip


def test_a_fix_round_that_refutes_with_no_commit_goes_to_the_writer_once_not_a_stall(
    tmp_path: Path,
) -> None:
    files = store(tmp_path, PASSING, FAILING)
    first = step(tmp_path, files)
    kit = Kit(change=FakeChange(tests=files, code="c1"), cwd=tmp_path, shell=FakeShell())

    def visit(prev: Any, **more: Any) -> dict[str, Any]:
        doc = {"inputs": {"milestone": {"id": "M1"}, "change": {"slug": "x"}, "start": "none: no app",
                          "previous": prev, **more}}  # fmt: skip
        return hidden.run(doc, kit)["output"]  # type: ignore[no-any-return]

    asked = visit(first, fix=REFUTED)  # the same code, the builder refuted
    assert asked["status"] == "dispute" and asked["stalled"] == 0 and asked["history"] == []
    [item] = asked["pending"]
    assert item["id"] == "test-2" and "the page shows it" in item["refutation"]
    assert "agent-browser eval x" in item["refutation"] and "print(" not in item["refutation"]
    assert asked["disputed"] == ["test-2"] and "requirement 2" in asked["feedback"]
    confirmed = visit(asked, rewrite={"rewritten": [], "confirmed": ["test-2"]})
    assert confirmed["status"] == "failed" and confirmed["stalled"] == 1  # counts as today
    again = visit(confirmed, fix=REFUTED)  # a second refutation: no second dispute
    assert again["status"] == "unfixed" and again["stalled"] == 2
    files[1].write_text(PASSING)  # a rewrite that now passes is progress
    fresh = visit(asked, rewrite={"rewritten": ["test-2"], "confirmed": []})
    assert fresh["status"] == "passed" and fresh["stalled"] == 0
    assert fresh["history"] == [{"round": 1, "failing": 0, "progress": 1}]


def test_a_fix_round_that_commits_and_still_refutes_with_evidence_is_disputed(
    tmp_path: Path,
) -> None:
    files = store(tmp_path, PASSING, FAILING)
    first = step(tmp_path, files)
    kit = Kit(change=FakeChange(tests=files, code="c2"), cwd=tmp_path, shell=FakeShell())

    def visit(prev: Any, **more: Any) -> dict[str, Any]:
        doc = {"inputs": {"milestone": {"id": "M1"}, "change": {"slug": "x"}, "start": "none: no app",
                          "previous": prev, **more}}  # fmt: skip
        return hidden.run(doc, kit)["output"]  # type: ignore[no-any-return]

    asked = visit(first, fix=REFUTED)  # the builder committed (c1 -> c2), the test still fails
    assert asked["status"] == "dispute" and asked["stalled"] == 0 and asked["history"] == []
    assert [p["id"] for p in asked["pending"]] == ["test-2"] and asked["disputed"] == ["test-2"]
    assert "404" in asked["pending"][0]["observed"]  # the failure on the new code
    confirmed = visit(asked, rewrite={"rewritten": [], "confirmed": ["test-2"]})
    assert confirmed["status"] == "failed" and confirmed["stalled"] == 1
    again = visit(confirmed, fix=REFUTED)  # one dispute per test, even with a new commit
    assert again["status"] == "unfixed" and again["stalled"] == 2


def test_a_builders_evidence_rows_become_commands_and_what_they_printed() -> None:
    from factory_engine.stepkit import native

    out = {"evidence": [{"req": "r", "command": "c1", "observed": "o1", "result": "PASS"},
                        {"req": "r", "command": "", "observed": "x"}, "junk"]}  # fmt: skip
    assert native._commands(out) == [
        {"req": "r", "command": "c1", "observed": "o1", "result": "PASS"}
    ]
    assert native._commands(None) == []


def test_only_a_failure_the_refutation_names_and_evidences_is_disputed(tmp_path: Path) -> None:
    files = store(tmp_path, FAILING, FAILING)
    first = step(tmp_path, files)
    assert [f["id"] for f in first["failed"]] == ["test-1", "test-2"]
    kit = Kit(change=FakeChange(tests=files, code="c1"), cwd=tmp_path, shell=FakeShell())

    def visit(fix: dict[str, Any]) -> dict[str, Any]:
        doc = {"inputs": {"milestone": {"id": "M1"}, "change": {"slug": "x"}, "start": "none: no app",
                          "previous": first, "fix": fix}}  # fmt: skip
        return hidden.run(doc, kit)["output"]  # type: ignore[no-any-return]

    one = visit(REFUTED)  # names requirement 2 only
    assert one["status"] == "dispute" and [p["id"] for p in one["pending"]] == ["test-2"]
    assert one["disputed"] == ["test-2"] and "requirement 1" not in one["pending"][0]["refutation"]
    bare = visit({"refuted": REFUTED["refuted"], "evidence": []})  # a claim without evidence
    assert bare["status"] == "failed" and bare["stalled"] == 1 and bare["disputed"] == []


def test_a_setup_failure_of_a_test_that_got_past_setup_before_is_a_product_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_engine.stepkit import app

    monkeypatch.setattr(app, "begin", lambda ins, cwd: {"app": {"url": "http://x/", "port": 1}})
    monkeypatch.setattr(app, "end", lambda ins, cwd: None)
    files = store(tmp_path, FAILING, SETUP_400, SETUP_400)
    past: set[str] = set()
    hidden.broken_at_base(files, {"start": "x"}, tmp_path, None, past)
    assert past == {"test-1"}  # only the test that reached its assertion at base
    kit = Kit(change=FakeChange(tests=files, code="c1"), cwd=tmp_path, shell=FakeShell())
    kit.change.past = {"test-2"}  # type: ignore[attr-defined]  # test-2 created its data at base
    doc = {"inputs": {"milestone": {"id": "M1"}, "change": {"slug": "x"}, "start": "none: no app"}}
    out = hidden.run(doc, kit)["output"]
    by = {f["id"]: f["observed"] for f in out["failed"]}
    assert "test-2" in by and "400" in by["test-2"]  # a regression, told to the builder
    assert "requirement 2" in out["feedback"]
    assert [e["id"] for e in out["errors"]] == ["test-3"]  # the other is a broken test: repair
    assert out["pending"] == [{"id": "test-3"}] and out["status"] == "repair"


def _visit(tmp_path: Path, files: list[Path], prev: Any, code: str, **more: Any) -> dict[str, Any]:
    kit = Kit(change=FakeChange(tests=files, code=code), cwd=tmp_path, shell=FakeShell())
    doc = {"inputs": {"milestone": {"id": "M1"}, "change": {"slug": "x"}, "start": "none: no app",
                      "previous": prev, **more}}  # fmt: skip
    return hidden.run(doc, kit)["output"]  # type: ignore[no-any-return]


def test_the_synthetic_app_failure_is_never_disputed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_engine.stepkit import app

    monkeypatch.setattr(app, "begin", lambda ins, cwd: {"appError": "no answer"})
    monkeypatch.setattr(app, "end", lambda ins, cwd: None)
    files = store(tmp_path, PASSING)
    app_fail = {"id": "app", "requirement": "the app starts on the candidate and answers its health "
                "URL", "observed": "no answer"}  # fmt: skip
    prev = {"status": "failed", "failed": [app_fail], "tests": [], "sha": "c1", "disputed": []}
    fix = {"refuted": [{"finding": app_fail["requirement"], "reason": "it starts", "req": "req-1"}],
           "evidence": [{"req": "req-1", "command": "curl /", "observed": "ok", "result": "PASS"}]}  # fmt: skip
    out = _visit(tmp_path, files, prev, "c2", fix=fix)
    assert out["status"] != "dispute" and out["disputed"] == []


def test_evidence_of_another_requirement_does_not_dispute_a_failure(tmp_path: Path) -> None:
    files = store(tmp_path, PASSING, FAILING)
    first = step(tmp_path, files)
    other = {"refuted": REFUTED["refuted"],
             "evidence": [{"req": "req-9", "command": "curl /health", "observed": "ok",
                           "result": "PASS"}]}  # fmt: skip
    assert _visit(tmp_path, files, first, "c2", fix=other)["status"] == "failed"
    undriven = {"refuted": REFUTED["refuted"],
                "evidence": [{**REFUTED["evidence"][0], "result": "INCONCLUSIVE"}]}  # fmt: skip
    assert _visit(tmp_path, files, first, "c2", fix=undriven)["status"] == "failed"
    unbound = {"refuted": [{"finding": "requirement 2", "reason": "x"}],
               "evidence": REFUTED["evidence"]}  # fmt: skip
    assert _visit(tmp_path, files, first, "c2", fix=unbound)["status"] == "failed"
    assert _visit(tmp_path, files, first, "c2", fix=REFUTED)["status"] == "dispute"


def test_a_test_fixed_in_a_dispute_round_is_progress(tmp_path: Path) -> None:
    files = store(tmp_path, FAILING, FAILING)  # test-1 and test-2 fail
    first = step(tmp_path, files)
    stalled = _visit(tmp_path, files, first, "c2")  # one round without progress
    assert stalled["stalled"] == 1
    files[0].write_text(PASSING)  # the commit fixes test-1; the builder disputes test-2
    asked = _visit(tmp_path, files, stalled, "c3", fix=REFUTED)
    assert asked["status"] == "dispute" and asked["stalled"] == 0
    assert asked["history"][-1]["progress"] == 1
    done = _visit(tmp_path, files, asked, "c3", rewrite={"rewritten": [], "confirmed": ["test-2"]})
    assert done["status"] == "failed" and done["stalled"] == 1  # not unfixed


def test_capture_time_is_not_the_products_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hidden, "TIMEOUT", 2)
    slow = (
        "import json, os, time\n"
        "open(os.environ['FACTORY_SCRATCH'] + '/.shot-state.json', 'w').write("
        "json.dumps({'seconds': 2.5}))\ntime.sleep(3)\n"
    )  # a test that spent 2.5 of its 3 seconds in captures
    stuck = "import time\ntime.sleep(30)\n"
    files = store(tmp_path, slow, stuck)
    env = {"FACTORY_SHOT": "x"}
    first, second = (hidden.run_one(f, env) for f in files)
    assert first["result"] == "PASS"
    assert second["result"] == "FAIL" and second["observed"] == hidden.TIMED_OUT


def test_a_test_the_captures_held_past_their_allowance_is_a_writer_error_not_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hidden, "TIMEOUT", 5)
    monkeypatch.setattr(hidden.shots, "ALLOWANCE", 1)
    held = (
        "import json, os, time\n"
        "open(os.environ['FACTORY_SCRATCH'] + '/.shot-state.json', 'w').write("
        "json.dumps({'seconds': 100}))\ntime.sleep(30)\n"
    )
    row = hidden.run_one(store(tmp_path, held)[0], {"FACTORY_SHOT": "x"})
    assert row["result"] == "ERROR" and "captures" in row["why"]


def test_a_failing_hidden_test_gets_one_rerun_and_a_pass_is_recorded_as_flaky(
    tmp_path: Path,
) -> None:
    mark = tmp_path / "ran-once"
    flaky = (
        f"import os, sys\nif os.path.exists({str(mark)!r}):\n    sys.exit(0)\n"
        f"open({str(mark)!r}, 'w').close()\n" + FAILING
    )
    out = step(tmp_path, store(tmp_path, flaky, FAILING))
    assert [t["result"] for t in out["tests"]] == ["PASS", "FAIL"]  # FAILING fails both times
    assert out["flaky"] == ["test-1"] and any(
        "test-1" in f and "flaky" in f for f in out["flagged"]
    )
    assert [f["id"] for f in out["failed"]] == ["test-2"]


def test_a_carried_pass_is_run_again_at_the_new_sha_before_the_result_is_passed(
    tmp_path: Path,
) -> None:
    files = store(tmp_path, PASSING, FAILING)
    first = step(tmp_path, files)  # c1: test-1 passes, test-2 fails
    assert first["status"] == "failed"
    files[0].write_text("# requirement: requirement 1\n" + FAILING)  # the fix broke test-1 ...
    files[1].write_text(
        "# requirement: requirement 2\nimport sys\nsys.exit(0)\n"
    )  # ... and fixed 2
    out = step(tmp_path, files, previous=first, code="c2")
    assert out["status"] == "failed"
    assert [f["id"] for f in out["failed"]] == ["test-1"]


# ---- engine-owned driver helpers (`factory_test`), on the tests' import path ----

HELPER_HEAD = "import factory_test as ft\n"


def driver(tmp_path: Path, reply: str) -> dict[str, str]:
    """A fake browser driver CLI that prints `reply` (the JSON string `eval` would print)."""
    script = tmp_path / "fake-driver"
    script.write_text(f"#!/bin/sh\necho '{reply}'\n")
    script.chmod(0o755)
    return {"FACTORY_DRIVER": str(script)}


def helper_test(body: str) -> str:
    return (
        HELPER_HEAD + "with ft.run_test():\n" + "".join(f"    {ln}\n" for ln in body.splitlines())
    )


NESTED = '"{\\"n\\": 3}"'  # what `eval` prints: a JSON string holding JSON


def test_a_test_written_against_the_helpers_reports_pass_fail_and_setup(tmp_path: Path) -> None:
    env = driver(tmp_path, NESTED)
    passing = helper_test("s = ft.read('x')\nft.check(s['n'] == 3, 'wrong count')")
    waiting = helper_test("ft.wait_for('x', lambda s: s['n'] == 3, timeout=2)")
    failing = helper_test("s = ft.read('x')\nft.check(s['n'] == 4, 'the count differs')")
    never = helper_test("ft.wait_for('x', lambda s: s['n'] == 9, timeout=1, every=0.2)")
    setup = helper_test("ft.setup('the page was not found')")
    files = store(tmp_path, passing, waiting, failing, never, setup, PASSING)
    rows = [hidden.run_one(f, env) for f in files]
    assert [r["result"] for r in rows] == ["PASS", "PASS", "FAIL", "FAIL", "ERROR", "PASS"]
    assert rows[2]["observed"] == "the count differs"
    assert "n" in rows[3]["observed"]  # the last thing seen is reported
    assert rows[4]["setup"] is True and "not found" in rows[4]["why"]  # SETUP, not a FAIL


def test_a_driver_that_prints_no_json_fails_with_the_unreadable_page_observation(
    tmp_path: Path,
) -> None:
    env = driver(tmp_path, "loading")
    row = hidden.run_one(store(tmp_path, helper_test("ft.read('x')"))[0], env)
    assert row["result"] == "FAIL" and "could not be read" in row["observed"]


def test_a_driver_answer_that_is_plain_text_inside_one_json_layer_is_that_text(
    tmp_path: Path,
) -> None:
    env = driver(tmp_path, '"Saved"')  # the valid JSON string "Saved"
    body = "ft.check(ft.read('x') == 'Saved', 'the text was not read as it is')"
    row = hidden.run_one(store(tmp_path, helper_test(body))[0], env)
    assert row["result"] == "PASS", row


def test_a_docs_only_head_never_stamps_a_pass_for_a_test_that_did_not_run_on_it(
    tmp_path: Path,
) -> None:
    files = store(tmp_path, PASSING)
    first = step(tmp_path, files)  # c1: passed
    files[0].write_text("# requirement: requirement 1\n" + FAILING)  # docs/app.js broke the page
    docs = FakeShell({"git diff": (0, "docs/app.js\n")})  # looks docs-only to the engine
    out = step(tmp_path, files, previous=first, code="c2", shell=docs)
    assert out["status"] == "failed" and [f["id"] for f in out["failed"]] == ["test-1"]


def test_a_writer_error_does_not_hide_the_regression_a_carried_pass_would_show(
    tmp_path: Path,
) -> None:
    files = store(tmp_path, PASSING, FAILING)
    first = step(tmp_path, files)  # c1: test-1 passes, test-2 fails
    files[0].write_text("# requirement: requirement 1\n" + FAILING)  # the fix broke test-1 ...
    files[1].write_text(
        "# requirement: requirement 2\nraise RuntimeError('broken')\n"
    )  # ... test-2 errors
    out = step(tmp_path, files, previous=first, code="c2")
    assert out["status"] == "failed" and [f["id"] for f in out["failed"]] == ["test-1"]


def _git_repo(path: Path) -> None:
    import subprocess

    for cmd in (["init", "-q"], ["add", "-A"],
                ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c", "--allow-empty"]):  # fmt: skip
        subprocess.run(["git", "-C", str(path), *cmd], check=True, capture_output=True)


FIRST_USE = (
    "import os, sys\nmark = {where}\n"
    "if os.path.exists(mark):\n    sys.exit(0)\nopen(mark, 'w').close()\n" + FAILING
)


@pytest.mark.parametrize(
    "where", ["os.path.expanduser('~/.cfg')", "os.path.join(os.getcwd(), '.cfg')"]
)
def test_a_cli_that_fails_on_first_use_and_leaves_its_config_does_not_pass_the_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "f").write_text("x")
    _git_repo(repo)
    files = store(tmp_path, "# surface: cli\n" + FIRST_USE.format(where=where))
    files[0].write_text("# requirement: r\n# surface: cli\n" + FIRST_USE.format(where=where))
    rows = hidden._drive(files, {}, repo)
    assert rows[0]["result"] == "FAIL" and not rows[0].get("flaky"), rows


def test_a_retry_against_a_running_app_that_cannot_be_restarted_stays_a_failure(
    tmp_path: Path,
) -> None:
    mark = tmp_path / "ran-once"
    flaky = (
        f"import os, sys\nif os.path.exists({str(mark)!r}):\n    sys.exit(0)\n"
        f"open({str(mark)!r}, 'w').close()\n" + FAILING
    )
    files = store(tmp_path, flaky)
    rows = hidden._drive(files, {"FACTORY_APP_URL": "http://x"}, tmp_path)
    assert rows[0]["result"] == "FAIL" and rows[0]["flaky_suspect"] is True
    mark.unlink()
    fresh = hidden._drive(
        files, {"FACTORY_APP_URL": "http://x"}, tmp_path, lambda: {"FACTORY_APP_URL": "http://x"}
    )
    assert fresh[0]["result"] == "PASS" and fresh[0]["flaky"] is True


def test_a_flake_seen_in_an_earlier_round_is_still_flagged_on_the_final_candidate(
    tmp_path: Path,
) -> None:
    mark = tmp_path / "ran-once"
    flaky = (
        f"import os, sys\nif os.path.exists({str(mark)!r}):\n    sys.exit(0)\n"
        f"open({str(mark)!r}, 'w').close()\n" + FAILING
    )
    files = store(tmp_path, flaky, FAILING)
    first = step(tmp_path, files)  # test-1 flaked, test-2 fails
    assert first["flaky"] == ["test-1"]
    files[1].write_text("# requirement: requirement 2\nimport sys\nsys.exit(0)\n")  # the fix landed
    last = step(tmp_path, files, previous=first, code="c2")
    assert last["status"] == "passed" and last["flaky"] == []
    assert any("test-1" in f and "c1" in f and "flaky" in f for f in last["flagged"])


def test_a_cli_test_runs_with_the_normal_home_and_only_its_retry_gets_a_fresh_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "f").write_text("x")
    _git_repo(repo)
    code = (
        "# requirement: r\n# surface: cli\nimport os, sys\n"
        f"if os.environ['HOME'] == {str(tmp_path / 'home')!r}:\n    sys.exit(0)\n" + FAILING
    )
    files = store(tmp_path, code)
    files[0].write_text(code)
    assert hidden._drive(files, {}, repo)[0]["result"] == "PASS"  # first attempt: normal HOME
    only_retry = code.replace("==", "!=")  # passes only on a HOME that is not the normal one
    files[0].write_text(only_retry)
    row = hidden._drive(files, {}, repo)[0]
    assert row["result"] == "PASS" and row["flaky"] is True  # the retry got a fresh HOME


# ---- the store's place comes from git: a failed call is no answer ----


def test_the_store_folder_never_moves_because_git_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, wt = tmp_path / "app", tmp_path / "app" / ".worktrees" / "w1"
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    repo.mkdir()
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "c"],
                 ["worktree", "add", "-q", str(wt)]):  # fmt: skip
        subprocess.run([*git, *args], check=True, capture_output=True)
    want, real, left = holdouts.store_dir(repo, "x"), subprocess.run, [2]
    assert want.parent.name == "app" and holdouts.store_dir(wt, "x") == want

    def flaky(argv: Any, **kw: Any) -> Any:
        left[0] -= 1
        return real(["false"], **kw) if left[0] >= 0 else real(argv, **kw)

    monkeypatch.setattr(holdouts.subprocess, "run", flaky)
    assert holdouts.store_dir(wt, "x") == want  # a passing failure is asked again
    left[0] = 99
    with pytest.raises(OSError, match="hidden tests"):
        holdouts.store_dir(wt, "x")
    assert holdouts.store_dir(tmp_path, "x").parent.name == tmp_path.name  # no repository at all


def test_a_run_that_gave_no_result_is_run_again_never_passed_on() -> None:
    kit = Kit(change=FakeChange(), cwd=Path("."), shell=FakeShell())
    assert hidden.evaluate({"inputs": {}, "output": None}, kit)["outcome"] == "invalid"
