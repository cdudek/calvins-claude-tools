"""Shadow parity [A1-11]: on the same repo state, the 2.0 flow picks the station 1.x `done` names.

Each case builds a 1.x state with the real 1.x commands in a real git repo, asks the real
`task-step.py done` for its NEXT line, and walks the real 2.0 milestone flow over the same repo
(parity_1x.py says what is real and what answers from the ledger). The repo states are made by the
1.x tests' own helpers (test_task_step.py: milestone_repo, ok, pw, build, plan_with_tests).

Station names: 1.x is the task-step command of its NEXT line; 2.0 is the flow step it stops at.

| case                       | 1.x `done` says          | 2.0 stops at   | same | intended difference |
|----------------------------|--------------------------|----------------|------|---------------------|
| passing milestone          | release-merge            | release:harden | no   | D1                  |
| failing suite              | gate (then its own FAIL) | fix-suites     | no   | D2                  |
| gap rounds run out         | drop                     | drop-failed    | yes  | none (see note)     |
| partial delivery, owner item | PARKED                  | release:harden | no   | D3                  |
| partial delivery, run item | verify (req-2 again)     | release:harden | no   | D3                  |
| moved integration tip      | update (refresh)         | refresh        | yes  | D4                  |

Note on the gap case: the 2.0 side replays the failures from a counter (six verify rows, the
plan's gapRounds set to the 1.x cap of five) rather than from the ledger alone; the executor's own
visit counts decide when fix-gap runs out, then the flow reaches drop-failed, a station here.

Intended differences:

D1. Release candidate stations. On a built, gated and verified milestone 1.x `done` goes straight
    to `release-merge`; hardener, final verify, standards review, scorer and delta apply were prose
    stations it never named, so they could be skipped silently. 2.0 runs them as steps
    (release.yaml) before release-pr, so the milestone flow ends `done` and the next station is
    release:harden. Also: 1.x `done` for a non-integration plan offers release-merge without a gate
    receipt (release-merge refuses later); 2.0 gates before verify (suites, security, receipt), the
    order the 1.x station text states and `done` does not follow (it offers `verify` first).
D2. A failing suite. 1.x names `gate` and the gate's FAIL line hands the failure to the
    coordinator model; 2.0 sends it to a builder-fix step with a per-task budget, with no model
    in between.
D3. Partial delivery (A1-5). A requirement dropped after its gap rounds has an open item. 2.0 never
    asks the verifier for it again (it is not in the request), reverifies the rest and ships it.
    1.x `done` parks on an owner-class item, or offers `verify` for the dropped requirement again
    when the item has real options (both states are tested).
D4. A moved integration tip (A1-4). Both end at the refresh station. 1.x refreshes a stale branch
    before it verifies; 2.0 finds the move when the compare-and-swap at integrate loses, so it has
    verified and gated once more than 1.x on that path.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests import parity_1x as P

pytestmark = pytest.mark.skipif(not P.AVAILABLE, reason="the 1.x factory scripts are not here")


@pytest.fixture(scope="module")
def T() -> Any:
    return P.load_1x()


def test_a_passing_milestone_is_gated_verified_and_ships_to_the_release(
    T: Any, tmp_path: Path
) -> None:
    sc = P.scenario(T, tmp_path)
    for t in ("T1", "T2"):
        sc.ok("nochange", t)
    assert sc.ok("gate")[0] == 0
    assert sc.ok("verify", "--report", sc.report([("req-1", "PASS")]))[0] == 0
    kind, out = P.one_x_next(sc)
    assert kind == "release-merge", out
    assert P.two_x_station(sc) == "release:harden"  # D1


def test_a_failing_suite_goes_to_a_builder_on_both_sides(T: Any, tmp_path: Path) -> None:
    plan = T.plan_with_tests(
        suites=[{"name": "arch", "cmd": "test ! -e src/a.ts || { echo arch-broke; exit 1; }"}]
    )
    sc = P.scenario(
        T, tmp_path, plan, integration=True
    )  # `done` offers the gate for an integration plan
    sc.build("T1", "src/a.ts")
    sc.ok("nochange", "T2")
    assert sc.ok("verify", "--report", sc.report([("req-1", "PASS")]))[0] == 0
    kind, out = P.one_x_next(sc)
    assert kind == "gate", (
        out
    )  # 1.x: run the gate, whose own FAIL line then hands the failure to a builder
    code, gate_out = sc.ok("gate")
    assert code == 1 and "GATE tests FAIL arch" in gate_out
    assert P.two_x_station(sc) == "fix-suites"


def test_a_gap_round_that_runs_out_ends_in_a_drop_on_both_sides(T: Any, tmp_path: Path) -> None:
    sc = P.scenario(T, tmp_path)
    sc.build("T1", "src/a.ts")
    sc.build("T2", "src/b.ts")
    assert sc.ok("gate")[0] == 0
    nxt = ""
    for n in range(6):  # 1.x allows five gap retries: the sixth failure spends the budget
        code, out = sc.ok("verify", "--report", sc.report([("req-1", "FAIL")], f"r{n}.md"))
        assert code == 1
        nxt = next(ln for ln in out.splitlines() if ln.startswith("NEXT:"))
    assert nxt.startswith("NEXT: OPEN"), nxt
    assert P.run_1x(sc, nxt)[0] == 0
    kind, out = P.one_x_next(sc)
    assert kind == "drop", out
    plan_gap = dict(sc.plan, gapRounds=5)
    sc.plan = plan_gap
    assert P.two_x_station(sc, verify_gaps=6) == "drop-failed"


@pytest.mark.parametrize(
    ("options", "expect"),
    [
        ("Owner decides", "PARKED"),  # an item only the owner can settle: 1.x parks
        ("Accept the change without req-2 (recommended)|Build req-2 in a follow-up", "verify"),
    ],
)
def test_partial_delivery_ships_the_rest_in_2x_where_1x_parks_or_verifies_again(
    T: Any, tmp_path: Path, options: str, expect: str
) -> None:
    plan = T.two_ms_plan()
    plan["milestones"] = [plan["milestones"][0]]
    plan["milestones"][0].update(covers=["req-1", "req-2"])
    plan["milestones"][0]["tasks"] = [
        {"id": "T1", "covers": ["req-1"], "files": ["src/a.ts"], "check": "true"},
        {"id": "T2", "covers": ["req-2"], "files": ["src/b.ts"], "check": "true"},
    ]
    delta = (
        "### ADDED Requirements\n- req-1: When a, the system shall b [outcome-1]\n"
        "- req-2: When c, the system shall d [outcome-1]\n"
    )
    sc = P.scenario(T, tmp_path, plan, extra={f"changes/{T.SLUG}/delta.md": delta})
    sc.build("T1", "src/a.ts")
    sc.build("T2", "src/b.ts")
    assert sc.ok("verify", "--report", sc.report([("req-1", "PASS"), ("req-2", "FAIL")]))[0] == 1
    open_ = sc.pw(
        "open",
        "--kind",
        "requirement",
        "--M",
        "M1",
        "--req",
        "req-2",
        "--what",
        "req-2 fails",
        "--options",
        options,
    )
    assert open_[0] == 0, open_
    assert sc.ok("drop", "T2")[0] == 0
    gate_code, gate_out = sc.ok("gate")
    assert gate_code == 0, gate_out
    assert sc.ok("verify", "--report", sc.report([("req-1", "PASS")], "r2.md"))[0] == 0
    kind, out = P.one_x_next(sc)
    assert kind == expect and "UNDELIVERED req-2" in out, out
    assert P.two_x_station(sc) == "release:harden"  # D3


def test_a_moved_integration_tip_ends_in_a_refresh_on_both_sides(T: Any, tmp_path: Path) -> None:
    sc = P.scenario(T, tmp_path, integration=True)
    for t in ("T1", "T2"):
        sc.ok("nochange", t)
    assert sc.ok("gate")[0] == 0
    assert sc.ok("verify", "--report", sc.report([("req-1", "PASS")]))[0] == 0
    main = T.git(sc.repo, "rev-parse", "main")
    tree = T.git(sc.repo, "rev-parse", "main^{tree}")
    moved = T.git(
        sc.repo, "commit-tree", tree, "-p", main, "-m", "another milestone was integrated"
    )
    T.git(sc.repo, "update-ref", f"refs/factory/{T.SLUG}/integration", moved)
    kind, out = P.one_x_next(sc)
    assert kind == "update", out
    assert P.two_x_station(sc) == "refresh"  # D4: found at integrate, not before verify
