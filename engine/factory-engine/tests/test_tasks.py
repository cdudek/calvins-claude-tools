"""The task lifecycle on real temporary repos: target, runnable, start, finish, attempt, drop."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from factory_engine import ledger, tasks
from factory_engine.tasks import TEST_EDIT_REQUEST, Tasks, grant_files, next_round

SLUG = "2026-12-12-x"
M1: dict[str, Any] = {
    "id": "M1",
    "covers": ["req-1"],
    "mayTouch": ["src/api/*"],
    "tasks": [
        {"id": "T1", "covers": ["req-1"], "files": ["src/a.ts"]},
        {"id": "T2", "files": ["src/b.ts"], "needs": []},
        {"id": "T3", "files": ["src/c.ts"], "needs": ["T1"]},
    ],
}
PLAN: dict[str, Any] = {
    "change": {"slug": SLUG, "approved": "", "planPath": f"changes/{SLUG}/plan.md"},
    "shipping": {"base": "main"},
    "milestones": [M1],
}


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(cwd), *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip


class World:
    def __init__(self, tmp: Path, **plan: Any) -> None:
        origin = tmp / "origin.git"
        git(tmp, "init", "-q", "--bare", "-b", "main", str(origin))
        self.main = tmp / "main"
        git(tmp, "clone", "-q", str(origin), str(self.main))
        git(self.main, "checkout", "-q", "-b", "main")
        base = {
            "src/a.ts": "a\n", "src/b.ts": "b\n", "src/a.test.ts": "it('a', () => {})\n",
            "src/alpha.ts": "x\n", "src/alpha.test.ts": "it('alpha', () => {})\n",
            "specs/app.md": "req-1 is a requirement of the app\n", "AGENTS.md": "agents\n",
        }  # fmt: skip
        for name, text in base.items():
            (self.main / name).parent.mkdir(parents=True, exist_ok=True)
            (self.main / name).write_text(text)
        git(self.main, "add", ".")
        git(self.main, "commit", "-qm", "base")
        git(self.main, "push", "-q", "origin", "main")
        self.plan = {
            **PLAN,
            **plan,
            "change": {**PLAN["change"], "approved": git(self.main, "rev-parse", "HEAD")},
        }
        self.ms = self.main / ".worktrees" / f"{SLUG}-M1"
        git(self.main, "worktree", "add", "-q", "-b", f"milestone/{SLUG}-M1", str(self.ms), "main")
        self.t = Tasks(self.ms, self.plan, "M1")

    def build(self, task: str, files: dict[str, str]) -> Path:
        started = self.t.start(task)
        assert started.ok and started.path, started.text
        for name, text in files.items():
            (started.path / name).parent.mkdir(parents=True, exist_ok=True)
            (started.path / name).write_text(text)
        git(started.path, "add", "-A")
        git(started.path, "commit", "-qm", f"{task} work")
        return started.path


@pytest.fixture
def w(tmp_path: Path) -> World:
    world = World(tmp_path)
    assert world.t.target().ok
    return world


def accepted(w: World) -> list[str]:
    return [r["T"] for r in ledger.read(w.main, SLUG) if r["t"] == "accepted"]


def test_target_records_the_tip_and_runs_setup_once(tmp_path: Path) -> None:
    world = World(tmp_path, setup="echo ran >> .setup-log")
    out = world.t.target()
    assert out.ok and out.text == git(world.main, "rev-parse", "origin/main")
    world.t.target()
    assert (world.ms / ".setup-log").read_text() == "ran\n"  # the manifests did not change
    assert world.t.state()["target"] == out.text


def test_target_when_main_moved_past_the_branch_is_the_merge_base(tmp_path: Path) -> None:
    world = World(tmp_path)
    base = git(world.main, "rev-parse", "origin/main")
    (world.main / "other.txt").write_text("unrelated\n")
    git(world.main, "add", "other.txt")
    git(world.main, "commit", "-qm", "unrelated")
    git(world.main, "push", "-q", "origin", "main")  # the tip moves; the milestone stays at base
    out = world.t.target()
    assert out.ok and out.text == base != git(world.main, "rev-parse", "origin/main")
    assert world.t.target_ok(out.text)
    world.build("T1", {"src/a.ts": "a2\n", "src/a.spec.ts": "it('x', () => {})\n"})
    done = world.t.finish("T1")
    assert done.ok and done.kind == "accepted", done.text


def test_target_without_the_tip_says_so(tmp_path: Path) -> None:
    world = World(tmp_path)
    git(world.main, "remote", "remove", "origin")
    assert "cannot resolve refs/remotes/origin/main" in world.t.target().text


def test_start_cuts_a_task_branch_at_the_milestone_head_and_names_each_requirement(
    w: World,
) -> None:
    out = w.t.start("T1")
    assert out.ok and out.kind == "started" and out.path == w.main / ".worktrees" / f"{SLUG}-M1-T1"
    assert git(out.path, "rev-parse", "HEAD") == git(w.ms, "rev-parse", "HEAD")
    assert out.reqs == ["req-1 needs a test"]
    again = w.t.start("T1")  # a second visit reuses the checkout
    assert again.ok and again.path == out.path


def test_a_requirement_a_check_proves_needs_no_test(w: World) -> None:
    (w.ms / ".factory").mkdir(exist_ok=True)
    (w.ms / ".factory" / "factory.yaml").write_text(
        "checks:\n  - command: ci --cheap\n    proves: [req-1]\n"
    )
    out = w.t.start("T1")
    assert out.reqs == ["req-1 proved by the check `ci --cheap`: write no test for it"]
    more = "knownRed:\n  - command: ci --cheap\n    why: red on the base\n"
    file = w.ms / ".factory" / "factory.yaml"
    file.write_text(file.read_text() + more)
    assert w.t.start("T1").reqs == ["req-1 needs a test"]  # it fails: it proves nothing


def test_start_reattaches_a_surviving_task_branch_with_its_commits(w: World) -> None:
    path = w.build("T1", {"src/a.ts": "a2\n"})
    sha = git(path, "rev-parse", "HEAD")
    git(w.main, "worktree", "remove", "--force", str(path))
    out = w.t.start("T1")
    assert out.ok and git(out.path or path, "rev-parse", "HEAD") == sha


def test_start_fails_for_a_task_the_plan_does_not_have(w: World) -> None:
    assert "not a task of M1" in w.t.start("T9").text


def test_a_failed_setup_is_charged_and_refused(tmp_path: Path) -> None:
    world = World(tmp_path, setup="false")
    out = world.t.start("T1")
    assert not out.ok and "setup `false` failed" in out.text and out.n == 1


def test_finish_merges_the_task_and_records_it_accepted(w: World) -> None:
    path = w.build("T1", {"src/a.ts": "a2\n", "src/a.spec.ts": "it('x', () => {})\n"})
    out = w.t.finish("T1")
    assert out.ok and out.kind == "accepted", out.text
    subjects = git(w.ms, "log", "--first-parent", "--format=%s").splitlines()
    assert f"chore(factory): merge {SLUG}-M1-T1" in subjects
    # a repo's commit-message check on HEAD reads the engine's own merge: it is a Conventional Commit
    assert all(re.match(r"^[a-z]+(\([\w-]+\))?!?: \S", s) for s in subjects[:1]), subjects
    assert (w.ms / "src/a.ts").read_text() == "a2\n" and not path.exists()
    rec = next(r for r in ledger.read(w.main, SLUG) if r["t"] == "accepted")
    assert rec["M"] == "M1" and rec["T"] == "T1" and rec["codeSha"] == ledger.code_sha(w.ms, "HEAD")
    st = w.t.state()
    assert st["tasks"]["T1"]["merged"] == git(w.ms, "rev-parse", "HEAD") and st["checked"]


def test_a_task_that_committed_nothing_is_recorded_as_no_change(w: World) -> None:
    w.t.start("T2")
    out = w.t.finish("T2")
    assert out.ok and out.kind == "nochange" and "no changes" in out.text
    assert [r["t"] for r in ledger.read(w.main, SLUG)] == ["nochange"]


def test_a_blocked_builder_with_no_commit_is_a_failed_attempt_not_no_change(w: World) -> None:
    w.t.start("T2")
    said = {"status": "blocked", "commits": [], "notes": "needs T1 built and M2 merged first"}
    out = w.t.finish("T2", said)
    assert not out.ok and out.kind == "blocked"
    assert "blocked" in out.text and "needs T1 built and M2 merged first" in out.text
    recs = ledger.read(w.main, SLUG)
    assert not [r for r in recs if r["t"] in ("nochange", "accepted")]
    assert [r["T"] for r in recs if r["t"] == "attempt"] == ["T2"]
    assert w.t.runnable().count("T2") == 1  # still open: the milestone cannot call it settled


def test_a_builder_that_says_done_with_no_commit_is_no_change_when_its_check_passes(
    tmp_path: Path,
) -> None:
    task = {"id": "T2", "files": ["src/b.ts"], "needs": [], "check": "true"}
    world = World(tmp_path, milestones=[{**M1, "tasks": [task]}])
    assert world.t.target().ok
    world.t.start("T2")
    out = world.t.finish("T2", {"status": "built", "commits": [], "notes": "already there"})
    assert out.ok and out.kind == "nochange"
    assert [r.get("said") for r in ledger.read(world.main, SLUG)] == ["done"]


def test_a_no_commit_task_whose_check_fails_on_the_base_is_refused(tmp_path: Path) -> None:
    task = {"id": "T2", "files": ["src/b.ts"], "needs": [], "check": "echo no crate; false"}
    world = World(tmp_path, milestones=[{**M1, "tasks": [task]}])
    assert world.t.target().ok
    world.t.start("T2")
    out = world.t.finish("T2", {"status": "built", "commits": []})
    assert not out.ok and out.kind == "refused" and "check fails" in out.text
    assert not [r for r in ledger.read(world.main, SLUG) if r["t"] == "nochange"]


def test_a_task_that_touches_a_sibling_is_refused_with_text_and_charged(w: World) -> None:
    w.build("T1", {"src/a.ts": "a2\n", "src/b.ts": "b2\n"})
    out = w.t.finish("T1")  # defect 33: the builder is told why
    assert not out.ok and out.kind == "refused" and "outside task T1: src/b.ts" in out.text
    assert "retry 1 of 3" in out.text
    assert accepted(w) == [] and (w.ms / "src/b.ts").read_text() == "b\n"
    att = [r for r in ledger.read(w.main, SLUG) if r["t"] == "attempt"]
    assert att[0]["kind"] == "builder" and att[0]["T"] == "T1" and att[0]["n"] == 1


def record_app_dirt(w: World, *paths: str) -> None:
    f = w.ms / "changes" / SLUG / "evidence" / "M1" / "app.json"
    f.parent.mkdir(parents=True)
    f.write_text(json.dumps({"port": 1, "dirt": list(paths)}))


def test_a_committed_rewrite_by_the_app_is_dropped_by_code_not_refused(w: World) -> None:
    record_app_dirt(w, "AGENTS.md")
    w.build("T1", {"src/a.ts": "a2\n", "AGENTS.md": "next dev block\n"})
    out = w.t.finish("T1")
    assert out.ok and out.kind == "accepted", out.text
    assert (w.ms / "AGENTS.md").read_text() == "agents\n"  # back to the base content
    assert (w.ms / "src/a.ts").read_text() == "a2\n"
    log = git(w.ms, "log", "--format=%an %s")
    assert "factory chore(factory): drop the app's own rewrite of AGENTS.md" in log


def test_an_app_rewrite_does_not_excuse_another_outside_path(w: World) -> None:
    record_app_dirt(w, "AGENTS.md")
    w.build("T1", {"src/a.ts": "a2\n", "AGENTS.md": "x\n", "src/b.ts": "b2\n"})
    out = w.t.finish("T1")
    assert out.kind == "refused" and "outside task T1: src/b.ts" in out.text
    assert "factory" not in git(w.ms, "log", "--format=%an")


def test_an_existing_test_edit_is_refused(w: World) -> None:
    w.build("T1", {"src/a.ts": "a2\n", "src/a.test.ts": "// weaker\n"})
    out = w.t.finish("T1")
    assert out.kind == "refused" and "existing test changed or deleted: src/a.test.ts" in out.text


def test_a_protected_path_is_the_owners_and_not_charged(w: World) -> None:
    w.build("T1", {"src/a.ts": "a2\n", ".github/workflows/ci.yml": "x\n"})
    out = w.t.finish("T1")
    assert not out.ok and out.kind == "owner" and "protected path changed" in out.text
    assert [r for r in ledger.read(w.main, SLUG) if r["t"] == "attempt"] == []


def test_a_failing_hand_back_command_refuses_with_its_output(tmp_path: Path) -> None:
    world = World(tmp_path, tests={"related": "echo boom {files}; exit 1"})
    world.t.target()
    world.build("T1", {"src/a.ts": "a2\n"})
    out = world.t.finish("T1")
    assert out.kind == "refused" and "tests fail: echo boom src/a.ts; exit 1" in out.text
    assert "boom src/a.ts" in out.text


def test_a_hand_back_that_runs_out_of_time_blames_nobody(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tasks, "TIMEOUT", 0.3)
    world = World(tmp_path, tests={"related": "echo 1 failed; sleep 5 # {files}"})
    world.t.target()
    was = git(world.ms, "rev-parse", "HEAD")
    world.build("T1", {"src/a.ts": "a2\n"})
    out = world.t.finish("T1")
    assert out.kind == "unavailable" and not out.ok and "T1 could not be checked" in out.text
    assert "tests fail" not in out.text and git(world.ms, "rev-parse", "HEAD") == was
    assert [r for r in ledger.read(world.main, SLUG) if r["t"] == "attempt"] == []


def test_hand_back_runs_the_nearby_unit_tests_of_a_changed_source(tmp_path: Path) -> None:
    ms = {**M1, "tasks": [{"id": "T1", "files": ["src/alpha.ts"]}]}
    world = World(tmp_path, tests={"unit": "echo ran {tests} >> ../ran.log"}, milestones=[ms])
    world.t.target()
    world.build("T1", {"src/alpha.ts": "a2\n"})
    assert world.t.finish("T1").ok
    assert (world.main / ".worktrees" / "ran.log").read_text() == "ran src/alpha.test.ts\n"


def test_an_environment_failure_is_not_charged(tmp_path: Path) -> None:
    world = World(tmp_path, tests={"related": "echo 'Cannot find module x'; exit 1"})
    world.t.target()
    world.build("T1", {"src/a.ts": "a2\n"})
    out = world.t.finish("T1")
    assert out.kind == "refused" and "environment lacks" in out.text
    assert [r for r in ledger.read(world.main, SLUG) if r["t"] == "attempt"] == []


PNPM_NONE = "ERR_PNPM_NO_IMPORTER_MANIFEST_FOUND  No package.json was found in /home"


def test_a_hand_back_where_the_tool_finds_no_project_is_skipped(tmp_path: Path) -> None:
    # nymphes run 8 M4: data-only milestone cut before the app's package.json existed
    world = World(tmp_path, tests={"related": f"echo '{PNPM_NONE}'; exit 1"})
    world.t.target()
    world.build("T1", {"src/a.ts": "a2\n"})
    out = world.t.finish("T1")
    assert out.ok and out.kind == "accepted", out.text


def test_no_project_is_judged_by_the_code_when_the_manifest_exists(tmp_path: Path) -> None:
    world = World(tmp_path, tests={"related": f"echo '{PNPM_NONE}'; exit 1"})
    world.t.target()
    world.build("T1", {"src/a.ts": "a2\n", "package.json": "{}\n"})
    assert world.t.finish("T1").kind == "refused"


def test_finish_before_target_asks_for_it(tmp_path: Path) -> None:
    world = World(tmp_path)
    world.build("T1", {"src/a.ts": "a2\n"})
    assert "run target first" in world.t.finish("T1").text


def test_attempt_counts_one_failure_per_kind_and_is_spent_past_the_retries(w: World) -> None:
    first = w.t.attempt("builder", "x")
    assert first.ok and first.n == 1 and "retries allowed: 3" in first.text
    w.t.attempt("builder")
    w.t.attempt("builder")
    fourth = w.t.attempt("builder")
    assert not fourth.ok and fourth.spent and fourth.n == 4
    assert w.t.attempt("ux").n == 1  # another kind counts on its own
    assert not w.t.attempt("nonsense").ok


def test_attempts_before_an_owner_retry_do_not_count(w: World) -> None:
    for _ in range(4):
        w.t.attempt("builder")
    assert w.t.attempt("builder").spent
    w.t.add({"t": "retry", "M": w.t.ms})
    assert w.t.attempt("builder").n == 1  # a fresh budget; the earlier ones are history
    w.t.add({"t": "retry", "M": "M9"})  # another milestone's retry changes nothing here
    assert w.t.attempt("builder").n == 2


def test_runnable_leaves_out_settled_tasks_unmet_needs_and_held_ones(w: World) -> None:
    assert w.t.runnable() == ["T1", "T2"]  # T3 needs T1, a task of the same plan, not merged yet
    w.build("T1", {"src/a.ts": "a2\n"})
    assert w.t.finish("T1").ok
    assert w.t.runnable() == ["T2"]  # T1 settled; T3 waits for the milestone's merge
    ledger.add(w.main, SLUG, {"t": "merged", "M": "M1"})
    assert w.t.runnable() == ["T2", "T3"]
    ledger.add(
        w.main, SLUG, {"t": "open", "id": "credential-1", "kind": "credential", "neededBy": ["T3"]}
    )
    assert w.t.runnable() == ["T2"]
    ledger.add(w.main, SLUG, {"t": "resolve", "id": "credential-1"})
    assert w.t.runnable() == ["T2", "T3"]


def test_a_dropped_task_is_not_rebuilt(w: World) -> None:
    w.build("T1", {"src/a.ts": "a2\n"})
    w.t.finish("T1")
    assert w.t.drop("T1").ok
    assert "T1" not in w.t.runnable()


def test_drop_reverts_the_merge_and_every_accepted_dependent(tmp_path: Path) -> None:
    ms = {**M1, "tasks": [M1["tasks"][0], {"id": "T3", "files": ["src/c.ts"], "needs": ["T1"]}]}
    world = World(tmp_path, milestones=[ms])
    world.t.target()
    world.build("T1", {"src/a.ts": "a2\n"})
    world.t.finish("T1")
    ledger.add(world.main, SLUG, {"t": "merged", "M": "M1"})
    world.build("T3", {"src/c.ts": "c\n"})
    world.t.finish("T3")
    out = world.t.drop("T1")
    assert out.ok and "T1, T3 reverted" in out.text
    assert (world.ms / "src/a.ts").read_text() == "a\n" and not (world.ms / "src/c.ts").exists()
    recs = ledger.read(world.main, SLUG)
    assert [(r["T"]) for r in recs if r["t"] == "dropped"] == ["T3", "T1"]
    assert not world.t.drop("T2").ok  # never accepted


# ---- repair rounds and their grants ----


def test_the_next_round_follows_the_highest_round_the_ledger_knows() -> None:
    assert next_round([], "M1") == 1  # defect 37: whatever verify charged
    recs = [{"t": "grant", "M": "M1", "T": "M1-gap1"}, {"t": "accepted", "M": "M1", "T": "M1-gap3"}]
    assert next_round(recs, "M1") == 4 and next_round(recs, "M2") == 1
    assert next_round([{"t": "nochange", "M": "M1", "T": "M1-gap"}], "M1") == 2  # `-gap` is round 1


def test_a_round_numbered_past_five_is_a_task_like_any_other(w: World) -> None:
    for n in range(1, 7):  # defect 59: the engine's flow budgets the rounds, not the id
        assert w.t.start(f"M1-gap{n}").ok


def test_grants_are_read_by_kind_and_by_round() -> None:
    recs = [
        {"t": "grant", "kind": "gap", "M": "M1", "T": "M1-gap1", "files": ["a", "b"]},
        {"t": "grant", "kind": "gap", "M": "M1", "T": "M1-gap2", "files": ["c"]},
        {"t": "grant", "kind": "arch", "M": "M1", "files": ["ARCHITECTURE.md"]},
        {"t": "widen", "M": "M1", "files": ["lib/x.ts"]},
        {"t": "grant", "kind": "gap", "M": "M2", "T": "M2-gap1", "files": ["z"]},
    ]
    assert grant_files(recs, "M1", "gap", "M1-gap1") == ["a", "b"]
    assert grant_files(recs, "M1", "arch") == ["ARCHITECTURE.md"]
    assert grant_files(recs, "M1", "widen") == ["lib/x.ts"]


def test_a_repair_round_touches_the_files_its_grant_names_and_nothing_else(w: World) -> None:
    w.t.grant(
        "gap", ["src/a.ts", "src/routes.ts"], "security: set the header at src/routes.ts", "M1-gap1"
    )
    w.build("M1-gap1", {"src/routes.ts": "headers\n", "src/a.ts": "a2\n"})
    out = w.t.finish("M1-gap1")
    assert out.ok and out.kind == "accepted", out.text  # a file no task owns, granted by name
    rec = [r for r in ledger.read(w.main, SLUG) if r["t"] == "grant"]
    assert rec[0]["T"] == "M1-gap1" and rec[0]["round"] == 1 and rec[0]["kind"] == "gap"
    w.t.grant("gap", ["src/a.ts"], "round 2", "M1-gap2")
    w.build("M1-gap2", {"src/b.ts": "b2\n"})
    refused = w.t.finish("M1-gap2")
    assert refused.kind == "refused" and "outside task M1-gap2: src/b.ts" in refused.text


def test_a_repair_round_may_touch_the_approved_may_touch_without_a_grant(w: World) -> None:
    w.t.grant("gap", ["src/a.ts"], "x", "M1-gap1")
    w.build("M1-gap1", {"src/api/x.ts": "x\n"})
    assert w.t.finish("M1-gap1").ok  # `src/api/*` is the milestone's approved mayTouch


def test_the_milestones_scope_takes_in_every_rounds_grant(w: World) -> None:
    from factory_engine.integrity import check
    from factory_engine.tasks import milestone_scope

    w.t.grant("gap", ["src/routes.ts"], "security", "M1-gap1")
    w.t.grant("arch", ["ARCHITECTURE.md"], "docs")
    w.build("M1-gap1", {"src/routes.ts": "h\n", "elsewhere/new.test.ts": "it('x', () => {})\n"})
    assert w.t.finish("M1-gap1").ok
    git(
        w.ms,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "x",
    )
    (w.ms / "ARCHITECTURE.md").write_text("# map\n")
    git(w.ms, "add", "-A")
    git(w.ms, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "docs")
    target = w.t.state()["target"]
    scope = milestone_scope(w.plan, M1, ledger.read(w.main, SLUG), target)
    assert check(w.ms, target, scope).ok  # the gate sees the same files the round was granted
    bare = milestone_scope(w.plan, M1, [], target)
    # src/routes.ts is a new file beside an owned one: no grant needed; the others still need theirs
    assert "outside milestone M1: elsewhere/new.test.ts" in "\n".join(
        v.why for v in check(w.ms, target, bare).violations
    )


def test_the_milestones_scope_carries_the_slug_and_the_architecture_grant(w: World) -> None:
    from factory_engine.tasks import milestone_scope

    w.t.grant("arch", ["ARCHITECTURE.md"], "docs")
    scope = milestone_scope(w.plan, M1, ledger.read(w.main, SLUG), None, None, SLUG)
    assert scope.change == SLUG and scope.arch == ["ARCHITECTURE.md"]


def keep_app_dirt(w: World, path: str, content: str) -> None:
    """What stays after `end` ran: `dirt.json`, with the content id of the app's rewrite."""
    import subprocess

    blob = subprocess.run(["git", "-C", str(w.ms), "hash-object", "--stdin"], input=content,
                          capture_output=True, text=True).stdout.strip()  # fmt: skip
    f = w.ms / "changes" / SLUG / "evidence" / "M1" / "dirt.json"
    f.parent.mkdir(parents=True)
    f.write_text(json.dumps({path: [blob]}))


def test_an_exact_rewrite_is_dropped_after_the_visit_ended(w: World) -> None:
    keep_app_dirt(w, "AGENTS.md", "next dev block\n")  # app.json is gone, dirt.json stays
    w.build("T1", {"src/a.ts": "a2\n", "AGENTS.md": "next dev block\n"})
    out = w.t.finish("T1")
    assert out.ok and out.kind == "accepted", out.text
    assert (w.ms / "AGENTS.md").read_text() == "agents\n"


def test_different_content_at_a_recorded_path_is_still_refused(w: World) -> None:
    keep_app_dirt(w, "AGENTS.md", "next dev block\n")
    w.build("T1", {"src/a.ts": "a2\n", "AGENTS.md": "the builder's own rule\n"})
    out = w.t.finish("T1")
    assert out.kind == "refused" and "outside task T1: AGENTS.md" in out.text


def test_hand_back_checks_skip_a_rewrite_the_corrective_commit_dropped(tmp_path: Path) -> None:
    world = World(tmp_path, tests={"related": "echo ran {files} >> ../ran.log"})
    world.t.target()
    keep_app_dirt(world, "AGENTS.md", "next dev block\n")
    world.build("T1", {"src/a.ts": "a2\n", "AGENTS.md": "next dev block\n"})
    assert world.t.finish("T1").ok
    assert (world.main / ".worktrees" / "ran.log").read_text() == "ran src/a.ts\n"


def test_a_repair_round_may_edit_a_test_a_milestone_task_was_allowed_to_edit(
    tmp_path: Path,
) -> None:
    tasks = [{**M1["tasks"][0], "allowTestEdits": ["src/a.test.ts"]}, *M1["tasks"][1:]]
    world = World(tmp_path, milestones=[{**M1, "tasks": tasks}])
    assert world.t.target().ok
    world.t.grant("gap", ["src/a.ts"], "lint: spacing in src/a.test.ts", "M1-gap1")
    world.build("M1-gap1", {"src/a.test.ts": "it('a', () => {})\n\nit('b', () => {})\n"})
    out = world.t.finish("M1-gap1")
    assert out.ok, out.text  # T1's add-only grant reaches the round fixing the milestone's work


# ---- an owner's retry takes the moved base before it builds ----


class Idle:
    """An agent that builds nothing and notes what each task worktree holds when it is called."""

    def __init__(self) -> None:
        self.seen: dict[str, tuple[bool, str]] = {}

    def run(self, call: Any) -> Any:
        from factory_engine.ports import Result

        if call.cwd:
            self.seen[Path(call.cwd).name] = (
                (Path(call.cwd) / "fix.txt").exists(),
                git(Path(call.cwd), "log", "--format=%s"),
            )
        return Result(output={"status": "built"})


def retried(w: World, agent: Idle, **inputs: Any) -> Any:
    from factory_engine.context import RunContext
    from factory_engine.ports import StepCall
    from factory_engine.stepkit import native
    from factory_engine.stepkit.kit import RealShell
    from factory_engine.stepkit.native import NativeEnv

    ctx = RunContext(repo=w.main, run_id="r", worktree=w.ms)
    env = NativeEnv(ctx=ctx, agent=agent, plan=w.plan, shell=RealShell())
    ins = {"milestone": M1, "change": w.plan["change"], **inputs}
    return native.build_tasks(StepCall("s", "run", "build", 1, 1, ins, cwd=str(w.ms)), env)


def main_moves(w: World, name: str = "fix.txt", text: str = "the fix\n", push: bool = True) -> str:
    (w.main / name).write_text(text)
    git(w.main, "add", name)
    git(w.main, "commit", "-qm", f"main moves: {name}")
    if push:
        git(w.main, "push", "-q", "origin", "main")
    return git(w.main, "rev-parse", "HEAD")


def test_a_retried_build_takes_the_moved_base_and_cuts_task_worktrees_from_it(w: World) -> None:
    w.t.target()
    tip = main_moves(w)
    agent = Idle()
    retried(w, agent, retry=True)
    git(w.ms, "merge-base", "--is-ancestor", tip, "HEAD")  # raises when the tip is not in
    assert w.t.state()["target"] == tip
    assert agent.seen[w.t.worktree("T1").name][0]  # the worktree T1 was built in had the fix


def test_a_task_worktree_from_an_earlier_round_takes_the_new_head(w: World) -> None:
    w.t.target()
    old = w.t.start("T1")
    assert old.ok and old.path and not (old.path / "fix.txt").exists()
    git(old.path, "commit", "--allow-empty", "-qm", "its own work")
    main_moves(w)
    agent = Idle()
    retried(w, agent, retry=True)
    had_fix, log = agent.seen[old.path.name]
    assert had_fix and "its own work" in log  # the builder's commit stays


def test_a_retried_build_that_conflicts_parks_and_names_the_files(w: World) -> None:
    w.t.target()
    (w.ms / "src/a.ts").write_text("milestone\n")
    git(w.ms, "commit", "-qam", "milestone edit")
    main_moves(w, "src/a.ts", "main\n")
    res = retried(w, Idle(), retry=True)
    assert res.output["status"] == "none" and res.output["conflicted"] == ["src/a.ts"]
    assert "src/a.ts" in res.log


def test_a_build_that_is_not_a_retry_leaves_the_branch_alone(w: World) -> None:
    w.t.target()
    head = git(w.ms, "rev-parse", "HEAD")
    main_moves(w)
    retried(w, Idle())
    assert git(w.ms, "rev-parse", "HEAD") == head


def test_a_retried_build_takes_a_base_fix_origin_does_not_hold_yet(w: World) -> None:
    w.t.target()
    done = w.build("T1", {"src/a.ts": "a1\n"})
    assert w.t.finish("T1").ok and done
    tip = main_moves(w, push=False)  # the fix sits on the local base, not on origin
    agent = Idle()
    retried(w, agent, retry=True)
    git(w.ms, "merge-base", "--is-ancestor", tip, "HEAD")  # raises when the fix is not in
    assert agent.seen[w.t.worktree("T2").name][0]  # the open task started from the updated tip


def test_a_retried_build_whose_cut_conflicts_parks_and_names_the_files(w: World) -> None:
    w.t.target()
    (w.ms / "src/a.ts").write_text("milestone\n")
    git(w.ms, "commit", "-qam", "milestone edit")
    main_moves(w, "src/a.ts", "main\n", push=False)
    head = git(w.ms, "rev-parse", "HEAD")
    res = retried(w, Idle(), retry=True)
    assert res.output["status"] == "none" and "src/a.ts" in res.log
    assert git(w.ms, "rev-parse", "HEAD") == head  # nothing half-merged


def test_a_merge_of_the_integration_tip_is_not_a_task_merge(w: World) -> None:
    """Run nymphes-desktop-v1 M3: T6's branch sat at the integration tip, the milestone later took
    that tip with a plain merge, and `start` answered `already merged` for a task never built."""
    git(w.main, "checkout", "-q", "-b", "integration", "main")
    (w.main / "other.txt").write_text("from another milestone\n")
    git(w.main, "add", "other.txt")
    git(w.main, "commit", "-qm", "other milestone")
    tip = git(w.main, "rev-parse", "HEAD")
    git(w.main, "checkout", "-q", "main")
    git(w.main, "branch", f"{SLUG}-M1-T1", tip)
    git(w.ms, "merge", "-q", "--no-ff", "-m", "Merge integration into the milestone", tip)
    out = w.t.start("T1")
    assert out.ok and out.kind == "started", out.text


def test_one_request_grants_two_pictures(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    (tmp_path / "e2e").mkdir()
    for name in ("a.png", "b.png"):
        (tmp_path / "e2e" / name).write_bytes(b"\x89PNG\r\n\x1a\n\x00\xff")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "base")
    delta = "- req-1: When the page opens, the system shall show the new header. [outcome-1]"
    quote = "the system shall show the new header"
    ask = {"tests": [{"test": f"e2e/{n}.png", "quote": quote} for n in "ab"]}
    (tmp_path / TEST_EDIT_REQUEST).write_text(json.dumps(ask))
    grants, why = tasks.test_edit_grants(tmp_path, delta, "HEAD", [], "M1")
    assert why == "" and [g[0] for g in grants] == ["e2e/a.png", "e2e/b.png"]


def test_a_fix_round_finishes_with_changed_pictures_it_asked_for(tmp_path: Path) -> None:
    world = World(tmp_path, tests={"unit": "false {tests}"})  # a picture given to it would fail
    png = b"\x89PNG\r\n\x1a\n\x00\x00"
    (world.main / "tests").mkdir()  # the pictures are part of the approved commit: locked
    (world.main / "changes" / SLUG).mkdir(parents=True)
    for name in ("a.png", "b.png"):
        (world.main / "tests" / name).write_bytes(png + b"\xff")
    delta = "- req-1: When the page opens, the system shall show the new header. [outcome-1]\n"
    (world.main / "changes" / SLUG / "delta.md").write_text(delta)
    git(world.main, "add", "tests", "changes")
    git(world.main, "commit", "-qm", "pictures")
    git(world.main, "push", "-q", "origin", "main")
    git(world.ms, "merge", "-q", "--ff-only", "main")
    world.plan["change"]["approved"] = git(world.main, "rev-parse", "HEAD")
    world.t = Tasks(world.ms, world.plan, "M1")
    assert world.t.target().ok
    world.t.grant("gap", ["src/a.ts"], "the header", "M1-gap1")
    started = world.t.start("M1-gap1")
    assert started.ok and started.path, started.text
    for name in ("a.png", "b.png"):
        (started.path / "tests" / name).write_bytes(png + b"\xfe")
    git(started.path, "commit", "-qam", "new pictures")
    refused = world.t.finish("M1-gap1")
    assert not refused.ok and "tests/a.png" in refused.text
    quote = "the system shall show the new header"
    ask = {"tests": [{"test": f"tests/{n}.png", "quote": quote} for n in "ab"]}
    (started.path / TEST_EDIT_REQUEST).write_text(json.dumps(ask))
    out = world.t.finish("M1-gap1")
    assert out.ok and out.kind == "accepted", out.text
    assert grant_files(ledger.read(world.main, SLUG), "M1", "test") == [
        "tests/a.png",
        "tests/b.png",
    ]


def test_a_merge_the_engine_was_stopped_after_is_recorded_once(tmp_path: Path) -> None:
    w = World(tmp_path)
    # settings of the person's git that change what `git merge` writes and `git log` prints
    for key, value in {"merge.log": "true", "log.showSignature": "true",
                       "trailer.separators": "#"}.items():  # fmt: skip
        git(w.main, "config", key, value)
    assert w.t.target().ok
    w.build("T1", {"src/a.ts": "mine\n"})
    add = w.t.add

    def cut(rec: dict[str, Any]) -> Any:
        if rec["t"] == "accepted":
            raise KeyboardInterrupt
        return add(rec)

    w.t.add = cut  # type: ignore[method-assign]
    with pytest.raises(KeyboardInterrupt):
        w.t.finish("T1")
    again = Tasks(w.ms, w.plan, "M1")
    assert accepted(w) == []
    again.settle_merged()
    again.settle_merged()
    assert accepted(w) == ["T1"]


def test_a_merge_from_before_the_milestone_is_not_its_own(tmp_path: Path) -> None:
    w = World(tmp_path)
    assert w.t.target().ok
    w.build("T1", {"src/a.ts": "mine\n"})
    assert w.t.finish("T1").ok
    st = w.t.state()
    w.t.save({**st, "target": git(w.ms, "rev-parse", "HEAD")})
    w.t.add = lambda rec: pytest.fail(f"recorded {rec}")  # type: ignore[method-assign]
    w.t.records = list  # type: ignore[method-assign]  # a ledger that knows nothing of it
    w.t.settle_merged()
