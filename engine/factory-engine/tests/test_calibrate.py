"""D8 `factory calibrate`: a change's hidden tests on a reference patch (expected pass) and seeded
bad patches (expected fail); code reports TPR/TNR per test and per surface."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from factory_engine import calibrate, light
from factory_engine.cli import main


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True, capture_output=True, text=True,
    ).stdout  # fmt: skip


def cli_test(body: str) -> str:
    return (
        "import sys\n"
        f"if not ({body}):\n    print('FACTORY-OBSERVED: the value is not as required')\n    sys.exit(1)\n"
    )


def patch_of(root: Path, name: str, value: str) -> Path:
    (root / "value.txt").write_text(value)
    diff = git(root, "diff")
    git(root, "checkout", "--", "value.txt")
    out = root.parent / f"{name}.patch"
    out.write_text(diff)
    return out


def setup(tmp: Path) -> tuple[Path, Path, Path, list[Path]]:
    root = tmp / "repo"
    root.mkdir()
    git(root, "init", "-q")
    (root / "value.txt").write_text("base\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "c")
    store = tmp / "store"
    light.write_hidden(
        store,
        ["a story"],
        [
            {"requirement": "value is good", "surface": "cli",
             "code": cli_test("open('value.txt').read().strip() == 'good'")},
            {"requirement": "file exists", "surface": "cli",
             "code": cli_test("open('value.txt').read() != ''")},
            {"requirement": "value is wrong", "surface": "cli",
             "code": cli_test("open('value.txt').read().strip() == 'never'")},
        ],
    )  # fmt: skip
    ref = patch_of(root, "ref", "good\n")
    bads = [patch_of(root, "bad1", "evil\n"), patch_of(root, "bad2", "worse\n")]
    return root, store, ref, bads


def test_score_reports_tpr_tnr_per_test_and_surface_and_the_tests_that_never_fail() -> None:
    surface = {"test-1": "cli", "test-2": "cli", "test-3": "http"}
    ref = {"test-1": "PASS", "test-2": "PASS", "test-3": "FAIL"}
    bads = [
        {"test-1": "FAIL", "test-2": "PASS", "test-3": "FAIL"},
        {"test-1": "FAIL", "test-2": "PASS", "test-3": "ERROR"},
    ]
    got = calibrate.score(ref, bads, surface)
    assert got["tests"]["test-1"] == {"surface": "cli", "tpr": 1.0, "tnr": 1.0}
    assert got["tests"]["test-2"]["tnr"] == 0.0 and got["tests"]["test-3"]["tpr"] == 0.0
    assert got["surfaces"]["cli"] == {"tpr": 1.0, "tnr": 0.5}
    assert got["surfaces"]["http"] == {"tpr": 0.0, "tnr": 0.5}
    assert got["never_fail"] == ["test-2"]


def test_calibrate_runs_the_stored_tests_on_each_patch(tmp_path: Path) -> None:
    root, store, ref, bads = setup(tmp_path)
    got = calibrate.run(root, store, ref, bads)
    assert got["tests"]["test-1"] == {"surface": "cli", "tpr": 1.0, "tnr": 1.0}
    assert got["tests"]["test-3"]["tpr"] == 0.0
    assert got["never_fail"] == ["test-2"]
    assert git(root, "status", "--porcelain") == ""  # the repo itself is never patched


def test_the_calibrate_command_prints_json_and_exits_1_on_an_uncalibrated_test(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, store, ref, bads = setup(tmp_path)
    argv = [
        "calibrate",
        "x",
        "--repo",
        str(root),
        "--holdouts",
        str(store),
        "--reference",
        str(ref),
        "--json",
    ]
    for b in bads:
        argv += ["--bad", str(b)]
    assert main(argv) == 1
    assert json.loads(capsys.readouterr().out)["never_fail"] == ["test-2"]


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def test_calibrate_stops_the_app_it_started_for_every_patch(tmp_path: Path) -> None:
    root, store, ref, bads = setup(tmp_path)
    pids = tmp_path / "pids.txt"
    start = f"echo $$ >> {pids}; exec python3 -m http.server $PORT --bind 127.0.0.1"
    ins = {"start": start, "health": "http://127.0.0.1:$PORT/"}
    calibrate.run(root, store, ref, bads, ins=ins)
    started = [int(p) for p in pids.read_text().split()]
    assert len(started) == 3  # the reference and both bad patches
    assert not [p for p in started if alive(p)]


def test_calibrate_starts_the_repo_configured_app_when_no_start_is_given(tmp_path: Path) -> None:
    root, store, ref, bads = setup(tmp_path)
    marker = tmp_path / "started.txt"
    (root / ".factory").mkdir()
    (root / ".factory" / "factory.yaml").write_text(
        f'start: "echo x >> {marker}; exec python3 -m http.server $PORT --bind 127.0.0.1"\n'
        'health: "http://127.0.0.1:$PORT/"\n'
    )
    git(root, "add", "-A")
    git(root, "commit", "-qm", "config")
    calibrate.run(root, store, ref, bads)
    assert len(marker.read_text().split()) == 3


def test_calibrate_reports_an_app_that_does_not_start_apart_from_test_results(
    tmp_path: Path,
) -> None:
    root, store, ref, bads = setup(tmp_path)
    with pytest.raises(RuntimeError, match="app did not start"):
        calibrate.run(root, store, ref, bads, ins={"start": "exit 3", "health": "http://x/"})
