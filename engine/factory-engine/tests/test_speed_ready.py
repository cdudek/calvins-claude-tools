"""Speed pass: the toolchain is proved on the base commit while the design step runs; the build's
preflight reuses a passing result when the plan commit adds nothing but documents."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from factory_engine import cli_plan
from factory_engine.stepkit import readiness
from factory_engine.stepkit.kit import Kit, RealShell


def git(repo: Path, *argv: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *argv],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return done.stdout.strip()


def repo_at(tmp_path: Path) -> tuple[Path, str]:
    r = tmp_path / "r"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    (r / "app.py").write_text("x = 1\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "base")
    return r, git(r, "rev-parse", "HEAD")


def plan_commit(r: Path, name: str) -> str:
    (r / "changes" / "x").mkdir(parents=True, exist_ok=True)
    (r / name).parent.mkdir(parents=True, exist_ok=True)
    (r / name).write_text("y\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "plan")
    return git(r, "rev-parse", "HEAD")


def test_readiness_is_proved_while_the_design_runs_and_reused_for_a_documents_only_plan(
    tmp_path: Path,
) -> None:
    r, base = repo_at(tmp_path)
    cli_plan._ready_while_designing(r, "x", base, {"setup": "echo installed"}).join()
    approved = plan_commit(r, "changes/x/ux.md")  # the plan commit: the design's documents only
    kit = Kit(change=None, cwd=r, shell=RealShell())  # type: ignore[arg-type]
    got = readiness.reuse(kit, {"slug": "x", "approved": approved}, "echo installed", "", "")
    assert got is not None and got.ok and "while the design ran" in got.notes[-1]
    assert "setup ok: `echo installed`" in got.notes[0]


def test_nothing_is_reused_when_code_or_the_commands_changed(tmp_path: Path) -> None:
    r, base = repo_at(tmp_path)
    cli_plan._ready_while_designing(r, "x", base, {"setup": "echo installed"}).join()
    kit = Kit(change=None, cwd=r, shell=RealShell())  # type: ignore[arg-type]
    code = plan_commit(r, "src/app.ts")  # the plan commit holds code
    assert readiness.reuse(kit, {"slug": "x", "approved": code}, "echo installed", "", "") is None
    docs = plan_commit(r, "changes/x/ux.md")
    assert readiness.reuse(kit, {"slug": "x", "approved": docs}, "echo other", "", "") is None
    assert readiness.reuse(kit, {"slug": "y", "approved": docs}, "echo installed", "", "") is None


def test_a_failing_early_check_is_never_kept(tmp_path: Path) -> None:
    r, base = repo_at(tmp_path)
    cli_plan._ready_while_designing(r, "x", base, {"setup": "exit 3"}).join()
    approved = plan_commit(r, "changes/x/ux.md")
    kit = Kit(change=None, cwd=r, shell=RealShell())  # type: ignore[arg-type]
    assert readiness.reuse(kit, {"slug": "x", "approved": approved}, "exit 3", "", "") is None


def test_preflight_skips_its_own_readiness_when_the_early_one_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_engine.stepkit import simple
    from factory_engine.stepkit.fake import FakeChange

    monkeypatch.setattr(simple, "plan_block", lambda kit, change: {})
    monkeypatch.setattr(simple, "plan_problem", lambda *a: "")
    monkeypatch.setattr(simple, "missing_config", lambda *a: [])
    monkeypatch.setattr(simple, "run_preflight", lambda *a: readiness.Preflight())
    monkeypatch.setattr(simple, "effective_setup", lambda setup, root: "echo s")
    monkeypatch.setattr(simple, "reuse", lambda *a: readiness.Readiness(notes=["early"]))

    def boom(*a: object, **k: object) -> None:
        raise AssertionError("readiness ran again")

    monkeypatch.setattr(simple, "check_readiness", boom)
    kit = Kit(change=FakeChange(), cwd=tmp_path)
    out = simple.preflight_run({"inputs": {"change": {"slug": "x", "approved": "a"}}}, kit)
    assert out["output"]["status"] == "passed" and out["output"]["note"] == "early"


def test_the_early_readiness_key_is_the_one_the_plans_own_preflight_computes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through the real stub plan and `preflight_run`: the key matches, so nothing runs twice."""
    from factory_engine import light
    from factory_engine.stepkit import simple
    from factory_engine.stepkit.app import repo_config

    r, base = repo_at(tmp_path)
    (r / ".factory").mkdir()
    (r / ".factory" / "factory.yaml").write_text(
        "setup: echo installed\nchecks:\n  - command: 'true'\nstart: none\nhealth: none\n"
    )
    git(r, "add", "-A")
    git(r, "commit", "-qm", "profile")
    base = git(r, "rev-parse", "HEAD")
    profile = repo_config(r)
    profile = {**profile, "setup": profile.get("setup") or light.detect_setup(r)}
    cli_plan._ready_while_designing(r, "x", base, profile).join()
    git(r, "checkout", "-q", "-b", "plan/x")
    docs = light.stub_documents("x", "issue", "main", "normal", profile, "feature")
    (r / "changes" / "x").mkdir(parents=True)
    for name, text in docs.items():
        (r / "changes" / "x" / name).write_text(text)
    (r / "changes" / "x" / "ux.md").write_text("## States\n")  # the design's document
    git(r, "add", "-A")
    git(r, "commit", "-qm", "plan")
    change = {"slug": "x", "approved": git(r, "rev-parse", "HEAD"), "planPath": "changes/x/plan.md"}

    def boom(*a: object, **k: object) -> None:
        raise AssertionError("readiness ran again")

    monkeypatch.setattr(simple, "check_readiness", boom)
    kit = Kit(change=None, cwd=r, shell=RealShell())  # type: ignore[arg-type]
    out = simple.preflight_run({"inputs": {"change": change}}, kit)
    assert out["output"]["status"] == "passed", out
    assert "while the design ran" in out["output"]["note"]
