"""A fix round is granted the files its failing findings name, also when no task owns them
(seen on a real release: an app-wide requirement failed on admin pages no task owned, the
builder fixed them, the guard refused, the builder reverted, until the release parked)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from factory_engine import integrity, ledger
from factory_engine.loader import SHIPPED
from factory_engine.questions import public_reason
from factory_engine.stepkit import native, simple
from factory_engine.stepkit.findings import touched_line

from .test_tasks import SLUG, World, git

PAGE = "src/app/(app)/admin/page.tsx"
USERS = "src/app/(app)/admin/users/page.tsx"
LINKS = "src/app/(app)/app/[id]/page.tsx"  # named only by a failing requirement's instance
OUT: dict[str, Any] = {
    "requirements": [
        {"id": "req-74", "result": "FAIL", "instances": [f"{LINKS}:3 next/link underline"]},
        {"id": "req-1", "result": "PASS", "instances": ["src/passed.ts:1"]},
    ],
    "findings": [
        {"severity": "major", "file": PAGE, "line": 8, "files": [PAGE, USERS, ".github/w.yml"],
         "message": "scenario-3 expects a hidden value"},
        {"severity": "minor", "file": "src/minor.ts", "message": "advice"},
    ],
}  # fmt: skip
RELEASE = [{"id": "M1", "tasks": [{"id": "T1", "files": ["src/a.ts"]}]}]


def round_log() -> str:
    """The log an automatic release round really hands `fix-all`: triage's, not the verifier's."""
    ins = {"milestone": RELEASE[0], "verify": "bug", "verifyOut": OUT, "rounds": 0}
    return str(simple.triage_run({"inputs": ins}, None)["output"]["log"])  # type: ignore[arg-type]


def test_triage_names_the_files_and_nothing_else_of_the_findings() -> None:
    log = round_log()
    assert PAGE in log and LINKS in log
    assert "hidden value" not in log and "src/passed.ts" not in log and "src/minor.ts" not in log
    assert touched_line(None) == "" == touched_line({"findings": []})


def test_an_owner_granted_round_is_told_about_the_failing_requirements_files() -> None:
    item = {"id": "item-1", "review": "verify", "reason": f"verify: major {PAGE}:8 broken"}
    grant = {"t": "grant", "kind": "fix-round", "M": "M1", "rounds": 4, "items": [item]}
    change = SimpleNamespace(
        records=lambda: [grant], withheld_checks=dict, code_sha=lambda *_: None,
        hidden_text=list, spec_text=str,
    )
    kit = SimpleNamespace(change=change, cwd=Path("/r"))
    ins = {"milestone": RELEASE[0], "verify": "bug", "verifyOut": OUT, "rounds": 4}
    todo = simple.triage_run({"inputs": ins}, kit)["output"]["todo"]  # type: ignore[arg-type]
    assert [t["id"] for t in todo] == ["item-1", "verify"]
    assert LINKS in todo[1]["text"]


@pytest.mark.parametrize(
    "log",
    [
        round_log(),
        f"## verify\nverify: major {PAGE}:8 broken (the fix touches {USERS}, {LINKS})",
    ],
    ids=["automatic-round", "owner-granted-item"],
)
def test_the_round_is_granted_the_files_and_the_guard_accepts_them(
    tmp_path: Path, log: str
) -> None:
    w = World(tmp_path, milestones=RELEASE)
    assert w.t.target().ok
    files, _ = native.round_files(RELEASE[0], RELEASE, log, w.ms, RELEASE)
    assert {PAGE, USERS, LINKS} <= set(files) and ".github/w.yml" not in files
    w.t.grant("gap", files, "review: req-74", "M1-gap1")
    wt = w.build("M1-gap1", {PAGE: "a\n", USERS: "b\n", LINKS: "c\n"})
    assert [r["files"] for r in ledger.read(w.main, SLUG) if r["t"] == "grant"] == [files]
    done = w.t.finish("M1-gap1")
    assert done.ok, done.text
    assert git(w.ms, "show", f"HEAD:{PAGE}") == "a" and wt


def test_an_unnamed_file_stays_refused(tmp_path: Path) -> None:
    w = World(tmp_path, milestones=RELEASE)
    w.t.target()
    files, _ = native.round_files(RELEASE[0], RELEASE, round_log(), w.ms, RELEASE)
    w.t.grant("gap", files, "review", "M1-gap1")
    w.build("M1-gap1", {PAGE: "a\n", "lib/other.ts": "x\n"})
    out = w.t.finish("M1-gap1")
    assert out.kind == "refused" and "lib/other.ts" in out.text
    assert f"outside task M1-gap1: {PAGE}" not in out.text


def test_a_milestone_gap_round_takes_bracketed_paths_of_another_milestone() -> None:
    other = {"id": "M2", "tasks": [{"id": "T2", "files": [LINKS]}]}
    ms = [*RELEASE, other]
    log = f"req-74\n{touched_line(OUT)}"  # what `verify.evaluate` appends to its log
    files, _ = native.round_files(RELEASE[0], ms, log, Path("/r"), ms)
    assert {PAGE, USERS, LINKS} <= set(files)


@pytest.mark.parametrize("step", ["fix-bug", "fix-gap"])
def test_both_verify_fix_rounds_of_a_milestone_see_every_milestone(step: str) -> None:
    doc = yaml.safe_load((SHIPPED / "flows/milestone.yaml").read_text())
    inputs = next(s["with"] for s in doc["steps"] if s["id"] == step)
    assert inputs["milestones"] == "plan.milestones"


def test_a_protected_path_of_the_plan_is_never_granted() -> None:
    log = f"(the fix touches {PAGE}, arch.yaml, .factory/factory.yaml)"
    files, _ = native.round_files(RELEASE[0], RELEASE, log, Path("/r"), RELEASE,
                                  protected=["arch.yaml"])  # fmt: skip
    assert files == sorted(["src/a.ts", PAGE])


def test_public_reason_keeps_a_file_list_with_route_groups() -> None:
    said = public_reason(f"verify: major {PAGE}:8 broken. (the fix touches {USERS})")
    assert said.endswith(f"(the fix touches {USERS})")


def test_files_the_integrity_lines_name_are_granted_never_protected_ones() -> None:
    log = (
        f"INTEGRITY FAIL existing test changed or deleted: {PAGE}.test.tsx\n"
        f"INTEGRITY FAIL added lint suppression # noqa in {USERS}\n"
        "INTEGRITY FAIL added lint suppression biome-ignore in arch.yaml\n"
        "INTEGRITY FAIL existing test changed or deleted: .github/x.test.ts\n"
    )
    files, _ = native.round_files(RELEASE[0], RELEASE, log, Path("/r"), RELEASE,
                                  protected=["arch.yaml"])  # fmt: skip
    assert files == sorted(["src/a.ts", f"{PAGE}.test.tsx", USERS])


def test_a_fix_round_clears_the_integrity_lines_of_a_real_gate(tmp_path: Path) -> None:
    w = World(tmp_path, milestones=RELEASE)
    assert w.t.target().ok
    target = str(w.t.state()["target"])
    (w.ms / "src/a.test.ts").write_text("it('a', () => { })\n")
    (w.ms / "src/menu.tsx").write_text("// biome-ignore x\n")
    git(w.ms, "add", "-A")
    git(w.ms, "commit", "-qm", "earlier work")
    log = integrity.check(w.ms, target, integrity.Scope(files=["src/a.ts"])).text
    files, _ = native.round_files(RELEASE[0], RELEASE, log, w.ms, RELEASE)
    assert {"src/a.test.ts", "src/menu.tsx"} <= set(files)
    w.t.grant("gap", files, "review", "M1-gap1")
    fix = {"src/a.test.ts": "it('a', () => {})\n", "src/menu.tsx": "ok\n",
           "src/heading.test.tsx": "it('h', () => {})\n"}  # fmt: skip
    w.build("M1-gap1", fix)
    done = w.t.finish("M1-gap1")
    assert done.ok, done.text
