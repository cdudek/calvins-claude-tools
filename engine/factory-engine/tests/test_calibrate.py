"""D8 `factory calibrate`: a change's hidden tests on a reference patch (expected pass) and seeded
bad patches (expected fail); code reports TPR/TNR per test and per surface."""

from __future__ import annotations

import json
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
