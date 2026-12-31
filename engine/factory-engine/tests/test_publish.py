"""integrate, update and release-pr, native (port batch P5): real git for the refs, a scripted
gh for the PR. Ported from the 1.x `test_task_step.py` integrate cases and the release-merge
cases the engine reads (handoff, stale, waiting, ci-red, refused)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from factory_engine import integrate
from factory_engine.stepkit import publish, simple
from factory_engine.stepkit.fake import FakeChange, FakeShell, FakeTasks
from factory_engine.stepkit.kit import Kit, RealShell
from tests.test_stepkit import (
    SHA,
    doc,
    full_ledger,
    full_release_ledger,
    kit,
    release_doc,
)

SHIP = {"integration": "integ", "base": "main"}


def git(cwd: Path, *args: str) -> str:
    p = subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return p.stdout.strip()


def real_kit(repo: Path, leg: FakeChange, shell: Any = None) -> Kit:
    return Kit(change=leg, cwd=repo, shell=shell or RealShell(), now=lambda: 1000.0)


def milestone_repo(tmp_path: Path) -> tuple[Path, str]:
    """A repo on a milestone branch one commit past its recorded target."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("a\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-qb", "milestone/x-M1")
    (repo / "b.txt").write_text("b\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "work")
    state = repo / ".factory" / "state"
    state.mkdir(parents=True)
    (state / "M1.json").write_text(json.dumps({"target": base}))
    return repo, base


def run_integrate(
    repo: Path, leg: FakeChange, ship: dict[str, Any] | None = None, shell: RealShell | None = None
) -> str:
    """With the record that this candidate is checked against the target the state file names."""
    state = repo / ".factory/state/M1.json"
    target = json.loads(state.read_text())["target"] if state.exists() else ""
    for r in leg.recs:
        if r["t"] == "gate":
            r["target"] = target
    d = doc(shipping=SHIP if ship is None else ship)
    kit = real_kit(repo, leg, shell) if shell else real_kit(repo, leg)
    return str(publish.integrate_run(d, kit)["output"]["status"])


# ---- integrate: the compare-and-swap ----


def test_integrate_advances_the_local_ref_and_records_merged(tmp_path: Path) -> None:
    repo, base = milestone_repo(tmp_path)
    leg = FakeChange(recs=full_ledger(), holdout="d1")
    assert run_integrate(repo, leg) == "merged"
    head = git(repo, "rev-parse", "HEAD")
    assert git(repo, "rev-parse", integrate.local_ref("x")) == head
    assert leg.recs[-1] == {"t": "merged", "kind": "milestone", "M": "M1", "sha": head}


def test_integrate_without_an_integration_branch_is_refused(tmp_path: Path) -> None:
    repo, _ = milestone_repo(tmp_path)
    leg = FakeChange(recs=full_ledger(), holdout="d1")
    assert run_integrate(repo, leg, ship={"base": "main"}) == "refused"
    assert not leg.recs[len(full_ledger()) :]


def test_integrate_refuses_a_head_that_does_not_descend_from_the_target(tmp_path: Path) -> None:
    repo, _ = milestone_repo(tmp_path)
    (repo / ".factory/state/M1.json").write_text(json.dumps({"target": "f" * 40}))
    assert run_integrate(repo, FakeChange(recs=full_ledger(), holdout="d1")) == "refused"
    (repo / ".factory/state/M1.json").unlink()  # no recorded target at all
    assert run_integrate(repo, FakeChange(recs=full_ledger(), holdout="d1")) == "refused"


def test_a_tip_that_moved_since_the_cut_is_moved_and_the_ref_stays(tmp_path: Path) -> None:
    repo, base = milestone_repo(tmp_path)
    git(repo, "checkout", "-q", "main")
    git(repo, "commit", "-q", "--allow-empty", "-m", "other milestone")
    other = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "milestone/x-M1")
    git(repo, "update-ref", integrate.local_ref("x"), other)
    leg = FakeChange(recs=full_ledger(), holdout="d1")
    assert run_integrate(repo, leg) == "moved"
    assert git(repo, "rev-parse", integrate.local_ref("x")) == other


def test_a_lost_compare_and_swap_is_moved_not_merged(tmp_path: Path) -> None:
    repo, _ = milestone_repo(tmp_path)

    class Racy(RealShell):
        def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
            if argv[:2] == ["git", "update-ref"] and len(argv) == 5 and argv[3] != "0" * 40:
                return 1, "cannot lock ref"  # the second update-ref is the swap
            return super().run(argv, cwd)

    leg = FakeChange(recs=full_ledger(), holdout="d1")
    assert run_integrate(repo, leg, shell=Racy()) == "moved"
    assert len(leg.recs) == len(full_ledger())


def test_integrating_again_after_a_spec_only_commit_advances_its_own_head(tmp_path: Path) -> None:
    repo, _ = milestone_repo(tmp_path)
    leg = FakeChange(recs=full_ledger(), holdout="d1")
    assert run_integrate(repo, leg) == "merged"
    git(repo, "commit", "-q", "--allow-empty", "-m", "delta applied")
    assert run_integrate(repo, leg) == "merged"
    assert git(repo, "rev-parse", integrate.local_ref("x")) == git(repo, "rev-parse", "HEAD")


# ---- update: merge the tip into the milestone branch ----


def update_repos(tmp_path: Path) -> tuple[Path, Path]:
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", "-q", str(origin), str(seed)], check=True, capture_output=True)
    (seed / "app.py").write_text("x = 1\n")
    (seed / ".factory").mkdir()
    (seed / ".factory/g.txt").write_text("old\n")
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", "base")
    git(seed, "push", "-q", "origin", "HEAD:refs/heads/main", "HEAD:refs/heads/integ")
    work = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True, capture_output=True)
    git(work, "checkout", "-qb", "milestone/x-M1", "origin/integ")
    return seed, work


def advance(seed: Path, name: str, text: str) -> None:
    (seed / name).write_text(text)
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", f"tip {name}")
    git(seed, "push", "-q", "origin", "HEAD:refs/heads/integ")


def test_update_merges_the_moved_tip_and_is_a_noop_when_current(tmp_path: Path) -> None:
    seed, work = update_repos(tmp_path)
    k = real_kit(work, FakeChange())
    assert integrate.update(k, SHIP, "x", "plan.md")[0] is True
    advance(seed, "new.py", "n\n")
    ok, text = integrate.update(k, SHIP, "x", "plan.md")
    assert ok and (work / "new.py").exists() and "now contains" in text
    assert "already contains" in integrate.update(k, SHIP, "x", "plan.md")[1]


def test_update_prefers_the_local_integration_ref_once_it_exists(tmp_path: Path) -> None:
    _, work = update_repos(tmp_path)
    k = real_kit(work, FakeChange())
    assert integrate.tip_ref(k, SHIP, "x") == "refs/remotes/origin/integ"
    git(work, "update-ref", integrate.local_ref("x"), "HEAD")
    assert integrate.tip_ref(k, SHIP, "x") == integrate.local_ref("x")


def test_update_takes_the_incoming_run_files_and_leaves_other_conflicts_open(
    tmp_path: Path,
) -> None:
    seed, work = update_repos(tmp_path)
    (work / ".factory/g.txt").write_text("mine\n")
    git(work, "commit", "-qam", "mine")
    advance(seed, ".factory/g.txt", "theirs\n")
    k = real_kit(work, FakeChange())
    assert integrate.update(k, SHIP, "x", "plan.md")[0] is True
    assert (work / ".factory/g.txt").read_text() == "theirs\n"
    (work / "app.py").write_text("x = 2\n")
    git(work, "commit", "-qam", "app mine")
    advance(seed, "app.py", "x = 3\n")
    ok, text = integrate.update(k, SHIP, "x", "plan.md")
    assert not ok and "app.py" in text
    git(work, "rev-parse", "-q", "--verify", "MERGE_HEAD")  # left in progress for a builder


def test_refresh_is_update_then_target_without_the_1x_update(tmp_path: Path) -> None:
    seed, work = update_repos(tmp_path)
    advance(seed, "new.py", "n\n")
    leg, tasks = FakeChange(), FakeTasks()
    k = real_kit(work, leg)
    k.fake_tasks = tasks
    out = simple.refresh_run(doc(shipping=SHIP), k)["output"]
    assert out["status"] == "clean" and tasks.cmds() == ["target"]


def test_refresh_reports_an_update_conflict(tmp_path: Path) -> None:
    seed, work = update_repos(tmp_path)
    (work / "app.py").write_text("x = 2\n")
    git(work, "commit", "-qam", "mine")
    advance(seed, "app.py", "x = 3\n")
    leg = FakeChange()
    out = simple.refresh_run(doc(shipping=SHIP), real_kit(work, leg))["output"]
    assert out["status"] == "conflict" and out["conflicted"] == ["app.py"]


# ---- release-pr: gh scripted, the engine writes the records ----

VIEW: dict[str, Any] = {
    "number": 7, "url": "https://x/pull/7", "state": "OPEN", "headRefOid": SHA,
    "headRefName": "integ", "baseRefName": "main", "baseRefOid": "b" * 40,
    "mergeStateStatus": "CLEAN", "mergeCommit": None, "isDraft": False,
}  # fmt: skip


class Gh(FakeShell):
    """git answers HEAD and the integration ref as SHA; gh answers from `view`, `checks`."""

    def __init__(self, view: dict[str, Any] | None = None, checks: Any = None, **r: Any) -> None:
        super().__init__()
        self.view = {**VIEW, **(view or {})}
        self.checks = [] if checks is None else checks
        self.listed = r.get("listed", (0, "7\n"))
        self.create = r.get("create", (1, "unexpected create"))
        self.merged = r.get("merged", (0, "[]"))
        self.same = r.get("same", 1)  # exit of `git diff --quiet base head`: 1 = differs
        self.anc = r.get("anc", 1)  # exit of `git merge-base --is-ancestor`

    def run(self, argv: list[str], cwd: Any = None) -> tuple[int, str]:
        self.calls.append(argv)
        if argv[:3] == ["gh", "pr", "list"]:
            return self.merged if "merged" in argv else self.listed
        if argv[:3] == ["git", "diff", "--quiet"]:
            return self.same, ""
        if argv[:2] == ["git", "merge-base"]:
            return self.anc, ""
        if argv[:3] == ["gh", "pr", "create"]:
            return self.create
        if argv[:3] == ["gh", "pr", "view"]:
            return 0, json.dumps(self.view) + "\nhint: noise"
        if argv[:3] == ["gh", "pr", "checks"]:
            if isinstance(self.checks, str):
                return 1, self.checks
            return 1, json.dumps(self.checks)  # gh exits non-zero for red or pending rows
        if argv[:2] == ["git", "rev-parse"]:
            return 0, SHA
        return 0, ""


def ship_it(sh: Gh, recs: list[dict[str, Any]] | None = None, **extra: Any) -> tuple[Any, Any]:
    leg = FakeChange(recs=recs if recs is not None else full_release_ledger(), holdout="d1")
    return publish.release_pr_run(release_doc(**extra), kit(leg, sh)), leg


def test_a_green_pr_at_the_candidate_is_a_handoff_the_engine_records() -> None:
    out, leg = ship_it(Gh(checks=[{"name": "ci", "bucket": "pass"}]))
    assert out["output"] == {
        "status": "handoff", "pr": "7", "url": "https://x/pull/7", "verifiedHead": SHA,
    }  # fmt: skip
    rec = leg.recs[-1]
    assert rec["t"] == "handoff" and rec["pr"] == "7" and rec["headSha"] == SHA
    assert rec["baseOid"] == "b" * 40 and rec["final"] is True


def test_defect_55_the_handoff_needs_no_text_line() -> None:
    # nothing parses stdout for HANDOFF any more: the PR state alone ends the run as `handoff`
    out, _ = ship_it(Gh(checks="no required checks reported on the branch"))
    assert out["output"]["status"] == "handoff"


def test_the_same_handoff_is_recorded_once() -> None:
    sh = Gh(checks=[{"name": "ci", "bucket": "pass"}])
    out, leg = ship_it(sh)
    again = publish.release_pr_run(release_doc(), kit(leg, sh))
    assert again["output"]["status"] == "handoff"
    assert [r["t"] for r in leg.recs].count("handoff") == 1


def test_defect_39_the_release_pr_comes_from_the_integration_branch() -> None:
    sh = Gh(checks=[])
    ship_it(sh)
    pushed = next(c for c in sh.calls if c[:2] == ["git", "push"])
    assert pushed[3] == f"{SHA}:refs/heads/integ"  # the verified commit, whatever the ref says
    listed = next(c for c in sh.calls if c[:3] == ["gh", "pr", "list"])
    assert listed[listed.index("--head") + 1] == "integ"
    bad, _ = ship_it(Gh(view={"headRefName": "release/x"}))  # a PR from any other branch
    assert bad["output"]["status"] == "refused"


def test_defect_64_an_open_pr_is_reused_never_created_twice() -> None:
    sh = Gh(listed=(0, "7\nhint: if you need to wait, use gh event listen\n"), checks=[])
    out, _ = ship_it(sh)
    assert out["output"]["status"] == "handoff"
    assert not [c for c in sh.calls if c[:3] == ["gh", "pr", "create"]]
    raced = Gh(listed=(0, ""), create=(1, "already exists:\nhttps://github.com/o/r/pull/7\n"))
    out, _ = ship_it(raced)
    assert out["output"]["pr"] == "7"


def test_a_pr_that_is_behind_or_conflicts_is_stale() -> None:
    behind = Gh(view={"mergeStateStatus": "BEHIND"})
    out, _ = ship_it(behind)
    assert out["output"]["status"] == "stale"
    assert not any(c[:3] == ["gh", "pr", "update-branch"] for c in behind.calls)  # never a rebase
    dirty, _ = ship_it(Gh(view={"mergeStateStatus": "DIRTY"}))
    assert dirty["output"]["status"] == "stale" and "pending" not in dirty


def test_a_dirty_pr_whose_candidate_holds_the_base_tip_waits_for_github_not_a_merge_loop() -> None:
    for state in ("DIRTY", "BEHIND"):
        out, leg = ship_it(Gh(view={"mergeStateStatus": state}, anc=0))
        assert out["output"]["status"] == "waiting" and out["pending"]["id"] == "ci-7", state
        assert not [r for r in leg.recs if r["t"] == "handoff"]


def test_pending_unreadable_and_unknown_checks_wait_with_a_job() -> None:
    for sh in (
        Gh(checks=[{"name": "ci", "bucket": "pending"}]),
        Gh(checks="boom"),  # unknown is never green
        Gh(view={"mergeStateStatus": "UNKNOWN"}),
    ):
        out, leg = ship_it(sh)
        assert out["output"]["status"] == "waiting" and out["pending"]["id"] == "ci-7"
        assert out["pending"]["deadline"] == 1000.0 + publish.CI_WAIT
        assert not [r for r in leg.recs if r["t"] == "handoff"]


def test_a_red_required_check_is_ci_red_and_no_handoff() -> None:
    out, leg = ship_it(Gh(checks=[{"name": "lint", "bucket": "fail"}], anc=0))
    assert out["output"]["status"] == "ci-red" and "lint" in out["log"]
    assert not [r for r in leg.recs if r["t"] == "handoff"]


def test_a_red_check_on_a_candidate_without_the_base_tip_merges_the_base_first() -> None:
    # heapthat #307: BLOCKED with a red `ci` after the fix landed on main as #308; a builder
    # could not fix it inside the change, so the flow merges the base instead
    out, leg = ship_it(
        Gh(view={"mergeStateStatus": "BLOCKED"}, checks=[{"name": "ci", "bucket": "fail"}])
    )
    assert out["output"]["status"] == "stale" and "main moved" in out["log"]
    assert not [r for r in leg.recs if r["t"] == "handoff"]
    unknown, _ = ship_it(Gh(checks=[{"name": "ci", "bucket": "fail"}], anc=128))
    assert unknown["output"]["status"] == "ci-red"


def facts(leg: Any) -> list[dict[str, Any]]:
    return [r for r in leg.recs if r["t"] != "out"]


def test_the_pr_is_refused_when_it_is_not_the_candidate_or_not_mergeable() -> None:
    for view in (
        {"headRefOid": "c" * 40},  # not the verified head
        {"baseRefName": "dev"},
        {"isDraft": True},
        {"mergeStateStatus": "BLOCKED"},
        {"state": "CLOSED"},
    ):
        out, leg = ship_it(Gh(view=view, checks=[]))
        assert out["output"]["status"] == "refused", view
        assert facts(leg) == full_release_ledger(), view  # nothing recorded but the push itself


def test_a_pr_the_owner_already_merged_is_recorded_as_merged() -> None:
    view = {"state": "MERGED", "mergeCommit": {"oid": "d" * 40}}
    out, leg = ship_it(Gh(view=view))
    assert out["output"]["status"] == "handoff" and out["output"]["merged"] is True
    rec = leg.recs[-1]
    assert rec["t"] == "merged" and rec["kind"] == "release" and rec["mergeSha"] == "d" * 40
    other, _ = ship_it(Gh(view={**view, "baseRefName": "dev"}))
    assert other["output"]["status"] == "refused"


def test_a_milestone_pr_is_scoped_and_records_its_milestone() -> None:
    ship = {"spend": "release-pr", "base": "main"}
    sh = Gh(view={"headRefName": "release/x"}, checks=[])
    out, leg = ship_it(sh, scope="milestone", shipping=ship)
    assert out["output"]["status"] == "handoff"
    assert leg.recs[-1]["M"] == "M1" and leg.recs[-1]["final"] is False


def test_release_pr_publishes_the_verified_candidate_not_a_stale_integration_ref() -> None:
    new, old = "b" * 40, "a" * 40

    class Sh(Gh):
        def __init__(self, ancestor: int = 0) -> None:
            super().__init__(view={"headRefOid": new}, checks=[])
            self.ancestor = ancestor

        def run(self, argv: list[str], cwd: Any = None) -> tuple[int, str]:
            if argv[:2] == ["git", "rev-parse"]:
                self.calls.append(argv)
                return 0, new if argv[2] == "HEAD" else old
            if argv[:2] == ["git", "merge-base"]:
                self.calls.append(argv)
                return self.ancestor, ""
            return super().run(argv, cwd)

    sh = Sh()
    leg = FakeChange(recs=full_release_ledger(), holdout="d1")
    assert publish.release_pr_run(release_doc(), kit(leg, sh))["output"]["status"] == "handoff"
    bump = ["git", "update-ref", "refs/factory/x/integration", new, old]
    assert bump in sh.calls
    assert sh.calls.index(bump) < next(
        i for i, c in enumerate(sh.calls) if c[:2] == ["git", "push"]
    )
    diverged = Sh(ancestor=1)
    out = publish.release_pr_run(release_doc(), kit(leg, diverged))["output"]
    assert out["status"] == "refused" and "not the verified candidate" in out["why"]
    assert not [c for c in diverged.calls if c[:2] == ["git", "push"]]


def test_a_merged_pr_with_the_same_head_is_done_and_opens_no_new_pr() -> None:
    merged = json.dumps([{"number": 179, "headRefOid": SHA}])
    view = {"state": "MERGED", "mergeCommit": {"oid": "d" * 40}}
    sh = Gh(view=view, merged=(0, merged), listed=(0, ""))
    out, leg = ship_it(sh)
    assert out["output"]["status"] == "handoff" and out["output"]["merged"] is True
    rec = leg.recs[-1]
    assert rec["t"] == "merged" and rec["kind"] == "release" and rec["pr"] == "179"
    assert rec["mergeSha"] == "d" * 40 and rec["headSha"] == SHA
    assert not [c for c in sh.calls if c[:3] == ["gh", "pr", "create"] or c[:2] == ["git", "push"]]


def test_a_merged_pr_with_an_older_head_does_not_count() -> None:
    merged = json.dumps([{"number": 179, "headRefOid": "c" * 40}])
    out, _ = ship_it(Gh(merged=(0, merged), checks=[]))
    assert out["output"]["pr"] == "7" and out["output"]["status"] == "handoff"


def test_nothing_ahead_of_the_base_opens_no_pr() -> None:
    sh = Gh(listed=(0, ""), same=0)
    out, _ = ship_it(sh)
    assert out["output"]["status"] == "refused" and "no changes against" in out["log"]
    assert not [c for c in sh.calls if c[:3] == ["gh", "pr", "create"]]


def test_the_base_merged_back_into_a_merged_head_is_still_done() -> None:
    old = "e" * 40  # PR 179's merged head; the candidate is a merge of the base into it
    merged = json.dumps([{"number": 179, "headRefOid": old}])
    view = {"state": "MERGED", "mergeCommit": {"oid": "d" * 40}, "headRefOid": old}
    sh = Gh(view=view, merged=(0, merged), listed=(0, ""), same=0, anc=0)
    out, leg = ship_it(sh)
    assert out["output"]["status"] == "handoff" and out["output"]["merged"] is True
    rec = leg.recs[-1]
    assert rec["t"] == "merged" and rec["pr"] == "179" and rec["headSha"] == old
    assert not [c for c in sh.calls if c[:3] == ["gh", "pr", "create"] or c[:2] == ["git", "push"]]
    # a head that differs from the base is not shipped by that merge
    class Newer(Gh):  # the candidate came after the merged head, which does not hold it
        def run(self, argv: list[str], cwd: Any = None) -> tuple[int, str]:
            rc, out = super().run(argv, cwd)
            return (1, "") if argv[3:] == [SHA, old] else (rc, out)

    out, _ = ship_it(Newer(merged=(0, merged), same=1, anc=0, checks=[]))
    assert out["output"]["pr"] == "7"


def test_a_blocked_pr_waits_while_a_required_check_has_not_reported_yet() -> None:
    # heapthat #307: `ci` runs after `changes`, so `gh pr checks --required` saw none and the
    # BLOCKED state was read as a missing review
    running = [{"name": "changes", "status": "IN_PROGRESS"}]
    view = {"mergeStateStatus": "BLOCKED", "statusCheckRollup": running}
    out, leg = ship_it(Gh(view=view, checks="no required checks reported on the branch"))
    assert out["output"]["status"] == "waiting"
    assert facts(leg) == full_release_ledger()
    done = {**view, "statusCheckRollup": [{"name": "changes", "status": "COMPLETED"}]}
    out, _ = ship_it(Gh(view=done, checks="no required checks reported on the branch"))
    assert out["output"]["status"] == "refused"


# ---- release-pr: a release branch left on origin by a shipped milestone ----

OLD, MERGE = "r" * 40, "m" * 40
NFF = "! [rejected] HEAD -> release (non-fast-forward)"


class Rejecting(Gh):
    """The first push is rejected as non-fast-forward; origin's branch is at OLD."""

    def __init__(self, shipped: bool, **kw: Any) -> None:
        super().__init__(view={"headRefOid": MERGE if shipped else SHA}, **kw)
        self.shipped = shipped
        self.pushed: list[str] = []

    def run(self, argv: list[str], cwd: Any = None) -> tuple[int, str]:
        if argv[:2] == ["git", "push"]:
            self.calls.append(argv)
            self.pushed.append(argv[-1].split(":")[0])
            return (1, NFF) if len(self.pushed) == 1 else (0, "")
        if argv[:3] == ["git", "merge-tree", "--write-tree"]:
            self.calls.append(argv)
            return (0, SHA + "\n") if self.shipped and argv[-1] == OLD else (1, "CONFLICT")
        if argv[:2] == ["git", "rev-parse"] and argv[-1] == "FETCH_HEAD":
            return 0, OLD
        if "commit-tree" in argv:
            self.calls.append(argv)
            return 0, MERGE + "\n"
        return super().run(argv, cwd)


def test_a_rejected_push_merges_a_remote_head_that_already_shipped() -> None:
    sh = Rejecting(shipped=True, checks=[{"name": "ci", "bucket": "pass"}])
    out, _ = ship_it(sh)
    assert out["output"]["status"] == "handoff" and out["output"]["verifiedHead"] == MERGE
    assert sh.pushed == [SHA, MERGE]
    tree = next(c for c in sh.calls if "commit-tree" in c)
    assert tree[tree.index("commit-tree") + 1] == f"{SHA}^{{tree}}"  # the candidate's own tree
    assert ["-p", SHA, "-p", OLD] == tree[tree.index("-p") :][:4]


def test_a_rejected_push_with_unshipped_remote_work_still_refuses() -> None:
    sh = Rejecting(shipped=False)
    out, _ = ship_it(sh)
    assert out["output"]["status"] == "refused" and OLD[:7] in out["output"]["why"]
    assert sh.pushed == [SHA] and not any("commit-tree" in c for c in sh.calls)


def shipped_repos(tmp_path: Path) -> tuple[Path, Kit]:
    """origin with main; a clone `work` to build remote heads in. `branch` is origin's release."""
    _, work = update_repos(tmp_path)
    k = real_kit(work, FakeChange(), NoGh())
    return work, k


class NoGh(RealShell):
    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        return (1, "") if argv[0] == "gh" else super().run(argv, cwd)  # no merged PR on record


def release_at(work: Path, sha: str) -> None:
    git(work, "push", "-qf", "origin", f"{sha}:refs/heads/release")


def test_a_remote_equal_to_an_older_base_counts_as_shipped_after_the_base_moves(
    tmp_path: Path,
) -> None:
    # the real case: the remote head is a merge of an old main into a squash-merged release head
    work, k = shipped_repos(tmp_path)
    old_main = git(work, "rev-parse", "origin/main")
    git(work, "checkout", "-q", "-b", "rel", "origin/main")
    (work / "f.py").write_text("a\n")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "work")
    git(work, "checkout", "-q", "-b", "squashed", old_main)
    git(work, "commit", "-q", "--allow-empty", "-m", "squash of work")
    git(work, "merge", "-q", "--no-edit", "-s", "ours", "rel")  # same tree as old_main + work
    git(work, "checkout", "-q", "--detach", old_main)
    head = git(work, "commit-tree", f"{old_main}^{{tree}}", "-p", "rel", "-p", old_main, "-m", "m")
    release_at(work, head)
    (work / "later.py").write_text("later\n")  # main moves on: its tree differs from the remote's
    git(work, "add", "-A")
    git(work, "commit", "-qm", "later")
    git(work, "update-ref", "refs/heads/newmain", "HEAD")
    assert publish.shipped_remote(k, "release", "main", "refs/heads/newmain") == (head, "")


def test_a_remote_whose_commits_were_squash_merged_counts_as_shipped(tmp_path: Path) -> None:
    work, k = shipped_repos(tmp_path)
    fork = git(work, "rev-parse", "origin/main")
    git(work, "checkout", "-q", "-b", "rel", fork)
    (work / "f.py").write_text("a\n")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "w1")
    (work / "f.py").write_text("a\nb\n")
    git(work, "commit", "-qam", "w2")
    head = git(work, "rev-parse", "HEAD")
    release_at(work, head)
    git(work, "checkout", "-q", "-b", "sq", fork)  # main takes the same change as one squash commit
    (work / "f.py").write_text("a\nb\n")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "squash")
    (work / "later.py").write_text("later\n")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "later")
    assert publish.shipped_remote(k, "release", "main", "refs/heads/sq") == (head, "")


def test_a_remote_with_a_genuinely_new_change_still_refuses(tmp_path: Path) -> None:
    work, k = shipped_repos(tmp_path)
    git(work, "checkout", "-q", "-b", "rel", "origin/main")
    (work / "new.py").write_text("unshipped\n")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "unshipped")
    release_at(work, git(work, "rev-parse", "HEAD"))
    git(work, "checkout", "-q", "-b", "other", "origin/main")
    (work / "later.py").write_text("later\n")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "later")
    old, why = publish.shipped_remote(k, "release", "main", "refs/heads/other")
    assert old == "" and "has not shipped" in why


def folded(tmp_path: Path, second: str) -> tuple[Path, Kit, str, str]:
    """M1 (`rel`) shipped as a squash. M2's candidate was folded with `second` and pushed, then a fix
    round moved it on. Returns the fold on origin and the fixed candidate."""
    work, k = shipped_repos(tmp_path)

    def commit(name: str) -> str:
        (work / name).write_text(name)
        git(work, "add", "-A")
        git(work, "commit", "-qm", name)
        return git(work, "rev-parse", "HEAD")

    fork = git(work, "rev-parse", "origin/main")
    git(work, "checkout", "-q", "-b", "rel", fork)
    commit("m1.py")
    git(work, "checkout", "-q", "-b", "foreign", fork)
    commit("foreign.py")
    git(work, "checkout", "-q", "-b", "sq", fork)  # the base takes M1 as one squash commit
    commit("m1.py")
    git(work, "commit", "-q", "--amend", "-m", "squash of m1")
    git(work, "checkout", "-q", "-b", "cand")
    first = commit("m2.py")
    fold = git(work, "commit-tree", f"{first}^{{tree}}", "-p", first, "-p", second, "-m", "fold")
    release_at(work, fold)
    return work, k, fold, commit("fix.py")


def test_the_engines_fold_of_an_earlier_candidate_does_not_block_the_fixed_one(
    tmp_path: Path,
) -> None:
    # the real case: M2's PR is open on a fold, the final check asks for a fix, the push is refused
    _, k, fold, fixed = folded(tmp_path, "rel")
    assert publish.shipped_remote(k, "release", "main", "refs/heads/sq", fixed) == (fold, "")


def test_a_fold_that_hides_unshipped_work_still_refuses(tmp_path: Path) -> None:
    _, k, _, fixed = folded(tmp_path, "foreign")
    old, why = publish.shipped_remote(k, "release", "main", "refs/heads/sq", fixed)
    assert old == "" and "has not shipped" in why


def test_a_commit_on_top_of_the_fold_still_refuses(tmp_path: Path) -> None:
    work, k, fold, fixed = folded(tmp_path, "rel")
    git(work, "checkout", "-q", "--detach", fold)
    (work / "by-hand.py").write_text("by hand\n")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "by hand")
    release_at(work, git(work, "rev-parse", "HEAD"))
    old, why = publish.shipped_remote(k, "release", "main", "refs/heads/sq", fixed)
    assert old == "" and "has not shipped" in why


def fold(work: Path, tree: str, *parents: str) -> str:
    args = [x for p in parents for x in ("-p", p)]
    return git(work, "commit-tree", f"{tree}^{{tree}}", *args, "-m", "fold")


def refolded(tmp_path: Path, second: str = "rel", evil: bool = False) -> tuple[Path, Kit, str, str]:
    """The base moved and a fix round followed, twice, with the PR still open: the fold on origin
    has an earlier fold as its other parent. That inner fold joined `second`; `evil` gives it a
    file of its own. Returns the outer fold on origin and the candidate, a merge of a later fix."""
    work, k, _, _ = folded(tmp_path, "rel")  # leaves `cand` checked out on the fixed candidate
    fixed = git(work, "rev-parse", "HEAD")
    first = git(work, "rev-parse", "HEAD~1")
    tree = first
    if evil:
        git(work, "checkout", "-q", "--detach", first)
        (work / "own.py").write_text("own\n")
        git(work, "add", "-A")
        git(work, "commit", "-qm", "own")
        tree = git(work, "rev-parse", "HEAD")
        git(work, "checkout", "-q", "cand")
    outer = fold(work, fixed, fixed, fold(work, tree, first, second))
    release_at(work, outer)
    git(work, "checkout", "-q", "-b", "side", first)
    (work / "later-fix.py").write_text("fix\n")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "later fix")
    git(work, "checkout", "-q", "cand")
    git(work, "merge", "-q", "--no-ff", "--no-edit", "side")
    return work, k, outer, git(work, "rev-parse", "HEAD")


def judge(k: Kit, candidate: str) -> tuple[str, str]:
    return publish.shipped_remote(k, "release", "main", "refs/heads/sq", candidate)


def test_a_fold_of_an_earlier_fold_does_not_block_the_fixed_candidate(tmp_path: Path) -> None:
    work, k, outer, cand = refolded(tmp_path)
    assert judge(k, cand) == (outer, "")
    third = fold(work, cand, cand, outer)  # and a third round, one level deeper
    release_at(work, third)
    git(work, "commit", "-q", "--allow-empty", "-m", "next fix")
    assert judge(k, git(work, "rev-parse", "HEAD")) == (third, "")


@pytest.mark.parametrize(("second", "evil"), [("rel", True), ("foreign", False)])
def test_a_nested_fold_that_hides_unshipped_work_still_refuses(
    tmp_path: Path, second: str, evil: bool
) -> None:
    _, k, _, cand = refolded(tmp_path, second, evil)
    old, why = judge(k, cand)
    assert old == "" and "has not shipped" in why


def test_a_commit_on_top_of_a_nested_fold_still_refuses(tmp_path: Path) -> None:
    work, k, outer, cand = refolded(tmp_path)
    git(work, "checkout", "-q", "--detach", outer)
    (work / "by-hand.py").write_text("by hand\n")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "by hand")
    release_at(work, git(work, "rev-parse", "HEAD"))
    old, why = judge(k, cand)
    assert old == "" and "has not shipped" in why


def test_an_accepted_push_does_not_fetch_or_merge() -> None:
    sh = Gh(checks=[{"name": "ci", "bucket": "pass"}])
    out, _ = ship_it(sh)
    assert out["output"]["status"] == "handoff"
    assert not any(c[:2] == ["git", "fetch"] or "commit-tree" in c for c in sh.calls)


class Revisit(Rejecting):
    """A second handoff visit: origin's branch is the engine's own merge (OLD) of this candidate."""

    def __init__(self, **kw: Any) -> None:
        super().__init__(shipped=False, **kw)
        self.view["headRefOid"] = OLD
        self.anc = 0  # the candidate is an ancestor of OLD
        self.same = 0  # and OLD has the candidate's tree


def test_a_revisit_reuses_the_engines_own_merge_head_with_no_push_and_no_refusal() -> None:
    sh = Revisit(checks=[{"name": "ci", "bucket": "pass"}])
    out, leg = ship_it(sh)
    assert out["output"]["status"] == "handoff" and out["output"]["verifiedHead"] == OLD
    assert leg.recs[-1]["headSha"] == OLD
    assert sh.pushed == [SHA]  # the one rejected try; no merge commit, no second push
    assert not any("commit-tree" in c for c in sh.calls)


def test_a_remote_head_with_another_tree_still_goes_through_the_old_logic() -> None:
    sh = Revisit()
    sh.same = 1  # OLD differs from the candidate: not a copy of it
    out, _ = ship_it(sh)
    assert out["output"]["status"] == "refused" and OLD[:7] in out["output"]["why"]


def test_the_engines_merge_head_of_a_merged_pr_counts_as_shipped(tmp_path: Path) -> None:
    work, _ = shipped_repos(tmp_path)
    main = git(work, "rev-parse", "origin/main")
    git(work, "checkout", "-q", "-b", "cand", main)
    (work / "f.py").write_text("a\n")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "candidate")
    cand = git(work, "rev-parse", "HEAD")
    merge = git(work, "commit-tree", f"{cand}^{{tree}}", "-p", cand, "-p", main, "-m", "m")
    git(work, "checkout", "-q", "-b", "other", main)  # the base moved on: it differs from cand
    (work / "later.py").write_text("later\n")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "later")

    class Listed(RealShell):
        def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
            if argv[:3] == ["gh", "pr", "list"]:
                return 0, json.dumps([{"number": 9, "headRefOid": merge}])
            return super().run(argv, cwd)

    k = real_kit(work, FakeChange(), Listed())
    assert publish.merged_pr(k, "release", "main", cand, "other") == ("9", merge)


def test_a_partial_release_body_lists_only_the_shipped_outcomes_and_names_the_withheld(
    tmp_path: Path,
) -> None:
    change = tmp_path / "changes" / "s"
    change.mkdir(parents=True)
    (change / "intent.md").write_text(
        "## Problem\nslow\n\n## Outcome\n- outcome-1: connect\n- outcome-2: edit\n- outcome-3: save\n"
    )
    (change / "delta.md").write_text(
        "### ADDED Requirements\n- req-1: shall connect [outcome-1]\n"
        "- req-2: shall edit [outcome-2]\n- req-3: shall save [outcome-2] [outcome-3]\n"
    )
    what, _ = publish.what_why(tmp_path, "s", ["req-1"])
    assert what == ["- **Outcome:** connect"]
    assert len(publish.what_why(tmp_path, "s")[0]) == 3  # a full release lists every outcome
    ins = {"withheld": ["req-2", "req-3"], "withheldMilestones": {"M2": "park", "M3": "skipped"}}
    assert publish.withheld_line(ins) == [
        "- **Withheld:** M2 (parked), M3 (skipped): their requirements (req-2, req-3) are not in "
        "this PR and ship with the run that delivers them"
    ]
    assert publish.withheld_line({}) == []


def test_the_engine_never_pushes_to_the_branch_the_pr_merges_into() -> None:
    sh = Gh(checks=[])
    out, _ = ship_it(sh, shipping={**SHIP, "integration": "main"})
    assert out["output"]["status"] == "refused" and "never pushes" in out["log"]
    assert not [c for c in sh.calls if c[:2] == ["git", "push"]]


def test_a_pr_a_person_closed_is_not_opened_again_for_the_same_commit() -> None:
    first = Gh(listed=(0, ""), create=(0, "https://x/pull/7\n"))
    _, leg = ship_it(first)
    assert any(c[:3] == ["gh", "pr", "create"] for c in first.calls)
    late = Gh(view={"state": "CLOSED"}, listed=(0, ""))
    out, _ = ship_it(late, leg.recs)
    assert out["output"]["status"] == "refused" and "CLOSED" in out["output"]["why"]
    assert not any(c[:3] == ["gh", "pr", "create"] for c in late.calls)
