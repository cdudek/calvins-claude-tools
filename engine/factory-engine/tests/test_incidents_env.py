"""Incidents where the machine's state was mistaken for a code defect: a missing browser, an
expired login, a full disk, a stale tracker. One test per incident, on generic fixture repos and
scripted flows. The rule: an environment failure dispatches no builder, charges no attempt, parks
with `environment: <what>` and the fix, and a plain `factory resume` retries the step."""

# ruff: noqa: F811, F401
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest

from factory_engine import questions, waits
from factory_engine.cli_owner import cmd_resume
from factory_engine.events import EventLog
from factory_engine.executor import Executor
from factory_engine.fakes import ScriptedPorts
from factory_engine.record import RunRecord
from factory_engine.stepkit import checks
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.kit import Kit, RealShell
from factory_engine.store import GitRefStore, MemoryStore
from factory_engine.trackers import FakeTracker
from tests.test_executor import custom
from tests.test_go import SLUG, run_go
from tests.test_incidents_run import commit_file, repo_with
from tests.test_run_issue import CFG, repo, sdefs

GIB = 1024**3
PLAYWRIGHT = "Error: browserType.launch: Executable doesn't exist at /cache/chromium/chrome"


def suites_flow() -> tuple[Any, Any]:
    """`suites` (the gate's step) sends a failure to `fix`, a builder that spends the budget."""
    return custom(
        {
            "gate-suites": {"outcomes": ["passed", "failed"]},
            "builder-fix": {"outcomes": ["done", "exhausted"]},
            "ship": {"outcomes": ["ok"]},
        },
        [
            {"id": "suites", "uses": "gate-suites", "next": {"passed": "ship", "failed": "fix"}},
            {"id": "fix", "uses": "builder-fix", "next": {"done": "suites", "exhausted": "park"}},
            {"id": "ship", "uses": "ship", "next": {"ok": "done"}},
        ],
    )


def executor(script: dict[str, list[Any]], store: Any = None) -> tuple[Executor, ScriptedPorts]:
    flow, defs = suites_flow()
    ports = ScriptedPorts(script)
    ex = Executor(flow, defs, store or MemoryStore(), ports.ports, EventLog())
    ex.start({})
    return ex, ports


def failed(log: str) -> dict[str, Any]:
    return {"outcome": "failed", "log": log}


# ---- 1: an environment failure costs no builder and no attempt ----


@pytest.mark.parametrize(
    ("text", "sig", "hint"),
    [
        (PLAYWRIGHT, "Executable doesn't exist", "npx playwright install chromium"),
        ("Cannot connect to the Docker daemon at unix:///x", "Cannot connect to the Docker", ""),
        ("Cannot connect to Podman. Is the podman socket running", "Cannot connect to Podman", ""),
        ("Error: connect ECONNREFUSED 127.0.0.1:5432", "ECONNREFUSED 127.0.0.1", ""),
        ("listen EADDRINUSE :::3000", "EADDRINUSE", ""),
        ("OSError: [Errno 98] Address already in use", "address already in use", ""),
        ("write ENOSPC", "ENOSPC", ""),
        ("OSError: No space left on device", "No space left on device", ""),
        ("run `gcloud auth login` to continue", "gcloud auth login", "gcloud auth login"),
        ("Reauthentication required.", "Reauthentication required", "gcloud auth login"),
        ("error: you are not logged in", "not logged in", ""),
    ],
)
def test_incident_environment_signatures_are_named_with_the_fix_where_known(
    text: str, sig: str, hint: str
) -> None:
    got = checks.environment(f"some output\n{text}\nmore")
    assert got is not None and got[0].lower().startswith(sig.lower())
    assert hint in got[1]
    assert checks.environment("AssertionError: expected 3 got 4") is None


def test_incident_a_failing_check_with_an_environment_signature_is_an_environment_failure(
    tmp_path: Path,
) -> None:
    cfg = 'checks:\n  - command: "cat msg.txt; exit 1"\n'
    root, head = repo_with(tmp_path / "r", {"msg.txt": PLAYWRIGHT}, cfg)
    out = checks.run_checks(Kit(change=FakeChange(code="c1"), cwd=root), head)
    assert not out.ok and out.env  # not the builder's to fix


def test_incident_environment_failure_parks_without_a_builder_or_an_attempt() -> None:
    ex, ports = executor({"suites": [failed(PLAYWRIGHT), "passed"], "ship": ["ok"], "fix": []})
    rec = ex.run()
    assert rec.status == "park" and rec.current == "suites"
    assert rec.reason.startswith("environment: Executable doesn't exist")
    assert "npx playwright install chromium" in rec.reason and "factory resume" in rec.reason
    assert rec.visits.get("suites", 0) == 0 and rec.visits.get("fix", 0) == 0  # nothing charged
    assert not [c for c in ports.agent_calls() if c.step == "fix"]  # no builder was dispatched
    # a plain resume retries the step: no answer, no question
    assert not rec.questions and not waits.holds(rec)
    done = ex.run(resume=True)
    assert done.status == "done" and done.visits["suites"] == 1


def test_incident_a_code_failure_still_goes_to_the_builder() -> None:
    ex, ports = executor(
        {"suites": [failed("$ pnpm test (exit 1)\nAssertionError: 3 != 4"), "passed"],
         "fix": ["done"], "ship": ["ok"]}
    )  # fmt: skip
    rec = ex.run()
    assert rec.status == "done" and rec.visits["fix"] == 1


def test_incident_resume_after_an_environment_park_needs_no_answer(
    repo: Path,
    sdefs: dict[str, Any],
) -> None:
    run_go(repo, FakeTracker(), sdefs)
    store = GitRefStore(repo, SLUG)
    reason = "environment: Executable doesn't exist; fix: npx playwright install chromium"
    store.update(lambda r: (setattr(r, "status", "park"), setattr(r, "reason", reason),
                            setattr(r, "current", "preflight")))  # fmt: skip
    ports = ScriptedPorts({"preflight": ["passed"], "milestones": ["done"], "release": ["done"]})
    assert cmd_resume(repo, "1", defs=sdefs, tracker=None, cfg=CFG, ports=ports.ports) == 0
    rec = store.load()
    assert rec is not None and rec.status == "done"


# ---- 2: disk and leftover processes mid-run ----


class RepoStore(MemoryStore):
    """A store that knows where the repo is, as the git-ref store does."""

    def __init__(self, repo: Path) -> None:
        super().__init__()
        self.repo = repo


def test_incident_low_disk_at_a_step_boundary_parks_once_and_charges_nothing(
    tmp_path: Path,
) -> None:
    ex, ports = executor({"suites": ["passed"], "ship": ["ok"]}, RepoStore(tmp_path))
    ex.free_bytes = lambda _: 2 * GIB  # the floor is 10
    rec = ex.run()
    assert rec.status == "park" and rec.reason == "environment: low disk (2.0 GiB free)"
    assert rec.current == "suites" and not rec.visits and ports.calls == []
    assert ex.run(resume=True).reason.startswith("environment: low disk")  # still low: parks again
    ex.free_bytes = lambda _: 50 * GIB
    assert ex.run(resume=True).status == "done"


def test_incident_a_check_that_leaves_a_process_behind_has_it_killed(tmp_path: Path) -> None:
    rc, out = RealShell().run(["bash", "-c", "sleep 60 >/dev/null 2>&1 & echo $!"], tmp_path)
    pid = int(out.split()[0])
    assert rc == 0
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)
    os.kill(pid, 9)  # do not leave it, then fail
    raise AssertionError("the check's leftover process was still alive")


# ---- 3: a new red timeout is compared with the base ----

TIMEOUT_SH = "echo 'Test timeout of 30000ms exceeded'; exit 1\n"


def timeout_repo(tmp: Path, base_text: str) -> tuple[Path, str]:
    cfg = "checks:\n  - command: bash scripts/t.sh\n"
    return repo_with(tmp / "r", {"scripts/t.sh": base_text}, cfg)


def test_incident_a_timeout_that_passes_on_the_base_is_a_regression(tmp_path: Path) -> None:
    root, base = timeout_repo(tmp_path, "exit 0\n")
    cand = commit_file(root, "scripts/t.sh", TIMEOUT_SH)
    out = checks.run_checks(Kit(change=FakeChange(code="c1"), cwd=root), cand, base)
    assert not out.ok and out.verdicts == {"bash scripts/t.sh": "regression"}
    assert "regression" in out.tails() and "passes on the base" in out.tails()


def test_incident_a_timeout_that_also_fails_on_the_base_is_pre_existing(tmp_path: Path) -> None:
    root, base = timeout_repo(tmp_path, TIMEOUT_SH)
    cand = commit_file(root, "g.txt", "unrelated")
    out = checks.run_checks(Kit(change=FakeChange(code="c1"), cwd=root), cand, base)
    assert not out.ok and out.verdicts == {"bash scripts/t.sh": "pre-existing"}
    assert "pre-existing" in out.tails()


def test_incident_only_a_timeout_is_re_run_on_the_base(tmp_path: Path) -> None:
    root, base = timeout_repo(tmp_path, "exit 0\n")
    cand = commit_file(root, "scripts/t.sh", "echo 'AssertionError: 3 != 4'; exit 1\n")
    out = checks.run_checks(Kit(change=FakeChange(code="c1"), cwd=root), cand, base)
    assert not out.ok and out.verdicts == {}  # no second run for an ordinary failure


# ---- 4: the agent's login expires mid-run ----


def test_incident_an_expired_agent_login_parks_with_the_command_and_charges_nothing() -> None:
    ex, ports = executor(
        {"suites": [{"outcome": "failed", "unavailable": "not logged in"}, "passed"],
         "ship": ["ok"]}
    )  # fmt: skip
    rec = ex.run()
    assert rec.status == "park" and rec.reason.startswith("environment: agent login")
    assert "claude auth login" in rec.reason and rec.visits.get("suites", 0) == 0
    assert not rec.questions and not questions.asks_owner(rec)
    assert ex.run(resume=True).status == "done"


def test_incident_a_usage_limit_still_blocks_as_before() -> None:
    ex, _ = executor({"suites": [{"outcome": "failed", "unavailable": "usage limit reached"}]})
    rec = ex.run()
    assert rec.status == "blocked" and "unavailable" in rec.reason


# ---- 5: tracker records that vanished before the resume ----


def test_incident_resume_parks_naming_the_tracker_records_that_are_gone(
    repo: Path,
    sdefs: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    t = FakeTracker(author="owner")
    run_go(repo, t, sdefs)
    store = GitRefStore(repo, SLUG)
    store.update(lambda r: (setattr(r, "status", "blocked"), setattr(r, "reason", "x"),
                            setattr(r, "current", "preflight")))  # fmt: skip
    del t._rows["2"], t._rows["3"]  # a cleanup removed both milestone records
    ports = ScriptedPorts({})
    assert cmd_resume(repo, "1", defs=sdefs, tracker=t, cfg=CFG, ports=ports.ports) == 1
    rec: RunRecord | None = store.load()
    assert rec is not None and rec.status == "park" and ports.calls == []
    assert rec.reason.startswith("tracker: ") and "2 (M1)" in rec.reason and "3 (M2)" in rec.reason
    assert "2 (M1)" in capsys.readouterr().out


def test_incident_a_whole_tracker_resumes_as_before(
    repo: Path,
    sdefs: dict[str, Any],
) -> None:
    t = FakeTracker(author="owner")
    run_go(repo, t, sdefs)
    store = GitRefStore(repo, SLUG)
    store.update(lambda r: (setattr(r, "status", "blocked"), setattr(r, "current", "preflight")))
    ports = ScriptedPorts({"preflight": ["passed"], "milestones": ["done"], "release": ["done"]})
    assert cmd_resume(repo, "1", defs=sdefs, tracker=t, cfg=CFG, ports=ports.ports) == 0
