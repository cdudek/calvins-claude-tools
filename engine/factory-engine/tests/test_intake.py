"""P3: the duplicate-work gate before planning or picking up an issue. No model, no network."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from factory_engine.intake import PullRequest, check_intake, gh_host
from factory_engine.trackers import FakeTracker, TrackerError
from factory_engine.trackers._cli import RunResult
from factory_engine.watch import watch

OPEN = PullRequest("https://github.com/o/r/pull/5", "open")
MERGED = PullRequest("https://github.com/o/r/pull/4", "merged")


def ready_issue(t: FakeTracker) -> str:
    i = t.create("t", "b")
    t.set_state(i, "ready")
    return i


def test_proceed_when_nothing_overlaps() -> None:
    t = FakeTracker()
    r = check_intake(t, ready_issue(t), lambda ref: [])
    assert r.outcome == "proceed"


def test_stop_with_the_link_of_an_open_pr() -> None:
    t = FakeTracker()
    r = check_intake(t, ready_issue(t), lambda ref: [OPEN])
    assert (r.outcome, r.url) == ("stop", OPEN.url)


def test_verify_only_when_a_merged_pr_fixed_it() -> None:
    t = FakeTracker()
    r = check_intake(t, ready_issue(t), lambda ref: [MERGED])
    assert (r.outcome, r.url) == ("verify-only", MERGED.url)


def test_an_open_pr_beats_a_merged_one() -> None:
    t = FakeTracker()
    assert check_intake(t, ready_issue(t), lambda ref: [MERGED, OPEN]).outcome == "stop"


def test_stop_when_the_issue_is_claimed_by_an_assignee() -> None:
    t = FakeTracker()
    i = ready_issue(t)
    t.assign(i, "someone")
    r = check_intake(t, i, lambda ref: [])
    assert r.outcome == "stop" and "claimed" in r.reason


def test_stop_when_the_issue_is_in_progress() -> None:
    t = FakeTracker()
    i = ready_issue(t)
    t.claim(i, "other-run")
    assert check_intake(t, i, lambda ref: []).outcome == "stop"


def test_stop_when_the_issue_is_already_fixed() -> None:
    t = FakeTracker()
    i = ready_issue(t)
    t.close(i)
    r = check_intake(t, i, lambda ref: [])
    assert r.outcome == "stop" and "already fixed" in r.reason


def test_the_host_gets_the_issue_id() -> None:
    t = FakeTracker()
    i = ready_issue(t)
    seen: list[str] = []
    check_intake(t, i, lambda ref: seen.append(ref) or [])
    assert seen == [i]


def test_gh_host_keeps_only_prs_that_name_the_issue() -> None:
    prs = [
        {"url": "u1", "state": "OPEN", "title": "Fix #12", "body": ""},
        {"url": "u2", "state": "MERGED", "title": "x", "body": "Closes #12."},
        {"url": "u3", "state": "OPEN", "title": "Fix #123", "body": ""},
        {"url": "u4", "state": "CLOSED", "title": "Fix #12", "body": ""},
    ]
    calls: list[Sequence[str]] = []

    def run(argv: Sequence[str], stdin: str | None = None) -> RunResult:
        calls.append(argv)
        return RunResult(0, json.dumps(prs), "")

    got = gh_host(run)("12")
    assert [(p.url, p.state) for p in got] == [("u1", "open"), ("u2", "merged")]
    assert calls[0][:3] == ["gh", "pr", "list"]


def test_watch_skips_a_stopped_issue_and_runs_the_rest(tmp_path: Path) -> None:
    t = FakeTracker()
    a, b = ready_issue(t), ready_issue(t)
    ran: list[str] = []
    verified: list[str] = []
    host = lambda ref: [OPEN] if ref == a else []  # noqa: E731
    started = watch(t, ran.append, lock=tmp_path / "h.lock", host=host, verify_only=verified.append)
    assert (ran, started, verified) == ([b], [b], [])


def test_watch_hands_a_merged_fix_to_verify_only(tmp_path: Path) -> None:
    t = FakeTracker()
    a = ready_issue(t)
    ran: list[str] = []
    verified: list[str] = []
    watch(t, ran.append, lock=tmp_path / "h.lock", host=lambda ref: [MERGED],
          verify_only=verified.append)  # fmt: skip
    assert (ran, verified) == ([], [a])


def test_a_following_watcher_reconsiders_a_deferred_issue_after_the_interval(
    tmp_path: Path,
) -> None:
    t = FakeTracker()
    a = ready_issue(t)
    ran: list[str] = []
    state = {"open": True, "sleeps": 0}

    def sleep(_: float) -> None:
        state["sleeps"] += 1
        state["open"] = False  # the open PR was closed unmerged while the watcher slept
        if state["sleeps"] > 2:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        watch(t, ran.append, follow=True, sleep=sleep, lock=tmp_path / "h.lock",
              host=lambda ref: [OPEN] if state["open"] else [])  # fmt: skip
    assert ran == [a]


def _gh(view: dict, prs: list) -> "object":  # noqa: UP037
    def run(argv: Sequence[str], stdin: str | None = None) -> RunResult:
        return RunResult(0, json.dumps(view if argv[1] == "issue" else prs), "")

    return run


URL = "https://github.com/o/r/issues/12"
OPEN_VIEW = {"state": "OPEN", "assignees": [], "labels": []}


def test_plan_gate_reads_a_github_issue_url() -> None:
    from factory_engine.intake import check_issue_url

    pr = {"url": "u1", "state": "OPEN", "title": "Fix #12", "body": ""}
    assert check_issue_url(URL, _gh(OPEN_VIEW, [pr])).outcome == "stop"  # type: ignore[arg-type]
    merged = {**pr, "state": "MERGED"}
    assert check_issue_url(URL, _gh(OPEN_VIEW, [merged])).outcome == "verify-only"  # type: ignore[arg-type]
    claimed = {**OPEN_VIEW, "assignees": [{"login": "x"}]}
    assert check_issue_url(URL, _gh(claimed, [])).outcome == "stop"  # type: ignore[arg-type]
    assert check_issue_url(URL, _gh(OPEN_VIEW, [])).outcome == "proceed"  # type: ignore[arg-type]
    assert check_issue_url("issue.md").outcome == "proceed"


def test_plan_stops_before_planning_when_the_gate_says_stop(
    tmp_path: Path,
    monkeypatch: "pytest.MonkeyPatch",  # noqa: UP037
) -> None:
    from factory_engine import cli_plan
    from factory_engine.intake import Intake

    monkeypatch.setattr(cli_plan, "read_issue", lambda ref: "issue")
    monkeypatch.setattr(cli_plan, "check_issue_url", lambda ref: Intake("stop", "claimed"))
    lines: list[str] = []
    rc = cli_plan.plan_issue(tmp_path, URL, "slug", {}, out=lines.append)
    assert rc == 1 and lines == ["intake: stop: claimed"]


def test_a_host_that_cannot_answer_never_stops_work(capsys: pytest.CaptureFixture[str]) -> None:
    t = FakeTracker()
    t.create("one", "")

    def broken(_: str) -> list[PullRequest]:
        raise TrackerError("gh pr list failed: not logged in")

    assert check_intake(t, "1", broken).outcome == "proceed"
    assert "PR lookup for 1 failed" in capsys.readouterr().err


def test_the_host_is_bound_to_the_selected_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    from factory_engine.intake import repo_host
    from factory_engine.trackers import _cli

    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "factory.yaml").write_text("tracker:\n  type: github\n  repo: o/b\n")
    seen: list[tuple[list[str], object]] = []

    def fake(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        seen.append((argv, kw.get("cwd")))
        return subprocess.CompletedProcess(argv, 0, "[]", "")

    monkeypatch.setattr(_cli.subprocess, "run", fake)
    repo_host(tmp_path)("5")
    ((argv, cwd),) = seen
    assert cwd == str(tmp_path) and argv[argv.index("-R") + 1] == "o/b"
