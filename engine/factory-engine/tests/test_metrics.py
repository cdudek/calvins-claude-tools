"""L4: `factory metrics` from a fixture run folder: records, events.jsonl, the ledger, a real git
repo for the commits, and a fake `gh` behind the engine's Shell."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from factory_engine import ledger, metrics
from factory_engine.cli import main
from factory_engine.questions import ANSWERED, ITEM, STOP
from factory_engine.record import RunRecord
from factory_engine.stepkit.kit import RealShell
from factory_engine.store import GitRefStore

ROOT = "chg"
URL = "https://github.com/o/r/pull/7"
START = 1_000_000.0
MERGE_OID = "m" * 40


def git(repo: Path, *args: str, author: str = "Ann <ann@x>") -> str:
    name, email = author.rstrip(">").split(" <")
    env = {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email,
           "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email}  # fmt: skip
    import os

    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                       check=True, env={**os.environ, **env})  # fmt: skip
    return p.stdout.strip()


def commit(repo: Path, name: str, author: str = "Ann <ann@x>") -> str:
    (repo / name).write_text(name)
    git(repo, "add", "-A", author=author)
    git(repo, "commit", "-qm", f"add {name}", author=author)
    return git(repo, "rev-parse", "HEAD")


class FakeGh:
    """`gh` answers from a dict keyed by what is asked; everything else runs for real (git)."""

    def __init__(self, view: dict[str, Any] | None, later: list[dict[str, str]] | None = None,
                 inline: list[dict[str, str]] | None = None) -> None:  # fmt: skip
        self.view, self.later, self.inline = view, later or [], inline or []
        self.calls: list[list[str]] = []

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        if argv[0] != "gh":
            return RealShell().run(argv, cwd)
        self.calls.append(argv)
        if self.view is None:
            return 127, "gh: not found"
        jl = lambda rows: "hint: wait with gh event listen\n" + "\n".join(map(json.dumps, rows))  # noqa: E731
        if argv[1:3] == ["pr", "view"]:
            return 0, "hint: gh event listen\n" + json.dumps(self.view)
        return (0, jl(self.inline)) if "pulls" in argv[2] else (0, jl(self.later))


def pr_view(**kw: Any) -> dict[str, Any]:
    return {
        "state": "MERGED", "createdAt": "1970-01-12T14:30:00Z", "mergedAt": "1970-01-12T15:30:00Z",
        "mergeCommit": {"oid": MERGE_OID}, "baseRefName": "main",
        "comments": [{"author": {"login": "ann"}}, {"author": {"login": "ci[bot]", "is_bot": True}}],
        "reviews": [{"author": {"login": "bob"}, "body": "nit"}, {"author": {"login": "bob"}, "body": ""}],
        "commits": [{"oid": "h" * 40, "messageHeadline": "factory head"},
                    {"oid": "p" * 40, "messageHeadline": "fix by hand"}],
        **kw,
    }  # fmt: skip


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q", "-b", "main")
    base = commit(tmp_path, "base")
    git(tmp_path, "branch", f"milestone/{ROOT}-M1")
    git(tmp_path, "checkout", "-q", f"milestone/{ROOT}-M1")
    builder = commit(tmp_path, "built")  # a builder commit: the repo's identity, but in the ledger
    human = commit(tmp_path, "by-hand", author="Zed <zed@x>")  # nobody recorded it
    commit(
        tmp_path, "stamped", author="factory <factory@localhost>"
    )  # not in the ledger: the identity says it's the factory's
    ledger.add(tmp_path, ROOT, {"t": "handoff", "baseOid": base, "url": URL})
    ledger.add(tmp_path, ROOT, {"t": "accepted", "M": "M1", "T": "T1", "builder": builder})
    assert human != builder
    root = RunRecord(
        run_id=ROOT, flow="change", status="done", started=START,
        questions=[
            {"id": "stop-1", "kind": STOP, "status": ANSWERED, "answer": "a", "text": "Take M1 up again?"},
            {"id": "item-1", "kind": ITEM, "status": ANSWERED, "answer": "a", "text": "Accept?"},
        ],
    )  # fmt: skip
    child = RunRecord(
        run_id=f"{ROOT}/release", flow="release", status="done", started=START,
        visits={"fix-gap": 2, "gate": 1}, items=[{"id": "i1", "step": "s", "reason": "open"}],
        data={"release-pr": {"output": {"status": "handoff", "url": URL, "verifiedHead": "h" * 40}}},
    )  # fmt: skip
    for rid, rec in ((ROOT, root), (f"{ROOT}/release", child)):
        GitRefStore(tmp_path, rid).init(rec)
    runs = tmp_path / ".factory" / "runs" / ROOT
    (runs / "release").mkdir(parents=True)
    (runs / "events.jsonl").write_text(
        json.dumps({"step": "build", "visit": 1, "start": START, "end": START + 60, "outcome": "ok",
                    "model": "sonnet", "tokens": 100, "cost": 1.5}) + "\n"
        + json.dumps({"type": "owner.resume", "at": START + 70, "step": "build", "why": "factory resume"}) + "\n"
    )  # fmt: skip
    (runs / "release" / "events.jsonl").write_text(
        json.dumps({"step": "standards", "visit": 1, "start": START + 100, "end": START + 700,
                    "outcome": "ok", "model": "opus", "tokens": 50, "cost": 2.0}) + "\n"
    )  # fmt: skip
    return tmp_path


def test_a_run_is_measured_from_its_record_events_and_ledger(repo: Path) -> None:
    gh = FakeGh(pr_view(), inline=[{"login": "cy", "type": "User"}, {"login": "x", "type": "Bot"}])
    row = metrics.collect(repo, shell=gh)["runs"][0]
    assert row["wallSeconds"] == 700 and row["cost"] == 3.5 and row["tokens"] == 150
    assert row["byModel"]["opus"] == {"cost": 2.0, "tokens": 50}
    assert row["byStep"]["build"]["cost"] == 1.5
    assert (row["fixRounds"], row["openItems"], row["parks"]) == (2, 1, 1)
    kinds = sorted(i["kind"] for i in row["interventions"])
    assert kinds == ["answer", "commit", "item-resolved", "resume"]
    commit_ev = next(i for i in row["interventions"] if i["kind"] == "commit")
    assert (
        "Zed" in commit_ev["evidence"]
        and "by-hand" in commit_ev["evidence"]
        and "stamped" not in commit_ev["evidence"]
    )  # not the builder's


def test_the_release_pr_after_the_handoff(repo: Path) -> None:
    gh = FakeGh(pr_view(), inline=[{"login": "cy", "type": "User"}, {"login": "x", "type": "Bot"}],
                later=[{"sha": MERGE_OID, "message": "m"}, {"sha": "z" * 40, "message": "ok"}])  # fmt: skip
    row = metrics.collect(repo, shell=gh)["runs"][0]
    assert row["humanComments"] == 3  # ann, bob's review, cy; not the bots or the empty review
    assert row["commitsAfterHandoff"] == 1 and row["merged"] is True
    assert row["secondsToPr"] == 2600
    assert row["secondsToMerge"] - row["secondsToPr"] == 3600
    assert row["reverted"] is False


def test_a_later_revert_of_the_merge_commit_is_found(repo: Path) -> None:
    later = [{"sha": "r" * 40, "message": f'Revert "x"\n\nThis reverts commit {MERGE_OID}.'}]
    row = metrics.collect(repo, shell=FakeGh(pr_view(), later=later))["runs"][0]
    assert row["reverted"] is True
    assert (
        metrics.collect(repo, shell=FakeGh(pr_view(), later=later))["totals"]["revertRate"] == 1.0
    )


def test_without_gh_the_pr_metrics_are_unknown_not_zero(repo: Path) -> None:
    data = metrics.collect(repo, shell=FakeGh(None))
    row = data["runs"][0]
    assert row["merged"] is None and row["humanComments"] is None and row["reverted"] is None
    assert row["interventions"]  # what the record knows is still counted
    assert data["totals"]["costPerMergedPr"] is None and data["totals"]["revertRate"] is None
    assert "unknown" in metrics.render(data)


def test_the_gh_answer_for_a_merged_pr_is_cached(repo: Path) -> None:
    first = FakeGh(pr_view())
    metrics.collect(repo, shell=first)
    assert (repo / ".factory" / "runs" / ROOT / metrics.CACHE).is_file()
    second = FakeGh(None)  # gh is gone: the cache answers
    assert metrics.collect(repo, shell=second)["runs"][0]["merged"] is True
    assert second.calls == []


def test_totals_and_the_cli(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = metrics.collect(repo, shell=FakeGh(pr_view()))
    t = data["totals"]
    assert t["interventionsPerRun"] == 4 and t["merged"] == 1 and t["costPerMergedPr"] == 3.5
    assert t["medianSecondsToMerge"] is not None and t["revertRate"] == 0.0
    assert (
        metrics.collect(repo, since=metrics.since_epoch("2999-01-01"), shell=FakeGh(None))["runs"]
        == []
    )
    assert main(["metrics", "--repo", str(repo), "--json", "--since", "1970-01-01"]) == 0
    assert json.loads(capsys.readouterr().out)["totals"]["runs"] == 1
