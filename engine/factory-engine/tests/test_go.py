"""`factory go` on a temp git repo with an approved sample plan and the in-memory tracker, and
`factory init`."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from factory_engine import cli_go
from factory_engine.cli import main
from factory_engine.config import load_roles
from factory_engine.loader import SHIPPED, load_stepdefs
from factory_engine.stepkit.readiness import Readiness
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker, create_tracker, load_tracker_config

SLUG = "2026-12-11-search"
SECTIONS = (
    "Modules and boundaries",
    "Interfaces and contracts",
    "Data model and migrations",
    "Data flow",
    "Error handling",
    "Existing code reused",
    "Rejected alternatives",
    "ADRs raised",
)
BLOCK = {
    "change": SLUG,
    "base": "main",
    "goalTurns": 8,
    "requirements": ["req-1", "req-2"],
    "milestones": [
        {
            "id": "M1", "layer": "components", "covers": ["req-1"], "decision4": "undo",
            "tasks": [{"id": "T1", "module": "mod-app", "covers": ["req-1"], "files": ["a.tsx"],
                       "check": "npm test", "needs": []}],
        },
        {
            "id": "M2", "layer": "backend", "covers": ["req-2"], "decision4": "undo",
            "tasks": [{"id": "T2", "module": "mod-app", "covers": ["req-2"], "files": ["b.py"],
                       "check": "pytest", "needs": ["T1"]}],
        },
    ],
}  # fmt: skip


def git(repo: Path, *args: str) -> str:
    p = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return p.stdout.strip()


def write_change(repo: Path, block: dict[str, object]) -> Path:
    folder = repo / "changes" / SLUG
    folder.mkdir(parents=True)
    (folder / "plan.md").write_text(f"# Plan\n\n```json factory\n{json.dumps(block)}\n```\n")
    (folder / "intent.md").write_text("# intent\n- outcome-1: people save a search\n")
    (folder / "delta.md").write_text(
        "# delta\n### ADDED Requirements\n"
        + "".join(
            f"- {r}: When ..., the system shall ... [outcome-1]\n" for r in ("req-1", "req-2")
        )
    )
    notes = "".join(
        f"\n## {h}\n" + ("### mod-app: The app\n- paths: `**`\n" if i == 0 else "- none\n")
        for i, h in enumerate(SECTIONS)
    )
    (folder / "design.md").write_text("# design\n" + notes)
    (repo / "ARCHITECTURE.md").write_text("# Architecture\n")
    return folder


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    write_change(tmp_path, BLOCK)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "approved plan")
    return tmp_path


@pytest.fixture
def defs():  # type: ignore[no-untyped-def]
    return load_stepdefs(SHIPPED / "steps")


def run_go(repo: Path, tracker: FakeTracker, defs, **kw):  # type: ignore[no-untyped-def]
    lines: list[str] = []
    code = cli_go.go(repo, f"changes/{SLUG}", tracker=tracker, defs=defs, out=lines.append, **kw)
    return code, lines


def test_go_writes_the_tracker_once_and_records_it(repo: Path, defs) -> None:  # type: ignore[no-untyped-def]
    t = FakeTracker()
    code, lines = run_go(repo, t, defs)
    assert code == 0
    parent = t.get("1")
    assert parent.state == "ready" and parent.labels == (
        "factory:ready",
        "change:search",
        "factory:run",
    )
    assert "people save a search" in parent.body and "M2 (backend)" in parent.body
    assert git(repo, "rev-parse", "HEAD") in parent.body
    assert t.children("1") == ["2", "3"]
    assert t.blockers("3") == ["2"] and t.blockers("2") == []
    assert lines[-1] == "factory run 1"

    rec = GitRefStore(repo, SLUG).load()
    assert rec is not None
    assert rec.issue == {"id": "1", "children": {"M1": "2", "M2": "3"}}
    assert rec.plan["change"]["approved"] == git(repo, "rev-parse", "HEAD")
    assert rec.plan["milestones"][0]["ui"] is True and rec.plan["milestones"][1]["ui"] is False
    assert rec.plan["shipping"] == {"base": "main"}
    assert (rec.plan["securityRounds"], rec.plan["securityVisits"], rec.plan["gapRounds"]) == (
        2,
        3,
        3,
    )
    assert set(rec.frozen["flows"]) == {"change", "milestone", "release"}
    assert rec.frozen["flow"] == rec.frozen["flows"]["change"]
    assert all(len(d) == 64 for d in rec.frozen["flows"].values())
    assert {"build-tasks", "gate-suites", "run-flow"} <= set(rec.frozen["steps"])


def test_a_rerun_creates_nothing_and_keeps_the_state(repo: Path, defs) -> None:  # type: ignore[no-untyped-def]
    t = FakeTracker()
    run_go(repo, t, defs)
    t.claim("1", "run-1")  # the run started
    git(repo, "commit", "-q", "--allow-empty", "-m", "unrelated")
    code, lines = run_go(repo, t, defs)
    assert code == 0 and lines[-1] == "factory run 1"
    assert t.children("1") == ["2", "3"] and t.get("1").state == "running"
    assert len(t._rows) == 3  # type: ignore[attr-defined]


def test_a_half_written_go_is_completed_not_duplicated(repo: Path, defs) -> None:  # type: ignore[no-untyped-def]
    t = FakeTracker()
    run_go(repo, t, defs)
    GitRefStore(repo, SLUG).update(lambda r: r.issue["children"].pop("M2"))
    t._rows.pop("3")  # type: ignore[attr-defined]
    code, _ = run_go(repo, t, defs)
    assert code == 0 and t.children("1") == ["2", "3"] and t.blockers("3") == ["2"]


def test_a_failing_plan_check_blocks_before_anything_is_written(
    repo: Path,
    defs,  # type: ignore[no-untyped-def]
    capsys: pytest.CaptureFixture[str],
) -> None:
    (repo / "changes" / SLUG / "delta.md").write_text("# delta\n")
    git(repo, "commit", "-qam", "break the delta")
    t = FakeTracker()
    code, _ = run_go(repo, t, defs)
    assert code == 1 and "plan check failed" in capsys.readouterr().err
    assert not t._rows and GitRefStore(repo, SLUG).load() is None  # type: ignore[attr-defined]


def test_a_plan_without_rules_still_goes_in_a_repo_with_agent_files(
    repo: Path,
    defs,  # type: ignore[no-untyped-def]
) -> None:
    (repo / "AGENTS.md").write_text("# rules\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "agent rules")
    code, _ = run_go(repo, FakeTracker(), defs)
    assert code == 0  # no rules step: the plan needs no rules


def test_a_plan_that_carries_a_rule_nobody_quoted_still_goes(
    repo: Path,
    defs,  # type: ignore[no-untyped-def]
) -> None:
    (repo / "AGENTS.md").write_text("# rules\nUse the one word for a thing.\n")
    block = json.loads(json.dumps(BLOCK))
    block["milestones"][0]["tasks"][0]["rules"] = [
        {"source": "AGENTS.md", "rule": "Put a zod schema at every edge."},
    ]
    write = repo / "changes" / SLUG / "plan.md"
    write.write_text(f"# Plan\n\n```json factory\n{json.dumps(block)}\n```\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "rules")
    assert run_go(repo, FakeTracker(), defs)[0] == 0  # the field is ignored


def test_go_records_the_change_the_steps_read(
    repo: Path,
    defs,  # type: ignore[no-untyped-def]
) -> None:
    run_go(repo, FakeTracker(), defs)
    rec = GitRefStore(repo, SLUG).load()
    assert rec is not None and set(rec.plan["change"]) == {"planPath", "approved", "slug"}


def test_an_uncommitted_plan_blocks(repo: Path, defs, capsys: pytest.CaptureFixture[str]) -> None:  # type: ignore[no-untyped-def]
    (repo / "changes" / SLUG / "plan.md").write_text("edited")
    code, _ = run_go(repo, FakeTracker(), defs)
    assert code == 1 and "uncommitted" in capsys.readouterr().err


def test_a_changed_approval_after_go_is_refused(
    repo: Path, defs, capsys: pytest.CaptureFixture[str]
) -> None:  # type: ignore[no-untyped-def]
    run_go(repo, FakeTracker(), defs)
    git(repo, "commit", "-q", "--allow-empty", "-m", "later")
    code, _ = run_go(repo, FakeTracker(), defs, approved=git(repo, "rev-parse", "HEAD"))
    assert code == 1 and "went GO at" in capsys.readouterr().err


def test_a_linear_config_without_its_key_stops_with_the_fix(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("LINEAR_API_KEY", raising=False)
    (repo / ".factory").mkdir()
    (repo / ".factory" / "factory.yaml").write_text(
        cli_go.init_text("linear").replace("team: TEAM", "team: ENG")
    )
    rc = main(["go", f"changes/{SLUG}", "--repo", str(repo)])
    err = capsys.readouterr().err
    assert rc == 2 and "export LINEAR_API_KEY=" in err
    assert GitRefStore(repo, SLUG).load() is None


def test_the_placeholder_team_stops_with_the_fix(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LINEAR_API_KEY", "k")
    (repo / ".factory").mkdir()
    (repo / ".factory" / "factory.yaml").write_text(cli_go.init_text("linear"))
    rc = main(["go", f"changes/{SLUG}", "--repo", str(repo)])
    assert rc == 2 and "set tracker.team" in capsys.readouterr().err
    assert GitRefStore(repo, SLUG).load() is None


def test_a_trailing_milestone_without_tasks_is_accepted_with_a_note(
    repo: Path,
    defs,  # type: ignore[no-untyped-def]
) -> None:
    later = {
        **BLOCK,
        "milestones": [*BLOCK["milestones"], {"id": "M3", "layer": "screens", "covers": []}],
    }  # type: ignore[list-item]
    (repo / "changes" / SLUG / "plan.md").write_text(
        f"# Plan\n\n```json factory\n{json.dumps(later)}\n```\n"
    )
    git(repo, "commit", "-qam", "add an untasked milestone")
    code, lines = run_go(repo, FakeTracker(), defs)
    assert code == 0 and any(ln.startswith("PLAN NOTE PLAN-NEXT M3") for ln in lines)
    assert GitRefStore(repo, SLUG).load() is not None


def test_go_refuses_a_repo_without_architecture_md_and_writes_nothing(
    repo: Path,
    defs,
    capsys: pytest.CaptureFixture[str],  # type: ignore[no-untyped-def]
) -> None:
    git(repo, "rm", "-q", "ARCHITECTURE.md")
    git(repo, "commit", "-qm", "no map")
    t = FakeTracker()
    code, _ = run_go(repo, t, defs)
    err = capsys.readouterr().err
    assert code == 1 and "no ARCHITECTURE.md at the root or in docs/" in err
    assert "/factory:run" in err and err.count("\n") == 1  # one line, the fix inside it
    assert not t._rows and GitRefStore(repo, SLUG).load() is None  # type: ignore[attr-defined]


def test_go_accepts_architecture_md_in_docs(repo: Path, defs) -> None:  # type: ignore[no-untyped-def]
    git(repo, "mv", "ARCHITECTURE.md", "docs-arch.md")
    (repo / "docs").mkdir()
    git(repo, "mv", "docs-arch.md", "docs/ARCHITECTURE.md")
    git(repo, "commit", "-qm", "map in docs")
    code, _ = run_go(repo, FakeTracker(), defs)
    assert code == 0


def test_go_without_a_tracker_config_points_at_init(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(["go", f"changes/{SLUG}", "--repo", str(repo)])
    assert rc == 2 and "factory init" in capsys.readouterr().err


def test_go_refuses_a_repo_with_no_checks_and_names_the_file(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli_go, "open_tracker", lambda _repo: FakeTracker())
    rc = main(["go", f"changes/{SLUG}", "--repo", str(repo)])
    err = capsys.readouterr().err
    assert rc == 1 and ".factory/factory.yaml" in err and "checks: [{command:" in err
    assert GitRefStore(repo, SLUG).load() is None  # nothing written, nothing built
    (repo / ".factory").mkdir()
    (repo / ".factory" / "factory.yaml").write_text("checks: [{command: npm test}]\n")
    # the sample plan has no toolchain to run `npm test` in: readiness has its own tests
    monkeypatch.setattr(cli_go.ready, "run", lambda *a, **k: Readiness())
    assert main(["go", f"changes/{SLUG}", "--repo", str(repo), "--no-start"]) == 0


# ---- init ----


@pytest.mark.parametrize("kind", ["linear", "github", "beads", "beans"])
def test_init_writes_a_config_the_tracker_and_roles_parsers_read(tmp_path: Path, kind: str) -> None:
    cli_go.init(tmp_path, kind, env={}, which=lambda _: "/bin/x", out=lambda _: None)
    cfg = load_tracker_config(tmp_path)
    assert cfg.type == kind
    roles = load_roles(tmp_path)
    assert roles["builder"].kind == "claude" and roles["security-codex"].kind == "codex"
    if kind == "linear":
        assert cfg.team == "TEAM" and cfg.api_key_env == "LINEAR_API_KEY"
        with pytest.raises(Exception, match="LINEAR_API_KEY"):
            create_tracker(cfg, tmp_path, env={})


def test_init_prints_the_fix_for_each_missing_prerequisite(tmp_path: Path) -> None:
    lines: list[str] = []
    rc = cli_go.init(tmp_path, "linear", env={}, which=lambda _: None, out=lines.append)
    text = "\n".join(lines)
    assert rc == 1
    assert "set tracker.team" in text and "export LINEAR_API_KEY=" in text
    assert "install Claude Code" in text and "note: `codex` is not installed" in text
    assert (
        "(engine 2.x)" not in text
        and "engine: 2.x" in (tmp_path / ".factory" / "factory.yaml").read_text()
    )


def test_init_keeps_an_existing_file_and_passes_when_nothing_is_missing(tmp_path: Path) -> None:
    (tmp_path / ".factory").mkdir()
    f = tmp_path / ".factory" / "factory.yaml"
    f.write_text("tracker:\n  type: linear\n  team: ENG\n")
    lines: list[str] = []
    rc = cli_go.init(tmp_path, env={"LINEAR_API_KEY": "k"}, which=lambda _: "/x", out=lines.append)
    assert rc == 0 and f.read_text().startswith("tracker:") and "kept" in lines[0]


def test_the_engine_plan_carries_the_plans_setup() -> None:
    from factory_engine.cli_go import engine_plan

    block = {"milestones": [{"id": "M1"}], "setup": "pnpm install --frozen-lockfile"}
    assert engine_plan(block, {})["setup"] == "pnpm install --frozen-lockfile"
    assert engine_plan({"milestones": [{"id": "M1"}]}, {})["setup"] == ""


def test_go_freezes_the_flow_the_run_loads_with_its_stations_off() -> None:
    """o2: GO froze the flow before switching stations off and the run compared the flow after,
    so every run with a station off blocked at once: "the flow changed since GO"."""
    from factory_engine.loader import apply_off, load_merged, resolve_flow_path
    from factory_engine.schema import flow_digest

    defs = load_stepdefs(SHIPPED / "steps")
    path, off = resolve_flow_path("release"), frozenset({"harden"})
    frozen = cli_go.freeze([path], defs, off)
    assert frozen["flows"]["release"] == flow_digest(apply_off(load_merged(path)[0], defs, off))
    assert frozen["flows"]["release"] != cli_go.freeze([path], defs)["flows"]["release"]


def _go_record(repo: Path, defs):  # type: ignore[no-untyped-def]
    run_go(repo, FakeTracker(), defs)
    store = GitRefStore(repo, SLUG)
    return store, store.load()


def test_a_changed_shipped_step_or_flow_is_refrozen_not_refused(repo: Path, defs) -> None:  # type: ignore[no-untyped-def]
    from factory_engine.events import EventLog

    store, rec = _go_record(repo, defs)
    assert rec is not None
    store.update(lambda r: r.frozen["steps"].update({"holdout-write": "old"}))
    store.update(lambda r: r.frozen["flows"].update({"release": "old"}))
    rec = store.load()
    assert rec is not None
    assert cli_go.frozen_changes(repo, rec, defs) == []
    log = repo / "events.jsonl"
    rec = cli_go.refreeze_shipped(repo, store, rec, defs, EventLog(log))
    assert rec.frozen["steps"]["holdout-write"] != "old" and rec.frozen["flows"]["release"] != "old"
    events = [json.loads(ln) for ln in log.read_text().splitlines()]
    assert len(events) == 1 and events[0]["type"] == "engine.refreeze"
    assert events[0]["changes"]["step:holdout-write"][0] == "old"
    assert events[0]["changes"]["flow:release"][0] == "old"
    assert cli_go.refreeze_shipped(repo, store, rec, defs, EventLog(log)) is rec  # nothing left


def test_a_repo_flow_override_that_changed_is_still_refused(repo: Path, defs) -> None:  # type: ignore[no-untyped-def]
    flows = repo / ".factory" / "flows"
    flows.mkdir(parents=True)
    (flows / "extra.yaml").write_text((SHIPPED / "flows" / "change.yaml").read_text())
    run_go(repo, FakeTracker(), defs)
    store = GitRefStore(repo, SLUG)
    store.update(lambda r: r.frozen["flows"].update({"extra": "old"}))
    rec = store.load()
    assert rec is not None
    assert any("flow `extra`" in c for c in cli_go.frozen_changes(repo, rec, defs))


def test_go_no_start_queues_the_run_and_the_watcher_never_takes_it(repo: Path, defs) -> None:  # type: ignore[no-untyped-def]
    t = FakeTracker()
    run_go(repo, t, defs, queued=True)
    assert t.get("1").state == "queued" and t.get("1").labels[0] == "factory:queued"
    assert t.list_ready() == []


def test_check_runs_gos_checks_and_writes_nothing(
    repo: Path, tmp_path: Path, monkeypatch, capsys
) -> None:  # type: ignore[no-untyped-def]
    registry = tmp_path.parent / f"{tmp_path.name}-repos.txt"
    monkeypatch.setenv("FACTORY_REPOS", str(registry))
    settings = repo / ".factory" / "factory.yaml"
    settings.parent.mkdir()
    settings.write_text("engine: 2.x\ntracker:\n  type: linear\nchecks: [{command: 'true'}]\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "settings")

    def state() -> tuple[str, dict[str, bytes]]:
        files = {str(p): p.read_bytes() for p in repo.rglob("*") if p.is_file()}
        return git(repo, "for-each-ref"), files

    before = state()
    argv = ["check", f"changes/{SLUG}", "--repo", str(repo)]
    assert main(argv) == 0  # no tracker key is needed: nothing is written there either
    sha = git(repo, "rev-parse", "HEAD")
    assert f"PLAN OK {SLUG}: {sha[:12]}, 2 milestone(s), 2 task(s)" in capsys.readouterr().out
    assert state() == before and not registry.exists()

    bad = {**BLOCK, "light": True, "milestones": BLOCK["milestones"][:1]}
    plan = repo / "changes" / SLUG / "plan.md"
    plan.write_text(f"# Plan\n\n```json factory\n{json.dumps(bad)}\n```\n")
    assert main(argv) == 1 and "uncommitted changes" in capsys.readouterr().err
    git(repo, "commit", "-qam", "a light plan")
    assert main([*argv, "--approved", sha]) == 0  # the named commit is read, not the checkout
    assert f"PLAN OK {SLUG}: {sha[:12]}, 2 milestone(s), 2 task(s)" in capsys.readouterr().out
    late = {"suites": [{"name": "u", "cmd": "true", "timeout": 7200, "milestones": ["M9"]}]}
    plan.write_text(f"# Plan\n\n```json factory\n{json.dumps({**bad, 'tests': late})}\n```\n")
    git(repo, "commit", "-qam", "a light plan with a suite")
    assert main(argv) == 1  # a light plan is asked this much
    said = capsys.readouterr().err
    assert "timeout must be whole seconds" in said and "not in this plan: M9" in said
    del bad["light"]
    plan.write_text(f"# Plan\n\n```json factory\n{json.dumps(bad)}\n```\n")
    git(repo, "commit", "-qam", "bad plan")
    assert main(argv) == 1
    assert "PLAN FAIL requirement req-2 is covered by no milestone" in capsys.readouterr().err
