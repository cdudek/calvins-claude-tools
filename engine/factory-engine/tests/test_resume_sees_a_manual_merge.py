"""Issue 407: a milestone stopped after its PR was opened, and a person merged that PR at exactly the
checked version. A resume asks GitHub first and ends the milestone; no test runs again."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from factory_engine import cli_owner, ledger
from factory_engine.context import RunContext
from factory_engine.executor import Executor
from factory_engine.fakes import ScriptedPorts
from factory_engine.loader import SHIPPED, load_merged
from factory_engine.portset import PortSet, make_subflow
from factory_engine.record import RunRecord
from factory_engine.stepkit import publish
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.kit import RealShell
from factory_engine.store import GitRefStore
from factory_engine.trackers import TrackerConfig
from tests.test_flows import DEFS
from tests.test_milestone_fix_round import PLAN
from tests.test_publish import git, milestone_repo, real_kit
from tests.test_stepkit import full_ledger, release_doc

ROWS = {"t": "out", "what": "push", "state": "ended", "rc": 0}


class Merged(RealShell):
    """Real git; GitHub says PR 7 is merged with `head`, or gives no answer."""

    def __init__(self, head: str, asked: list[str]) -> None:
        self.head, self.asked = head, asked

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        if argv[0] != "gh":
            return super().run(argv, cwd)
        self.asked.append(" ".join(argv[1:3]))
        if not self.head:
            return 1, "HTTP 401"
        if argv[2] == "list":
            return 0, json.dumps([{"number": 7, "headRefOid": self.head}] * ("merged" in argv))
        return 0, json.dumps({"state": "MERGED", "headRefOid": self.head, "baseRefName": "main",
                              "url": "https://x/pull/7", "mergeCommit": {"oid": "m" * 40}})  # fmt: skip


def commit(repo: Path, name: str = "") -> str:
    if name:
        (repo / name).write_text("more\n")
        git(repo, "add", name)
    git(repo, "commit", "-q", "--allow-empty", "-m", name or "empty")
    return git(repo, "rev-parse", "HEAD")


def resume(
    repo: Path, monkeypatch: pytest.MonkeyPatch, head: str, by: str, at: str, **out: Any
) -> Any:
    """The steps one resume runs, the record it ends with and what GitHub was asked."""
    asked: list[str] = []
    monkeypatch.setattr("factory_engine.portset.RealShell", lambda: Merged(head, asked))
    ports = ScriptedPorts({
        "refresh": ["clean"], "fix-ci": ["done"], "checks": ["clear"], "suites": ["unheard-of"],
        "handoff": ["handoff"],
    })  # fmt: skip
    monkeypatch.setattr(PortSet, "real", staticmethod(lambda *a, **k: ports.ports))
    store = GitRefStore(repo, "r/M1")
    flow = load_merged(SHIPPED / "flows" / "milestone.yaml")[0]
    Executor(flow, DEFS, store, ScriptedPorts({}).ports, run_id="r/M1").start(PLAN)

    def stopped(r: RunRecord) -> None:
        r.status, r.reason, r.current = "blocked", f"`{at}` stopped", at
        r.visits = {"build": 1, "risk": 1, "suites": 1, "handoff": 40, "fix-ci": 2}
        r.outcomes = {"build": "done", "handoff": "ci-red"}
        r.data = {"build": {"output": {"milestone": PLAN["milestone"]}},
                  "handoff": {"output": {"status": "ci-red", "pr": "7", **out}}}  # fmt: skip

    store.update(stopped)
    if by == "parent":
        make_subflow(RunContext(repo=repo, run_id="r"), DEFS)("milestone", PLAN, "M1", repo)
    else:
        cli_owner.cmd_resume(
            repo, "r/M1", defs=DEFS, tracker=None, cfg=TrackerConfig(), worktree=repo
        )
    return [c.step for c in ports.agent_calls()], store.load(), asked


@pytest.mark.parametrize("by", ["parent", "hand"])
@pytest.mark.parametrize("at", ["fix-ci", "handoff"])
def test_a_merge_at_the_checked_version_ends_the_milestone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, by: str, at: str
) -> None:
    repo, _ = milestone_repo(tmp_path)
    head = git(repo, "rev-parse", "HEAD")
    ledger.add(repo, "chg", {**ROWS, "of": ["release/chg", head]})
    steps, rec, asked = resume(repo, monkeypatch, head, by, at)
    assert steps == ["handoff"] and rec.status == "done"
    assert asked == ["pr list"]  # once


@pytest.mark.parametrize(
    "case", ["more on top", "own fix", "never pushed", "no answer", "no receipts"]
)
def test_any_other_merge_is_tested_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    repo, _ = milestone_repo(tmp_path)
    head = git(repo, "rev-parse", "HEAD")
    if case != "never pushed":
        ledger.add(repo, "chg", {**ROWS, "of": ["release/chg", head]})
    if case == "more on top":  # somebody pushed to the PR, then merged it
        git(repo, "checkout", "-q", "--detach")
        merged = commit(repo, "extra.txt")
        git(repo, "checkout", "-q", "milestone/x-M1")
        git(repo, "branch", "-q", "theirs", merged)
        head = merged
    if case == "own fix":  # the checkout went on after the push
        commit(repo, "fix.txt")
    # the PR step refused it before: going there again would stop at the same place for ever
    out = {"status": "refused", "missing": ["gate M1"]} if case == "no receipts" else {}
    gone = "" if case == "no answer" else head
    steps, rec, _ = resume(repo, monkeypatch, gone, "parent", "fix-ci", **out)
    assert "suites" in steps and "handoff" not in steps and rec.status != "done"


def test_the_step_it_goes_to_records_the_merge(tmp_path: Path) -> None:
    repo, _ = milestone_repo(tmp_path)
    head = git(repo, "rev-parse", "HEAD")
    leg = FakeChange(recs=full_ledger(), holdout="d1")
    doc = release_doc(scope="milestone", shipping={"spend": "release-pr", "base": "main"})
    out = publish.release_pr_run(doc, real_kit(repo, leg, Merged(head, [])))["output"]
    assert out["status"] == "handoff" and out["merged"] is True
    assert {"t": "merged", "pr": "7", "headSha": head, "M": "M1"}.items() <= leg.recs[-1].items()


def test_receipts_that_no_longer_hold_are_not_recorded_as_merged(tmp_path: Path) -> None:
    repo, _ = milestone_repo(tmp_path)
    head = git(repo, "rev-parse", "HEAD")
    leg = FakeChange(recs=[], holdout="d1")
    doc = release_doc(scope="milestone", shipping={"spend": "release-pr", "base": "main"})
    out = publish.release_pr_run(doc, real_kit(repo, leg, Merged(head, [])))["output"]
    assert out["status"] == "refused" and not leg.recs


def test_the_engines_own_commit_around_the_candidate_counts_as_the_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After an earlier milestone's squash merge the engine pushes the candidate inside a merge of
    its own, with the same files."""
    repo, _ = milestone_repo(tmp_path)
    fold = git(repo, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-p", "main", "-m", "fold")
    ledger.add(repo, "chg", {**ROWS, "of": ["release/chg", fold]})
    steps, rec, _ = resume(repo, monkeypatch, fold, "parent", "fix-ci")
    assert steps == ["handoff"] and rec.status == "done"
