"""Ownership: a new file beside an owned one is
the task's (B), the same refusal twice stops the fix (C), builders run the repo's own check (D)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine.integrity import Scope, check
from factory_engine.profiles import build_profile
from factory_engine.stepkit import native
from factory_engine.stepkit.fake import FakeTasks
from factory_engine.tasks import Out

from .test_integrity import commit, git, write
from .test_native import FakeAgent, call, env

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


def test_d_a_verifier_may_run_the_configured_check_and_nothing_wider() -> None:
    def prof(**kw: Any) -> list[str]:
        p = build_profile(
            "verifier", worktree=Path("/r/w"), repo=Path("/r"), runs=Path("/r/.factory/runs/x"),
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


# ---- review round: scope, checks, refusals ----

from factory_engine.cli_go import engine_plan  # noqa: E402
from factory_engine.profiles import check_rules  # noqa: E402
from factory_engine.tasks import Tasks  # noqa: E402


def _grant_ms() -> list[dict[str, Any]]:
    return [
        {"id": "M1", "tasks": [{"id": "T1", "files": ["src/a.ts"]}]},
        {"id": "M2", "tasks": [{"id": "T2", "files": ["lib/", "conf/*.yaml", "gate.sh"]}]},
    ]


def test_plan_protected_reaches_the_engine_plan() -> None:
    block = {"milestones": [], "protected": ["architecture.yaml", 3]}
    plan = engine_plan(block, {"slug": "x"})
    assert plan["protected"] == ["architecture.yaml"]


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


# ---- E: one existing test may change when the issue's own sentence requires it ----

ISSUE = "Notes are archived.\n- Deleting a note now archives it instead of removing it.\n"


def ask(wt: Path, test: Any, quote: str, block: Any = "test_delete") -> None:
    import json

    req = {"test": test, "quote": quote, "block": block}
    (wt / ".factory-test-edit.json").write_text(json.dumps(req))


def grant(proj: Path) -> tuple[str | None, str]:
    from factory_engine import tasks

    path, why, _ = tasks.test_edit_grant(proj, ISSUE, "main", [], "M1")
    return path, why


def test_e_a_real_quote_and_one_existing_test_is_granted(proj: Path) -> None:
    commit(proj, {"tests/test_notes.py": "def test_delete():\n    pass\n"})
    git(proj, "checkout", "-q", "main")
    git(proj, "merge", "-q", "task")
    git(proj, "checkout", "-qb", "task2")
    ask(proj, "tests/test_notes.py", "Deleting a note now archives it instead of removing it.")
    path, why = grant(proj)
    assert path == "tests/test_notes.py" and "archives" in why


@pytest.mark.parametrize(
    ("test", "quote", "word"),
    [
        ("tests/test_notes.py", "Deleting a note is fast.", "issue"),  # not in the issue
        ("tests/test_missing.py", "Notes are archived.", "exist"),  # not an existing test
        ("src/notes.py", "Notes are archived.", "test"),  # not a test file
        (["tests/a.py", "tests/b.py"], "Notes are archived.", "one"),  # a second file
    ],
)
def test_e_a_bad_request_is_refused(proj: Path, test: Any, quote: str, word: str) -> None:
    commit(proj, {"tests/test_notes.py": "def test_delete():\n    pass\n"})
    ask(proj, test, quote)
    path, why = grant(proj)
    assert path is None and word in why


def test_e_the_grant_lets_integrity_accept_only_that_test() -> None:
    from factory_engine import tasks

    recs = [{"t": "grant", "kind": "test", "M": "M1", "files": ["tests/test_notes.py"]}]
    scope = tasks.milestone_scope({}, {"id": "M1", "tasks": []}, recs, None)
    assert scope.allow_test_edits == ["tests/test_notes.py"]


def test_e_a_test_grant_flags_the_pr_for_sampling() -> None:
    from factory_engine.stepkit import publish

    assert not publish.test_edit_granted([])
    assert publish.test_edit_granted([{"t": "grant", "kind": "test", "M": "M1", "files": ["t.py"]}])


def test_e_the_request_file_is_never_committed_and_is_deleted_once_granted(proj: Path) -> None:
    from factory_engine import tasks

    tasks.exclude_request(proj)  # what `Tasks.start` does for every task worktree
    commit(proj, {"tests/test_notes.py": "def test_delete():\n    pass\n"})
    git(proj, "checkout", "-q", "main")
    git(proj, "merge", "-q", "task")
    git(proj, "checkout", "-qb", "task2")
    ask(proj, "tests/test_notes.py", "Notes are archived.")
    write(proj, {"src/mod/x.ts": "export {}\n"})
    git(proj, "add", "-A")  # the builder's own commit, a later `git add -A`
    git(proj, "commit", "-qm", "builder commit")
    assert ".factory-test-edit.json" not in git(proj, "show", "--name-only", "--format=", "HEAD")
    assert (proj / ".factory-test-edit.json").exists()
    grant(proj)
    assert not (proj / ".factory-test-edit.json").exists()  # read once, then gone


# ---- F: a redesign retires many tests, each tied to an issue or delta sentence ----

TWO = "def test_old():\n    pass\n"


def ask_many(wt: Path, items: list[dict[str, Any]]) -> None:
    import json

    (wt / ".factory-test-edit.json").write_text(json.dumps({"tests": items}))


def many(proj: Path) -> tuple[list[Any], str]:
    from factory_engine import tasks

    return tasks.test_edit_grants(proj, ISSUE, "main", [], "M1")


def with_tests(proj: Path) -> None:
    commit(proj, {"tests/test_a.py": TWO, "tests/test_b.py": TWO})
    git(proj, "checkout", "-q", "main")
    git(proj, "merge", "-q", "task")
    git(proj, "checkout", "-qb", "task2")


def test_f_many_tests_and_a_whole_file_are_granted_at_once(proj: Path) -> None:
    with_tests(proj)
    q = "Deleting a note now archives it instead of removing it."
    ask_many(proj, [
        {"test": "tests/test_a.py", "quote": q, "block": "test_old"},
        {"test": "tests/test_b.py", "quote": q, "delete": True},
    ])  # fmt: skip
    got, why = many(proj)
    assert why == "" and [(g[0], g[2], g[3]) for g in got] == [
        ("tests/test_a.py", "test_old", False),
        ("tests/test_b.py", "", True),
    ]


def test_f_one_refused_item_grants_none(proj: Path) -> None:
    with_tests(proj)
    ask_many(proj, [
        {"test": "tests/test_a.py", "quote": "Notes are archived.", "block": "test_old"},
        {"test": "tests/test_b.py", "quote": "Not in the issue.", "delete": True},
    ])  # fmt: skip
    got, why = many(proj)
    assert got == [] and "issue" in why


def test_f_a_granted_delete_passes_integrity_and_an_ungranted_one_does_not(proj: Path) -> None:
    with_tests(proj)
    commit(proj, {"tests/test_b.py": None})
    allowed = Scope(files=[], allow_test_edits=["tests/test_b.py"],
                    granted={"tests/test_b.py": set()}, granted_delete=["tests/test_b.py"])  # fmt: skip
    assert check(proj, "task", allowed).ok
    plain = Scope(files=[], allow_test_edits=["tests/test_b.py"])
    assert "the file is deleted" in check(proj, "task", plain).text


def test_f_the_ledger_grants_become_the_milestone_scope() -> None:
    from factory_engine import tasks

    recs = [{"t": "grant", "kind": "test", "M": "M1", "files": ["tests/test_b.py"], "delete": True}]
    scope = tasks.milestone_scope({}, {"id": "M1", "tasks": []}, recs, None)
    assert scope.granted_delete == ["tests/test_b.py"]


def test_f_a_verbatim_clause_is_a_quote_in_the_many_form_only(proj: Path) -> None:
    with_tests(proj)
    clause = "archives it instead of removing"
    ask_many(proj, [{"test": "tests/test_a.py", "quote": clause, "block": "test_old"}])
    got, why = many(proj)
    assert why == "" and got[0][0] == "tests/test_a.py"
    ask(proj, "tests/test_a.py", clause, "test_old")  # the single form wants a whole sentence
    assert grant(proj)[0] is None


def test_f_a_refusal_names_the_test_and_keeps_the_request(proj: Path) -> None:
    with_tests(proj)
    ask_many(proj, [{"test": "tests/test_b.py", "quote": "archives it", "delete": True}])
    got, why = many(proj)
    assert got == [] and "tests/test_b.py" in why and "4 words" in why
    assert (proj / ".factory-test-edit.json").exists()  # the builder amends it
