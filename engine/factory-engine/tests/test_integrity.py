"""Test integrity: the four kept rules and the defect regressions, on real temporary repos."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from factory_engine import integrity
from factory_engine.integrity import Result, Scope, check, may_touch


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(repo), *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip


def write(repo: Path, files: dict[str, str | None]) -> None:
    for name, text in files.items():
        p = repo / name
        if text is None:
            p.unlink()
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q", "-b", "main")
    write(tmp_path, {
        "src/a.ts": "export const a = 1\n",
        "src/a.test.ts": 'it("adds", () => {\n  expect(1).toBe(1)\n})\n',
        "src/b.ts": "export const b = 1\n",
        "README.md": "x\n",
    })  # fmt: skip
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    git(tmp_path, "checkout", "-qb", "task")
    return tmp_path


def commit(repo: Path, files: dict[str, str | None]) -> None:
    write(repo, files)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "work", "--allow-empty")


def run(repo: Path, **kw: object) -> Result:
    kw.setdefault("files", ["src/a.ts"])  # type: ignore[arg-type]
    return check(repo, "main", Scope(**kw))  # type: ignore[arg-type]


def whys(res: Result) -> str:
    return "\n".join(v.why for v in res.violations)


def test_a_change_inside_the_tasks_files_with_a_new_test_beside_it_is_clean(repo: Path) -> None:
    commit(repo, {"src/a.ts": "export const a = 2\n", "src/a.spec.ts": 'it("x", () => {})\n'})
    assert run(repo).ok


def test_a_path_of_another_task_is_refused_as_outside_the_task(repo: Path) -> None:
    commit(repo, {"src/b.ts": "export const b = 2\n"})
    res = run(repo, label="task T1")
    assert not res.ok and "outside task T1: src/b.ts" in whys(res) and not res.owner


def test_a_new_test_far_from_the_tasks_files_is_refused(repo: Path) -> None:
    commit(repo, {"elsewhere/x.test.ts": 'it("x", () => {})\n'})
    assert "outside task: elsewhere/x.test.ts" in whys(run(repo))


def test_the_outside_refusal_names_where_the_file_may_go(repo: Path) -> None:
    commit(repo, {"src/b.ts": "export const b = 2\n"})
    res = run(
        repo, label="task T7", files=["src/a.ts", "tests/fx/"], allow_test_edits=["test/fx.test.ts"]
    )
    first, *rest = whys(res).splitlines()
    assert first == "outside task T7: src/b.ts"
    hint = " ".join(rest)
    assert "T7 may change only: src/a.ts, tests/fx/" in hint
    assert "add blocks to these tests: test/fx.test.ts" in hint


def test_the_outside_hint_list_is_capped(repo: Path) -> None:
    commit(repo, {"src/b.ts": "export const b = 2\n"})
    many = [f"tests/t{i}.test.ts" for i in range(45)]
    hint = whys(run(repo, allow_test_edits=many))
    assert "t29.test.ts" in hint and "t30.test.ts" not in hint and "…and 15 more" in hint


def test_the_outside_refusal_of_a_long_plan_still_names_the_file_in_its_tail(repo: Path) -> None:
    tests = [f"test/some/longer/folder/name/module-{i:04}.integration.test.ts" for i in range(900)]
    commit(repo, {"elsewhere/new.ts": "x\n"})
    text = whys(run(repo, files=[f"src/{t}" for t in tests], allow_test_edits=tests))
    assert "outside task: elsewhere/new.ts" in text[-1500:] and "more" in text


def test_a_task_glob_owns_what_it_matches(repo: Path) -> None:
    commit(repo, {"src/b.ts": "export const b = 2\n"})
    assert run(repo, files=["src/*.ts"]).ok


@pytest.mark.parametrize(
    "path", [".github/workflows/ci.yml", "specs/x.md", "changes/x/plan.md", ".factory/x.py"]
)
def test_a_protected_path_goes_to_the_owner(repo: Path, path: str) -> None:
    commit(repo, {path: "x\n"})
    res = run(repo)
    assert [v.kind for v in res.violations] == ["owner"]
    assert f"protected path changed: {path}" in whys(res)


def test_a_protected_path_the_task_lists_exactly_is_its_own_but_a_plan_glob_never_is(
    repo: Path,
) -> None:
    commit(repo, {".github/workflows/ci.yml": "x\n", "config/x.yml": "x\n"})
    own = run(repo, files=[".github/workflows/ci.yml", "config/x.yml"])
    assert own.ok  # defect 9
    plan = run(repo, files=[".github/workflows/ci.yml", "config/x.yml"], protected=["config/*"])
    assert [v.why for v in plan.violations] == ["protected path changed: config/x.yml"]
    approved = run(
        repo, files=["config/x.yml"], protected=["config/*"], owner_ok=["config/x.yml"],
    )  # fmt: skip
    assert "config/x.yml" not in whys(approved)  # the owner's answer, recorded as a grant


def test_an_existing_test_may_not_be_edited_or_deleted(repo: Path) -> None:
    commit(repo, {"src/a.test.ts": 'it("adds", () => {})\n'})
    assert "existing test changed or deleted: src/a.test.ts" in whys(run(repo))
    commit(repo, {"src/a.test.ts": None})
    assert "existing test changed or deleted" in whys(run(repo))


def test_an_allowed_test_edit_may_only_grow(repo: Path) -> None:
    grown = 'it("adds", () => {\n  expect(1).toBe(1)\n})\nit("more", () => {})\n'
    commit(repo, {"src/a.test.ts": grown})
    assert run(repo, allow_test_edits=["src/a.test.ts"]).ok
    commit(repo, {"src/a.test.ts": 'it("more", () => {})\n'})
    res = run(repo, allow_test_edits=["src/a.test.ts"])
    assert "block adds: test block removed or renamed" in whys(res)


def test_a_count_of_blocks_with_one_name_may_not_drop(repo: Path) -> None:
    two = 'it("adds", () => {})\nit("adds", () => {})\n'
    commit(repo, {"src/a.test.ts": two})
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "task")
    git(repo, "checkout", "-qb", "task2")
    commit(repo, {"src/a.test.ts": 'it("adds", () => {})\n'})
    res = check(repo, "main", Scope(files=[], allow_test_edits=["src/a.test.ts"]))
    assert "block count dropped from 2 to 1" in whys(res)


def test_a_testchanges_rename_or_removal_lets_a_block_go(repo: Path) -> None:
    commit(repo, {"src/a.test.ts": 'it("sums", () => {})\n'})
    allow = ["src/a.test.ts"]
    assert not run(repo, allow_test_edits=allow).ok
    rename = [{"file": "src/a.test.ts", "block": "adds", "to": "sums"}]
    assert run(repo, allow_test_edits=allow, test_changes=rename).ok
    commit(repo, {"src/a.test.ts": "// nothing left\n"})
    remove = [{"file": "src/a.test.ts", "block": "adds", "remove": True, "why": "obsolete"}]
    assert run(repo, allow_test_edits=allow, test_changes=remove).ok


def test_a_test_change_for_a_file_outside_allow_test_edits_is_ignored(repo: Path) -> None:
    commit(repo, {"src/a.test.ts": 'it("sums", () => {})\n'})
    rename = [{"file": "src/a.test.ts", "block": "adds", "to": "sums"}]
    assert "existing test changed" in whys(run(repo, test_changes=rename))


def test_a_deleted_allowed_test_file_needs_its_blocks_listed(repo: Path) -> None:
    commit(repo, {"src/a.test.ts": None})
    allow = ["src/a.test.ts"]
    assert "the file is deleted" in whys(run(repo, allow_test_edits=allow))
    gone = [{"file": "src/a.test.ts", "deleteFile": True, "removed": ["adds"]}]
    assert run(repo, allow_test_edits=allow, test_changes=gone).ok
    partial = [{"file": "src/a.test.ts", "deleteFile": True, "removed": ["other"]}]
    assert "no `removed` entry names: adds" in whys(
        run(repo, allow_test_edits=allow, test_changes=partial)
    )


def test_a_json_fixture_may_only_gain_keys(repo: Path) -> None:
    commit(repo, {"tests/f.json": json.dumps({"a": 1, "b": [1]})})
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "task")
    git(repo, "checkout", "-qb", "t2")
    commit(repo, {"tests/f.json": json.dumps({"a": 1})})
    res = check(repo, "main", Scope(files=[], allow_test_edits=["tests/f.json"]))
    assert "may only gain keys" in whys(res)


@pytest.mark.parametrize(
    "line",
    ["it.only('x', () => {})", "x.skip('y')", "run || true", "@pytest.mark.skip", "xit('z')"],
)
def test_an_added_skip_or_focus_marker_is_refused(repo: Path, line: str) -> None:
    commit(repo, {"src/new.test.ts": f"{line}\n"})
    assert "added line contains" in whys(run(repo, files=["src/"]))


def test_exit_calls_are_not_the_xit_skip(repo: Path) -> None:  # defect 17
    commit(repo, {"src/a.ts": "process.exit(1)\nsys.exit(2)\n"})
    assert run(repo).ok


@pytest.mark.parametrize("pat", ["eslint-disable", "@ts-ignore", "# noqa", "biome-ignore"])
def test_an_added_lint_suppression_in_code_is_refused(repo: Path, pat: str) -> None:
    commit(repo, {"src/a.ts": f"// {pat}\nexport const a = 2\n"})
    assert f"added lint suppression {pat}" in whys(run(repo))


def test_a_suppression_in_docs_or_an_existing_test_is_not_flagged_here(repo: Path) -> None:
    commit(repo, {"README.md": "use # noqa sparingly\n"})
    assert "suppression" not in whys(run(repo, files=["README.md"]))


def test_the_scripts_of_package_json_are_the_owners_the_rest_is_not(repo: Path) -> None:
    commit(repo, {"package.json": json.dumps({"scripts": {"test": "vitest"}, "name": "x"})})
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "task")
    git(repo, "checkout", "-qb", "t2")
    commit(repo, {"package.json": json.dumps({"scripts": {"test": "true"}, "name": "x"})})
    res = run(repo, files=["package.json"])
    assert [v.kind for v in res.violations] == ["owner"]
    assert "the scripts of package.json" in whys(res)
    commit(repo, {"package.json": json.dumps({"scripts": {"test": "vitest"}, "name": "y"})})
    assert run(repo, files=["package.json"]).ok


def test_a_new_package_json_has_no_scripts_to_weaken_but_is_still_scanned(repo: Path) -> None:
    commit(repo, {"package.json": json.dumps({"scripts": {"test": "vitest || true"}})})
    res = run(repo, files=["package.json"])
    assert "protected" not in whys(res) and "added line contains || true" in whys(res)  # defect 18


def test_a_declared_baseline_may_improve_never_worsen(repo: Path) -> None:
    commit(repo, {"limits.json": json.dumps({"max": 10})})
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "task")
    git(repo, "checkout", "-qb", "t2")
    base = {"limits.json": "lower-is-better"}
    commit(repo, {"limits.json": json.dumps({"max": 8})})
    assert run(repo, files=["limits.json"], baselines=base).ok
    commit(repo, {"limits.json": json.dumps({"max": 12})})
    res = run(repo, files=["limits.json"], baselines=base)
    assert [v.kind for v in res.violations] == ["owner"] and "got worse" in whys(res)


def test_an_undeclared_baseline_file_is_the_owners(repo: Path) -> None:
    commit(repo, {".fitness/x.json": "{}\n", "src/coverage-baseline.json": "{}\n"})
    res = run(repo, files=["src/"])
    assert whys(res).count("baseline changed") == 2 and len(res.owner) == 2


def test_a_declared_baseline_renamed_with_the_same_content_is_fine(repo: Path) -> None:
    commit(repo, {"a-baseline.json": json.dumps({"n": 1})})
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "task")
    git(repo, "checkout", "-qb", "t2")
    git(repo, "mv", "a-baseline.json", "b-baseline.json")
    git(repo, "commit", "-qm", "rename")
    base = {"a-baseline.json": "lower-is-better", "b-baseline.json": "lower-is-better"}
    assert run(repo, files=[], baselines=base).ok


# ---- moves: a rename is not a new file, a moved baseline key is not a removed one ----


def _on_main(repo: Path, files: dict[str, str | None]) -> None:
    commit(repo, files)
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "task")
    git(repo, "checkout", "-qb", "t2")


OLD_SH = "set -e\nrun one\nrun two || true\nrun three\nrun four\n"


def test_a_moved_file_with_an_unchanged_or_true_passes(repo: Path) -> None:
    _on_main(repo, {"ops/replay.sh": OLD_SH})
    git(repo, "mv", "ops/replay.sh", "scripts/replay.sh") if (
        repo / "scripts"
    ).mkdir() is None else 0
    git(repo, "commit", "-qm", "move")
    assert run(repo, files=["scripts/", "ops/"]).ok


def test_a_new_or_true_in_a_moved_file_still_fails(repo: Path) -> None:
    _on_main(repo, {"ops/replay.sh": OLD_SH})
    (repo / "scripts").mkdir()
    git(repo, "mv", "ops/replay.sh", "scripts/replay.sh")
    commit(repo, {"scripts/replay.sh": OLD_SH + "run five || true\n"})
    assert "added line contains || true" in whys(run(repo, files=["scripts/", "ops/"]))


BL = {"a": {"/ops/h.ts": {"x": 3, "y": 1}, "/ops/g.ts": {"x": 1}}}


def _moved_baseline(repo: Path, key_value: dict[str, int]) -> Result:
    _on_main(repo, {"ops/h.ts": "export const h = 1\n", "bl.json": json.dumps(BL)})
    (repo / "scripts").mkdir()
    git(repo, "mv", "ops/h.ts", "scripts/h.ts")
    moved = {"a": {"/scripts/h.ts": key_value, "/ops/g.ts": {"x": 1}}}
    commit(repo, {"bl.json": json.dumps(moved)})
    return run(
        repo, files=["scripts/", "ops/", "bl.json"], baselines={"bl.json": "lower-is-better"}
    )


def test_a_moved_baseline_key_with_equal_or_lower_counts_passes(repo: Path) -> None:
    assert _moved_baseline(repo, {"x": 3, "y": 1}).ok


def test_a_moved_baseline_key_with_a_raised_count_fails(repo: Path) -> None:
    res = _moved_baseline(repo, {"x": 4, "y": 1})
    assert [v.kind for v in res.violations] == ["owner"] and "is new" in whys(res)


def test_a_baseline_key_of_a_deleted_file_is_a_shrink_when_lower_is_better(repo: Path) -> None:
    _on_main(repo, {"ops/h.ts": "export const h = 1\n", "bl.json": json.dumps(BL)})
    git(repo, "rm", "-q", "ops/h.ts")
    commit(repo, {"bl.json": json.dumps({"a": {"/ops/g.ts": {"x": 1}}})})
    res = run(repo, files=["ops/", "bl.json"], baselines={"bl.json": "lower-is-better"})
    assert res.ok


def test_a_baseline_key_removed_is_worse_when_higher_is_better() -> None:
    assert "removed" in (integrity._worse({"a": 1, "b": 2}, {"a": 1}, lower=False) or "")


def test_a_string_leaf_has_no_direction_only_the_numbers_carry_the_verdict() -> None:
    old = {"f": {"metric": 170, "sha256": "aa", "symbol": "K"}}
    for lower in (True, False):  # a hash or label changing is not a regression either way
        same = {"f": {"metric": 170, "sha256": "bb", "symbol": "K"}}
        assert integrity._worse(old, same, lower) is None
    down = {"f": {"metric": 167, "sha256": "bb", "symbol": "K"}}
    up = {"f": {"metric": 171, "sha256": "bb", "symbol": "K"}}
    assert integrity._worse(old, down, lower=True) is None
    assert "got worse" in (integrity._worse(old, up, lower=True) or "")
    assert "got worse" in (integrity._worse(old, down, lower=False) or "")
    assert integrity._worse(old, {"f": {"metric": "x", "sha256": "aa", "symbol": "K"}}, True)


def type_error(line: int, sha: str = "aa", **kw: Any) -> dict[str, Any]:
    return {"file": "a.py", "line": line, "column": 4, "code": "no-untyped-def",
            "message": "no return type", "source_sha256": sha, **kw}  # fmt: skip


def test_recorded_errors_that_only_moved_or_went_are_not_worse() -> None:
    old = {"diagnostics": [type_error(5), type_error(9)]}
    was = {"line": 5, "source_sha256": "aa"}
    moved = [type_error(7, "bb", rekeyed_from=was), type_error(11, "bb")]
    assert integrity._worse(old, {"diagnostics": moved}, lower=True) is None
    assert integrity._worse({"diagnostics": moved}, old, lower=True) is None
    assert integrity._worse(old, {"diagnostics": moved[:1]}, lower=True) is None


@pytest.mark.parametrize(
    "new",
    [
        [type_error(7), type_error(11), type_error(13)],  # one more of the same
        [type_error(5), type_error(9, message="other")],
        [type_error(5), type_error(9, code="other")],
        [type_error(5), type_error(9, column=8)],
        [type_error(5), type_error(9, file="b.py")],
        [type_error(5), type_error(9, severity="error")],
    ],
)
def test_one_new_or_changed_recorded_error_is_worse(new: list[dict[str, Any]]) -> None:
    old = {"diagnostics": [type_error(5), type_error(9)]}
    assert "grew" in (integrity._worse(old, {"diagnostics": new}, lower=True) or "")


def test_a_line_that_is_no_position_still_counts() -> None:
    old, new = [{"file": "a.py", "line": 80}], [{"file": "a.py", "line": 90}]  # a measured value
    assert integrity._worse(old, new, lower=True)
    a, b = [type_error(5)], [type_error(7)]
    assert integrity._worse(a, b, lower=False)  # a floor's list is compared as it stands


def test_a_removed_map_key_is_a_shrink_a_new_key_or_a_raised_value_is_worse() -> None:
    old = {"/a.ts": {"x": 3}, "/b.ts": {"x": 1}}
    assert integrity._worse(old, {"/a.ts": {"x": 3}}, lower=True) is None
    assert "is new" in (integrity._worse(old, {**old, "/c.ts": {"x": 1}}, lower=True) or "")
    assert "got worse" in (integrity._worse(old, {**old, "/a.ts": {"x": 4}}, lower=True) or "")


def test_outside_the_task_on_a_plain_path_is_the_builders_on_a_protected_one_the_owners(
    repo: Path,
) -> None:
    commit(repo, {"test/x.test.ts": 'it("n", () => {})\n', ".github/w.yml": "x\n"})
    kinds = {
        v.why.splitlines()[0].rpartition(": ")[2]: v.kind
        for v in run(repo, files=["src/a.ts"]).violations
    }
    assert kinds == {"test/x.test.ts": "fix", ".github/w.yml": "owner"} or (
        kinds["test/x.test.ts"] == "fix" and kinds[".github/w.yml"] == "owner"
    )


# ---- repair (gap) rounds ----


def test_a_repair_round_may_add_a_test_anywhere_but_not_edit_one_or_add_code(repo: Path) -> None:
    commit(repo, {"elsewhere/new.test.ts": 'it("x", () => {})\n'})
    assert run(repo, repair=True).ok  # defect 66
    commit(repo, {"elsewhere/code.ts": "export {}\n"})
    assert "outside task: elsewhere/code.ts" in whys(run(repo, repair=True))
    commit(repo, {"src/a.test.ts": "// gone\n"})
    assert "existing test changed" in whys(run(repo, repair=True))


def test_a_repair_round_may_edit_a_test_this_change_wrote_but_none_from_before(
    repo: Path,
) -> None:
    """Owner, 2026-12-12 (f10): a review found a test an earlier task of this change weakened, and
    the fix round was refused for editing it. Tests that exist before the change stay locked."""
    before = git(repo, "rev-parse", "main").strip()
    git(repo, "checkout", "-q", "main")
    commit(repo, {"src/c.test.ts": 'it("c", () => {\n  expect(1).toBe(1)\n})\n'})  # earlier task
    git(repo, "checkout", "-qB", "task")
    commit(repo, {"src/c.test.ts": 'it("c", () => {\n  expect(2).toBe(2)\n})\n'})
    assert "existing test changed" in whys(run(repo, repair=True))  # without the change's base
    assert run(repo, repair=True, before=before).ok
    assert "existing test changed" in whys(run(repo, before=before))  # a task, not a repair round
    commit(repo, {"src/a.test.ts": "// gone\n"})
    assert "existing test changed or deleted: src/a.test.ts" in whys(
        run(repo, repair=True, before=before)
    )


def test_a_round_owns_the_paths_the_ledger_granted_and_only_in_a_repair(repo: Path) -> None:
    commit(repo, {"ARCHITECTURE.md": "# map\n", "src/b.ts": "export const b = 2\n"})
    assert "outside task: ARCHITECTURE.md" in whys(run(repo))  # defect 61: no grant, no scope
    both = ["ARCHITECTURE.md", "src/b.ts"]
    assert run(repo, repair=True, grants=both).ok
    assert not run(repo, grants=both).ok  # a plain task ignores grants


def test_a_repair_round_may_touch_what_the_approved_may_touch_covers(repo: Path) -> None:
    commit(repo, {"src/b.ts": "export const b = 2\n"})
    assert run(repo, repair=True, may_touch=["src/*.ts"]).ok
    assert not run(repo, repair=True, may_touch=["lib/*.ts"]).ok
    assert not run(repo, may_touch=["src/*.ts"]).ok  # only a repair round reads it


def test_star_never_crosses_a_slash_and_wildcard_first_segments_match_nothing() -> None:
    assert may_touch("src/api/x.ts", ["src/api/*.ts"])
    assert not may_touch("src/api/deep/x.ts", ["src/api/*"])
    assert not may_touch("src/x.ts", ["*/x.ts"]) and not may_touch("a/b.ts", ["a/**"])
    assert may_touch("tests/api/x.ts", ["tests/api/"])


def test_an_unresolvable_base_or_target_is_a_refusal_never_a_pass(repo: Path) -> None:
    assert "cannot resolve nope" in whys(check(repo, "nope", Scope(files=[])))
    assert "cannot resolve target" in whys(check(repo, "main", Scope(files=[], target="0" * 40)))


def test_what_is_new_is_decided_by_the_recorded_target_not_the_base_ref(repo: Path) -> None:
    commit(repo, {"src/late.test.ts": 'it("late", () => {})\n'})
    assert run(repo).ok  # absent on main: new
    git(repo, "checkout", "-qb", "integration", "main")
    write(repo, {"src/late.test.ts": 'it("late", () => {})\n'})
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "the integration tip already has it")
    tip = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "task")
    assert "existing test changed" in whys(run(repo, target=tip))


# ---- the coordinator exemptions: the engine's own writes at the release regate ----

PLAN = '# Plan\n\n```json factory\n{"milestones": []}\n```\n\nlog\n'
DELTA = "# Delta\n\n## ADDED\n\n### specs/s.md\n\n- req-1: it does x\n"


@pytest.fixture
def change(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q", "-b", "main")
    write(tmp_path, {
        "src/a.ts": "a\n", "specs/s.md": "# S\n\n- req-0: old\n",
        "changes/s/plan.md": PLAN, "changes/s/delta.md": DELTA, "ARCHITECTURE.md": "# map\n",
    })  # fmt: skip
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "approved")
    git(tmp_path, "checkout", "-qb", "run")
    return tmp_path


def coordinator(repo: Path, **kw: object) -> Result:
    kw.setdefault("files", ["src/a.ts"])
    return check(repo, "main", Scope(approved="main", change="s", **kw))  # type: ignore[arg-type]


def test_a_plan_log_line_below_the_block_is_the_engines(change: Path) -> None:
    commit(change, {"changes/s/plan.md": PLAN + "more\n"})
    assert coordinator(change).ok


def test_a_changed_plan_block_is_refused(change: Path) -> None:
    commit(change, {"changes/s/plan.md": PLAN.replace("[]", '[{"id": "M9"}]')})
    assert "protected path changed: changes/s/plan.md" in whys(coordinator(change))


def test_the_plan_is_not_exempt_without_a_coordinator_scope(change: Path) -> None:
    commit(change, {"changes/s/plan.md": PLAN + "more\n"})
    assert not check(change, "main", Scope(files=["src/a.ts"])).ok


def test_the_runs_own_files_in_the_change_folder_are_free(change: Path) -> None:
    commit(change, {"changes/s/evidence/M1/v.md": "x\n", "changes/s/fixes.md": "x\n",
                    "changes/s/checks-M1.md": "x\n"})  # fmt: skip
    assert coordinator(change).ok


def test_another_file_in_the_change_folder_is_refused(change: Path) -> None:
    commit(change, {"changes/s/intent.md": "x\n", "changes/other/evidence/x.md": "x\n"})
    out = whys(coordinator(change))
    assert "changes/s/intent.md" in out and "changes/other/evidence/x.md" in out


def test_the_approved_delta_applied_to_a_spec_is_the_engines(change: Path) -> None:
    commit(change, {"specs/s.md": "# S\n\n- req-0: old\n- req-1: it does x\n"})
    assert coordinator(change).ok


def test_a_spec_edit_beyond_the_delta_is_refused(change: Path) -> None:
    commit(change, {"specs/s.md": "# S\n\n- req-0: old\n- req-1: it does y\n"})
    assert "protected path changed: specs/s.md" in whys(coordinator(change))


def test_delta_addenda_are_allowed_and_an_edit_of_the_delta_is_not(change: Path) -> None:
    commit(change, {"changes/s/delta.md": DELTA + "\n## Addenda (decided during the run)\n\n- a\n"})
    assert coordinator(change).ok
    commit(change, {"changes/s/delta.md": DELTA.replace("does x", "does z")})
    assert "changes/s/delta.md" in whys(coordinator(change))


def test_an_architecture_doc_needs_the_grant_that_names_it(change: Path) -> None:
    commit(change, {"ARCHITECTURE.md": "# new map\n"})
    assert "outside" in whys(coordinator(change))
    assert coordinator(change, arch=["ARCHITECTURE.md"]).ok
    assert not coordinator(change, arch=["AGENTS.md"]).ok


def test_an_ordinary_file_is_not_opened_by_an_architecture_grant(change: Path) -> None:
    commit(change, {"lib/other.ts": "x\n"})  # not beside src/a.ts: a new file there is its own
    assert not coordinator(change, arch=["lib/other.ts"]).ok


def test_content_the_approval_commit_carried_is_not_a_change(change: Path) -> None:
    git(change, "checkout", "-q", "main")
    git(change, "checkout", "-qb", "appr")
    commit(change, {"changes/s/intent.md": "approved\n"})
    git(change, "checkout", "-q", "run")
    commit(change, {"changes/s/intent.md": "approved\n"})
    res = check(change, "main", Scope(files=["src/a.ts"], approved="appr"))
    assert res.ok
    commit(change, {"changes/s/intent.md": "edited\n"})
    assert not check(change, "main", Scope(files=["src/a.ts"], approved="appr")).ok


def test_what_a_base_sync_brought_in_is_not_blamed_on_the_milestone(repo: Path) -> None:
    """Run 140 M1: main and the integration tip were merged into the milestone, and ci.yml,
    README.md, package.json scripts and another milestone's files were refused as M1's."""
    git(repo, "branch", "cut", "main")  # the target the milestone was cut from; main then moves
    git(repo, "checkout", "-q", "main")
    write(repo, {"package.json": '{"scripts": {"a": "1"}}\n'})
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "main moves")
    git(repo, "checkout", "-qb", "side", "main")
    commit(repo, {".github/workflows/ci.yml": "on: push\n", "README.md": "y\n",
                  "src/other.ts": "o\n", "src/a.test.ts": "changed\n"})  # fmt: skip
    git(repo, "checkout", "-q", "task")
    commit(repo, {"src/a.ts": "export const a = 2\n"})
    git(repo, "merge", "-q", "--no-edit", "-m", "Merge integration into task", "side")
    git(repo, "merge", "-q", "--no-edit", "main")
    res = check(repo, "cut", Scope(files=["src/a.ts"]))
    assert res.ok, whys(res)
    commit(repo, {"README.md": "mine\n"})  # editing a synced file afterwards is the builder's
    later = whys(check(repo, "cut", Scope(files=["src/a.ts"])))
    assert "outside" in later and "README.md" in later


TABLE_BLOCKS = {
    "identifier": "test.each(TABLE)('adds %s', (a) => {\n  expect(a).toBe(1)\n})\n",
    "array": "it.each([\n  [1, ':)', 'it\\'s ('], // )\n  [2, [3, 4], fn(5)],\n])(\n  'adds %s',\n  (a) => {\n    expect(a).toBe(1)\n  },\n)\n",
    "template": "test.each`\n  a    | b\n  ${1} | ${f(2)}\n`('adds %s', ({ a }) => {\n  expect(a).toBe(1)\n})\n",
    "describe": "describe.each(TABLE)('adds %s', () => {\n  expect(1).toBe(1)\n})\n",
    "for": "test.concurrent.for<[number]>([[1]])('adds %s', ([a]) => {\n  expect(a).toBe(1)\n})\n",
    "string table": "it.each('ab')('adds %s', (a) => {\n  expect(a).toBe(1)\n})\n",
}
OTHER = "it('other', () => {\n  expect(2).toBe(2)\n})\n"


@pytest.mark.parametrize("shape", TABLE_BLOCKS)
def test_an_each_block_is_one_named_block_on_both_sides(shape: str) -> None:
    text = TABLE_BLOCKS[shape] + OTHER
    assert integrity._blocks(text, False) == {"adds %s": 1, "other": 1}
    assert any("expect(" in ln for ln in integrity._asserts(text, False)["adds %s"])


@pytest.mark.parametrize("shape", TABLE_BLOCKS)
def test_removing_or_emptying_an_each_block_is_reported(repo: Path, shape: str) -> None:
    block = TABLE_BLOCKS[shape]
    commit(repo, {"src/c.test.ts": block + OTHER})
    git(repo, "branch", "-f", "main", "HEAD")
    scope = {"files": [], "allow_test_edits": ["src/c.test.ts"]}
    commit(repo, {"src/c.test.ts": block + OTHER + "it('new', () => {})\n"})
    assert run(repo, **scope).ok
    assert integrity._granted_edit(block, block.replace("expect(", "void("), "c.test.ts", "x")
    commit(repo, {"src/c.test.ts": OTHER})
    assert "block adds %s: test block removed or renamed" in whys(run(repo, **scope))


def test_a_skipped_each_block_is_reported(repo: Path) -> None:
    commit(repo, {"src/a.spec.ts": "test.skip.each(TABLE)('x %s', () => {})\n"})
    assert "added line contains .skip.each" in whys(run(repo))


def test_the_table_scan_stays_linear_on_a_large_file() -> None:
    text = "it.each([\n" + "  ['a', 1],\n" * 50_000 + "])('big', () => {})\n" + "\n" * 50_000
    text += "it.each([ /* never closed\n" * 200
    start = time.monotonic()
    assert integrity._blocks(text, False)["big"] == 1
    assert time.monotonic() - start < 10


def picture(repo: Path, tail: bytes) -> None:
    """A real binary file under a test folder: a PNG signature (byte 0x89) and NULs."""
    p = repo / "e2e" / "home.png"
    p.parent.mkdir(exist_ok=True)
    p.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00" + tail)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "picture")


def test_a_changed_picture_is_judged_not_decoded(repo: Path) -> None:
    picture(repo, b"\xff")
    git(repo, "branch", "-f", "main", "HEAD")
    picture(repo, b"\xfe")  # both bytes decode to the same replacement character
    kw = {"files": [], "allow_test_edits": ["e2e/home.png"]}
    assert "unsupported file type, cannot verify" in whys(run(repo, **kw))
    assert run(repo, **kw, granted={"e2e/home.png": set()}).ok


@pytest.mark.parametrize(
    ("tracker", "path"),
    [
        ("{type: beans, path: .}", ".beans/x.md"),
        ("{type: beads}", ".beads/issues.jsonl"),
        ("{type: beans, path: ops}", "ops/.beans/x.md"),
    ],
)
def test_the_file_trackers_own_folder_is_not_the_builders_scope(
    repo: Path, tracker: str, path: str
) -> None:
    write(repo, {".factory/factory.yaml": f"tracker: {tracker}\n", ".git/info/exclude": ".factory\n"})
    commit(repo, {path: "title: x\n"})
    assert run(repo, change="c").ok
    commit(repo, {"src/b.ts": "export const b = 2\n"})
    assert "outside task: src/b.ts" in whys(run(repo, change="c"))


def test_a_beans_folder_is_outside_scope_when_the_tracker_keeps_no_files(repo: Path) -> None:
    commit(repo, {".beans/x.md": "title: x\n"})
    assert "outside task: .beans/x.md" in whys(run(repo, change="c"))


def test_a_suppression_line_names_its_file(repo: Path) -> None:
    commit(repo, {"src/a.ts": "// biome-ignore x\n"})
    assert "added lint suppression biome-ignore in src/a.ts" in whys(run(repo))


def test_a_repair_round_may_put_a_granted_test_back_to_the_targets_content(repo: Path) -> None:
    orig = (repo / "src/a.test.ts").read_text()
    commit(repo, {"src/a.test.ts": "it('adds', () => {})\n"})
    git(repo, "branch", "ms")  # the milestone already holds the bad edit
    commit(repo, {"src/a.test.ts": orig})
    kw: dict[str, object] = {"files": ["src/a.ts", "src/a.test.ts"], "target": "main"}
    assert check(repo, "ms", Scope(repair=True, **kw)).ok  # type: ignore[arg-type]
    assert not check(repo, "ms", Scope(**kw)).ok  # type: ignore[arg-type]
    commit(repo, {"src/a.test.ts": "it('adds', () => { expect(2).toBe(2) })\n"})
    assert not check(repo, "ms", Scope(repair=True, **kw)).ok  # type: ignore[arg-type]


# ---- the base branch merged into the checkout is not the milestone's change ----

FACTORY = ".factory/factory.yaml"
LINES = "a: 1\nb: 2\nc: 3\nd: 4\ne: 5\nf: 6\ng: 7\nh: 8\n"


@pytest.fixture
def synced(repo: Path) -> Path:
    """The release side already differs from main in the protected file; main then changes it and
    an ordinary file, and is merged in: the merged file equals neither side."""
    git(repo, "checkout", "-q", "main")
    commit(repo, {FACTORY: LINES})
    git(repo, "checkout", "-qB", "base-of-milestone")
    commit(repo, {FACTORY: LINES + "start: x\n"})
    git(repo, "checkout", "-q", "main")
    commit(repo, {FACTORY: "ci: local\n" + LINES, "docs.ts": "export const d = 1\n"})
    git(repo, "checkout", "-qB", "task", "base-of-milestone")
    git(repo, "merge", "-q", "--no-edit", "main")
    return repo


def test_a_protected_and_an_outside_file_the_merged_base_brought_in_pass(synced: Path) -> None:
    res = check(synced, "base-of-milestone", Scope(files=["src/a.ts"]))
    assert res.ok, res.text


def test_a_milestone_edit_to_a_file_the_merged_base_also_changed_still_fails(synced: Path) -> None:
    commit(synced, {FACTORY: "ci: local\n" + LINES + "start: x\nmine: 1\n"})
    res = check(synced, "base-of-milestone", Scope(files=["src/a.ts"]))
    assert [(v.kind, v.path) for v in res.violations] == [("owner", FACTORY)]
