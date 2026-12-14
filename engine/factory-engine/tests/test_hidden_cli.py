"""CLI-surface hidden tests run inside an isolated checkout of the candidate (codex review 2 #11)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from factory_engine import light
from factory_engine.stepkit import hidden
from factory_engine.stepkit.fake import FakeChange, FakeShell
from factory_engine.stepkit.kit import Kit

CLI = (
    "import os, sys\n"
    "ok = os.path.isfile('marker.txt') and os.path.isdir(os.environ['FACTORY_SCRATCH'])\n"
    "open(os.path.join(os.environ['FACTORY_SCRATCH'], 'out.txt'), 'w').write('x')\n"
    "if not ok:\n    print('FACTORY-OBSERVED: no marker.txt in the cwd')\n    sys.exit(1)\n"
)
HTTP = "import os, sys\nsys.exit(1 if os.path.exists('marker.txt') else 0)\n"


def repo(tmp: Path) -> Path:
    root = tmp / "repo"
    root.mkdir()
    for cmd in (["init", "-q"], ["add", "marker.txt"], ["commit", "-qm", "c"]):
        if cmd[0] == "add":
            (root / "marker.txt").write_text("m")
        subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *cmd],
                       check=True, capture_output=True)  # fmt: skip
    return root


def run(tmp: Path, root: Path, *tests: tuple[str, str]) -> dict[str, Any]:
    dest = tmp / "store"
    light.write_hidden(
        dest,
        ["a story"],
        [{"requirement": f"r{n}", "surface": s, "code": c} for n, (s, c) in enumerate(tests, 1)],
    )
    files = sorted((dest / "tests").glob("test-*.py"))
    kit = Kit(change=FakeChange(tests=files), cwd=root, shell=FakeShell())
    doc = {"inputs": {"milestone": {"id": "M1"}, "change": {"slug": "x"}, "start": "none: no app"}}
    return hidden.run(doc, kit)["output"]  # type: ignore[no-any-return]


def test_a_cli_test_runs_in_the_candidate_and_an_http_test_does_not(tmp_path: Path) -> None:
    root = repo(tmp_path)
    out = run(tmp_path, root, ("cli", CLI), ("http", HTTP))
    assert [t["result"] for t in out["tests"]] == ["PASS", "PASS"], out
    listed = subprocess.run(["git", "-C", str(root), "worktree", "list"], capture_output=True,
                            text=True).stdout  # fmt: skip
    assert len(listed.strip().splitlines()) == 1  # the temporary checkout is gone
    assert not (root / "out.txt").exists()  # scratch output never lands in a checkout


def test_a_cli_test_without_a_checkout_is_a_writer_error_never_a_fail(tmp_path: Path) -> None:
    out = run(tmp_path, tmp_path / "not-a-repo", ("cli", CLI))
    assert out["status"] == "writer-error" and not out["failed"]
