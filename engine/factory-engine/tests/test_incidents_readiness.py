"""Incidents: problems that cost hours and paid builders because they were found only after GO.
One test per incident, on generic fixture repos. Readiness (`ready.run`) runs before anything is
written, so each of these is refused or reported while it still costs nothing."""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest

from factory_engine import cli_go, ready
from factory_engine.loader import SHIPPED, load_stepdefs
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker
from factory_engine.trackers._cli import RunResult
from factory_engine.trackers.beads import BeadsTracker
from tests.test_go import BLOCK, SLUG, git, write_change

GIB = 1024**3
RED, RED2 = "echo red-one; exit 1", "echo red-two; exit 2"


def _commit(repo: Path, msg: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", msg)
    return git(repo, "rev-parse", "HEAD")


def make_repo(
    root: Path, factory_yaml: str = "checks:\n  - command: 'true'\n", **block: Any
) -> Path:
    """A repo on `main` with a committed plan (no app, setup touches a file) and a factory.yaml."""
    repo = root / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    plan = {**BLOCK, "setup": "touch built.flag", "start": "none: fixture has no app", **block}
    write_change(repo, plan)
    (repo / ".factory").mkdir()
    (repo / ".factory" / "factory.yaml").write_text(factory_yaml)
    _commit(repo, "approved plan")
    return repo


def readiness(repo: Path, tracker: Any = None, **kw: Any) -> ready.Readiness:
    block = cli_go.read_block((repo / "changes" / SLUG / "plan.md").read_text())
    change = {"planPath": f"changes/{SLUG}/plan.md", "approved": git(repo, "rev-parse", "HEAD")}
    return ready.run(
        repo, cli_go.engine_plan(block, {**change, "slug": SLUG}), block, tracker, **kw
    )


def go(repo: Path, tracker: FakeTracker) -> tuple[int, list[str]]:
    lines: list[str] = []
    code = cli_go.go(
        repo, f"changes/{SLUG}", tracker=tracker, defs=load_stepdefs(SHIPPED / "steps"),
        out=lines.append, readiness=True,
    )  # fmt: skip
    return code, lines


def fake_node(tmp: Path, monkeypatch: pytest.MonkeyPatch, version: str) -> None:
    bin_ = tmp / "bin"
    bin_.mkdir()
    node = bin_ / "node"
    node.write_text(f"#!/bin/sh\necho {version}\n")
    node.chmod(node.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_}{os.pathsep}{os.environ['PATH']}")


def lines_of(res: ready.Readiness) -> str:
    return "\n".join(res.failures)


def test_incident_gate_red_on_base_is_refused_before_go(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = make_repo(tmp_path, f"checks:\n  - command: {json.dumps(RED)}\n")
    code, _ = go(repo, FakeTracker())
    err = capsys.readouterr().err
    assert code == 1 and "red-one" in err  # the command and the tail of its output
    assert "knownRed" in err and "fix it on the base" in err


def test_incident_known_red_is_reported_not_refused(tmp_path: Path) -> None:
    known = [
        {"command": RED, "why": "flaky on the base, fixed in its own change"},
        {"command": "true", "why": "was red once"},
    ]
    repo = make_repo(
        tmp_path, f"checks:\n  - command: {json.dumps(RED)}\n  - command: 'true'\n",
        knownRed=known,
    )  # fmt: skip
    res = readiness(repo)
    assert res.ok, res.failures
    notes = "\n".join(res.notes)
    assert "known red" in notes and "flaky on the base" in notes
    assert "`true` is listed under knownRed and passes: remove it" in notes


def test_incident_base_behind_origin_is_refused(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", str(origin))
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "origin", "main")
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(origin), str(other))
    (other / "more.txt").write_text("newer\n")
    _commit(other, "newer base")
    git(other, "push", "-q", "origin", "main")
    res = readiness(repo)
    assert any("main is 1 commit behind origin/main" in f for f in res.failures), res.failures
    assert "git merge --ff-only origin/main" in lines_of(res)


def test_incident_wrong_node_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = make_repo(tmp_path)
    (repo / ".nvmrc").write_text("18\n")
    _commit(repo, "pin node")
    fake_node(tmp_path, monkeypatch, "v20.1.0")
    (line,) = [f for f in readiness(repo).failures if f.startswith("node:")]
    assert "18" in line and "v20.1.0" in line and "PATH" in line


def test_incident_missing_tracker_db_is_refused_before_any_write(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = make_repo(tmp_path)
    calls: list[list[str]] = []

    def broken(argv: Any, stdin: str | None = None) -> RunResult:
        calls.append(list(argv))
        return RunResult(1, "", "no beads database found")

    lines: list[str] = []
    code = cli_go.go(
        repo, f"changes/{SLUG}", tracker=BeadsTracker(broken),
        defs=load_stepdefs(SHIPPED / "steps"), out=lines.append, readiness=True,
    )  # fmt: skip
    assert code == 1 and "no beads database found" in capsys.readouterr().err
    assert all(c[1] == "list" for c in calls)  # only reads: no `bd create`
    assert GitRefStore(repo, SLUG).load() is None


def test_incident_low_disk_is_refused(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    res = readiness(repo, free_bytes=lambda p: 2 * GIB)
    (line,) = [f for f in res.failures if f.startswith("disk:")]
    assert "2.0 GiB free" in line and "10 GiB needed" in line
    assert readiness(repo, free_bytes=lambda p: 50 * GIB).ok


def test_incident_second_failing_check_is_also_named(tmp_path: Path) -> None:
    repo = make_repo(
        tmp_path, f"checks:\n  - command: {json.dumps(RED)}\n  - command: {json.dumps(RED2)}\n"
    )
    text = lines_of(readiness(repo))
    assert "red-one" in text and "red-two" in text


def test_incident_go_refusal_writes_no_run_record(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, f"checks:\n  - command: {json.dumps(RED)}\n")
    tracker = FakeTracker()
    code, _ = go(repo, tracker)
    assert code == 1
    assert not tracker._rows and GitRefStore(repo, SLUG).load() is None  # type: ignore[attr-defined]
    refs = subprocess.run(
        ["git", "-C", str(repo), "for-each-ref"], capture_output=True, text=True, check=True
    ).stdout
    assert SLUG not in refs  # no record ref either


def test_incident_every_problem_is_named_by_one_readiness_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(
        tmp_path, f"checks:\n  - command: {json.dumps(RED)}\n  - command: {json.dumps(RED2)}\n"
    )
    (repo / ".nvmrc").write_text("18\n")
    _commit(repo, "pin node")
    fake_node(tmp_path, monkeypatch, "v22.0.0")
    res = readiness(repo, free_bytes=lambda p: GIB)
    text = lines_of(res)
    for needle in ("red-one", "red-two", "node:", "18", "v22.0.0", "disk:", "1.0 GiB free"):
        assert needle in text, (needle, text)


def test_known_red_needs_a_reason_and_a_number_floor_must_be_a_number() -> None:
    from factory_engine.config import SchemaError, check_settings
    from factory_engine.plancheck import _keys_errs

    assert _keys_errs({"milestones": [], "knownRed": [{"command": "make t"}]})  # no why
    assert not _keys_errs(
        {"milestones": [], "knownRed": [{"command": "make t", "why": "red on the base"}]}
    )
    with pytest.raises(SchemaError):
        check_settings({"minFreeGiB": "lots"})
