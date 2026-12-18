"""Settings come from the checkout the owner launched from, not the run checkout at the approved
commit (a start:/health:/tracker change committed after approval must reach the run)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from factory_engine import cli
from factory_engine.settings import ENV, launched_from, settings_file
from factory_engine.stepkit.readiness import missing_config
from factory_engine.trackers import load_tracker_config

UI = [{"id": "M1", "ui": True, "tasks": [{"id": "T1", "check": "none: the builder names it"}]}]
OLD = "checks: [{command: 'true'}]\nsetup: 'true'\ntracker: {type: github, repo: acme/old}\n"
NEW = (
    OLD.replace("acme/old", "acme/new")
    + "start: 'serve $PORT'\nhealth: 'http://127.0.0.1:$PORT/'\n"
)


def checkout(root: Path, text: str) -> Path:
    (root / ".factory").mkdir(parents=True)
    (root / ".factory" / "factory.yaml").write_text(text)
    return root


@pytest.fixture
def pair(tmp_path: Path) -> tuple[Path, Path]:
    return checkout(tmp_path / "run", OLD), checkout(tmp_path / "launch", NEW)


def test_launch_settings_satisfy_preflight_the_run_checkout_lacks(
    pair: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    run, launch = pair
    monkeypatch.delenv(ENV, raising=False)
    assert [ln.split(":")[0] for ln in missing_config(run, "", "", "", UI)] == ["start", "health"]
    with launched_from(launch):
        assert missing_config(run, "", "", "", UI) == []
    assert ENV not in os.environ


def test_without_a_launch_file_the_run_checkout_is_read(
    tmp_path: Path, pair: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    run, _ = pair
    monkeypatch.delenv(ENV, raising=False)
    with launched_from(tmp_path / "nowhere"):
        assert settings_file(run) == run / ".factory" / "factory.yaml"
        assert len(missing_config(run, "", "", "", UI)) == 2


def test_the_message_names_the_file_it_read(
    pair: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    run, launch = pair
    monkeypatch.delenv(ENV, raising=False)
    lines = missing_config(run, "", "", "", UI)
    assert lines and all(f"(read {run}/.factory/factory.yaml)" in ln for ln in lines)
    (launch / ".factory" / "factory.yaml").write_text("checks: [{command: 'true'}]\n")
    with launched_from(launch):
        lines = missing_config(run, "", "", "", UI)
    assert lines
    assert all(f"(read {launch}/.factory/factory.yaml)" in ln for ln in lines)


def test_a_tracker_changed_after_approval_reaches_the_run(
    pair: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    run, launch = pair
    monkeypatch.delenv(ENV, raising=False)
    assert load_tracker_config(run).repo == "acme/old"
    with launched_from(launch):
        assert load_tracker_config(run).repo == "acme/new"


def test_the_cli_names_the_launch_repo_for_the_whole_command(
    pair: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    run, launch = pair
    monkeypatch.delenv(ENV, raising=False)
    seen: list[str | None] = []
    monkeypatch.setattr(cli, "_dispatch", lambda args: seen.append(os.environ.get(ENV)) or 0)
    assert cli.main(["status", "--repo", str(launch)]) == 0
    assert seen == [str(launch / ".factory" / "factory.yaml")]
    assert ENV not in os.environ
