"""verify-only: a merged PR fixed the issue; the hidden-test writer and runner check it, code
decides. Fake agent and tracker, a real throwaway git repo, no network."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine.cli_verify_issue import verify_issue
from factory_engine.intake import FAILED_MARK, PullRequest, check_intake
from factory_engine.trackers import FakeTracker
from tests.test_worktype_review import REAL_REQS, Scripted, git, make_repo, writer_answer

MERGED = PullRequest("https://github.com/o/r/pull/4", "merged")
PASS = "raise SystemExit(0)"
FAIL = "print('FACTORY-OBSERVED: GET /x answered 404')\nraise SystemExit(1)"


def answer(*codes: str) -> dict[str, Any]:
    out = writer_answer(REAL_REQS[: len(codes)])
    for n, (t, c) in enumerate(zip(out["tests"], codes, strict=True), 1):
        t["code"], t["covers"] = c, [f"ac-{n}"]  # test n covers criterion n unless a test says so
    return out


def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, FakeTracker, str]:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = make_repo(tmp_path)
    t = FakeTracker()
    i = t.create("Topics", "- A topic choice on the form\n- Topic pages\n")
    t.set_state(i, "ready")
    return repo, t, i


def test_all_pass_comments_the_pr_and_the_sha_and_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, t, i = setup(tmp_path, monkeypatch)
    sha = git(repo, "rev-parse", "HEAD")
    pr = PullRequest(MERGED.url, "merged", sha)
    assert verify_issue(repo, i, t, lambda ref: [pr], agent=Scripted(answer(PASS, PASS))) == 0  # type: ignore[arg-type]
    assert t.get(i).closed
    assert t.comments(i)[-1].body == f"verified fixed by {MERGED.url} at {sha[:12]}"


def test_an_untested_criterion_blocks_the_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, t, i = setup(tmp_path, monkeypatch)
    out = answer(PASS, PASS)
    for x in out["tests"]:
        x["covers"] = ["ac-1"]  # two passing tests, one criterion: ac-2 was never checked
    assert verify_issue(repo, i, t, lambda ref: [MERGED], agent=Scripted(out)) == 2  # type: ignore[arg-type]
    assert t.get(i).state == "ready" and not t.get(i).closed
    body = t.comments(i)[-1].body
    assert "ac-2" in body and "ac-1" not in body and "left as it was" in body


def test_a_failure_comments_the_requirement_never_the_test_and_sets_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, t, i = setup(tmp_path, monkeypatch)
    t.claim(i, "r")
    agent = Scripted(answer(PASS, FAIL))
    assert verify_issue(repo, i, t, lambda ref: [MERGED], agent=agent) == 1  # type: ignore[arg-type]
    assert t.get(i).state == "ready" and not t.get(i).closed
    body = t.comments(i)[-1].body
    assert body.startswith(FAILED_MARK) and REAL_REQS[1] in body
    assert "FACTORY-OBSERVED" not in body and "SystemExit" not in body


def test_after_a_failed_verification_the_gate_lets_a_normal_run_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, t, i = setup(tmp_path, monkeypatch)
    verify_issue(repo, i, t, lambda ref: [MERGED], agent=Scripted(answer(FAIL)))  # type: ignore[arg-type]
    assert check_intake(t, i, lambda ref: [MERGED]).outcome == "proceed"


def test_a_test_that_cannot_run_leaves_the_issue_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, t, i = setup(tmp_path, monkeypatch)
    assert (
        verify_issue(repo, i, t, lambda ref: [MERGED], agent=Scripted(answer("def broken(:"))) == 2
    )  # type: ignore[arg-type]
    assert t.get(i).state == "ready" and not t.get(i).closed
    assert "left as it was" in t.comments(i)[-1].body


def test_a_writer_that_gives_nothing_usable_leaves_the_issue_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, t, i = setup(tmp_path, monkeypatch)
    assert verify_issue(repo, i, t, lambda ref: [MERGED], agent=Scripted({"tests": []})) == 2  # type: ignore[arg-type]
    assert t.get(i).state == "ready" and "left as it was" in t.comments(i)[-1].body


def test_no_merged_pr_does_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, t, i = setup(tmp_path, monkeypatch)
    assert verify_issue(repo, i, t, lambda ref: [], agent=Scripted()) == 1  # type: ignore[arg-type]
    assert t.comments(i) == []


def test_the_worktree_and_private_store_are_gone_afterwards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, t, i = setup(tmp_path, monkeypatch)
    verify_issue(repo, i, t, lambda ref: [MERGED], agent=Scripted(answer(PASS)))  # type: ignore[arg-type]
    assert not list((repo / ".factory" / "runs").glob("verify-*"))
    assert not list((tmp_path / "home" / ".factory").rglob("test-*.py"))


def test_a_failed_fix_reopens_a_closed_issue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, t, i = setup(tmp_path, monkeypatch)
    t.close(i)
    assert verify_issue(repo, i, t, lambda ref: [MERGED], agent=Scripted(answer(FAIL))) == 1  # type: ignore[arg-type]
    assert not t.get(i).closed and t.get(i).state == "ready"


def test_a_failed_merge_is_skipped_but_a_new_merge_is_verified_again() -> None:
    t = FakeTracker()
    i = t.create("t", "b")
    t.set_state(i, "ready")
    t.comment(i, f"{FAILED_MARK} at abc ({MERGED.url}); still failing:\n- x")
    again = PullRequest("https://github.com/o/r/pull/9", "merged")
    assert check_intake(t, i, lambda ref: [MERGED]).outcome == "proceed"
    assert check_intake(t, i, lambda ref: [MERGED, again]).outcome == "verify-only"


def test_the_issue_url_gate_shares_the_failed_merge_check() -> None:
    import json

    from factory_engine.intake import check_issue_url
    from factory_engine.trackers._cli import RunResult

    view = {
        "state": "OPEN",
        "assignees": [],
        "labels": [],
        "comments": [{"body": f"{FAILED_MARK} at abc ({MERGED.url}); still failing"}],
    }
    pr = {"url": MERGED.url, "state": "MERGED", "title": "Fix #12", "body": ""}

    def run(argv: object, stdin: str | None = None) -> RunResult:
        return RunResult(0, json.dumps(view if argv[1] == "issue" else [pr]), "")  # type: ignore[index]

    url = "https://github.com/o/r/issues/12"
    assert check_issue_url(url, run).outcome == "proceed"  # type: ignore[arg-type]
