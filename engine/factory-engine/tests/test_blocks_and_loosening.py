"""req-7 (what blocks) and req-8 (gate loosening) of the factory-lauren-proof spec."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine.stepkit import publish, simple
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.findings import blocks, doc_ok, judge
from tests.test_decisions_1213 import BOUND, armed
from tests.test_publish import Gh, ship_it
from tests.test_stepkit import kit

CI = {"tier": "ship", "docsOnly": False, "jobs": ["static"], **BOUND}


def finding(**kw: Any) -> dict[str, Any]:
    return {"severity": "major", "file": "src/a.py", "line": 3, "message": "x",
            "repro": {"command": "pytest tests/test_a.py", "observed": "FAILED"},
            "reproduced": True, **kw}  # fmt: skip


# ---- req-7: doc contradiction ----


def doc_finding(**kw: Any) -> dict[str, Any]:
    d = {"file": "docs/guide.md", "line": 2, "quote": "run `x --fast`"}
    return finding(file="docs/guide.md", doc={**d, **kw})


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/guide.md").write_text("# Guide\nTo start, run `x --fast` now.\n")
    return tmp_path


def test_a_doc_contradiction_blocks_only_for_a_line_the_diff_added(repo: Path) -> None:
    f = doc_finding()
    judge(f, repo, {"docs/guide.md": {2}}, {"docs/guide.md"})
    assert f["docOk"] is True and blocks(f)
    old = doc_finding()  # the line was there before this change
    judge(old, repo, {"docs/guide.md": {1}}, {"docs/guide.md"})
    assert not blocks(old) and "not one this change added" in old["why"]


def test_a_doc_contradiction_needs_the_run_the_doc_file_and_the_quote(repo: Path) -> None:
    added = {"docs/guide.md": {2}}
    assert not doc_ok({**doc_finding(), "reproduced": False}, repo, added)  # no run in transcript
    assert not doc_ok(doc_finding(quote="something else"), repo, added)
    src = doc_finding(file="src/a.py")  # not a doc file
    src["doc"]["file"] = "src/a.py"
    assert not doc_ok(src, repo, {"src/a.py": {2}})
    for name, ok in (("README.md", True), ("notes.mdx", True), ("src/x.txt", False), ("src/p.md", False)):
        (repo / "src").mkdir(exist_ok=True)
        (repo / name).write_text("a\nrun `x --fast`\n")
        assert doc_ok(doc_finding(file=name), repo, {name: {2}}) is ok, name


def test_a_doc_finding_is_never_blocked_by_the_plain_reproduction_rule(repo: Path) -> None:
    f = doc_finding()  # reproduced, but the doc line is untouched: advice
    judge(f, repo, {}, {"src/a.py"})
    assert f["reproduced"] is True and not blocks(f)


# ---- req-7: a reproduction that also fails on the base ----


def test_a_reproduction_in_a_path_the_diff_does_not_touch_is_advice(repo: Path) -> None:
    f = finding()
    judge(f, repo, {}, {"src/other.py"})
    assert f["touched"] is False and not blocks(f) and "base" in f["why"]


@pytest.mark.parametrize(
    "changed", [{"src/a.py"}, {"tests/test_a.py"}, {"src/other.py", "tests/test_a.py"}]
)
def test_a_reproduction_the_diff_touches_still_blocks(repo: Path, changed: set[str]) -> None:
    f = finding()  # the located file, or a path in the command, is in the diff
    judge(f, repo, {}, changed)
    assert blocks(f)


def test_a_reproduction_that_names_no_path_still_blocks(repo: Path) -> None:
    f = finding(
        file="", repro={"command": "curl -s localhost:3000/api/greetings", "observed": "500"}
    )
    judge(f, repo, {}, {"src/other.py"})  # a route only: never judged the base's
    assert "touched" not in f and blocks(f)


def test_with_no_diff_known_a_reproduction_blocks_as_before(repo: Path) -> None:
    f = finding()
    judge(f, repo, {}, None)
    assert blocks(f)


def test_a_broken_rule_and_a_non_blocking_severity_are_unchanged(repo: Path) -> None:
    ruled = finding(reproduced=False, ruled=True)
    judge(ruled, repo, {}, {"src/other.py"})
    assert blocks(ruled)
    assert not blocks(finding(severity="minor"))


def test_triage_never_waives_a_reproduced_blocker() -> None:
    open_ = {"reason": "standards: major a.py:3 x", "finding": finding(), "review": "standards"}
    for round_no in (0, 1, 2):  # no round, and no amount of rounds, turns it into a pass
        ins = {"milestone": {"id": "M1"}, "security": "passed", "verify": "passed",
               "standards": "findings", "standardsOut": {"findings": [finding()]},
               "rounds": round_no, "fixed": "exhausted" if round_no else None}  # fmt: skip
        out = simple.triage_run({"inputs": ins}, kit(FakeChange()))["output"]
        assert out["status"] in ("fix", "done") and out["status"] != "clean"
    got = simple.triage_run(
        {
            "inputs": {
                "milestone": {"id": "M1"},
                "standards": "skipped",
                "previous": {"items": [open_]},
            }
        },
        kit(FakeChange()),
    )["output"]
    assert got["status"] == "done" and got["items"] == [open_]
    assert publish.vetoed({"triageItems": got["items"]})


# ---- req-8: loosenings ----


def diff(path: str, added: list[str], removed: list[str] | None = None, at: int = 4) -> str:
    gone = [f"-{t}" for t in removed or []]
    new = [f"+{t}" for t in added]
    return (
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
        f"@@ -{at},{len(gone)} +{at},{len(new)} @@\n" + "\n".join([*gone, *new]) + "\n"
    )


CASES = [
    ("a.test.ts", ["it.skip('x', () => {})"], None, "a.test.ts:4: added .skip("),
    ("a.test.ts", ["it.only('x', () => {})"], None, "added it.only("),
    ("src/a.py", ["x = 1  # noqa"], None, "src/a.py:4: added # noqa"),
    ("src/a.ts", ["// @ts-ignore"], None, "added @ts-ignore"),
    ("a.test.js", ["xit('x', f)"], None, "added xit("),
    (".github/workflows/ci.yml", ["    continue-on-error: true"], None, "continue-on-error: true"),
    (".github/workflows/ci.yml", ["      run: make test || true"], None, "added || true"),
    ("budget.json", ['  "maxSize": 300'], ['  "maxSize": 200'], "raised maxSize from 200 to 300"),
    ("ci.yml", ["max-complexity: 15"], ["max-complexity: 10"], "raised max-complexity from 10"),
    (".eslintignore", ["src/legacy/"], None, ".eslintignore:4: added allowlist entry src/legacy/"),
    ("config/allowlist.txt", ["evil.example.com"], None, "added allowlist entry"),
    (".github/ci-paths.json", ['{"paths": ["docs/**"]}'], None, "ci-paths.json rule added"),
    (".github/ci-paths.json", [], ['{"paths": ["src/**"]}'], "ci-paths.json rule removed"),
]


@pytest.mark.parametrize(("path", "added", "removed", "what"), CASES)
def test_each_loosening_is_listed_as_file_line_what(
    path: str, added: list[str], removed: list[str] | None, what: str
) -> None:
    got = publish.loosenings(diff(path, added, removed))
    assert any(what in g and g.startswith(f"{path}:") for g in got), got


CLEAN = [
    ("src/a.py", ["def f():", "    return 1"], None),
    ("budget.json", ['  "maxSize": 100'], ['  "maxSize": 200']),  # lowered: a limit goes down
    ("budget.json", ['  "name": "x"'], None),
    ("README.md", ["use `|| true` and it.skip( here"], None),  # prose, not a gate
    (".gitignore", ["dist/"], None),
    (".eslintignore", ["# a comment", ""], None),
    ("src/a.py", ["print('exit(1)')"], None),
    ("src/lib/google/allow-list.ts", ["export const allowed = ['a@b.c'];"], None),  # product code
]


@pytest.mark.parametrize(("path", "added", "removed"), CLEAN)
def test_a_clean_diff_lists_nothing(path: str, added: list[str], removed: list[str] | None) -> None:
    assert publish.loosenings(diff(path, added, removed)) == []


def test_a_removed_sql_comment_is_not_mistaken_for_a_file_header() -> None:
    text = diff("db/x.sql", ["select 1;"], ["-- old comment"])
    assert publish.loosenings(text) == []


class DiffGh(Gh):
    def __init__(self, text: str, **kw: Any) -> None:
        super().__init__(**kw)
        self.text = text

    def run(self, argv: list[str], cwd: Any = None) -> tuple[int, str]:
        if argv[:2] == ["git", "diff"] and "--name-only" not in argv:
            self.calls.append(argv)
            return 0, self.text
        return super().run(argv, cwd)


def test_a_loosening_opens_the_pr_without_auto_merge_and_lists_it() -> None:
    sh = DiffGh(diff("a.test.ts", ["it.skip('x', f)"]), checks=[{"name": "ci", "bucket": "pass"}])
    out, _ = ship_it(sh, ci=CI)
    assert out["output"]["status"] == "handoff" and not armed(sh)
    edit = [c for c in sh.calls if c[:3] == ["gh", "pr", "edit"]]
    body = edit[0][edit[0].index("--body") + 1]
    assert "## Before merge" in body and "a.test.ts:4: added .skip(" in body


def test_a_clean_diff_still_auto_merges() -> None:
    sh = DiffGh(diff("src/a.py", ["x = 1"]), checks=[{"name": "ci", "bucket": "pass"}])
    out, _ = ship_it(sh, ci=CI)
    assert out["output"]["status"] == "handoff" and armed(sh)
