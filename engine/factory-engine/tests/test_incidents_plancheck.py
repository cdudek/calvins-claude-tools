"""Incidents from real runs that failed after GO for faults the plan check could have named: one
test per incident, each red before its fix. Generic fixtures only."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

import factory_engine
from factory_engine import integrity
from factory_engine.plancheck import PlanResult

from .test_milestone_cap import MS, _peak, _repo
from .test_plancheck import mutated, run, says

GONE = "src/legacy.ts"
SHARED_TEST = "tests/registry.test.ts"


def _delete(p: dict[str, Any], **task: Any) -> None:
    """M1/T1 deletes `GONE` (declared in `deletes`) and owns it."""
    p["milestones"][0]["tasks"][0].update(files=[GONE], deletes=[GONE], **task)


def noted(res: PlanResult, text: str) -> bool:
    return any(text in n for n in res.notes)


# ---- 1. milestones start one at a time unless the repo raises the cap ----


def test_incident_parallel_milestones_are_capped_at_one_by_default(tmp_path: Path) -> None:
    _repo(
        tmp_path, None
    )  # five milestones with no `needs`, `continueOnOpen`, no cap in factory.yaml
    assert _peak(tmp_path, MS, 1, hold=0.1)[0] == 1
    raised = tmp_path / "raised"
    raised.mkdir()
    _repo(raised, "milestones:\n  maxParallel: 5\n")
    assert _peak(raised, MS, 5)[0] == 5  # an explicit number still means that many


# ---- 2. a deleted file still named elsewhere ----


def test_incident_deleted_file_named_in_an_unowned_test_fails_the_plan(tmp_path: Path) -> None:
    repo = {
        GONE: "export const legacy = 1\n",
        SHARED_TEST: "import { legacy } from '../src/legacy'\nit('x', () => {})\n",
        "src/registry.ts": "export const all = ['legacy']\n",
        "package-lock.json": '{"legacy": 1}\n',
        "docs/note.md": "no mention here\n",
    }
    res = run(tmp_path, mutated(_delete), extra=repo)
    assert says(res, f"{SHARED_TEST}:1") and says(res, GONE), res.errors
    assert not says(res, "package-lock.json") and not says(res, "registry.ts")
    assert noted(res, "src/registry.ts:1") and not noted(res, "package-lock.json")
    owned = mutated(lambda p: _delete(p, allowTestEdits=[SHARED_TEST]))
    assert not says(run(tmp_path, owned, extra=repo), SHARED_TEST)  # the task edits it: its own


# ---- 3. a baseline the plan does not declare ----


def test_incident_undeclared_baseline_is_noted(tmp_path: Path) -> None:
    repo = {GONE: "x\n", ".fitness/size.json": "{}\n", "ci/lint-baseline.json": "{}\n"}
    res = run(tmp_path, mutated(_delete), extra=repo)
    assert noted(res, ".fitness/size.json") and noted(res, "ci/lint-baseline.json")
    declared = mutated(lambda p: (_delete(p), p.update(baselines={
        ".fitness/size.json": "lower-is-better", "ci/lint-baseline.json": "lower-is-better"})))  # fmt: skip
    assert not noted(run(tmp_path, declared, extra=repo), "baseline")


# ---- 4. `it.each` and `describe.each` blocks in a grant ----

EACH = (
    "it.each([1, 2])('adds %s', (n) => {})\n"
    "describe.each([[1], [2]])('group %s', () => {\n  it('inner', () => {})\n})\n"
)


def test_incident_each_block_grant_is_read(tmp_path: Path) -> None:
    def grant(removed: list[str]) -> dict[str, Any]:
        gone = {"file": "a.test.ts", "deleteFile": True, "removed": removed, "why": "gone"}
        return mutated(lambda p: p["milestones"][0]["tasks"][0].update(
            allowTestEdits=["a.test.ts"], testChanges=[gone]))  # fmt: skip

    suite = {"a.test.ts": EACH}
    assert run(tmp_path, grant(["adds %s", "group %s", "inner"]), extra=suite).errors == []
    res = run(tmp_path, grant(["adds one", "group %s", "inner"]), extra=suite)
    assert says(res, "removed names blocks a.test.ts does not have: adds one")
    assert says(res, "the blocks it has: adds %s, group %s, inner")


# ---- 5. every commit subject the engine writes is a Conventional Commit ----

CONVENTIONAL = re.compile(
    r"^(feat|fix|chore|docs|refactor|test|build|ci|perf|style|revert)(\([^)]+\))?!?: .+"
)
SKIP_FILES = {"store.py", "ledger.py"}  # commits on internal refs, never on a branch or a PR


def _text(node: ast.AST, names: dict[str, ast.AST]) -> str | None:
    """The literal a message expression starts with; `x` stands for each unknown `{placeholder}`."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(_text(v, names) or "x" for v in node.values)
    if isinstance(node, ast.FormattedValue):
        return _text(node.value, names)
    if isinstance(node, ast.IfExp):  # `'chore' if checks else 'docs'`: both are types
        return _text(node.body, names)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _text(node.left, names)
    if isinstance(node, ast.Name) and node.id in names:
        return _text(names[node.id], names)
    return None


def _messages(tree: ast.Module) -> list[tuple[int, str]]:
    """(line, message) of each `"-m", <msg>` argument of a git call and each message argument of
    `commit_skill` and `open_pr`."""
    names = {
        t.id: n.value for n in ast.walk(tree) if isinstance(n, ast.Assign)
        for t in n.targets if isinstance(t, ast.Name)
    }  # fmt: skip
    names["MERGE_PREFIX"] = ast.Constant(integrity.MERGE_PREFIX)  # imported, so not assigned here
    out: list[tuple[int, str]] = []
    for n in ast.walk(tree):
        args: list[ast.expr] = []
        if isinstance(n, ast.List | ast.Tuple | ast.Call):
            seq = n.elts if isinstance(n, ast.List | ast.Tuple) else n.args
            verbs = {c.value for c in seq if isinstance(c, ast.Constant)} & {"commit", "merge", "commit-tree"}
            seq = seq if verbs else []  # `python -m module` is not a commit message
            args += [b for a, b in zip(seq, seq[1:], strict=False)
                     if isinstance(a, ast.Constant) and a.value == "-m"]  # fmt: skip
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute | ast.Name):
            fn = n.func.attr if isinstance(n.func, ast.Attribute) else n.func.id
            idx = {"commit_skill": 2, "open_pr": 4}.get(fn)
            if idx is not None and len(n.args) > idx:
                args.append(n.args[idx])
        for a in args:
            if (text := _text(a, names)) is not None:
                out.append((n.lineno, text))
    return out


def test_incident_engine_commit_subjects_are_conventional() -> None:
    src = Path(factory_engine.__file__).parent
    found: list[tuple[str, int, str]] = []
    for path in sorted(src.rglob("*.py")):
        if path.name not in SKIP_FILES:
            found += [(path.name, n, m) for n, m in _messages(ast.parse(path.read_text()))]
    assert len(found) >= 10, found  # the scan sees the call sites
    bad = [f"{f}:{n} {m!r}" for f, n, m in found if not CONVENTIONAL.match(m.splitlines()[0])]
    assert not bad, bad


# ---- 6. a map key that is a hash and changed with its value ----


def test_incident_rekeyed_baseline_entry_is_not_worse() -> None:
    old = {"h1": {"loc": 3, "n": 1}, "keep": {"loc": 2}}
    for lower in (True, False):
        assert integrity._worse(old, {"h2": {"loc": 3, "n": 1}, "keep": {"loc": 2}}, lower) is None
    assert "is new" in (
        integrity._worse(old, {"h2": {"loc": 4, "n": 1}, "keep": {"loc": 2}}, True) or ""
    )
    assert "is new" in (integrity._worse(old, {**old, "h3": {"loc": 3, "n": 1}}, True) or "")


# ---- one check, every planning fault ----


def test_incident_one_plan_check_names_every_planning_fault(tmp_path: Path) -> None:
    def faults(p: dict[str, Any]) -> None:
        p["continueOnOpen"], p["protected"] = True, [GONE]
        p["milestones"] = p["milestones"][:2]
        p["milestones"][1]["tasks"][0]["needs"] = []  # M1 and M2 are free to start together
        _delete(p, allowTestEdits=["a.test.ts"])
        p["milestones"][0]["tasks"][0]["testChanges"] = [
            {"file": "a.test.ts", "block": "lists the rows", "remove": True, "why": "gone"}
        ]  # a prose title: the file has no block of that name

    repo = {
        GONE: "x\n",
        "a.test.ts": "it('lists', () => {})\n",
        SHARED_TEST: "import '../src/legacy'\n",
        ".fitness/size.json": "{}\n",
    }
    res = run(tmp_path, mutated(faults), extra=repo)
    assert says(res, f"{SHARED_TEST}:1"), res.errors
    assert says(res, "is not a test block the checker can see in a.test.ts"), res.errors
    assert says(res, "the blocks it sees: lists"), res.errors
    assert noted(res, ".fitness/size.json"), res.notes
    [parallel] = [n for n in res.notes if "start at the same time" in n]
    assert "milestones.maxParallel" in parallel and "unset" in parallel
