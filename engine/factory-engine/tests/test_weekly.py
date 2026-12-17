"""`factory weekly`: skips when nothing is new, else prune + sweep + metrics + improve, files the
top 5 (deduplicated), proves each new check on the miss commit and on main, writes the report."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from factory_engine import sample, weekly
from factory_engine.record import RunRecord
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker

NOW = 1_800_000_000.0  # 2027-01-15, a Friday


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   capture_output=True, check=True)  # fmt: skip


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "a.txt").write_text("x\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "base")
    return tmp_path


def put_run(repo: Path, run_id: str, started: float, steps: int = 6) -> None:
    outcomes = {f"step{i}": "exhausted" for i in range(steps)}
    GitRefStore(repo, run_id).init(RunRecord(run_id=run_id, flow="f", status="blocked",
                                             started=started, outcomes=outcomes))  # fmt: skip


class FakeShell:
    """gh and git answers; the check command passes in the `main` worktree, fails in `miss`."""

    def __init__(self, miss_fails: bool = True, main_passes: bool = True,
                 prs: list[dict[str, Any]] | None = None) -> None:  # fmt: skip
        self.prs = prs or []
        self.calls: list[tuple[list[str], str]] = []
        self.miss_fails, self.main_passes = miss_fails, main_passes

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        self.calls.append((argv, cwd.name if cwd else ""))
        if argv[:3] == ["gh", "pr", "list"]:
            return 0, json.dumps(self.prs)
        if argv[:3] == ["gh", "pr", "view"]:
            return 0, json.dumps({"mergeCommit": {"oid": "abc123"}})
        if argv[:2] == ["git", "symbolic-ref"]:
            return 0, "origin/main\n"
        if argv[:2] == ["sh", "-c"]:
            if cwd and cwd.name == "wt-miss":
                return (1, "boom") if self.miss_fails else (0, "")
            return (0, "") if self.main_passes else (1, "still red")
        return 0, ""


def run_weekly(repo: Path, tracker: FakeTracker, shell: FakeShell | None = None,
               now: float = NOW, sweeps: list[Path] | None = None) -> tuple[int, list[str]]:  # fmt: skip
    out: list[str] = []
    rc = weekly.cmd_weekly(repo, tracker=tracker, shell=shell or FakeShell(), now=now,
                           sweep_fn=lambda r: (sweeps if sweeps is not None else []).append(r) or 0,
                           out=out.append)  # fmt: skip
    return rc, out


def titles(t: FakeTracker) -> list[str]:
    return [t.get(str(i)).title for i in range(1, len(t._rows) + 1)]


def test_nothing_new_exits_early_with_a_line(repo: Path) -> None:
    t = FakeTracker()
    sweeps: list[Path] = []
    rc, out = run_weekly(repo, t, sweeps=sweeps)
    assert rc == 0 and out == ["weekly: nothing new since never"]
    assert not t._rows and not sweeps
    assert not (repo / "docs" / "factory-learning" / "weekly").exists()


def test_new_run_chains_everything_and_files_the_top_five(repo: Path) -> None:
    put_run(repo, "r1", NOW - 3600)
    t, sweeps = FakeTracker(), []  # type: ignore[var-annotated]
    rc, out = run_weekly(repo, t, sweeps=sweeps)
    assert rc == 0 and sweeps == [repo]
    report = repo / "docs" / "factory-learning" / "weekly" / "2027-01-15.md"
    assert report.is_file() and "Weekly report" in report.read_text()
    patterns = [x for x in titles(t) if x.startswith("Weekly pattern:")]
    assert len(patterns) == 5  # six patterns exist, the top five are filed
    assert sum(1 for x in titles(t) if x.startswith("Factory weekly report")) == 1
    assert not any("screen" in line for line in out)  # no `weekly.screen:` set: nothing printed
    assert "screen" not in (repo / "docs/factory-learning/weekly/2027-01-15.md").read_text().lower()
    assert any("nothing to prune" in line for line in out)
    # a second pass with no new data stops, and the state remembers
    rc, out = run_weekly(repo, t, now=NOW + 86400)
    assert out == ["weekly: nothing new since 2027-01-15"] and len(t._rows) == 6


def test_filing_skips_open_duplicates_and_refiles_closed_ones(repo: Path) -> None:
    put_run(repo, "r1", NOW - 3600, steps=2)
    t = FakeTracker()
    run_weekly(repo, t)
    assert len(t._rows) == 3
    put_run(repo, "r2", NOW + 3600, steps=2)
    run_weekly(repo, t, now=NOW + 7200)
    assert len(t._rows) == 4  # only a new report issue: both patterns are still open
    t.close("1")
    put_run(repo, "r3", NOW + 10000, steps=2)
    run_weekly(repo, t, now=NOW + 20000)
    patterns = [x for x in titles(t) if x.startswith("Weekly pattern:")]
    assert len(patterns) == 3  # the closed one came back once


def log_check(repo: Path, at: str) -> None:
    sample._log(repo, {"t": "miss", "pr": 7, "level": "test", "what": "w", "issue": "1",
                       "areas": []})  # fmt: skip
    sample._log(repo, {"t": "check", "issue": "1", "cmd": "pytest t.py", "files": ["t.py"]})
    log = repo / ".factory" / "sample" / "log.jsonl"
    lines = [json.loads(x) for x in log.read_text().splitlines()]
    for r in lines:
        r["at"] = at
    log.write_text("".join(json.dumps(r) + "\n" for r in lines))


def test_closure_proved_when_it_fails_on_the_miss_and_passes_on_main(repo: Path) -> None:
    put_run(repo, "r1", NOW - 3600, steps=1)
    log_check(repo, "2027-01-14T08:00:00Z")
    t, shell = FakeTracker(), FakeShell()
    t.create("Add a check: w", "b")
    rc, out = run_weekly(repo, t, shell)
    assert any(line.startswith("closure 1: pass") for line in out)
    checkout = [a for a, _ in shell.calls if a[:2] == ["git", "checkout"]]
    assert checkout == [["git", "checkout", "origin/main", "--", "t.py"]]
    assert "pass" in (repo / "docs/factory-learning/weekly/2027-01-15.md").read_text()


@pytest.mark.parametrize(("miss_fails", "main_passes"), [(False, True), (True, False)])
def test_closure_fails_when_either_side_is_wrong_and_the_issue_gets_the_output(
    repo: Path, miss_fails: bool, main_passes: bool
) -> None:
    put_run(repo, "r1", NOW - 3600, steps=1)
    log_check(repo, "2027-01-14T08:00:00Z")
    t = FakeTracker()
    t.create("Add a check: w", "b")
    t.close("1")
    rc, out = run_weekly(repo, t, FakeShell(miss_fails, main_passes))
    assert any(line.startswith("closure 1: FAIL") for line in out)
    assert not t.get("1").closed or t.get("1").state == "ready"
    assert t.comments("1") and "closure check" in t.comments("1")[0].body


def test_check_added_records_a_check_for_the_next_weekly(repo: Path) -> None:
    assert sample.cmd_check(repo, "1", "pytest t.py", ["t.py"]) == 0
    rec = [json.loads(x) for x in (repo / ".factory/sample/log.jsonl").read_text().splitlines()][-1]
    assert (rec["t"], rec["issue"], rec["cmd"], rec["files"]) == (
        "check",
        "1",
        "pytest t.py",
        ["t.py"],
    )


def fix_pr(body: str = "Closes #1", refs: list[int] | None = None) -> dict[str, Any]:
    return {"number": 12, "body": body, "mergeCommit": {"oid": "fix1"},
            "closingIssuesReferences": [{"number": n} for n in refs or []],
            "files": [{"path": "tests/test_x.py"}, {"path": "src/a.py"}, {"path": "ruff.toml"}]}  # fmt: skip


def closed_miss(repo: Path, check: str | None = "make check") -> FakeTracker:
    """An `Add a check` issue closed by PR 12; the repo's shared check is `make check`."""
    put_run(repo, "r1", NOW - 3600, steps=1)
    sample._log(repo, {"t": "miss", "pr": 7, "level": "test", "what": "w", "issue": "1",
                       "areas": []})  # fmt: skip
    if check:
        (repo / ".factory").mkdir(exist_ok=True)
        (repo / ".factory" / "factory.yaml").write_text(yaml.safe_dump({"check": check}))
    t = FakeTracker()
    t.create("Add a check: w", "b")
    t.close("1")
    return t


@pytest.mark.parametrize("pr", [fix_pr("Closes #1"), fix_pr("", refs=[1])])
def test_closure_is_derived_from_the_closing_pr_and_the_shared_check(
    repo: Path, pr: dict[str, Any]
) -> None:
    t, shell = closed_miss(repo), FakeShell(prs=[pr])
    rc, out = run_weekly(repo, t, shell)
    assert "closure 1: pass" in out
    runs = [(a, w) for a, w in shell.calls if a[:2] == ["sh", "-c"]]
    assert runs == [
        (["sh", "-c", "make check"], "wt-miss"),
        (["sh", "-c", "make check"], "wt-main"),
    ]
    # only the test and lint-config files of the closing PR are applied at the miss commit
    assert [a for a, _ in shell.calls if a[:2] == ["git", "checkout"]] == [
        ["git", "checkout", "origin/main", "--", "tests/test_x.py", "ruff.toml"]
    ]
    run_weekly(repo, t, shell, now=NOW + 99)  # proved once: not proved again, and nothing is new
    assert sum(1 for a, _ in shell.calls if a[:2] == ["sh", "-c"]) == 2


def test_closure_without_a_shared_check_command_fails_loudly(repo: Path) -> None:
    t = closed_miss(repo, check=None)
    rc, out = run_weekly(repo, t, FakeShell(prs=[fix_pr()]))
    assert "closure 1: FAIL" in out
    assert (
        "no shared check command"
        in (repo / "docs/factory-learning/weekly/2027-01-15.md").read_text()
    )


def test_closed_weekly_pattern_issue_is_proved_against_its_fix_parent(repo: Path) -> None:
    put_run(repo, "r1", NOW - 3600, steps=1)
    (repo / ".factory").mkdir(exist_ok=True)
    (repo / ".factory" / "factory.yaml").write_text(yaml.safe_dump({"check": "make check"}))
    t = FakeTracker()
    run_weekly(repo, t)  # files the pattern as issue 1
    t.close("1")
    put_run(repo, "r2", NOW + 3600, steps=1)
    shell = FakeShell(prs=[fix_pr()])
    rc, out = run_weekly(repo, t, shell, now=NOW + 7200)
    assert "closure 1: pass" in out
    assert any(a[:4] == ["git", "worktree", "add", "--detach"] and a[-1] == "fix1^"
               for a, _ in shell.calls)  # fmt: skip


def test_screen_command_from_factory_yaml_is_printed_and_never_run(repo: Path) -> None:
    put_run(repo, "r1", NOW - 3600, steps=1)
    (repo / ".factory").mkdir(exist_ok=True)
    (repo / ".factory" / "factory.yaml").write_text(
        yaml.safe_dump({"weekly": {"screen": "make screen"}})
    )
    shell = FakeShell()
    rc, out = run_weekly(repo, FakeTracker(), shell)
    assert "screen (run it by hand): make screen" in out
    assert "make screen" in (repo / "docs/factory-learning/weekly/2027-01-15.md").read_text()
    assert not any("make screen" in a for argv, _ in shell.calls for a in argv)


class SetupFailShell(FakeShell):
    """git fails for one setup step: the miss checkout or the overlay of the check files."""

    def __init__(self, fail: str, **kw: Any) -> None:
        super().__init__(**kw)
        self.fail = fail

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        if self.fail == "checkout" and argv[:4] == ["git", "worktree", "add", "--detach"] \
                and argv[-1] == "abc123":  # fmt: skip
            return 128, "unknown revision"
        if self.fail == "overlay" and argv[:2] == ["git", "checkout"]:
            return 1, "pathspec did not match"
        return super().run(argv, cwd)


@pytest.mark.parametrize("fail", ["checkout", "overlay"])
def test_setup_failure_on_the_miss_is_an_error_never_a_pass(repo: Path, fail: str) -> None:
    put_run(repo, "r1", NOW - 3600, steps=1)
    log_check(repo, "2027-01-14T08:00:00Z")
    t = FakeTracker()
    t.create("Add a check: w", "b")
    t.close("1")
    rc, out = run_weekly(repo, t, SetupFailShell(fail))
    assert "closure 1: FAIL" in out
    assert "closure 1: pass" not in out
    assert "could not" in (repo / "docs/factory-learning/weekly/2027-01-15.md").read_text()


def test_failed_or_unavailable_closure_stays_eligible_next_week(repo: Path) -> None:
    put_run(repo, "r1", NOW - 3600, steps=1)
    log_check(repo, "2027-01-14T08:00:00Z")
    t = FakeTracker()
    t.create("Add a check: w", "b")
    t.close("1")
    run_weekly(repo, t, SetupFailShell("checkout"))
    state = json.loads((repo / ".factory/weekly/state.json").read_text())
    assert "1" not in state["proved"]
    put_run(repo, "r2", NOW + 3600, steps=1)
    t.close("1")
    (repo / ".factory" / "factory.yaml").write_text(yaml.safe_dump({"check": "make check"}))
    rc, out = run_weekly(repo, t, FakeShell(prs=[fix_pr()]), now=NOW + 7200)
    assert "closure 1: pass" in out
    assert "1" in json.loads((repo / ".factory/weekly/state.json").read_text())["proved"]


def test_a_closure_is_proved_even_when_only_the_tracker_changed(repo: Path) -> None:
    t = closed_miss(repo)
    shell = FakeShell(prs=[fix_pr()])
    t._rows["1"].closed = False  # the issue is open in the first week
    run_weekly(repo, t, shell)
    t.close("1")  # the check merged: no new run, no new log line, only the tracker moved
    rc, out = run_weekly(repo, t, shell, now=NOW + 7200)
    assert "closure 1: pass" in out


def test_could_be_a_check_issues_are_closure_candidates(repo: Path) -> None:
    put_run(repo, "r1", NOW - 3600, steps=1)
    sample._log(repo, {"t": "could-be-a-check", "standard": "s", "issue": "1", "level": "lint"})
    (repo / ".factory").mkdir(exist_ok=True)
    (repo / ".factory" / "factory.yaml").write_text(yaml.safe_dump({"check": "make check"}))
    t = FakeTracker()
    t.create("Add a check: s", "b")
    t.close("1")
    rc, out = run_weekly(repo, t, FakeShell(prs=[fix_pr()]))
    assert "closure 1: pass" in out
