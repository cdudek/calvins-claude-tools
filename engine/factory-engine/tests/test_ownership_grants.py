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
    conflict = {**CONFLICT, "task": "M1/T1", "files": ["architecture.yaml", ".github/x.yml"]}
    assigned = {"tasks": [], "conflicts": [conflict]}
    merged = rules.merge(ms(T1), assigned)
    assert merged[0]["tasks"][0]["files"] == ["src/a.ts", "architecture.yaml"]  # protected is cut
    out = rules.annotate(ms(T1), [conflict])
    assert "granted architecture.yaml to M1/T1" in rules.conflict_line(out[0])
    # a whole-change conflict goes to the first code task of the first milestone
    whole = {**conflict, "task": "change", "files": ["a.cfg"]}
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
    tasks = FakeTasks({"finish": [Out(False, MORE, "refused"), Out(False, WHY, "refused")]})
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
    assert "Bash(scripts/ci-local *)" in allow and "Bash(./scripts/ci-local *)" in allow
    assert not any("&&" in a for a in allow)
    assert "Bash(sed *)" not in allow
    assert "Bash(scripts/ci-local *)" not in prof()
