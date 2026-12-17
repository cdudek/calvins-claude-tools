"""D9: the `engine:` pin in .factory/factory.yaml is enforced by its major, never by minor/patch."""

from __future__ import annotations

from pathlib import Path

import pytest

from factory_engine import cli
from factory_engine.pin import check_pin


def repo_with(tmp_path: Path, pin: str | None) -> Path:
    (tmp_path / ".factory").mkdir()
    text = "tracker:\n  type: github\n" + (f"engine: {pin}\n" if pin else "")
    (tmp_path / ".factory" / "factory.yaml").write_text(text)
    return tmp_path


def test_a_different_major_is_refused_with_one_line(tmp_path: Path) -> None:
    msg = check_pin(repo_with(tmp_path, "3.x"), running="2.4.1")
    assert msg and "\n" not in msg and "3.x" in msg and "2.4.1" in msg


@pytest.mark.parametrize("pin", ["2.x", "2", "2.9", "2.4.0", "2.0.x", '"2.x"'])
def test_a_minor_or_patch_difference_never_blocks(tmp_path: Path, pin: str) -> None:
    assert check_pin(repo_with(tmp_path, pin), running="2.4.1") is None


def test_no_pin_or_no_file_is_not_a_refusal(tmp_path: Path) -> None:
    assert check_pin(repo_with(tmp_path, None), running="2.4.1") is None
    assert check_pin(tmp_path / "nowhere", running="2.4.1") is None


def test_an_unreadable_pin_is_refused(tmp_path: Path) -> None:
    assert check_pin(repo_with(tmp_path, "latest"), running="2.4.1")


@pytest.mark.parametrize(
    "argv",
    [
        ["go", "changes/x"],
        ["run", "7"],
        ["resume", "7"],
        ["watch"],
        ["verify-setup"],
        ["fuzz"],
        ["verify-issue", "7"],
        ["plan", "--issue", "x.md", "--slug", "s"],
    ],
)
def test_every_repo_entry_point_refuses_a_foreign_major(
    tmp_path: Path, argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    repo = repo_with(tmp_path, "9.x")
    assert cli.main([*argv, "--repo", str(repo)]) == 2
    assert "engine 9.x" in capsys.readouterr().err
