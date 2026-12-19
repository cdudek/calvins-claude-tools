"""Parallel milestones: after one takes the moved integration tip, its integrity covers only its own
work, never the files that arrived through the tip merge."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from factory_engine import gate_run
from factory_engine.tasks import Tasks
from tests.test_merge_cut import SLUG, commit, git

TIP = f"refs/factory/{SLUG}/integration"


class Parallel:
    """M1 and M2 are cut from one integration tip; M1 merges into it first."""

    def __init__(self, tmp: Path) -> None:
        self.repo = tmp / "app"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        self.base = commit(
            self.repo, {"src/a.ts": "a\n", "src/b.ts": "b\n", "src/c.ts": "c\n"}, "base"
        )
        git(self.repo, "update-ref", TIP, self.base)
        self.plan: dict[str, Any] = {
            "change": {"slug": SLUG, "approved": self.base, "planPath": f"x/{SLUG}.md"},
            "shipping": {"base": "main", "integration": "int"},
            "milestones": [
                {"id": "M1", "tasks": [{"id": "T1", "files": ["src/a.ts"]}]},
                {"id": "M2", "tasks": [{"id": "T2", "files": ["src/b.ts"]}]},
            ],
        }
        self.m2 = tmp / "m2"
        git(self.repo, "worktree", "add", "-q", "-b", "milestone/m2", str(self.m2), self.base)
        self.tasks = Tasks(self.m2, self.plan, "M2")
        self.tasks.save({**self.tasks.state(), "target": self.base})

    def m1_merges(self) -> str:
        git(self.repo, "checkout", "-q", "-b", "milestone/m1", self.base)
        head = commit(self.repo, {"src/a.ts": "a1\n"}, "M1 work")
        git(self.repo, "update-ref", TIP, head)
        git(self.repo, "checkout", "-q", "main")
        return head

    def m2_builds(self, extra: dict[str, str] | None = None) -> None:
        commit(self.m2, {"src/b.ts": "b2\n", **(extra or {})}, "M2 work")

    def m2_takes_tip(self) -> None:
        git(self.m2, "merge", "-q", "--no-edit", TIP)


def outside(p: Parallel) -> list[str]:
    return sorted(v.why.split(": ")[1].split("\n")[0] for v in p.tasks.integrity_now().violations)


def test_the_files_that_came_with_the_tip_are_not_the_milestones(tmp_path: Path) -> None:
    p = Parallel(tmp_path)
    p.m2_builds()
    p.m1_merges()
    p.m2_takes_tip()
    assert outside(p) == []
    assert p.tasks.target_moved()  # the gate records the merged tip as its base


def test_a_file_the_milestone_itself_changed_outside_its_list_still_fails(tmp_path: Path) -> None:
    p = Parallel(tmp_path)
    p.m2_builds({"src/c.ts": "c2\n"})
    p.m1_merges()
    p.m2_takes_tip()
    assert outside(p) == ["src/c.ts"]


def test_the_gate_records_the_merged_tip_as_its_target(tmp_path: Path) -> None:
    p = Parallel(tmp_path)
    p.m2_builds()
    tip = p.m1_merges()
    g: Any = SimpleNamespace(top=p.m2, slug=SLUG, plan=p.plan["shipping"], mid="M2")
    assert gate_run.repin_to_cut(g, gate_run.state(g)) == p.base  # not merged yet: unchanged
    p.m2_takes_tip()
    assert gate_run.repin_to_cut(g, gate_run.state(g)) == tip
    assert gate_run.state(g)["target"] == tip and not p.tasks.target_moved()


def test_a_tip_that_moved_again_after_the_merge_keeps_the_merged_one(tmp_path: Path) -> None:
    p = Parallel(tmp_path)
    p.m2_builds()
    first = p.m1_merges()
    p.m2_takes_tip()
    git(
        p.repo,
        "update-ref",
        TIP,
        git(p.repo, "commit-tree", f"{TIP}^{{tree}}", "-p", TIP, "-m", "M3"),
    )
    g: Any = SimpleNamespace(top=p.m2, slug=SLUG, plan=p.plan["shipping"], mid="M2")
    assert gate_run.repin_to_cut(g, gate_run.state(g)) == first
    assert outside(p) == []


def test_a_milestone_already_in_the_tip_keeps_its_target(tmp_path: Path) -> None:
    p = Parallel(tmp_path)
    p.m2_builds()
    git(p.repo, "update-ref", TIP, git(p.m2, "rev-parse", "HEAD"))  # M2 itself merged
    assert not p.tasks.target_moved()
