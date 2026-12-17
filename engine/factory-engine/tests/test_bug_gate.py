"""The bug gate wants evidence that the named regression test ran and failed on the base, by
its own failure lines, in any stack: a build or collection error is the wrong reason, an assertion
that merely prints one is not, and a failure it cannot attribute is flagged for the owner."""

from __future__ import annotations

import shlex
from pathlib import Path

from factory_engine.stepkit import native, publish
from tests.test_worktype_review import bug_repo, git


def _gate(tmp_path: Path, output: str, code: int = 1) -> tuple[str, str]:
    """bug_check with a base check that prints `output` and exits `code`, over a new test that
    holds `def test_widget`."""
    repo, env = bug_repo(tmp_path, expect=2)
    (repo / "tests" / "test_bug.py").write_text("def test_widget():\n    assert False\n")
    git(repo, "commit", "-qam", "named test")
    check = f"printf '%s\\n' {shlex.quote(output)}; exit {code}"
    m = {"tasks": [{"id": "T1", "check": check}]}
    return native.bug_check(env, repo, m)


def test_a_compile_error_is_the_wrong_reason(tmp_path: Path) -> None:
    gap, _ = _gate(
        tmp_path, "# widget\n./widget_test.go:9: undefined: NewWidget\nFAIL widget [build failed]"
    )
    assert "wrong reason" in gap


def test_an_assertion_that_prints_an_import_error_is_a_real_failure(tmp_path: Path) -> None:
    out = (
        "FAILED tests/test_bug.py::test_widget - AssertionError: expected 'ok', got "
        "'ImportError: no module named x'"
    )
    assert _gate(tmp_path, out) == ("", "")


def test_a_failure_that_names_no_test_is_flagged_not_judged(tmp_path: Path) -> None:
    gap, flag = _gate(tmp_path, "something went wrong")
    assert gap == "" and flag


def test_a_collection_error_outside_an_assertion_is_the_wrong_reason(tmp_path: Path) -> None:
    gap, _ = _gate(
        tmp_path, "ERROR collecting tests/test_bug.py\nImportError: cannot import name 'x'"
    )
    assert "wrong reason" in gap


def test_a_flagged_gate_reaches_the_pr_for_sampling() -> None:
    recs = [{"t": "sample", "why": "bug gate: unattributed failure"}]
    assert any("unattributed" in line for line in publish.flagged_lines(recs))
