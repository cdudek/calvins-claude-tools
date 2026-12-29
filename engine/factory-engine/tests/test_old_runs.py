"""`factory old-runs` names the unfinished runs that still need an old reader and changes nothing."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from factory_engine import old_runs
from factory_engine.cli import main
from factory_engine.record import RunRecord
from factory_engine.store import GitRefStore


def refs(repo: Path) -> str:
    return subprocess.run(["git", "-C", str(repo), "for-each-ref"], capture_output=True,
                          text=True, check=True).stdout  # fmt: skip


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = tmp_path / "app"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (tmp_path / "repos.txt").write_text(f"{repo}\n{tmp_path / 'gone'}\n")
    monkeypatch.setenv("FACTORY_REPOS", str(tmp_path / "repos.txt"))
    return repo


def test_only_unfinished_runs_of_older_engines_are_listed(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for run, engine, status, issue in (
        ("old", "2.25.30+abc", "park", {}),
        ("ancient", "", "running", {}),
        ("done", "2.25.30", "done", {}),
        ("closed", "2.25.30", "park", {"closed": True}),
        ("new", "9.0.0", "running", {}),
    ):
        GitRefStore(repo, run).init(
            RunRecord(run_id=run, flow="change", status=status, engine=engine, issue=issue)
        )
    before = refs(repo)
    assert main(["old-runs"]) == 1
    out = capsys.readouterr().out
    assert "app old: park, started by engine 2.25.30+abc" in out and "app ancient: running" in out
    assert "app done" not in out and "app closed" not in out and "app new" not in out
    assert "2 unfinished run(s)" in out and refs(repo) == before


def test_an_empty_list_says_so(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["old-runs"]) == 0
    assert "no unfinished run needs an old reader" in capsys.readouterr().out


def test_versions_are_compared_as_numbers() -> None:
    assert old_runs.version("2.9.5") < old_runs.version("2.12.0+x") < old_runs.version("2.25.18")
    assert old_runs.needs(RunRecord(run_id="r", flow="f", engine="2.25.47"))[-1].startswith("stops")
