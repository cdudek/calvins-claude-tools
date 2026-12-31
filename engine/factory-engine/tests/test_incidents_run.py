"""Incidents in the running engine: a run that repeated one failure until its budget was gone, a
verify that showed one check's tail and hid another's, two installs at once, a stale worktree
registration, and a fix that needed files its milestone does not own. One test per incident, on
generic fixture repos and scripted flows."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from factory_engine import gate_run, questions
from factory_engine.executor import walk
from factory_engine.fakes import ScriptedPorts
from factory_engine.record import RunRecord
from factory_engine.stepkit import checks, native, verify
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.kit import Kit
from factory_engine.tasks import Out, Tasks
from tests.test_executor import custom
from tests.test_native import FakeAgent, FakeTasks, _adopted, _git, call, env
from tests.test_stepkit import doc, request


def repo_with(root: Path, files: dict[str, str], config: str) -> tuple[Path, str]:
    """A repo with `files` and a factory.yaml, one commit; returns (root, sha)."""

    def git(*a: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *a],
            cwd=root, check=True, capture_output=True, text=True,
        ).stdout.strip()  # fmt: skip

    root.mkdir(parents=True, exist_ok=True)
    git("init", "-q", "-b", "main")
    (root / ".factory").mkdir()
    (root / ".factory" / "factory.yaml").write_text(config)
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    git("add", ".")
    git("commit", "-q", "-m", "c")
    return root, git("rev-parse", "HEAD")


def commit_file(root: Path, name: str, text: str) -> str:
    (root / name).write_text(text)
    for a in (["add", "."], ["commit", "-q", "-m", "next"]):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=root, check=True
        )
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


A = "echo ERROR a-broke-here; exit 1"
NOISY = "for i in $(seq 1 400); do echo noise-line-$i; done; echo ERROR b-broke-here; exit 1"


def two_failing(tmp: Path) -> tuple[Path, str]:
    cfg = f"checks:\n  - command: {json.dumps(A)}\n  - command: {json.dumps(NOISY)}\n"
    return repo_with(tmp / "r", {"f.txt": "x"}, cfg)


# ---- 1: verify runs every check and shows each failing check's own tail ----


def test_incident_verify_runs_every_check_and_keeps_a_tail_per_failing_check(
    tmp_path: Path,
) -> None:
    root, head = two_failing(tmp_path)
    out = checks.run_checks(Kit(change=FakeChange(code="c1"), cwd=root), head)
    assert not out.ok and out.commands == [A, NOISY]
    both = out.tails()
    assert f"$ {A} (exit 1)" in both and "a-broke-here" in both  # not hidden by the noisy one
    assert f"$ {NOISY} (exit 1)" in both and "b-broke-here" in both
    assert len(both) <= checks.TAIL + 100  # the total budget still holds


def test_incident_the_builder_is_handed_every_failing_check_not_the_last_1500_chars(
    tmp_path: Path,
) -> None:
    root, head = two_failing(tmp_path)
    exp = {**request(), "candidate": head}
    d = doc(None, expected=exp)
    d["inputs"]["change"] = {"planPath": "changes/x/plan.md", "approved": head, "slug": "x"}
    got = verify.evaluate(d, Kit(change=FakeChange(code="c1"), cwd=root))
    assert got["outcome"] == "bug"
    assert "a-broke-here" in str(got["log"]) and "b-broke-here" in str(got["log"])


KNOWN = "bash scripts/red.sh"


def red_repo(tmp: Path, base_text: str) -> tuple[Path, str]:
    cfg = (
        f"checks:\n  - command: {KNOWN}\n  - command: 'true'\n"
        f"knownRed:\n  - command: {KNOWN}\n    why: red on the base, fixed in its own change\n"
    )
    return repo_with(tmp / "r", {"scripts/red.sh": base_text}, cfg)


def test_incident_a_known_red_check_that_fails_as_on_the_base_is_not_a_failure(
    tmp_path: Path,
) -> None:
    root, base = red_repo(tmp_path, "echo ERROR old-failure 12; exit 1\n")
    cand = commit_file(root, "g.txt", "unrelated")
    out = checks.run_checks(Kit(change=FakeChange(code="c1"), cwd=root), cand, base)
    assert out.ok and out.known_red == [KNOWN]
    assert "known red" in out.transcript and out.status == "pass"


def test_incident_a_known_red_check_that_fails_in_a_new_way_still_fails(tmp_path: Path) -> None:
    root, base = red_repo(tmp_path, "echo ERROR old-failure 12; exit 1\n")
    cand = commit_file(root, "scripts/red.sh", "echo ERROR something-else; exit 1\n")
    out = checks.run_checks(Kit(change=FakeChange(code="c1"), cwd=root), cand, base)
    assert not out.ok and out.known_red == [] and "something-else" in out.tails()


def test_incident_a_failing_check_that_is_not_known_red_fails(tmp_path: Path) -> None:
    root, head = two_failing(tmp_path)
    cfg = f"checks:\n  - command: {json.dumps(A)}\nknownRed:\n  - command: other\n    why: w\n"
    (root / ".factory" / "factory.yaml").write_text(cfg)
    out = checks.run_checks(Kit(change=FakeChange(code="c1"), cwd=root), head, head)
    assert not out.ok and out.known_red == []


# ---- 2: stop on a repeated cause, and a spend cap ----

def _ping_pong() -> tuple[Any, Any]:
    """A check `a` that passes (`ok`, its proceed outcome) or sends the run to a fix `b`."""
    return custom(
        {"a": {"outcomes": ["ok", "again"]}, "b": {"outcomes": ["go"]}},
        [
            {"id": "a", "uses": "a", "next": {"again": "b", "ok": "done"}},
            {"id": "b", "uses": "b", "next": {"go": "a"}},
        ],
    )


BOOM = "$ pnpm test (exit 1)\nERROR boom at line {n}"


def failing(n: int, cause: str = BOOM) -> list[Any]:
    return [{"outcome": "again", "log": cause.format(n=i)} for i in range(n)]


def test_incident_the_same_failure_three_times_parks_the_run_with_that_reason() -> None:
    flow, defs = _ping_pong()
    script = {"a": [*failing(9), "ok"], "b": ["go"] * 20}
    rec, path = walk(flow, defs, ScriptedPorts(script).ports, {})
    assert rec.status == "park" and path.count("a") == 3
    assert rec.reason.startswith("repeated cause:") and "pnpm test" in rec.reason
    assert "boom at line" in rec.reason
    q = questions.stop_question(rec, 1)  # the owner's question says it too
    assert "repeated cause" in q["reason"]


def test_incident_the_repeat_limit_is_configurable() -> None:
    flow, defs = _ping_pong()
    script = {"a": [*failing(9), "ok"], "b": ["go"] * 20}
    rec, path = walk(flow, defs, ScriptedPorts(script).ports, {"sameCauseStops": 2})
    assert rec.status == "park" and path.count("a") == 2


def test_incident_failures_with_different_causes_do_not_park() -> None:
    flow, defs = _ping_pong()
    script = {"a": [*(failing(1, f"$ pnpm test (exit 1)\nERROR cause-{c}") for c in "xyzw"), "ok"]}
    script = {"a": [e[0] for e in script["a"][:-1]] + ["ok"], "b": ["go"] * 20}
    rec, _ = walk(flow, defs, ScriptedPorts(script).ports, {})
    assert rec.status == "done"


def test_incident_a_spend_cap_parks_the_run_and_unset_means_no_cap() -> None:
    flow, defs = _ping_pong()

    def script() -> dict[str, list[Any]]:
        mixed = [{"outcome": "again", "log": f"ERROR cause-{i}"} for i in range(5)]
        return {"a": [*mixed, "ok"], "b": ["go"] * 20}

    rec, path = walk(flow, defs, ScriptedPorts(script()).ports, {"maxDispatches": 4})
    assert rec.status == "park" and "maxDispatches" in rec.reason and len(path) == 4
    free, _ = walk(flow, defs, ScriptedPorts(script()).ports, {})
    assert free.status == "done"


def test_incident_run_limits_come_from_factory_yaml(tmp_path: Path) -> None:
    from factory_engine.config import SchemaError, run_limits

    assert run_limits(tmp_path) == {"sameCauseStops": 3}
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "factory.yaml").write_text("sameCauseStops: 2\nmaxDispatches: 40\n")
    assert run_limits(tmp_path) == {"sameCauseStops": 2, "maxDispatches": 40}
    (tmp_path / ".factory" / "factory.yaml").write_text("sameCauseStops: 0\n")
    with pytest.raises(SchemaError, match="sameCauseStops"):
        run_limits(tmp_path)


# ---- 3: setup takes the heavy lock ----


def test_incident_setup_waits_for_the_heavy_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FACTORY_HEAVY_LOCK", str(tmp_path / "heavy.lock"))
    mine, holder = gate_run.take_heavy(tmp_path, {"repo": "r", "suite": "another milestone"})
    tasks = Tasks(tmp_path, {"setup": "touch installed.flag"}, "M1")
    done: list[bool] = []
    t = threading.Thread(target=lambda: done.append(tasks.run_setup(tmp_path)))
    t.start()
    time.sleep(0.6)
    assert not (tmp_path / "installed.flag").exists() and not done  # queued behind the holder
    holder.unlink()
    mine.close()
    t.join(10)
    assert done == [True] and (tmp_path / "installed.flag").exists()


# ---- 4: a worktree folder deleted outside git ----


def test_incident_a_stale_worktree_registration_does_not_break_creation(tmp_path: Path) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    repo = e.ctx.repo
    gone = repo / ".worktrees" / "x-M7"
    _git(repo, "worktree", "add", "-q", "-b", "milestone/x-M7", str(gone), "HEAD~1")
    subprocess.run(["rm", "-rf", str(gone)], check=True)  # deleted outside git
    wt = native.ensure_worktree(e, "x", "M7", "main")
    assert wt.is_dir() and (wt / "b.txt").exists()


# ---- 5: a fix that needs files outside the milestone's own ----

FIX_MS = {"id": "M1", "tasks": [{"id": "T1", "files": ["f.py"]}]}
OUT = "M1-gap1 refused (retry 1 of 3):\nINTEGRITY FAIL outside task M1-gap1: src/other/util.ts"


def test_incident_a_fix_stopped_for_outside_files_asks_to_approve_exactly_those(
    tmp_path: Path,
) -> None:
    tasks = FakeTasks({"finish": [Out(False, OUT, "refused"), Out(False, OUT, "refused")]})
    res = native.builder_fix(
        call("x", milestone=FIX_MS, kind="bug", log="x"), env(FakeAgent(), tasks, tmp_path)
    )
    assert res.output is not None and res.output["status"] == "exhausted"
    [item] = res.items
    assert item["kind"] == native.OWNER_APPROVAL and item["paths"] == ["src/other/util.ts"]
    assert item["milestone"] == "M1" and "src/other/util.ts" in res.log
    parked = RunRecord(
        run_id="r", flow="milestone", status="park", current="fix", reason=res.log,
        items=[{**item, "id": "item-1", "step": "fix"}],
    )  # fmt: skip
    q = questions.stop_question(parked, 1)
    approve = next(o for o in q["options"] if o["action"] == questions.APPROVE_PATHS)
    assert "src/other/util.ts" in approve["label"] and "M1" in approve["label"]


def test_incident_an_approved_outside_path_is_granted_to_the_resumed_fix(tmp_path: Path) -> None:
    item = {"id": "item-1", "kind": native.OWNER_APPROVAL, "milestone": "M1", "scope": True,
            "paths": ["src/other/util.ts"], "reason": "M1 fix needs files outside its own"}  # fmt: skip
    answered = {"id": "item-1", "kind": "item", "status": "answered", "answer": "a",
                "options": [{"key": "a", "action": "accept"}]}  # fmt: skip
    parent = SimpleNamespace(items=[item], questions=[answered])
    tasks = FakeTasks()
    res = native.builder_fix(
        call("x", milestone=FIX_MS, kind="bug", log="x"),
        env(FakeAgent(), tasks, tmp_path, parent_record=lambda: parent),
    )
    assert res.output is not None and res.output["status"] == "done"
    owned = [files for kind, files, _, _ in tasks.grants if kind == "gap"]
    assert owned and "src/other/util.ts" in owned[0]
