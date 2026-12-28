"""A check that is red on the base on purpose never proves a requirement: not on the run that sees it
fail, and not on any later lookup of that run's result."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine import ledger
from factory_engine.stepkit import checks, verify
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.kit import Kit
from tests.test_incidents_run import commit_file, repo_with

RED = "bash red.sh"
KNOWN = [{"command": RED, "why": "fixed in its own change"}]
CONFIG = f"""checks:
  - command: {RED}
    proves: [req-1]
  - command: 'true'
    proves: [req-2]
"""


class Change(FakeChange):
    """The code sha of the real tree."""

    root: Path

    def code_sha(self, rev: str = "HEAD", cwd: Path | None = None) -> str | None:
        return ledger.code_sha(self.root, rev)


@pytest.fixture
def world(tmp_path: Path) -> tuple[Kit, str]:
    files = {"red.sh": "echo ERROR old; exit 1\n", "specs/app.md": "req-1 one\nreq-2 two\n"}
    root, base = repo_with(tmp_path / "r", files, CONFIG)
    change = Change([])
    change.root = root
    return Kit(change=change, cwd=root), base


M1 = {"id": "M1", "covers": ["req-1", "req-2"], "tasks": [{"id": "T1", "files": ["a.txt"]}]}


def final(kit: Kit, base: str, previous: dict[str, Any] | None = None) -> dict[str, Any]:
    """The final check's inputs for the checkout's HEAD, through the real `prepare`."""
    change = {"slug": "x", "approved": base, "planPath": "changes/x/plan.md"}
    ins = {"scope": "final", "milestone": M1, "milestones": [M1], "change": change}
    doc = {"inputs": {**ins, "previous": previous}}
    out = verify.prepare(doc, kit)["output"]
    return {"inputs": {**doc["inputs"], **out.get("inputs", {})}, "output": None}


def listed(root: Path) -> None:
    more = f"knownRed:\n  - command: {RED}\n    why: fixed in its own change\n"
    (root / ".factory" / "factory.yaml").write_text(CONFIG + more)


def recorded(kit: Kit, out: checks.Outcome, head: str, **row: Any) -> None:
    """What `evaluate` files of a run of the checks."""
    kit.change.add({"t": "evidence", "kind": "checks", "result": out.status.upper(), "setup": "",
                    "codeSha": kit.change.code_sha(head, kit.cwd),
                    "command": "; ".join(out.commands), "knownRed": out.known_red, **row})  # fmt: skip


def test_the_second_lookup_credits_what_the_first_run_did(world: tuple[Kit, str]) -> None:
    kit, base = world
    head = commit_file(kit.cwd, "a.txt", "x")
    first = checks.run_checks(kit, head, base, known=KNOWN)
    assert first.ok and first.known_red == [RED] and first.proved == ["req-2"]
    recorded(kit, first, head)
    again = checks.run_checks(kit, head, base, known=KNOWN)
    assert "cached" in again.transcript
    assert again.proved == ["req-2"] and again.known_red == [RED]
    docs = commit_file(kit.cwd, "README.md", "words")
    kept = verify.docs_since_proven(kit, docs, "", KNOWN)
    assert kept is not None and kept.proved == ["req-2"] and kept.known_red == [RED]


def test_a_record_that_does_not_name_its_red_checks_is_not_used(world: tuple[Kit, str]) -> None:
    kit, base = world
    head = commit_file(kit.cwd, "a.txt", "x")
    recorded(kit, checks.run_checks(kit, head, base, known=KNOWN), head)
    del kit.change.records()[-1]["knownRed"]  # an engine before 2.25.24 filed it
    again = checks.run_checks(kit, head, base, known=KNOWN)
    assert "cached" not in again.transcript and again.proved == ["req-2"]
    docs = commit_file(kit.cwd, "README.md", "words")
    assert verify.docs_since_proven(kit, docs, "", KNOWN) is None


def test_an_unclear_record_is_no_pass_after_the_check_is_delisted(world: tuple[Kit, str]) -> None:
    kit, base = world
    head = commit_file(kit.cwd, "a.txt", "x")
    recorded(kit, checks.run_checks(kit, head, base, known=KNOWN), head)
    old = {k: v for k, v in kit.change.records()[-1].items() if k != "knownRed"}
    kit.change.records().insert(0, old)  # an older engine's record behind the one that names it
    assert not checks.run_checks(kit, head, base, known=[]).ok
    kit.change.records().pop()  # and alone
    assert not checks.run_checks(kit, head, base, known=[]).ok


def test_two_folders_with_one_command_are_two_checks(world: tuple[Kit, str]) -> None:
    kit, base = world
    (kit.cwd / ".factory" / "factory.yaml").write_text(
        f"checks:\n  - command: {RED}\n    proves: [req-1]\n"
        f"  - command: {RED}\n    dir: web\n    proves: [req-2]\n"
    )
    (kit.cwd / "web").mkdir()
    head = commit_file(kit.cwd, "web/red.sh", "true\n")
    first = checks.run_checks(kit, head, base, known=KNOWN)
    assert first.ok and first.known_red == [RED] and first.proved == ["req-2"]
    recorded(kit, first, head)
    again = checks.run_checks(kit, head, base, known=KNOWN)
    assert "cached" in again.transcript and again.proved == ["req-2"]


def test_the_final_check_files_its_red_checks_and_asks_the_agent_for_their_requirement(
    world: tuple[Kit, str],
) -> None:
    kit, base = world
    listed(kit.cwd)
    kit.change.add({"t": "accepted", "M": "M1", "T": "T1"})
    commit_file(kit.cwd, "a.txt", "x")
    listed(kit.cwd)
    doc = final(kit, base)
    exp = doc["inputs"]["expected"]
    doc["output"] = {
        "testedRevision": exp["candidate"], "holdoutDigest": exp["holdoutDigest"],
        "scenarios": [], "findings": [],
        "requirements": [
            {"id": r["id"], "result": "UNVERIFIED", "inputHash": r["inputHash"], "expected": "e",
             "observed": "nothing seen", "command": "-", "candidate": exp["candidate"]}
            for r in exp["requirements"]
        ],
    }  # fmt: skip
    out = verify.evaluate(doc, kit)
    assert out["outcome"] == "unproven" and "req-1 UNVERIFIED" in out["log"], out
    row = next(r for r in kit.change.records() if r.get("kind") == "checks")
    assert row["knownRed"] == [RED]
    # an engine before 2.25.24 had credited req-1 from the red check on its second look
    report = out["output"]
    done = next(r for r in report["requirements"] if r["id"] == "req-2")
    assert done["command"] == verify.CHECK_RUN
    report["requirements"] = [done, {**done, "id": "req-1", "inputHash": next(
        r["inputHash"] for r in exp["requirements"] if r["id"] == "req-1")}]  # fmt: skip
    commit_file(kit.cwd, "a.txt", "y")
    after = final(kit, base, report)["inputs"]["expected"]
    assert after["recheck"] == ["req-1"] and [c["id"] for c in after["carried"]] == ["req-2"]


def test_a_check_no_longer_listed_as_red_is_no_pass_any_more(world: tuple[Kit, str]) -> None:
    kit, base = world
    head = commit_file(kit.cwd, "a.txt", "x")
    recorded(kit, checks.run_checks(kit, head, base, known=KNOWN), head)
    assert not checks.run_checks(kit, head, base, known=[]).ok


def test_a_red_check_never_lets_a_requirement_skip_the_final_check(world: tuple[Kit, str]) -> None:
    kit, base = world
    head = commit_file(kit.cwd, "a.txt", "x")
    assert verify.checks_prove(kit, base, head, KNOWN) == {"req-2"}
    assert verify.checks_prove(kit, base, head) == {"req-1", "req-2"}
