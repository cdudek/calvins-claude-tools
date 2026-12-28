from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from factory_engine.cli import main
from factory_engine.context import RunContext, token_hash
from factory_engine.loader import SHIPPED, load_merged, load_stepdefs
from factory_engine.portset import PortSet, dry_run, redact
from factory_engine.store import GitRefStore

FAKE = Path(__file__).with_name("fake_cli.py")

STEPS = {
    "build.yaml": "outcomes: [done]\nrun: {prompt: p.md}\neval: done.py\n",
    "verify.yaml": "outcomes: [done]\nrun: {prompt: p.md}\neval: done.py\n",
    "note.yaml": (
        "outcomes: [ok]\n"
        "run:\n"
        "  shell: |\n"
        '    echo \'{"outcome": "ok"}\' # --token=abc123abc123 Bearer sekrit-v\n'
    ),
}
FLOW = """version: 1
entry: build
steps:
  - id: build
    uses: build
    agent: builder
    next: {done: note}
  - id: note
    uses: note
    next: {ok: verify}
  - id: verify
    uses: verify
    agent: verifier
    next: {done: done}
"""


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("claude", "codex"):
        exe = bin_dir / name
        exe.write_text(f"#!{sys.executable}\n" + FAKE.read_text())
        exe.chmod(0o755)
    steps = tmp_path / "steps"
    steps.mkdir()
    for name, text in STEPS.items():
        (steps / name).write_text(text)
    (steps / "p.md").write_text("Do the step.")
    # the agent cannot set the outcome (A3): an eval does
    (steps / "done.py").write_text('import json\nprint(json.dumps({"outcome": "done"}))\n')
    (tmp_path / "f.yaml").write_text(FLOW)
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    rec = tmp_path / "rec"
    rec.mkdir()
    store = tmp_path / "store"
    store.mkdir()
    (store / "a.md").write_text("x")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_RECORD", str(rec))
    monkeypatch.setenv("MY_API_TOKEN", "super-secret-value-123")
    return {"steps": steps, "flow": tmp_path / "f.yaml", "repo": repo, "rec": rec, "store": store}


def test_a_real_run_through_the_executor_with_fake_clis(
    world: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    code = main([
        "--steps", str(world["steps"]), "run", str(world["flow"]),
        "--repo", str(world["repo"]), "--run-id", "t1", "--holdouts", str(world["store"]),
    ])  # fmt: skip
    assert code == 0, capsys.readouterr().out
    rec = GitRefStore(world["repo"], "t1").load()
    assert rec is not None and rec.status == "done" and rec.outcomes["verify"] == "done"
    builder, verifier = (json.loads(p.read_text()) for p in sorted(world["rec"].glob("*.json")))
    assert "FACTORY_TOKEN" not in builder["env"] and "FACTORY_ROLE" not in builder["env"]
    token = verifier["env"]["FACTORY_TOKEN"]
    assert rec.token_hash == token_hash(token) and token not in rec.to_json()
    # the guard, started the way the profile starts it, accepts exactly this child
    hook = json.loads(verifier["settings"])["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    event = {"tool_name": "Read", "tool_input": {"file_path": "/h/.factory/runs/t1/holdout/a.md"}}

    def ask(env: dict[str, str]) -> str:
        p = subprocess.run(
            hook, shell=True, input=json.dumps(event), capture_output=True, text=True,
            env={**os.environ, **env},
        )  # fmt: skip
        return p.stdout

    assert ask({"FACTORY_ROLE": "verifier", "FACTORY_TOKEN": token}) == ""
    assert "deny" in ask({"FACTORY_ROLE": "verifier", "FACTORY_TOKEN": "forged"})
    assert "deny" in ask({})
    assert not (world["repo"] / ".factory/runs/t1/holdout").exists()


def dry(world: dict[str, Path]) -> tuple[str, str]:
    defs = load_stepdefs(SHIPPED / "steps", world["steps"])
    flow = load_merged(world["flow"])[0]
    ctx = RunContext(
        repo=world["repo"], run_id="t1", step_dirs=(world["steps"],),
        holdouts=world["store"], record_ref="refs/factory/t1/run",
        base_env={**os.environ},
    )  # fmt: skip
    return "\n".join(dry_run(flow, defs, ctx)), ctx.token


def test_dry_run_lists_every_planned_child_with_secrets_redacted(world: dict[str, Path]) -> None:
    text, token = dry(world)
    lines = text.splitlines()
    assert any(ln.startswith("build run [builder] (claude)") and "--settings" in ln for ln in lines)
    assert any("verify run [verifier] (claude) env+=FACTORY_ROLE=verifier" in ln for ln in lines)
    assert any(ln.startswith("note run (shell)") and "bash -c" in ln for ln in lines)
    assert token not in text and "super-secret-value-123" not in text
    assert "abc123abc123" not in text and "sekrit-v" not in text
    assert "FACTORY_TOKEN=<redacted>" in text and "--token=<redacted>" in text


def test_dry_run_command_works_and_starts_nothing(
    world: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    code = main([
        "--steps", str(world["steps"]), "run", str(world["flow"]), "--dry-run",
        "--repo", str(world["repo"]), "--run-id", "t1",
    ])  # fmt: skip
    out = capsys.readouterr().out
    assert code == 0 and "build run [builder]" in out and "super-secret-value-123" not in out
    assert not list(world["rec"].glob("*.json"))  # no child ran
    assert GitRefStore(world["repo"], "t1").load() is None


def test_redact_handles_values_assignments_and_bearer_tokens() -> None:
    out = redact(
        "curl -H 'Authorization: Bearer abc.def' API_KEY=xyz12345 plain s3cret!", ["s3cret!"]
    )
    assert "abc.def" not in out and "xyz12345" not in out and "s3cret!" not in out
    assert "plain" in out


def test_portset_scripted_is_the_m1_fake() -> None:
    ports = PortSet.scripted({"a": ["done"]})
    assert ports.agent is ports.script is ports.shell


def test_a_child_release_run_writes_its_agent_log_where_the_review_reads_it(
    world: dict[str, Path],
) -> None:
    from factory_engine.stepkit import review
    from factory_engine.stepkit.fake import FakeChange
    from factory_engine.stepkit.kit import Kit

    defs = load_stepdefs(SHIPPED / "steps", world["steps"])
    ctx = RunContext(
        repo=world["repo"], run_id="p1", step_dirs=(world["steps"],), holdouts=world["store"],
        record_ref="refs/factory/p1/run", base_env={**os.environ},
    )  # fmt: skip
    ports = PortSet.real(ctx, {}, defs)
    assert ports.native.env.subflow is not None  # type: ignore[attr-defined]
    ports.native.env.subflow(str(world["flow"]), {}, "release", None)  # type: ignore[attr-defined]
    log = world["repo"] / ".factory/runs/p1/release/logs/build-v1-i1-run.log"
    assert log.is_file()  # the child's own agent wrote it, not the parent's router
    doc = {"step": "build", "visit": 1, "run": "p1/release"}
    kit = Kit(change=FakeChange(), cwd=world["repo"])
    assert review.transcript(doc, kit) is not None


def test_a_stopped_release_takes_the_plan_of_a_retry_that_ships_more_milestones() -> None:
    from factory_engine.portset import refit
    from factory_engine.record import RunRecord
    from factory_engine.schema import Flow
    from factory_engine.store import MemoryStore

    old = {"milestones": [{"id": "M1"}]}
    new = {"milestones": [{"id": "M1"}, {"id": "M2"}]}
    store = MemoryStore()
    rec = store.init(RunRecord(run_id="r/release", flow="release", status="park", plan=old,
                               current="gate"))  # fmt: skip
    flow = Flow(version=1, entry="risk", steps=[], source="release.yaml")
    refit(rec, store, flow, old)  # the same milestones: nothing moves
    assert (store.load() or rec).current == "gate"
    refit(rec, store, flow, new)
    got = store.load()
    assert got is not None and got.plan == new and got.current == "risk"


def test_a_stopped_milestone_goes_through_ship_again_when_the_shipping_was_revised() -> None:
    from factory_engine.portset import refit
    from factory_engine.record import RunRecord
    from factory_engine.schema import Flow, FlowStep
    from factory_engine.store import MemoryStore

    old = {"milestones": [{"id": "M1"}], "shipping": {"base": "main"}}
    new = {"milestones": [{"id": "M1"}], "shipping": {"base": "main", "integration": "integ/x"}}
    store = MemoryStore()
    rec = store.init(RunRecord(run_id="r/M1", flow="milestone", status="park", plan=old,
                               current="handoff"))  # fmt: skip
    flow = Flow(version=1, entry="build", steps=[FlowStep(id="ship", uses="ship-policy", next={})],
                source="milestone.yaml")  # fmt: skip
    refit(rec, store, flow, new)
    got = store.load()
    assert got is not None and got.plan == new and got.current == "ship"


def test_a_stopped_milestone_runs_its_suites_again_under_a_revised_approval() -> None:
    from factory_engine.portset import refit
    from factory_engine.record import RunRecord
    from factory_engine.schema import Flow, FlowStep
    from factory_engine.store import MemoryStore

    old = {"milestones": [{"id": "M1"}], "change": {"approved": "a1"}}
    new = {"milestones": [{"id": "M1"}], "change": {"approved": "b2"}}
    store = MemoryStore()
    rec = store.init(RunRecord(run_id="r/M1", flow="milestone", status="park", plan=old,
                               current="fix-suites"))  # fmt: skip
    flow = Flow(version=1, entry="build", steps=[FlowStep(id="suites", uses="gate-suites", next={})],
                source="milestone.yaml")  # fmt: skip
    refit(rec, store, flow, new)
    got = store.load()
    assert got is not None and got.plan == new and got.current == "suites"


def test_the_reviews_candidate_changes_with_what_they_judge_not_with_what_they_write(
    tmp_path: Path,
) -> None:
    from factory_engine import ledger
    from factory_engine.loader import SHIPPED
    from factory_engine.portset import review_candidate
    from tests.test_tasks import git

    repo, hidden = tmp_path / "repo", tmp_path / "hidden"
    repo.mkdir()
    hidden.mkdir()
    git(repo, "init", "-q")
    (repo / "a").write_text("1")
    git(repo, "add", "a")
    git(repo, "commit", "-qm", "a")
    plan = {"change": {"slug": "chg", "planPath": "p.md", "approved": "HEAD"}}
    own = tmp_path / "steps"
    ctx = RunContext(repo=repo, run_id="r", holdouts=hidden, step_dirs=(own, SHIPPED / "steps"))

    def now(uses: str = "final-verify") -> str:
        return review_candidate(ctx, plan, uses)

    first = now()
    assert first and review_candidate(ctx, {}, "final-verify") == ""
    assert now("architecture-script") == now("holdout-writer") == ""  # code, or no review
    ledger.add(repo, "chg", {"t": "verify", "M": "M1", "req": "security", "result": "PASS"})
    ledger.add(repo, "chg", {"t": "deviations", "items": []})
    assert now() == first
    ledger.add(repo, "chg", {"t": "grant", "kind": "waive", "reqs": ["req-1"], "why": "later"})
    waived = now()
    (hidden / "scenario-1.md").write_text("x")
    assert len({first, waived, now()}) == 3
    was = {now()}
    for name in (".factory/factory.yaml", "changes/chg/change.md", "AGENTS.md"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("x")
        assert now() not in was, name  # new settings, the builder's notes, a rule document
        was.add(now())
    (repo / "changes/chg/evidence").mkdir()
    (repo / "changes/chg/evidence/report.md").write_text("a review wrote it")
    assert now() in was
    own.mkdir()
    (own / "prompt.md").write_text("x")
    assert now() not in was
    was.add(now())
    ledger.add(repo, "chg", {"t": "evidence", "req": "req-1", "result": "FAIL"})
    assert now() not in was  # what a builder showed
    was.add(now())
    ledger.add(repo, "chg", {"t": "evidence", "kind": "checks", "result": "PASS"})
    assert now() in was  # what the final check wrote itself
    (repo / "a").write_text("2")
    assert now() == ""  # a checkout with changes is no candidate
    git(repo, "commit", "-qm", "b", "a")
    assert now() not in {"", *was}
