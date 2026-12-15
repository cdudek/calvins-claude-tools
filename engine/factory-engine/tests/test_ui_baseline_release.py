"""req-12/14b wiring: the design proof needs the style snapshot; the release PR carries the baseline."""

from __future__ import annotations

import json
from pathlib import Path

from factory_engine.stepkit import publish
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.kit import Kit, RealShell
from tests.test_ui_proof import git

BOARDS = "## Boards\n- `b/login.png`: login, error\n"
SNAP = {"name": "home-default", "elements": [
    {"role": "button", "name": "Save", "text": "Save", "index": 0, "style": {"color": "red"}}]}  # fmt: skip


def repo(tmp_path: Path) -> Path:
    r = tmp_path / "r"
    git(tmp_path, "init", "-q", "-b", "main", str(r))
    git(r, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "i")
    evi = r / "changes" / "x" / "evidence"
    evi.mkdir(parents=True)
    (evi / "home-default.style.json").write_text(json.dumps(SNAP))
    (r / "changes" / "x" / "change.md").write_text("## Requirements\n- req-1 [ui-flow]: x\n")
    (r / ".factory").mkdir()
    (r / ".factory/factory.yaml").write_text("ui:\n  baseline: [home]\n")
    return r


def test_the_baseline_is_committed_once_and_an_unnamed_change_is_a_finding(tmp_path: Path) -> None:
    r = repo(tmp_path)
    k = Kit(change=FakeChange(), cwd=r, shell=RealShell())
    assert publish.ui_baseline(k, "x", None)[0] == []  # first time: nothing to compare with
    assert git(r, "log", "-1", "--format=%s").strip() == "chore: ui baseline"
    assert (r / ".factory/ui-baseline/home-default.style.json").is_file()
    n = git(r, "rev-list", "--count", "HEAD").strip()
    assert (
        publish.ui_baseline(k, "x", None)[0] == []
        and git(r, "rev-list", "--count", "HEAD").strip() == n
    )
    changed = {**SNAP, "elements": [{**SNAP["elements"][0], "style": {"color": "blue"}}]}
    (r / "changes/x/evidence/home-default.style.json").write_text(json.dumps(changed))
    assert "color red -> blue" in publish.ui_baseline(k, "x", None)[0][0]
    (r / "changes/x/change.md").write_text("## Requirements\n- req-1 [ui-flow]: edit home\n")
    assert publish.ui_baseline(k, "x", None)[0] == []  # the change names the home screen


def test_without_the_key_nothing_is_written(tmp_path: Path) -> None:
    r = repo(tmp_path)
    (r / ".factory/factory.yaml").unlink()
    k = Kit(change=FakeChange(), cwd=r, shell=RealShell())
    assert publish.ui_baseline(k, "x", None) == ([], [])
    assert not (r / ".factory/ui-baseline").exists()


def test_a_changed_baseline_file_vetoes_auto_merge(tmp_path: Path) -> None:
    r = repo(tmp_path)
    base = git(r, "rev-parse", "HEAD").strip()
    k = Kit(change=FakeChange(), cwd=r, shell=RealShell())
    _, moved = publish.ui_baseline(k, "x", base)
    assert moved == [".factory/ui-baseline/home-default.style.json"]
    assert publish.vetoed({"uiBaseline": moved})


def test_a_unasked_ui_change_vetoes_auto_merge_and_is_listed() -> None:
    assert publish.vetoed({"uiUnasked": ["home-default: x"]})
    assert not publish.vetoed({"uiUnasked": []})


def test_a_hand_edited_baseline_vetoes_auto_merge_even_with_no_snapshot(tmp_path: Path) -> None:
    r = repo(tmp_path)
    k = Kit(change=FakeChange(), cwd=r, shell=RealShell())
    publish.ui_baseline(k, "x", None)  # commits the baseline
    base = git(r, "rev-parse", "HEAD").strip()
    (r / ".factory/ui-baseline/home-default.style.json").write_text("{}\n")
    git(r, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "edit baseline")
    (r / "changes/x/evidence/home-default.style.json").unlink()  # no snapshot this time
    assert publish.ui_baseline(k, "x", base) == (
        [],
        [".factory/ui-baseline/home-default.style.json"],
    )
