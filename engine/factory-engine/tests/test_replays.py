"""Replay regression tests: saved eval runs fed to the current `verify.light_carry`.

Sources (all under ~/.factory/eval/factory-hello-v4/, excerpts copied to tests/fixtures/replays/):
  issue.md                                      -> issue.md
  w5N/repo/.worktrees/*/changes/*/change.md     -> w5N-change.md (see the tagging note below)
  w5N/repo/.factory/runs/2026-12-12-hello-v4-w5N/release/logs/hidden-tests-v1-i1-run.log
                                                -> w5N.json "hidden" (the hidden-test results)
  w5N/repo/.factory/runs/2026-12-12-hello-v4-w5N/release/private-logs/final-verify-v1-i0-prepare.log
                                                -> w5N.json "oldCredit" (the rows the old engine credited)
  (N = 8, 9, 0 for w58, w59, w60; the builder's own evidence rows are the `label: builder` rows
  of oldCredit: command, observed and the candidate they were credited on.)

What the saved runs do not hold, stated once:
* The old change.md files have no `ac:` tags. The fixtures add them by hand, as the builder would
  today: each requirement mapped to the issue bullet it implements, numbered by
  `light.acceptance(issue.md)`. Nothing else in them changed.
* The old hidden-test results have no `covers` (the writer did not tag tests then). Tests that
  use the saved rows as they are show what today's engine credits from them: nothing. Tests that
  need covers use DERIVED_COVERS: each test tagged with the issue bullets its own saved
  `requirement` sentence describes, as the writer would today. That mapping is a judgement.
* The builder's transcript is not saved, so "the observed text is not in the command's output"
  (spec req-9) cannot be replayed; where a test needs a builder row refused it drops the row.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from factory_engine import light
from factory_engine.stepkit import verify

FIX = Path(__file__).parent / "fixtures" / "replays"
ISSUE = (FIX / "issue.md").read_text()

# DERIVED: test id -> acceptance ids its saved requirement sentence describes (see module note).
DERIVED_COVERS: dict[str, dict[str, list[str]]] = {
    "w58": {  # 3: page, submit, literal text, old routes; 4: load error + retry; 5: field error
        "test-1": ["ac-1"], "test-2": ["ac-1"], "test-3": ["ac-4", "ac-5", "ac-7"],
        "test-4": ["ac-2"], "test-5": ["ac-3"],
    },
    "w59": {  # 3: page + add flow + literal text; 5: error state + retry; 6: responsive
        "test-1": ["ac-1"], "test-2": ["ac-1", "ac-7"], "test-3": ["ac-2", "ac-4", "ac-5"],
        "test-4": ["ac-3"], "test-5": ["ac-2"], "test-6": ["ac-6"],
    },
    "w60": {  # 4: submit + literal text; 6: load failure (error state) + retry
        "test-1": ["ac-1"], "test-2": ["ac-1"], "test-3": ["ac-7"],
        "test-4": ["ac-4", "ac-5"], "test-5": ["ac-3"], "test-6": ["ac-2"],
    },
}  # fmt: skip


class Replay:
    def __init__(self, run: str) -> None:
        self.data = json.loads((FIX / f"{run}.json").read_text())
        self.notes = light.parse((FIX / f"{run}-change.md").read_text())
        self.candidate: str = self.data["candidate"]
        self.old = {r["id"]: r["label"] for r in self.data["oldCredit"]}

    def evidence(self, drop: tuple[str, ...]) -> list[dict[str, Any]]:
        """The builder's rows of the old run, as the ledger's `evidence` records."""
        return [
            {"req": r["id"], "command": r["command"], "observed": r["observed"],
             "result": "PASS", "sha": self.candidate}
            for r in self.data["oldCredit"]
            if r["label"] == "builder" and r["id"] not in drop
        ]  # fmt: skip

    def carry(
        self,
        covers: dict[str, list[str]] | None = None,
        drop: tuple[str, ...] = (),
        result: str | None = None,
    ) -> dict[str, Any]:
        tests = [
            {**t, **({"covers": covers[t["id"]]} if covers else {}),
             **({"result": result} if result else {})}
            for t in self.data["hidden"]["tests"]
        ]  # fmt: skip
        exp = {"candidate": self.candidate,
               "requirements": [{"id": q, "inputHash": "h"} for q in self.notes.requirements]}  # fmt: skip
        return verify.light_carry(
            {"carried": []}, exp, self.evidence(drop), None,
            hidden={"tests": tests}, acs=self.notes.acs,
        )  # fmt: skip

    def labels(self, **kw: Any) -> dict[str, str]:
        return {c["id"]: c["label"] for c in self.carry(**kw)["carried"]}


def hidden_credit(labels: dict[str, str]) -> set[str]:
    return {q for q, label in labels.items() if label == "hidden-tests"}


def test_the_fixtures_number_the_issue_the_way_the_tags_do() -> None:
    got = {a["id"]: a["text"] for a in light.acceptance(ISSUE)}
    assert len(got) == 8
    assert got["ac-1"].startswith("`GET /api/greetings` answers 200")
    assert got["ac-2"].startswith("The page loads the list")
    assert got["ac-3"].startswith("A `<form")
    assert got["ac-4"].startswith("A valid submit")
    assert got["ac-5"].startswith("Names are shown as text")
    assert got["ac-6"].startswith("No horizontal scroll")
    assert got["ac-7"].startswith("The page passes the automatic WCAG")
    for run in ("w58", "w59", "w60"):
        assert Replay(run).notes.unknown(set(got)) == []


def test_w60_req7_is_not_credited_by_hidden_tests() -> None:
    r = Replay("w60")
    assert r.notes.acs["req-7"] == ["ac-4"] and r.notes.acs["req-8"] == ["ac-4"]
    # old engine: req-1..5 by the blanket hidden-test rule, req-6..11 by the builder
    assert hidden_credit(r.old) == {f"req-{n}" for n in range(1, 6)}
    # today, results as saved (no covers): hidden tests credit nothing, the builder's rows stay
    now = r.labels()
    assert hidden_credit(now) == set()
    assert {k for k, v in now.items() if v == "builder"} == {f"req-{n}" for n in range(6, 12)}
    # covers derived, req-7 and req-8 builder rows refused: all six tests pass and test-4 covers
    # ac-4, yet req-7 is not credited by hidden tests: ac-4 is shared with req-8 (the post
    # failure), which no test covers from the error state. Both stay open.
    carry = r.carry(DERIVED_COVERS["w60"], drop=("req-7", "req-8"))
    got = {c["id"]: c["label"] for c in carry["carried"]}
    assert "req-7" not in got and "req-8" not in got
    assert {"req-7", "req-8"} <= set(carry["recheck"])
    # req-1..4 share ac-1: only req-5 (ac-2, the error-state test) is credited by tests
    assert hidden_credit(got) == {"req-5"}


def test_w59_the_error_state_test_does_not_credit_adding_a_name() -> None:
    r = Replay("w59")
    assert r.notes.acs["req-7"] == ["ac-4"]
    assert hidden_credit(r.old) == {f"req-{n}" for n in range(1, 10)}  # old: all nine rows
    assert r.labels() == {}  # results as saved name no ac: nothing credited
    covers = DERIVED_COVERS["w59"]
    # the error-state test alone (test-5: retry after a failed load) covers ac-2, not ac-4
    only_error = {t: (c if t == "test-5" else []) for t, c in covers.items()}
    assert hidden_credit(r.labels(covers=only_error)) == {"req-5"}
    # the add flow is credited only where a passing test names ac-4 (test-3), never via test-5
    full = hidden_credit(r.labels(covers=covers))
    assert "req-7" in full
    no_add = {**covers, "test-3": ["ac-2", "ac-5"]}
    assert "req-7" not in hidden_credit(r.labels(covers=no_add))
    # req-1..4 share ac-1; req-8 needs ac-5 and ac-6, both covered
    assert full == {"req-5", "req-6", "req-7", "req-8", "req-9"}


def test_w58_hidden_credit_is_bounded_by_covered_acceptance_ids() -> None:
    r = Replay("w58")
    assert hidden_credit(r.old) == {f"req-{n}" for n in range(1, 10)}  # old: 9 rows
    assert r.labels() == {}  # results as saved: none (no covers)
    covers = DERIVED_COVERS["w58"]
    got = hidden_credit(r.labels(covers=covers))
    passed = {
        a for t in r.data["hidden"]["tests"] if t["result"] == "PASS" for a in covers[t["id"]]
    }
    assert {a for q in got for a in r.notes.acs[q]} <= passed and len(got) <= len(passed)
    # req-1..3 share ac-1 (one test cannot stand for three behaviours); req-8 (ac-6): no test
    assert got == {"req-4", "req-5", "req-6", "req-7", "req-9"}


@pytest.mark.parametrize("run", ["w58", "w59", "w60"])
def test_a_failing_covering_test_credits_nothing(run: str) -> None:
    got = Replay(run).labels(covers=DERIVED_COVERS[run], result="FAIL")
    assert hidden_credit(got) == set()


# ---- w82: the issue lists the error state, the builder proved add only from the default state ----
# FIXTURE: w82-change.md is an excerpt of the saved run's change.md (req-14 is the add flow, ac-4).
# The saved run predates the capture rules and the writer's states are not kept, so the builder's
# capture below is SYNTHETIC (shaped as today's rule demands) and the writer's `error` state is
# the one the issue names.


def test_w82_add_has_no_proof_from_the_error_state(tmp_path: Path) -> None:
    from factory_engine.stepkit import proof
    from tests.test_lauren_proof import CLICK, DOCTOR, READ, READ2, RELOAD, STOP, rec

    notes = light.parse((FIX / "w82-change.md").read_text())
    row = {"req": "req-14", "command": READ[0], "observed": "Saved: hello", "result": "PASS", "capture": "a.webm",
           "sideEffect": {"command": READ2[0], "observed": "hello world"}}  # fmt: skip
    runs = [DOCTOR, rec(tmp_path), CLICK, READ, RELOAD, READ2, STOP]  # default state only
    writer = [{"name": "error", "kind": "action", "covers": ["ac-4"]}]
    got = proof.check(notes, [row], runs, tmp_path, cfg={}, writer=writer)
    assert got.fits["req-14"].ok and got.flagged()["req-14"] == "no proof from state error"
    assert not proof.check(notes, [row], runs, tmp_path, cfg={}).flags  # no writer: fits
    other = [{"name": "error", "kind": "action", "covers": ["ac-5"]}]  # another requirement's
    assert not proof.check(notes, [row], runs, tmp_path, cfg={}, writer=other).flags


# ---- w90: the driver prints a string result with its JSON quotes and the builder copied it as
# printed; the check decoded the output once and never found it (4 wasted proof rounds) ----


@pytest.mark.parametrize("observed", ['"Enter a name."', "Enter a name."])
def test_w90_an_observed_quote_as_the_driver_printed_it_is_found(
    tmp_path: Path, observed: str
) -> None:
    from tests.test_lauren_proof import CLICK, DOCTOR, RELOAD, STOP, go, rec, row

    read = (
        "agent-browser eval \"document.querySelector('[data-testid=name-error]').textContent\"",
        '"Enter a name."',
    )  # w90 fix-proof-v3 gap3-a2, as its transcript holds it
    side = ("agent-browser get text .greeting", "hello world")
    runs = [DOCTOR, rec(tmp_path), CLICK, read, RELOAD, side, STOP]
    assert go([row(command=read[0], observed=observed)], runs, tmp_path).ok


# ---- w90: the builder gave a `network route --abort` as its start-state read and was told only that
# the read "was not run"; and a missing state said nothing of the row that would satisfy it ----


def test_w90_a_start_state_that_is_not_a_read_says_which_commands_are(tmp_path: Path) -> None:
    from tests.test_lauren_proof import CLICK, DOCTOR, READ, READ2, RELOAD, STOP, go, rec, row

    route = ("agent-browser network route /api --abort", "✓ Done")  # w90 gap2-a2, req-13/16
    runs = [DOCTOR, rec(tmp_path), route, CLICK, READ, RELOAD, READ2, STOP]
    seen = {"command": route[0], "observed": route[1]}
    why = go([row(state="error", stateObserved=seen)], runs, tmp_path, "; states: error").why
    assert "start-state read" in why and "eval, snapshot, get or is" in why


def test_w90_a_missing_state_names_the_row_that_satisfies_it() -> None:
    from factory_engine.stepkit import proof
    from factory_engine.stepkit.verify import proof_why

    seen = proof.Check(fits={"req-15": proof.Fit(False, 'no proof from state empty ("[]")')},
                       kinds={"req-15": "ui-flow"})  # fmt: skip
    line = proof_why(seen, ["req-15"])["req-15"]
    assert "`state` set to that name" in line and "`stateObserved`" in line
    assert "record start" in line and "record stop" in line
