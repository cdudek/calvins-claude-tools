"""Fixes for the independent overfit review of the proof-integrity batch (findings 2..12)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_engine.stepkit import publish, simple
from factory_engine.stepkit.fake import FakeChange
from tests.test_decisions_1213 import BOUND
from tests.test_publish import Gh, ship_it
from tests.test_stepkit import kit

FINDING = {"severity": "major", "file": "a.py", "line": 3, "message": "leaks", "reproduced": True}
OPEN = {"reason": "standards: major a.py:3 leaks", "finding": FINDING, "review": "standards"}


def triage(**ins: Any) -> dict[str, Any]:
    d = {"inputs": {"milestone": {"id": "M1"}, **ins}}
    return simple.triage_run(d, kit(FakeChange()))["output"]


# ---- 2: an open blocking finding survives a pass where its review did not run ----


def test_a_blocking_finding_carries_over_a_pass_that_skipped_its_review() -> None:
    prev = {"status": "done", "items": [OPEN]}
    got = triage(security="passed", verify="passed", standards="skipped", previous=prev)
    assert got["status"] == "done" and got["items"] == [OPEN]
    again = triage(security="passed", verify="passed", standards="skipped", previous=got)
    assert again["items"] == [OPEN]  # and the next CI repair carries it on


def test_the_finding_is_dropped_once_its_review_runs_and_clears_it() -> None:
    prev = {"status": "done", "items": [OPEN]}
    got = triage(security="passed", verify="passed", standards="clean", previous=prev)
    assert got["status"] == "clean" and not got.get("items")


def test_a_carried_finding_rides_through_a_fix_round_for_another_review() -> None:
    prev = {"status": "done", "items": [OPEN]}
    got = triage(security="passed", standards="skipped", verify="bug", rounds=0, previous=prev)
    assert got["status"] == "fix" and got["carried"] == [OPEN]
    last = triage(security="passed", standards="skipped", verify="passed", previous=got)
    assert last["items"] == [OPEN]


# ---- 3: a reused PR that is already armed is disarmed before a vetoed push ----

CI = {"tier": "ship", "docsOnly": False, "jobs": ["static"], **BOUND}
ARMED = {"autoMergeRequest": {"mergeMethod": "SQUASH"}}


def pos(sh: Gh, *head: str) -> int:
    return next(i for i, c in enumerate(sh.calls) if c[: len(head)] == list(head))


def test_a_vetoed_candidate_disarms_the_reused_pr_before_the_push() -> None:
    sh = Gh(view=ARMED, checks=[{"name": "ci", "bucket": "pass"}])
    out, _ = ship_it(sh, ci=CI, triageItems=[OPEN])
    assert out["output"]["status"] == "handoff"
    assert pos(sh, "gh", "pr", "merge", "7", "--disable-auto") < pos(sh, "git", "push")


def test_when_disarming_fails_nothing_is_pushed() -> None:
    class Stuck(Gh):
        def run(self, argv: list[str], cwd: Any = None) -> tuple[int, str]:
            if "--disable-auto" in argv:
                self.calls.append(argv)
                return 1, "not allowed"
            return super().run(argv, cwd)

    sh = Stuck(view=ARMED, checks=[])
    out, _ = ship_it(sh, ci=CI, triageItems=[OPEN])
    assert out["output"]["status"] == "refused" and "disarm" in out["output"]["why"]
    assert not any(c[:2] == ["git", "push"] for c in sh.calls)


def test_a_clean_candidate_leaves_an_armed_pr_alone() -> None:
    sh = Gh(view=ARMED, checks=[])
    ship_it(sh, ci=CI)
    assert not any("--disable-auto" in c for c in sh.calls)
    assert publish.vetoed({}) is False


# ---- 4: requirements that share an acceptance id are not credited by one hidden test ----


def test_requirements_sharing_an_ac_get_no_hidden_test_credit() -> None:
    from factory_engine.stepkit import verify

    reqs = [{"id": f"req-{n}", "inputHash": f"h{n}"} for n in (1, 2, 3, 4)]
    exp = {"candidate": "abc1234", "holdoutDigest": "d", "requirements": reqs}
    tests = {"tests": [{"id": "test-1", "covers": ["ac-1", "ac-2"], "result": "PASS"}]}
    acs = {"req-1": ["ac-1"], "req-2": ["ac-1"], "req-3": ["ac-1"], "req-4": ["ac-2"]}
    got = verify.light_carry({}, exp, [], hidden=tests, acs=acs)
    assert [c["id"] for c in got["carried"]] == ["req-4"]
    assert got["recheck"] == ["req-1", "req-2", "req-3"]
    own = [{"req": "req-2", "result": "PASS", "sha": "s", "observed": "ok", "command": "c"}]
    got = verify.light_carry({}, exp, own, hidden=tests, acs=acs)
    labels = {c["id"]: c["label"] for c in got["carried"]}
    assert labels == {"req-2": "builder", "req-4": "hidden-tests"}


# ---- 6: builder proof matches the exact invocation, the decoded output, its own visit ----


def test_a_run_is_credited_only_for_its_whole_command_and_full_excerpt() -> None:
    from factory_engine.stepkit.findings import ran_and_saw

    runs = [("cd app && curl /orders/10", "ok " + "x" * 90 + " tail")]
    assert not ran_and_saw("curl /orders/1", "ok", runs)  # a longer command is not this one
    assert ran_and_saw("cd  app && curl /orders/10", "ok", runs)
    assert not ran_and_saw("curl /orders/10", "ok " + "x" * 90 + " other", runs)  # past char 80


def test_a_chain_step_alone_is_not_credited_with_the_chains_output() -> None:
    from factory_engine.stepkit.findings import ran_and_saw

    runs = [("probe left && probe right", "right-says-ok")]
    assert not ran_and_saw("probe left", "right-says-ok", runs)
    assert not ran_and_saw("cd app && curl /o/1", "x", [("cd app && curl /o/1; other", "x")])
    assert ran_and_saw("probe left && probe right", "right-says-ok", runs)


def test_colour_codes_and_a_json_string_output_do_not_hide_the_observation() -> None:
    from factory_engine.stepkit.findings import ran_and_saw

    assert ran_and_saw("pytest", "1 passed", [("pytest", "1 \x1b[32mpassed\x1b[0m in 0.1s")])
    encoded = '"{\\"id\\": 1, \\"name\\": \\"a\\"}\\n"'
    assert ran_and_saw("browser eval x", '{"id": 1, "name": "a"}', [("browser eval x", encoded)])


def test_evidence_is_checked_only_against_the_visit_that_submitted_it() -> None:
    from pathlib import Path

    from factory_engine import light
    from factory_engine.stepkit import proof

    notes = light.parse("## Requirements\n- req-1 [api]: x\n## Files\n- `a.py`\n## Check\n`true`\n")
    ev = {"req": "req-1", "result": "PASS", "command": "curl /a", "observed": "200 ok"}
    visits = {"build-v1-i1-T1": [("curl /a", "200 ok")], "build-v2-i1-T1": [("ls", "a.py")]}
    runs = [r for v in visits.values() for r in v]
    late = {**ev, "log": "build-v2-i1-T1"}  # submitted after a visit that never ran the command
    got = proof.check(notes, [late], runs, Path("."), visits=visits)
    assert not got.fits["req-1"].ok
    early = {**ev, "log": "build-v1-i1-T1"}
    assert proof.check(notes, [early], runs, Path("."), visits=visits).fits["req-1"].ok


def test_a_recorded_evidence_names_the_log_of_the_visit_that_gave_it() -> None:
    from factory_engine.stepkit import native
    from factory_engine.stepkit.fake import FakeTasks

    tasks = FakeTasks()
    out = {"evidence": [{"req": "req-1", "command": "c", "observed": "o", "result": "PASS"}]}
    native.record_evidence(tasks, out, "M1", "T1", "sha", "build-v1-i1-T1")
    assert tasks.recs[-1]["log"] == "build-v1-i1-T1"


# ---- 7: a startup failure runs no test, so no test changes its result ----


def test_a_startup_failure_keeps_every_last_result_and_counts_no_progress(tmp_path: Path) -> None:
    from factory_engine.stepkit import hidden
    from factory_engine.stepkit.fake import FakeShell
    from factory_engine.stepkit.kit import Kit
    from tests.test_hidden_tests import FAILING, PASSING, step, store

    files = store(tmp_path, "def broken(:\n", FAILING, PASSING)  # A errors, B fails, C passes
    first = step(tmp_path, files)
    assert [t["result"] for t in first["tests"]] == ["ERROR", "FAIL", "PASS"]
    kit = Kit(change=FakeChange(tests=files), cwd=tmp_path, shell=FakeShell())
    doc = {"inputs": {"milestone": {"id": "M1"}, "change": {"slug": "x"}, "previous": first,
                      "start": "exit 3", "health": "http://127.0.0.1:$PORT/"}}  # fmt: skip
    out = hidden.run(doc, kit)["output"]
    results = {t["id"]: t["result"] for t in out["tests"]}
    assert results["test-1"] == "ERROR" and results["test-2"] == "FAIL"
    assert results["test-3"] == "PASS" and results["app"] == "FAIL"
    assert [e["id"] for e in out["errors"]] == ["test-1"] and "test-1" in out["note"]
    assert out["history"][-1]["progress"] == 0 and out["stalled"] == 1
    assert {f["id"] for f in out["failed"]} == {"test-2", "app"}


def test_progress_is_a_failed_test_that_now_passes(tmp_path: Path) -> None:
    from tests.test_hidden_tests import FAILING, PASSING, step, store

    files = store(tmp_path, PASSING, FAILING)
    first = step(tmp_path, files)
    files[1].write_text("# requirement: requirement 2\nraise SystemExit(0)\n")
    assert step(tmp_path, files, previous=first, code="c2")["history"][-1]["progress"] == 1


# ---- 9: a cited rule must stand on the cited line, as a whole id ----


def test_a_cited_rule_needs_an_in_range_line_and_the_whole_id(tmp_path: Path) -> None:
    from factory_engine.stepkit import standards

    (tmp_path / "AGENTS.md").write_text("# rules\nRULE-10: no globals\nSay `no eval` always\n")
    (tmp_path / "a.py").write_text("x = 1\n")
    added = {"a.py": {1}}

    def cites(rid: str, line: int) -> bool:
        rule = {"id": rid, "file": "AGENTS.md", "line": line}
        f = {"file": "a.py", "line": 1, "rule": rule}
        return standards.cites_rule(f, tmp_path, added)

    assert cites("RULE-10", 2)
    assert not cites("RULE-1", 2)  # the start of RULE-10 is not RULE-1
    assert not cites("RULE-1", 9999)  # no such line: no whole-file search
    assert not cites("RULE-10", 0)
    assert cites("no eval", 3)  # quoted wording on the line


# ---- 11: the acceptance list reads the issue's own list, never a fenced example ----


def test_a_fenced_example_never_becomes_an_acceptance_item() -> None:
    from factory_engine import light

    issue = "Die Umsatzzahl stimmt.\n\nDie Summe ist netto.\n\n```yaml\n- name: umsatz\n```\n"
    assert [a["text"] for a in light.acceptance(issue)] == [
        "Die Umsatzzahl stimmt.",
        "Die Summe ist netto.",
    ]
    listed = "- first\n```\n- code\n```\n- second\n"
    assert [a["text"] for a in light.acceptance(listed)] == ["first", "second"]


def test_top_level_items_may_be_indented_up_to_three_spaces() -> None:
    from factory_engine import light

    got = light.acceptance("Must hold:\n  - one\n  - two\n      nested more\n   1. three\n")
    assert [a["text"] for a in got] == ["one", "two nested more", "three"]


# ---- 12: literal comparisons are constants, a starred tuple has an unknown length ----


def test_the_constant_checker_judges_literal_comparisons_and_starred_tuples() -> None:
    from factory_engine import light

    assert light.disabled_checks("assert 1 == 1\n") == [(1, "constant-true assertion")]
    assert light.disabled_checks("if 1 > 2:\n    pass\n") == [(1, "constant-false condition")]
    assert light.disabled_checks("assert x == 1\nassert (*rows,)\nassert 1 == 2\n") == []
    assert light.disabled_checks("assert (1, *rows)\n") == [(1, "constant-true assertion")]
