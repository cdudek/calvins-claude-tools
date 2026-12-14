"""Fixes for the independent overfit review of the proof-integrity batch (findings 2..12)."""

from __future__ import annotations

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
