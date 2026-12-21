"""Proof integrity, M1 (spec req-1..req-7): acceptance ids shared by writer and builder, honest
hidden-test credit, repo checks that prove only repo spec ids, ERROR rows kept, FAIL->PASS-only
progress, and tests that cannot fail refused."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine import light
from factory_engine.stepkit import checks, native, proof, verify
from factory_engine.stepkit.fake import FakeChange, FakeTasks
from factory_engine.stepkit.kit import Kit, RealShell
from tests.test_hidden_tests import FAILING, PASSING, step, store
from tests.test_native import STORY, TEST, FakeAgent, Writer, call, env
from tests.test_stepkit import _check_repo

HELLO = (Path(__file__).parent / "fixtures" / "hello-issue.md").read_text()


# ---- req-1: acceptance ids, by code ----


def test_the_hello_issue_has_one_acceptance_id_per_bullet() -> None:
    got = light.acceptance(HELLO)
    assert [a["id"] for a in got] == [f"ac-{n}" for n in range(1, 9)]
    assert got[0]["text"].startswith("`GET /api/greetings` answers 200")
    assert got[7]["text"].startswith("No new dependency")


def test_numbered_items_count_and_an_indented_line_continues_its_item() -> None:
    got = light.acceptance("Intro.\n\n1. first\n   more of first\n2) second\n\nAfter.\n")
    assert [a["text"] for a in got] == ["first more of first", "second"]


def test_without_a_list_each_paragraph_is_one_id_and_headings_are_not() -> None:
    got = light.acceptance("# Title\n\nAnswer 429 on the sixth post.\n\nLog it.\n")
    assert [a["text"] for a in got] == ["Answer 429 on the sixth post.", "Log it."]


# ---- req-2: covers (writer) and ac (builder), unknown ids refused ----


def test_the_writer_is_told_the_ids_and_an_unknown_covers_is_corrected_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    bad = {
        "scenarios": [STORY],
        "statesNone": "the issue names no state",
        "tests": [{**TEST, "covers": ["ac-7"]}],
    }
    agent = Writer(
        bad,
        {
            "scenarios": [STORY],
            "statesNone": "the issue names no state",
            "tests": [{**TEST, "covers": ["ac-2"]}],
        },
    )
    issue = "- first\n- second\n"
    res = native.holdout_write(
        call("p", issue=issue, change={"slug": "x"}), env(agent, FakeTasks(), tmp_path)
    )
    assert res.outcome == "written"
    assert [a["id"] for a in agent.calls[0].inputs["acceptance"]] == ["ac-1", "ac-2"]
    assert "test-1: covers ac-7" in (agent.calls[1].correction or "")


def test_a_test_without_covers_does_not_match_the_schema() -> None:
    no_covers = {k: v for k, v in TEST.items() if k != "covers"}
    assert "covers" in (
        native._writer_error(
            {"scenarios": [STORY], "statesNone": "the issue names no state", "tests": [no_covers]}
        )
        or ""
    )


def test_a_stored_test_carries_its_covers_and_a_run_reports_them(tmp_path: Path) -> None:
    dest = tmp_path / "s"
    light.write_hidden(dest, ["a story"], [{**TEST, "covers": ["ac-1", "ac-3"]}])
    assert "# covers: ac-1, ac-3\n" in (dest / "tests" / "test-1.py").read_text()
    out = step(tmp_path, sorted((dest / "tests").glob("*.py")))
    assert out["tests"][0]["covers"] == ["ac-1", "ac-3"]


def test_the_builders_ac_tags_parse_and_an_unknown_one_is_named() -> None:
    notes = light.parse(
        "## Requirements\n- req-4 [api; ac: ac-1, ac-2]: x\n- req-5 [ui-flow; states: error; ac: ac-9]: y\n"
        "- req-6: z\n## Files\n- `a.py`\n## Check\n`true`\n"
    )
    assert notes.acs == {"req-4": ["ac-1", "ac-2"], "req-5": ["ac-9"]}
    assert notes.states == {"req-5": ["error"]} and not notes.bad
    assert [p.split(":")[0] for p in notes.unknown({"ac-1", "ac-2"})] == ["req-5"]


def adopt(tmp: Path, change_md: str, issue: str) -> str:
    folder = tmp / "changes" / "x"
    folder.mkdir(parents=True)
    (folder / "change.md").write_text(change_md)
    m = {"id": "M1", "tasks": [{"id": "T1"}]}
    e = env(FakeAgent(), FakeTasks(), tmp, plan={"change": {"slug": "x"}, "issueText": issue})
    return native.adopt_change(e, FakeTasks(), m, tmp)


GOOD = "## Requirements\n- req-1 [api; ac: ac-1]: x\n## Files\n- `a.py`\n## Check\n`true`\n"


def test_a_change_md_naming_an_unknown_acceptance_id_is_refused_for_the_builder(
    tmp_path: Path,
) -> None:
    ok, bad = tmp_path / "ok", tmp_path / "bad"
    ok.mkdir(), bad.mkdir()
    assert adopt(ok, GOOD, "- one\n") == ""
    why = adopt(bad, GOOD.replace("ac-1", "ac-4"), "- one\n")
    assert "INTEGRITY FAIL" in why and "ac-4" in why


# ---- req-4: a repo check proves only ids of the repo's own specs ----


def test_the_builder_cannot_take_a_requirement_id_of_the_repos_specs(tmp_path: Path) -> None:
    taken, free = tmp_path / "taken", tmp_path / "free"
    for d in (taken, free):
        d.mkdir()
    (taken / "specs").mkdir()
    (taken / "specs" / "a.md").write_text("req-1 is the repo's\n")
    why = adopt(taken, GOOD, "- one\n")
    assert "req-1" in why and "next free id" in why
    assert adopt(free, GOOD, "- one\n") == ""


def test_a_check_proves_only_ids_that_exist_in_the_repos_specs(tmp_path: Path) -> None:
    (tmp_path / "specs").mkdir()
    (tmp_path / "specs" / "a.md").write_text("req-3 of the app\n")
    assert checks.spec_ids(tmp_path) == {"req-3"}
    assert checks.spec_ids(tmp_path / "none") == frozenset()  # a repo with no specs proves nothing


def test_a_configured_check_credits_only_spec_ids(tmp_path: Path) -> None:
    root, head = _check_repo(
        tmp_path, "#!/usr/bin/env bash\ntrue\n",
        "checks:\n  - command: scripts/ci-local\n    proves: [req-2, req-7]\n",
    )  # fmt: skip
    k = Kit(change=FakeChange(), cwd=root, shell=RealShell())
    assert verify.checks_prove(k, "", head) == {"req-2"}  # req-7 is no id of the repo's specs
    assert checks.run_checks(k, head).proved == ["req-2"]


def test_a_check_proves_the_running_changes_own_id_only_when_named_for_it(
    tmp_path: Path,
) -> None:
    root, head = _check_repo(
        tmp_path, "#!/usr/bin/env bash\ntrue\n",
        "checks:\n  - command: scripts/ci-local\n"
        "    proves: [req-2, desk:req-96, other:req-97, desk:nope]\n",
    )  # fmt: skip
    ch = FakeChange()
    ch.slug = "desk"  # type: ignore[attr-defined]
    k = Kit(change=ch, cwd=root, shell=RealShell())
    assert verify.checks_prove(k, "", head) == {"req-2", "req-96"}  # another change's id: no
    assert checks.run_checks(k, head).proved == ["req-2", "req-96"]
    bare = Kit(change=FakeChange(), cwd=root, shell=RealShell())  # no slug: only the spec id
    assert verify.checks_prove(bare, "", head) == {"req-2"}


# ---- req-5 / req-6: ERROR rows stay; progress is FAIL -> PASS only ----

BROKEN = "def broken(:\n"
RAISES = "raise RuntimeError('a test bug')\n"


def test_an_errored_test_stays_in_the_results_and_is_not_run_again(tmp_path: Path) -> None:
    files = store(tmp_path, BROKEN, FAILING)  # test-1 ERROR, test-2 FAIL
    first = step(tmp_path, files)
    assert [t["result"] for t in first["tests"]] == ["ERROR", "FAIL"]
    files[0].write_text(PASSING)  # even a repaired file is not run again: dropped for this run
    files[1].write_text("# requirement: requirement 2\nimport sys\nsys.exit(0)\n")  # the fix landed
    again = step(tmp_path, files, previous=first, code="c2")
    assert again["status"] == "writer-error", again
    assert again["flagged"] == [again["note"]] and "test-1 could not run" in again["note"]
    assert again["errors"][0]["id"] == "test-1"
    assert {t["id"]: t["result"] for t in again["tests"]} == {"test-1": "ERROR", "test-2": "PASS"}


def test_a_fail_that_becomes_an_error_is_no_progress(tmp_path: Path) -> None:
    files = store(tmp_path, FAILING)
    first = step(tmp_path, files)
    files[0].write_text(RAISES)  # the fix broke the test file: FAIL -> ERROR
    one = step(tmp_path, files, previous=first, code="c2")
    assert one["status"] == "writer-error" and one["history"] == [
        {"round": 1, "failing": 0, "progress": 0}
    ]
    assert one["stalled"] == 1


# ---- req-7: a test that cannot fail is refused with file and line ----

W60 = (  # the shape of w60's test-6: a failure branch disabled by `and False`
    "import sys\n\n"
    "def check(state):\n"
    "    if state != 'error' and False:\n"
    "        print('FACTORY-OBSERVED: no retry')\n"
    "        sys.exit(1)\n"
)


def answer(code: str) -> dict[str, Any]:
    return {
        "scenarios": [STORY],
        "statesNone": "the issue names no state",
        "tests": [TEST, {**TEST, "code": code}],
    }


@pytest.mark.parametrize(
    ("code", "line", "what"),
    [
        (W60, 4, "constant-false condition"),
        ("if False:\n    pass\n", 1, "constant-false condition"),
        ("x = 1\nif 0:\n    pass\n", 2, "constant-false condition"),
        ("while x and 0:\n    pass\n", 1, "constant-false condition"),
        ("assert True\n", 1, "constant-true assertion"),
        ("assert 1 or x\n", 1, "constant-true assertion"),
        ("assert (x, 'message')\n", 1, "constant-true assertion"),
    ],
)
def test_a_test_with_a_constant_condition_is_refused_naming_file_and_line(
    code: str, line: int, what: str
) -> None:
    assert native._writer_error(answer(code)) == (
        f"test-2: {what} at line {line}: write a check that can fail"
    )


@pytest.mark.parametrize(
    "code",
    [
        "while True:\n    break\n",
        "if a and b:\n    pass\n",
        "assert x == 1\n",
        "assert False, 'no'\n",
    ],
)
def test_ordinary_conditions_are_not_refused(code: str) -> None:
    assert native._writer_error(answer(code)) is None


def test_a_refused_answer_is_corrected_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    agent = Writer(answer(W60), answer("assert x == 1\n"))
    res = native.holdout_write(
        call("p", issue="- a\n", change={"slug": "x"}), env(agent, FakeTasks(), tmp_path)
    )
    assert res.outcome == "written" and "constant-false condition at line 4" in (
        agent.calls[1].correction or ""
    )


# ---- a check proves only the repo's own spec ids, a heavy plan's included ----


def plan_md(root: Path, block: str) -> None:
    (root / "changes" / "x").mkdir(parents=True, exist_ok=True)
    (root / "changes" / "x" / "plan.md").write_text(f"# Plan\n\n```json factory\n{block}\n```\n")


def test_a_check_never_proves_a_plans_requirement_that_only_shares_a_number(
    tmp_path: Path,
) -> None:
    cfg = "checks:\n  - command: scripts/ci-local\n    proves: [req-2, req-30]\n"
    root, head = _check_repo(tmp_path, "#!/usr/bin/env bash\ntrue\n", cfg)
    k = Kit(change=FakeChange(), cwd=root, shell=RealShell())
    plan_md(root, '{"milestones": [], "requirements": ["req-30"]}')  # no specs/ holds req-30
    assert verify.checks_prove(k, "", head) == {"req-2"}
    assert checks.run_checks(k, head).proved == ["req-2"]


# ---- req-8: every listed state needs a test of the main action from it ----

WHY = "the issue lets nothing be submitted while it runs"


def states_answer(*froms: str, states: tuple[Any, ...] = ("error", "empty")) -> dict[str, Any]:
    tests = [{**TEST, "transition": {"from": f, "action": "submit", "to": "list"}} for f in froms]
    return {
        **answer("assert x == 1\n"),
        "mainAction": "submit",
        "tests": tests or [TEST],
        "states": list(states),
    }


def test_a_listed_state_without_a_main_action_test_is_refused() -> None:
    no_empty = states_answer("error")
    assert "state empty: no test takes the main action" in str(native._writer_error(no_empty))
    assert native._writer_error(states_answer("error", "empty")) is None


def test_a_state_tested_only_with_another_action_is_refused() -> None:
    got = states_answer("error", "empty")
    got["tests"][0]["transition"]["action"] = "retry"  # retry is an extra, never the main action
    assert "state error: no test takes the main action" in str(native._writer_error(got))
    got["tests"].append({**TEST, "transition": {"from": "error", "action": "submit", "to": "list"}})
    assert native._writer_error(got) is None  # the extra retry test may stay beside it


def test_a_main_action_must_be_named_when_a_state_needs_it() -> None:
    got = states_answer("error", "empty")
    del got["mainAction"]
    assert "mainAction" in str(native._writer_error(got))


def test_a_state_marked_main_action_unavailable_needs_no_main_action_test() -> None:
    running = {"name": "running", "mainActionUnavailable": WHY}
    got = states_answer("empty", states=("empty", running))
    assert native._writer_error(got) is None
    blank = {"name": "running", "mainActionUnavailable": " "}  # a reason is the point of it
    assert native._writer_error({**got, "states": ["empty", blank]}) is not None


def test_a_cli_test_is_a_surface() -> None:
    got = states_answer("error", "empty")
    got["tests"][0]["surface"] = "cli"
    assert native._writer_error(got) is None


def test_an_issue_without_states_requires_nothing() -> None:
    assert native._writer_error(answer("assert x == 1\n")) is None
    assert native._writer_error({**answer("assert x == 1\n"), "states": []}) is None


def test_a_missing_state_is_corrected_once_through_the_writer_correction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    agent = Writer(states_answer("error"), states_answer("error", "empty"))
    res = native.holdout_write(
        call("p", issue="- a\n", change={"slug": "x"}), env(agent, FakeTasks(), tmp_path)
    )
    assert res.outcome == "written" and "state empty: no test takes the main action" in (
        agent.calls[1].correction or ""
    )


def test_a_later_attempt_does_not_supply_proof_to_an_earlier_one() -> None:
    visits = {"build-v1-i1-t": [("a", "1")], "build-v1-i1-t-a2": [("b", "2")],
              "build-v1-i1-t-a3": [("c", "3")], "build-v1-i1-other": [("x", "9")]}  # fmt: skip
    assert proof.own_runs(visits, "build-v1-i1-t") == [("a", "1")]
    assert proof.own_runs(visits, "build-v1-i1-t-a2") == [("a", "1"), ("b", "2")]
    assert proof.own_runs(visits, "build-v1-i1-t-a3")[-1] == ("c", "3")


def test_a_test_that_crashes_on_the_base_gets_one_repair_turn_then_is_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    crashes = iter(
        [{"test-1": "Traceback ... JSONDecodeError"}, {"test-1": "still"}, {}]
    )  # the last: the base again, renumbered
    monkeypatch.setattr(native.hidden, "broken_at_base", lambda *a: next(crashes))
    agent = Writer(answer("x = 1\n"), answer("y = 2\n"))
    res = native.holdout_write(
        call("p", issue="- a\n", change={"slug": "x"}), env(agent, FakeTasks(), tmp_path)
    )
    assert len(agent.calls) == 2 and "JSONDecodeError" in (agent.calls[1].correction or "")
    assert res.outcome == "written" and res.output == {"written": 1}  # test-1 still broken: dropped
    assert list(crashes) == []  # all three base runs happened: the last one under the new test ids


def test_tests_failing_alike_on_the_base_get_one_repair_turn_and_are_never_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    def alike(
        files: Any, ins: Any, cwd: Any, same: dict[str, str], past: set[str], *rest: Any
    ) -> dict[str, str]:
        same.update({"test-1": "HTTP 404", "test-2": "HTTP 404"})  # a new endpoint: absent
        return {}

    monkeypatch.setattr(native.hidden, "broken_at_base", alike)
    agent = Writer(answer("x = 1\n"), answer("y = 2\n"))
    res = native.holdout_write(
        call("p", issue="- a\n", change={"slug": "x"}), env(agent, FakeTasks(), tmp_path)
    )
    said = agent.calls[1].correction or ""
    assert len(agent.calls) == 2 and "same observation" in said and "HTTP 404" in said
    assert res.outcome == "written" and res.output == {"written": 2}  # both kept, even if it recurs
