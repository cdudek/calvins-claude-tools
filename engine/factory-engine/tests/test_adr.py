"""D12: the ADR gate check, and its place in gate-receipt."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from factory_engine import gate_run
from factory_engine.stepkit import adr, gate
from factory_engine.stepkit.fake import FakeChange, FakeShell
from factory_engine.stepkit.kit import Kit
from tests.test_stepkit import CHANGE, M1, fake_gate, plan_shell

GOOD = """---
status: accepted
date: 2026-12-13
deciders: Calvin
---
# 0007 Use a queue

## Context
Writes spike.

## Decision
Queue them.

## Class
Repair: revert the queue and the writes go direct again.

## Who answers
The product owner

## Rejected alternative
Batch inserts.

## Provenance
The agent proposed the queue; the owner chose it.

## Class history
None.

## Commits us to
One more moving part.

## Last validated
At approval.

## Revisit when
Writes stop spiking.
"""
PATH = "docs/adr/0007-use-a-queue.md"


def write(root: Path, text: str, rel: str = PATH) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text)


class Touching:
    """The change adds or edits the ADR: `git diff --name-only` lists it."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        return (0, PATH) if "diff" in argv else self.inner.run(argv, cwd)


def problems(root: Path, shell: Any = None) -> list[str]:
    return adr.adr_problems(CHANGE, root, Touching(shell or plan_shell([PATH])))


def test_a_complete_adr_passes(tmp_path: Path) -> None:
    write(tmp_path, GOOD)
    assert problems(tmp_path) == []


class ShowShell:
    """`git show <rev>:<path>` answers from a dict; any other path is `fatal`."""

    def __init__(self, files: dict[str, str]) -> None:
        self.files = files

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        if "diff" in argv:  # the change touches the ADR
            return 0, PATH
        if "show" not in argv:
            return 0, ""
        path = argv[-1].split(":", 1)[1]
        return (0, self.files[path]) if path in self.files else (128, "fatal")


PLAN = "```json factory\n" + json.dumps({"milestones": [], "adrs": [PATH]}) + "\n```"


def test_a_missing_file_fails(tmp_path: Path) -> None:
    out = problems(tmp_path, ShowShell({CHANGE["planPath"]: PLAN}))
    assert out and "does not exist" in out[0]


def test_a_worktree_without_the_file_reads_the_approved_commit(tmp_path: Path) -> None:
    shell = ShowShell({CHANGE["planPath"]: PLAN, PATH: GOOD})
    assert problems(tmp_path, shell) == []


@pytest.mark.parametrize("section", adr.SECTIONS)
def test_an_empty_or_missing_section_fails_by_name(tmp_path: Path, section: str) -> None:
    empty = GOOD.replace(f"## {section}\n", f"## {section}\n\n", 1)
    body = GOOD.split(f"## {section}\n", 1)[1].split("\n\n", 1)[0]
    write(tmp_path, empty.replace(body, "", 1))
    assert section in problems(tmp_path)[0]
    write(tmp_path, GOOD.replace(f"## {section}", "## Other", 1))
    assert section in problems(tmp_path)[0]


def test_frontmatter_status_is_known_and_superseded_names_its_successor(tmp_path: Path) -> None:
    write(tmp_path, GOOD.replace("accepted", "proposed"))
    assert problems(tmp_path) == []
    write(tmp_path, GOOD.replace("accepted", "maybe"))
    assert "status must be one of" in problems(tmp_path)[0]
    write(tmp_path, GOOD.replace("accepted", "superseded"))
    assert "names its successor" in problems(tmp_path)[0]
    write(tmp_path, GOOD.replace("accepted", 'superseded\nsuperseded_by: "0012"'))
    assert problems(tmp_path) == []


def test_missing_frontmatter_date_or_deciders_fails(tmp_path: Path) -> None:
    write(tmp_path, GOOD.split("---\n", 2)[2])
    assert "frontmatter" in problems(tmp_path)[0]
    write(tmp_path, GOOD.replace("date: 2026-12-13", "date: soon"))
    assert "date must be" in problems(tmp_path)[0]
    write(tmp_path, GOOD.replace("deciders: Calvin", "deciders:"))
    assert "deciders is empty" in problems(tmp_path)[0]


def test_the_index_is_regenerated_from_the_files(tmp_path: Path) -> None:
    assert adr.write_index(tmp_path) is False  # no ADRs, no index
    write(tmp_path, GOOD)
    assert adr.write_index(tmp_path) is True
    index = (tmp_path / adr.INDEX).read_text()
    assert "| [0007](0007-use-a-queue.md) | 0007 Use a queue | accepted | 2026-12-13 |" in index
    assert adr.write_index(tmp_path) is False  # unchanged: nothing to commit


def test_an_unreadable_approved_plan_is_a_problem_not_a_pass(tmp_path: Path) -> None:
    out = problems(tmp_path, FakeShell({"git -C": (128, "fatal")}))
    assert out and "cannot read the approved plan" in out[0]
    assert adr.adr_problems({}, tmp_path, FakeShell()) == []  # no plan path: nothing to read


def test_gate_receipt_fails_without_the_adr_and_never_asks_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []
    monkeypatch.setattr(gate_run, "evaluate", lambda g: gate_run.GateResult())
    monkeypatch.setattr(gate_run, "record_gate", lambda g, *a: asked.append("gate") or {})
    suites = {"tree": "c0de", "code": 0, "pending": False}
    fake_gate(monkeypatch)
    leg = FakeChange()
    shell = ShowShell({CHANGE["planPath"]: PLAN})
    k = Kit(change=leg, cwd=tmp_path, shell=shell, now=lambda: 0.0)
    out = gate.receipt_run({"inputs": {"change": CHANGE, "milestone": M1, "suites": suites}}, k)
    assert "does not exist" in out["output"]["problems"][0] and asked == []
    assert gate.receipt_eval({"output": out["output"]}, k)["outcome"] == "failed"
    write(tmp_path, GOOD)
    out = gate.receipt_run({"inputs": {"change": CHANGE, "milestone": M1, "suites": suites}}, k)
    assert out["output"]["code"] == 0 and asked == ["gate"]


@pytest.mark.parametrize("written", ["0031", '"0031"', "'0031'"])
def test_a_successor_id_keeps_its_leading_zeros(tmp_path: Path, written: str) -> None:
    write(tmp_path, GOOD.replace("accepted", f"superseded\nsuperseded_by: {written}"))
    assert problems(tmp_path) == []


@pytest.mark.parametrize("line", ["superseded_by: 31", "superseded_by:", ""])
def test_a_successor_that_is_not_four_digits_fails(tmp_path: Path, line: str) -> None:
    write(tmp_path, GOOD.replace("accepted", f"superseded\n{line}"))
    assert "names its successor" in problems(tmp_path)[0]
