"""Ownership grants: a rule conflict's files reach a task (A), a new file beside an owned one is
the task's (B), the same refusal twice stops the fix (C), builders run the repo's own check (D)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine.integrity import Scope, check
from factory_engine.profiles import build_profile
from factory_engine.stepkit import native, rules
from factory_engine.stepkit.fake import FakeTasks
from factory_engine.tasks import Out

from .test_integrity import commit, git, write
from .test_native import FakeAgent, call, env
from .test_rules import CONFLICT, T1, conflict_doc, conflict_repo, kit, ms

# ---- A: conflict files become grants ----


def test_a_conflict_files_are_validated(tmp_path: Path) -> None:
    sha = conflict_repo(tmp_path)
    good = {**CONFLICT, "files": ["architecture.yaml"]}
    assert rules.evaluate(conflict_doc(sha, good), kit(tmp_path))["outcome"] == "ready"
    hidden = ".factory/" + "scen" + "arios/x"
    for bad in ("../x.txt", "/etc/passwd", ".github/ci.yml", "specs/a.md", "src/*.ts", hidden,
                "changes/hello/plan.md"):  # fmt: skip
        res = rules.evaluate(conflict_doc(sha, {**CONFLICT, "files": [bad]}), kit(tmp_path))
        assert res["outcome"] == "refused" and res["retry"] is True, bad
        assert bad in res["log"]


def test_a_conflict_files_become_the_tasks_files_and_the_pr_line_says_so() -> None:
    named = {**CONFLICT, "rule": "Keep architecture.yaml current."}
    conflict = {**named, "task": "M1/T1", "files": ["architecture.yaml", ".github/x.yml"]}
    assigned = {"tasks": [], "conflicts": [conflict]}
    merged = rules.merge(ms(T1), assigned)
    assert merged[0]["tasks"][0]["files"] == ["src/a.ts", "architecture.yaml"]  # protected is cut
    out = rules.annotate(ms(T1), [conflict])
    assert "granted architecture.yaml to M1/T1" in rules.conflict_line(out[0])
    # a whole-change conflict goes to the first code task of the first milestone
    whole = {**conflict, "rule": "a.cfg lists modules", "task": "change", "files": ["a.cfg"]}
    docs = {"id": "T0", "files": ["README.md"]}
    merged = rules.merge(ms(docs, T1), {"conflicts": [whole]})
    assert merged[0]["tasks"][1]["files"] == ["src/a.ts", "a.cfg"]
    assert merged[0]["tasks"][0]["files"] == ["README.md"]
    # a protected glob the plan lists is never granted
    kept = rules.merge(ms(T1), assigned, protected=["architecture.yaml"])
    assert kept[0]["tasks"][0]["files"] == ["src/a.ts"]


# ---- B: a new file in an owned folder is the task's ----


@pytest.fixture
def proj(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q", "-b", "main")
    write(tmp_path, {"src/mod/public.ts": "export {}\n", "src/other/z.ts": "export {}\n"})
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    git(tmp_path, "checkout", "-qb", "task")
    return tmp_path


def test_b_a_new_file_beside_an_owned_one_is_not_outside(proj: Path) -> None:
    commit(proj, {"src/mod/wall.service.ts": "export {}\n"})
    res = check(proj, "main", Scope(files=["src/mod/public.ts"], label="task M1-gap1"))
    assert res.ok, res.text


def test_b_other_new_modified_or_foreign_files_stay_outside(proj: Path) -> None:
    commit(proj, {"src/other/new.ts": "x\n", "src/other/z.ts": "export const z = 1\n",
                  "src/mod/theirs.ts": "x\n", "src/mod/sub/deep.ts": "x\n"})  # fmt: skip
    scope = Scope(files=["src/mod/public.ts"], label="task T1", others=["src/mod/theirs.ts"])
    text = check(proj, "main", scope).text
    for p in ("src/other/new.ts", "src/other/z.ts", "src/mod/theirs.ts", "src/mod/sub/deep.ts"):
        assert f"outside task T1: {p}" in text


def test_b_a_protected_path_in_an_owned_folder_is_still_the_owners(proj: Path) -> None:
    commit(proj, {".github/w.yml": "x\n", ".github/v.yml": "x\n"})
    res = check(proj, "main", Scope(files=[".github/w.yml"]))
    assert any(v.kind == "owner" and "v.yml" in v.why for v in res.violations)


# ---- C: the same refusal twice stops at once ----

WHY = "M1-gap1 refused (retry 1 of 3):\nINTEGRITY FAIL outside task M1-gap1: architecture.yaml"
MORE = WHY + "\nINTEGRITY FAIL outside task M1-gap1: src/x.ts"
FIX_MS = {"id": "M1", "tasks": [{"id": "T1", "files": ["f.py"]}]}


def test_c_the_same_refused_files_twice_exhaust_the_fix(tmp_path: Path) -> None:
    tasks = FakeTasks({"finish": [Out(False, WHY, "refused"), Out(False, WHY, "refused")]})
    agent = FakeAgent()
    res = native.builder_fix(
        call("x", milestone=FIX_MS, kind="bug", log="x"), env(agent, tasks, tmp_path)
    )
    assert res.output is not None and res.output["status"] == "exhausted"
    assert "architecture.yaml" in res.log and len(agent.calls) == 2


def test_c_a_retry_refused_for_new_files_is_not_the_same_refusal(tmp_path: Path) -> None:
    tasks = FakeTasks({"finish": [Out(False, WHY, "refused"), Out(False, MORE, "refused")]})
    res = native.builder_fix(
        call("x", milestone=FIX_MS, kind="bug", log="x"), env(FakeAgent(), tasks, tmp_path)
    )
    assert res.output is not None and res.output["status"] == "failed"


def test_c_build_stops_a_task_refused_for_the_same_files_twice(tmp_path: Path) -> None:
    why = "T1 refused (retry 1 of 3):\nINTEGRITY FAIL outside task T1: architecture.yaml"
    tasks = FakeTasks({"runnable": Out(True, "T1"), "finish": Out(False, why, "refused")})
    agent = FakeAgent()
    res = native.build_tasks(
        call("x", milestone={"id": "M1", "tasks": [{"id": "T1"}]}), env(agent, tasks, tmp_path)
    )
    assert len(agent.calls) == 2 and "architecture.yaml" in res.log


# ---- D: builders run the repo's configured checks ----


def test_d_a_builder_may_run_the_configured_check_and_nothing_wider() -> None:
    def prof(**kw: Any) -> list[str]:
        p = build_profile(
            "builder", worktree=Path("/r/w"), repo=Path("/r"), runs=Path("/r/.factory/runs/x"),
            record_ref=None, **kw,
        )  # fmt: skip
        return list(p["permissions"]["allow"])

    allow = prof(checks=["scripts/ci-local --cheap", "pnpm lint && x"])
    assert (
        "Bash(scripts/ci-local --cheap *)" in allow and "Bash(./scripts/ci-local --cheap)" in allow
    )
    assert not any("&&" in a for a in allow)
    assert "Bash(sed *)" not in allow
    assert "Bash(scripts/ci-local --cheap *)" not in prof()


# ---- review round: what a conflict may grant, scope, checks, refusals ----

from factory_engine.cli_go import engine_plan  # noqa: E402
from factory_engine.profiles import check_rules  # noqa: E402
from factory_engine.tasks import Tasks  # noqa: E402

NAMED = {**CONFLICT, "rule": "Keep architecture.yaml and gate.sh current."}


def _grant_ms() -> list[dict[str, Any]]:
    return [
        {"id": "M1", "tasks": [{"id": "T1", "files": ["src/a.ts"]}]},
        {"id": "M2", "tasks": [{"id": "T2", "files": ["lib/", "conf/*.yaml", "gate.sh"]}]},
    ]


def test_conflict_never_grants_a_file_another_task_owns_or_the_rule_does_not_name() -> None:
    files = ["lib/architecture.yaml", "conf/architecture.yaml", "gate.sh", "other.txt",
             "architecture.yaml"]  # fmt: skip
    c = {**NAMED, "task": "M1/T1", "files": [*files, "architecture.yaml"]}
    merged = rules.merge(_grant_ms(), {"conflicts": [c]})
    assert merged[0]["tasks"][0]["files"] == ["src/a.ts", "architecture.yaml"]  # once
    line = rules.conflict_line(rules.annotate(_grant_ms(), [c])[0])
    assert "granted architecture.yaml to M1/T1" in line
    for f in ("lib/architecture.yaml", "conf/architecture.yaml", "gate.sh"):
        assert f"{f} is owned by a task of the plan" in line
    assert "other.txt is not named by the rule" in line
    assert "architecture.yaml was granted by an earlier conflict" in line


def test_conflict_does_not_grant_a_file_an_earlier_conflict_took() -> None:
    a = {**NAMED, "task": "M1/T1", "files": ["architecture.yaml"]}
    b = {**NAMED, "task": "M2/T2", "files": ["architecture.yaml"]}
    merged = rules.merge(_grant_ms(), {"conflicts": [a, b]})
    assert merged[1]["tasks"][0]["files"] == ["lib/", "conf/*.yaml", "gate.sh"]


def test_plan_protected_reaches_the_engine_plan_and_blocks_the_grant() -> None:
    block = {"milestones": [], "protected": ["architecture.yaml", 3]}
    plan = engine_plan(block, {"slug": "x"})
    assert plan["protected"] == ["architecture.yaml"]
    c = {**NAMED, "task": "M1/T1", "files": ["architecture.yaml"]}
    out = rules.annotate(_grant_ms(), [c], plan["protected"])
    assert "protected" in out[0]["notGranted"][0] and not out[0]["files"]


def test_a_new_file_may_not_be_one_a_later_milestone_task_owns(tmp_path: Path) -> None:
    plan = {"milestones": _grant_ms() + [{"id": "M3", "tasks": [{"id": "T3", "files": ["z/"]}]}]}
    plan["milestones"][0]["tasks"][0]["files"] = ["src/mod/a.ts"]
    plan["milestones"][1]["tasks"][0]["files"] = ["src/mod/later.ts"]
    scope = Tasks(tmp_path, plan, "M1").scope("T1", {}, [])
    assert "src/mod/later.ts" in scope.others and "z/" in scope.others
    assert "src/mod/a.ts" not in scope.others


def test_check_rules_grant_the_configured_invocation_only() -> None:
    assert check_rules(["bundle exec rubocop"]) == ["bundle exec rubocop", "bundle exec rubocop *"]
    assert "bundle *" not in check_rules(["bundle exec rubocop"])
    assert check_rules(["scripts/ci-local --cheap"]) == [
        "scripts/ci-local --cheap", "scripts/ci-local --cheap *",
        "./scripts/ci-local --cheap", "./scripts/ci-local --cheap *",
    ]  # fmt: skip
    both = check_rules(["bundle exec rubocop && bin/lint"])
    assert "bundle exec rubocop *" in both and "bin/lint" in both and "./bin/lint *" in both
    for bad in ("make lint; rm -rf x", "bundle exec $(x)", "a | b", "a > f", "a `b`", "a || b"):
        assert check_rules([bad]) == [], bad


def test_the_builder_brief_carries_the_configured_checks(tmp_path: Path) -> None:
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory/factory.yaml").write_text("checks:\n  - command: bundle exec rubocop\n")
    tasks = FakeTasks({"runnable": Out(True, "T1"), "finish": Out(True, "ok", "accepted")})
    agent = FakeAgent()
    native.build_tasks(
        call("x", milestone={"id": "M1", "tasks": [{"id": "T1"}]}), env(agent, tasks, tmp_path)
    )
    assert agent.calls[0].inputs["checks"] == ["bundle exec rubocop"]
    agent = FakeAgent()
    tasks = FakeTasks({"finish": Out(True, "ok", "accepted")})
    native.builder_fix(
        call("x", milestone=FIX_MS, kind="bug", log="x"), env(agent, tasks, tmp_path)
    )
    assert agent.calls[0].inputs["checks"] == ["bundle exec rubocop"]


def test_a_shrinking_refusal_is_progress_and_paths_keep_their_spaces(tmp_path: Path) -> None:
    two = "INTEGRITY FAIL outside task T1: a b.ts\nINTEGRITY FAIL outside task T1: c.ts"
    assert native.outside_files(two) == {"a b.ts", "c.ts"}
    one = "INTEGRITY FAIL outside task M1-gap1: a b.ts"
    tasks = FakeTasks({"finish": [Out(False, two, "refused"), Out(False, one, "refused")]})
    res = native.builder_fix(
        call("x", milestone=FIX_MS, kind="bug", log="x"), env(FakeAgent(), tasks, tmp_path)
    )
    assert res.output is not None and res.output["status"] == "failed"
