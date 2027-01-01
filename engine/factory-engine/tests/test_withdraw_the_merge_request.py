"""Issue 393: what the engine asked GitHub to merge by itself is taken back when a check is red, a
receipt is missing, the step refuses or the run stops. Only a handoff or a wait leaves it on."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from factory_engine import ledger
from factory_engine.executor import Executor
from factory_engine.fakes import ScriptedPorts
from factory_engine.loader import load_flow
from factory_engine.schema import StepDef
from factory_engine.stepkit.kit import RealShell
from factory_engine.store import GitRefStore
from tests.conftest import M1
from tests.test_auto_merge import GREEN, milestone
from tests.test_executor import plan
from tests.test_publish import Gh, git
from tests.test_stepkit import SHA

RED = [{"name": "ci", "bucket": "fail"}]
RUNNING = {"statusCheckRollup": [{"name": "ci", "status": "IN_PROGRESS"}]}


class Github(Gh):
    """PR 7 with the request on; `off` is the exit of its withdrawal. Nobody merges it."""

    def __init__(self, on: bool = True, off: int = 0, **kw: Any) -> None:
        super().__init__(
            **{"anc": 0, **kw, "view": {"headRefName": "release/x", **kw.get("view", {})}}
        )
        self.on, self.off = on, off

    def run(self, argv: list[str], cwd: Any = None) -> tuple[int, str]:
        if argv[:3] == ["gh", "pr", "merge"]:
            self.calls.append(argv)
            if "--disable-auto" in argv and self.off:
                return self.off, "not allowed"
            self.on = "--auto" in argv
            return 0, ""
        self.view["autoMergeRequest"] = {"mergeMethod": "SQUASH"} if self.on else None
        return super().run(argv, cwd)


@pytest.mark.parametrize(
    ("status", "gh", "extra"),
    [
        ("ci-red", {"checks": RED}, {}),
        ("stale", {"checks": RED, "anc": 1}, {}),
        ("refused", {"checks": GREEN}, {"recs": []}),  # no receipt at all
        ("refused", {"checks": GREEN, "view": {"isDraft": True}}, {}),
        ("refused", {"checks": GREEN, "view": {"headRefOid": "c" * 40}}, {}),  # a later push
        ("held", {"checks": GREEN}, {"shipping": {"hold": True, "base": "main"}, "recs": "armed"}),
        ("waiting", {"checks": [{"name": "ci", "bucket": "pending"}]}, {}),
        ("handoff", {"checks": GREEN}, {}),
    ],
)
def test_the_request_stays_only_for_a_handoff_or_a_wait(
    status: str, gh: dict[str, Any], extra: dict[str, Any]
) -> None:
    sh = Github(**gh)
    if extra.get("recs") == "armed":
        extra = {**extra, "recs": [{"t": "out", "what": "arm PR", "of": ["7", SHA]}]}
    out, _ = milestone(sh, **extra)
    assert out["output"]["status"] == status
    assert sh.on is (status in ("handoff", "waiting"))


def test_a_green_candidate_is_asked_for_again() -> None:
    sh = Github(checks=RED)
    milestone(sh)
    assert not sh.on
    sh.checks = GREEN
    out, _ = milestone(sh)
    assert out["output"]["status"] == "handoff" and sh.on


def test_a_pr_that_only_lacks_a_review_is_not_left_to_merge_by_itself() -> None:
    sh = Github(on=False, checks=GREEN, view={"mergeStateStatus": "BLOCKED"})
    out, _ = milestone(sh)
    assert out["output"]["status"] == "refused" and "required review" in out["output"]["why"]
    assert not any(c[:3] == ["gh", "pr", "merge"] for c in sh.calls)


@pytest.mark.parametrize(
    ("gh", "extra", "first"),
    [
        ({"checks": RED, "off": 1}, {}, "check ci"),
        ({"checks": GREEN, "listed": (1, "HTTP 401")}, {"recs": []}, "gate"),
    ],
)
def test_a_request_that_may_still_be_there_is_said_and_stops_the_run(
    gh: dict[str, Any], extra: dict[str, Any], first: str
) -> None:
    out, _ = milestone(Github(**gh), **extra)
    why = out["output"]["why"]
    assert out["output"]["status"] == "refused" and "it may still merge by itself" in why
    assert first in why  # and why the step stopped in the first place


class Asked(RealShell):
    """Real git; every `gh` call is written down, and PR views say the request is on."""

    def __init__(self, calls: list[str]) -> None:
        self.calls = calls

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        if argv[0] != "gh":
            return super().run(argv, cwd)
        self.calls.append(" ".join(argv[1:]))
        return 0, json.dumps({"autoMergeRequest": {"enabledAt": "now"}})


@pytest.mark.parametrize("how", ["blocked", "crash", "done"])
def test_a_run_that_stops_takes_back_its_own_request(
    tmp_path: Path, defs: dict[str, StepDef], monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "commit", "-q", "--allow-empty", "-m", "i")
    for pr in ("7", "8", "9"):  # 8 is a sibling's, 9 was handed off green
        ledger.add(tmp_path, "x", {"t": "out", "what": "arm PR", "of": [pr, SHA]})
    ledger.add(tmp_path, "x", {"t": "handoff", "pr": "9", "headSha": SHA})
    calls: list[str] = []
    monkeypatch.setattr("factory_engine.end.RealShell", lambda: Asked(calls))
    script: dict[str, list[Any]] = {"build": ["done"], "suites": ["passed"]}
    if how != "crash":  # else nothing is scripted for the next step
        script["security"] = ["unheard-of" if how == "blocked" else "passed"]
    if how == "done":
        script |= {"gate": ["passed"], "verify": ["passed"], "ship": ["local"]}
    store = GitRefStore(tmp_path, "x/M1")
    flow = load_flow(M1 / "flows" / "milestone.yaml")
    ex = Executor(flow, defs, store, ScriptedPorts(script).ports, run_id="x/M1")
    ex.start({**plan(risky=True), "change": {"slug": "x"}})
    store.update(
        lambda r: r.data.update(
            {"handoff": {"output": {"status": "waiting", "pr": "7"}},
             "was": {"output": {"status": "handoff", "pr": "9"}}}
        )
    )  # fmt: skip
    if how == "crash":
        with pytest.raises(Exception):  # noqa: B017
            ex.run()
    else:
        assert ex.run().status == ("done" if how == "done" else "blocked")
    took = [c for c in calls if "--disable-auto" in c]
    assert took == ([] if how == "done" else ["pr merge 7 --disable-auto"])
