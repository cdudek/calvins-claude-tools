"""A milestone cut with the approved code is measured against that cut, not the bare base."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from factory_engine.context import RunContext
from factory_engine.stepkit import native
from factory_engine.stepkit.kit import RealShell
from factory_engine.stepkit.native import NativeEnv
from factory_engine.tasks import Tasks

SLUG = "2026-12-12-x"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(cwd), *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip


def commit(repo: Path, files: dict[str, str], msg: str) -> str:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", msg)
    return git(repo, "rev-parse", "HEAD")


def pkg(scripts: str, other: int) -> str:
    return json.dumps({"scripts": {"a": scripts}, "other": other}, indent=2) + "\n"


class World:
    """main and the approved commit both changed package.json (different lines)."""

    def __init__(self, tmp: Path) -> None:
        origin = tmp / "origin.git"
        git(tmp, "init", "-q", "--bare", "-b", "main", str(origin))
        self.repo = tmp / "main"
        git(tmp, "clone", "-q", str(origin), str(self.repo))
        git(self.repo, "checkout", "-q", "-b", "main")
        commit(self.repo, {"package.json": pkg("1", 0), "src/a.ts": "a\n"}, "base")
        git(self.repo, "push", "-q", "origin", "main")
        git(self.repo, "checkout", "-q", "-b", "plan/x")
        self.approved = commit(
            self.repo, {"package.json": pkg("2", 0), f"changes/{SLUG}/plan.md": "p\n"}, "approved"
        )
        git(self.repo, "checkout", "-q", "main")
        commit(self.repo, {"package.json": pkg("1", 5)}, "main moved")
        git(self.repo, "push", "-q", "origin", "main")
        self.plan: dict[str, Any] = {
            "change": {"slug": SLUG, "approved": self.approved, "planPath": f"x/{SLUG}.md"},
            "shipping": {"base": "main"},
            "milestones": [{"id": "M1", "tasks": [{"id": "T1", "files": ["src/a.ts"]}]}],
        }
        self.env = NativeEnv(
            ctx=RunContext(repo=self.repo, run_id="r", worktree=self.repo),
            agent=None, plan={}, shell=RealShell(),
        )  # fmt: skip

    def cut(self) -> str:
        return native.cut_ref(self.env, SLUG, {"base": "main"}, self.approved)

    def tasks(self, at: str) -> Tasks:
        ms = self.repo / ".worktrees" / f"{SLUG}-M1"
        git(self.repo, "worktree", "add", "-q", "-b", f"milestone/{SLUG}-M1", str(ms), at)
        return Tasks(ms, self.plan, "M1")


def test_the_cut_is_stored_and_reused_while_its_parents_hold(tmp_path: Path) -> None:
    w = World(tmp_path)
    first = w.cut()
    assert first == f"refs/factory/{SLUG}/cut"
    sha = git(w.repo, "rev-parse", first)
    assert w.cut() == first and git(w.repo, "rev-parse", first) == sha
    commit(w.repo, {"b.txt": "b\n"}, "main moved again")  # a parent changed: a new cut
    assert w.cut() == first and git(w.repo, "rev-parse", first) != sha


def test_a_merge_cut_run_measures_against_the_cut_and_passes_integrity(tmp_path: Path) -> None:
    w = World(tmp_path)
    cut = git(w.repo, "rev-parse", w.cut())
    t = w.tasks(cut)
    out = t.target()
    assert out.ok and out.text == cut and t.state()["target"] == cut
    started = t.start("T1")
    assert started.ok and started.path, started.text
    commit(started.path, {"src/a.ts": "a2\n"}, "T1 work")
    done = t.finish("T1")
    assert done.ok and done.kind == "accepted", done.text


def test_a_plain_run_still_measures_against_the_base(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.plan["change"]["approved"] = git(w.repo, "rev-parse", "main")  # nothing the base lacks
    approved = w.plan["change"]["approved"]
    assert native.cut_ref(w.env, SLUG, {"base": "main"}, approved) == "main"
    t = w.tasks("main")
    assert t.tip_ref() == "refs/remotes/origin/main"
    assert t.target().text == git(w.repo, "rev-parse", "origin/main")


def test_a_stale_gate_target_is_repinned_to_the_cut(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from factory_engine import gate_run

    w = World(tmp_path)
    cut = git(w.repo, "rev-parse", w.cut())
    t = w.tasks(cut)
    old = git(w.repo, "rev-parse", "origin/main")
    t.save({**t.state(), "target": old})
    g: Any = SimpleNamespace(top=t.repo, slug=SLUG, plan=w.plan["shipping"], mid="M1")
    assert gate_run.repin_to_cut(g, gate_run.state(g)) == cut
    assert gate_run.state(g)["target"] == cut


def ship_squashed(w: World, mid: str = "M1") -> None:
    """The first milestone is cut from the merge cut, edits package.json further, and its PR is
    squash-merged: main gets the approved code plus the edit, but not the approved commit."""
    from factory_engine import ledger

    cut = w.cut()
    git(w.repo, "checkout", "-q", "-b", f"milestone/{mid}", cut)
    head = commit(w.repo, {"package.json": pkg("3", 5)}, "milestone work")
    git(w.repo, "checkout", "-q", "main")
    squash = commit(w.repo, {"package.json": pkg("3", 5)}, "squash of the milestone")
    ledger.add(
        w.repo, SLUG,
        {"t": "merged", "kind": "pr", "M": mid, "headSha": head, "mergeSha": squash},
    )  # fmt: skip


def test_once_a_milestone_shipped_the_cut_is_the_base(tmp_path: Path) -> None:
    w = World(tmp_path)
    ship_squashed(w)
    commit(w.repo, {"package.json": pkg("4", 5)}, "a later edit of the shipped file")  # M2b edits
    assert w.cut() == "main"


def test_a_milestone_is_cut_from_origin_when_the_local_base_is_behind(tmp_path: Path) -> None:
    # M1's PR merged on origin; the owner's checkout was never pulled, so M2 started without M1
    w = World(tmp_path)
    ship_squashed(w)
    git(w.repo, "push", "-q", "origin", "main")
    merged = git(w.repo, "rev-parse", "main")
    git(w.repo, "reset", "-q", "--hard", "HEAD~1")
    git(w.repo, "update-ref", "refs/remotes/origin/main", "main")  # not even fetched
    wt = native.ensure_worktree(w.env, SLUG, "M2", w.cut())
    assert git(wt, "rev-parse", "HEAD") == merged


def test_a_local_base_with_its_own_commit_stays_the_cut(tmp_path: Path) -> None:
    w = World(tmp_path)
    ship_squashed(w)
    git(w.repo, "push", "-q", "origin", "main")
    commit(w.repo, {"src/fix.ts": "fix\n"}, "a fix that is not pushed yet")
    assert w.cut() == "main"


def test_a_shipped_run_drops_the_old_cut_and_replaces_a_target_recorded_from_it(
    tmp_path: Path,
) -> None:
    w = World(tmp_path)
    ship_squashed(w)
    old_cut = git(w.repo, "rev-parse", f"refs/factory/{SLUG}/cut")
    git(w.repo, "push", "-q", "origin", "main")
    assert w.cut() == "main"
    assert subprocess.run(  # the cut ref is gone
        ["git", "-C", str(w.repo), "rev-parse", "--verify", "--quiet", f"refs/factory/{SLUG}/cut"],
        capture_output=True,
    ).returncode != 0  # fmt: skip
    t = w.tasks("main")
    t.save({**t.state(), "target": old_cut})  # recorded from the old tip
    assert t.tip_ref() == "refs/remotes/origin/main" and not t.target_ok(old_cut)
    assert t.target().text == git(w.repo, "rev-parse", "origin/main")
    assert t.state()["target"] == git(w.repo, "rev-parse", "origin/main")
    started = t.start("T1")
    assert started.ok and started.path, started.text
    commit(started.path, {"src/a.ts": "a2\n"}, "T1 work")
    done = t.finish("T1")
    assert done.ok and done.kind == "accepted", done.text


def test_a_resumed_run_drops_the_shipped_cut_without_cut_ref(tmp_path: Path) -> None:
    w = World(tmp_path)
    ship_squashed(w)
    git(w.repo, "push", "-q", "origin", "main")
    assert native.drop_shipped_cut(w.env, SLUG, "main", w.approved)
    assert git(w.repo, "for-each-ref", f"refs/factory/{SLUG}/cut") == ""
    assert w.tasks("main").tip_ref() == "refs/remotes/origin/main"


def test_drop_shipped_cut_keeps_the_cut_before_anything_shipped(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.cut()
    assert not native.drop_shipped_cut(w.env, SLUG, "main", w.approved)
    assert git(w.repo, "for-each-ref", f"refs/factory/{SLUG}/cut") != ""


def test_with_nothing_shipped_the_cut_still_merges(tmp_path: Path) -> None:
    from factory_engine import ledger

    w = World(tmp_path)
    ledger.add(w.repo, SLUG, {"t": "merged", "kind": "milestone", "M": "M1", "sha": w.approved})
    assert w.cut() == f"refs/factory/{SLUG}/cut"  # an integration-tip merge is not a shipped PR


def test_a_conflict_with_nothing_shipped_still_raises(tmp_path: Path) -> None:
    import pytest

    w = World(tmp_path)
    commit(w.repo, {"package.json": pkg("9", 0)}, "main edits the approved line")
    with pytest.raises(RuntimeError, match="package.json"):
        w.cut()


def test_a_resumed_milestone_branch_is_reused_without_computing_the_cut(tmp_path: Path) -> None:
    from factory_engine.record import RunRecord
    from factory_engine.store import GitRefStore

    w = World(tmp_path)
    commit(w.repo, {"package.json": pkg("9", 0)}, "main edits the approved line")  # a conflict
    git(w.repo, "branch", f"milestone/{SLUG}-M1", "main")
    GitRefStore(w.repo, f"{SLUG}/M1").init(
        RunRecord(run_id=f"{SLUG}/M1", flow="milestone")
    )  # its child run exists

    def boom() -> str:
        raise AssertionError("the cut must not be computed for a resumed milestone")

    wt = native.ensure_worktree(w.env, SLUG, "M1", boom)
    assert git(wt, "rev-parse", "--abbrev-ref", "HEAD") == f"milestone/{SLUG}-M1"
    assert git(wt, "rev-parse", "HEAD") == git(w.repo, "rev-parse", "main")
