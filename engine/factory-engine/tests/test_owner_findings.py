"""`factory finding`: the owner's own findings enter the run through the engine's writers, are
covered by a fix-round grant in the ledger, reach the fix round's builder log, and close only when
the verify after the round passed them by id."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import pytest

from factory_engine import ledger, owner_findings
from factory_engine.cli_owner import cmd_finding
from factory_engine.questions import settle_fix_rounds, surfacer
from factory_engine.record import RunRecord
from factory_engine.stepkit.native import explicit_files
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker
from tests.test_fix_round import landed, triage
from tests.test_owner_questions import repo  # noqa: F401

FILE = """\
intro the parser ignores

## blocker src/app/App.tsx:20 The app never mounts the shell
The header and frame are missing.
Faders collapse to 0 px.

## major src/screens/Panel.tsx Panel sliders have no height
See the board.
"""


def parked(repo: Path, status: str = "park") -> GitRefStore:  # noqa: F811
    items = [{"id": "item-1", "step": "release/security", "reason": "security: major a.ts:1 old"}]
    parent = GitRefStore(repo, "r")
    parent.init(RunRecord(run_id="r", flow="change", status=status, current="release",
                          reason="`release` -> parked: `release-pr` -> refused: verify",
                          issue={"id": "1"}, plan={"change": {"slug": "chg"}}, items=items))  # fmt: skip
    GitRefStore(repo, "r/release").init(
        RunRecord(run_id="r/release", flow="release", status="park", current="release-pr",
                  plan={"milestone": {"id": "M13"}}, visits={"triage": 1, "fix-all": 1}))  # fmt: skip
    t = FakeTracker(author="owner")
    t.create("run", "b")
    surfacer(parent, t)(parent.load())  # type: ignore[arg-type]
    return parent


def args(**kw: Any) -> argparse.Namespace:
    base = {"issue": "r", "source": None, "severity": None, "file": [], "title": None, "body": ""}
    return argparse.Namespace(**{**base, **kw})


def test_the_markdown_file_gives_one_finding_per_heading() -> None:
    a, b = owner_findings.parse(FILE)
    assert (a["severity"], a["file"], a["line"]) == ("blocker", "src/app/App.tsx", 20)
    assert a["message"] == (
        "The app never mounts the shell. The header and frame are missing. Faders collapse to 0 px."
    )
    assert (b["severity"], b["line"]) == ("major", None)
    for bad in ("## nit a.ts x", "## major /etc/passwd x", "## major a.ts:x t", "no heading"):
        with pytest.raises(owner_findings.FindingError):
            owner_findings.parse(bad)


def test_filed_findings_are_granted_reach_the_builder_and_supersede_the_stop(
    repo: Path,  # noqa: F811
) -> None:
    parent = parked(repo)
    stop = next(q for q in (parent.load() or RunRecord("x", "y")).questions if q["kind"] == "stop")
    src = repo / "f.md"
    src.write_text(FILE)
    assert cmd_finding(repo, args(source=str(src))) == 0
    rec = parent.load()
    assert rec is not None
    owned = [i for i in rec.items if i["step"] == "release/owner"]
    assert [i["id"] for i in owned] == ["item-2", "item-3"]
    assert owned[0]["reason"].startswith("owner: blocker src/app/App.tsx:20 ")
    assert rec.status == "running" and rec.reopened  # the answer reopened the parked run
    assert next(q for q in rec.questions if q["id"] == stop["id"])["status"] == "superseded"
    (g,) = [r for r in ledger.read(repo, "chg") if r.get("kind") == "fix-round"]
    assert [(c["review"], c["id"]) for c in g["items"]] == [
        ("owner", "item-2"),
        ("owner", "item-3"),
    ]
    # triage sends the builder with the findings, although no review failed
    got = triage([g], rounds=1, verify="passed", verifyLog="", security="passed")
    assert got["status"] == "fix" and got["code"]
    assert "## owner" in got["log"] and "src/app/App.tsx:20" in got["log"]
    assert explicit_files(got["log"]) == ["src/app/App.tsx", "src/screens/Panel.tsx"]
    assert [i["id"] for i in rec.items if i.get("fixRound") == 1] == ["item-2", "item-3"]


def test_a_second_filing_in_the_same_park_joins_the_one_round(repo: Path) -> None:  # noqa: F811
    parked(repo)
    assert cmd_finding(repo, args(severity="major", file=["a.ts:1"], title="One")) == 0
    assert cmd_finding(repo, args(severity="blocker", file=["b.ts"], title="Two")) == 0
    grants = [r for r in ledger.read(repo, "chg") if r.get("kind") == "fix-round"]
    assert len([g for g in grants if not g.get("itemsOnly")]) == 1  # one round, not two
    assert {c["id"] for g in grants for c in g["items"]} == {"item-2", "item-3"}


def test_a_finding_is_refused_while_the_run_is_running(repo: Path, capsys) -> None:  # noqa: F811
    parked(repo, status="running")
    assert cmd_finding(repo, args(severity="major", file=["a.ts"], title="T")) == 1
    assert "running" in capsys.readouterr().err
    assert cmd_finding(repo, args(severity="major", title="T")) == 2  # no file


def verify_after(parent: GitRefStore, rows: list[dict[str, Any]]) -> None:
    """The release after the granted round: one more triage visit, a final-verify that answered."""

    root = parent.repo  # type: ignore[attr-defined]

    def mutate(r: RunRecord) -> None:
        r.visits["triage"] = 2
        r.visits["fix-all"] = 2
        r.data["final-verify"] = {"output": {"owner": rows}}
        r.data["triage"] = {"output": {"items": []}}
        landed(root, r)

    GitRefStore(root, "r/release").update(mutate)


def test_an_owner_finding_closes_only_when_the_verify_passed_it_by_id(
    repo: Path,  # noqa: F811
) -> None:
    parent = parked(repo)
    cmd_finding(repo, args(severity="major", file=["a.ts:1"], title="One"))
    cmd_finding(repo, args(severity="major", file=["b.ts:1"], title="Two"))
    verify_after(parent, [{"id": "item-2", "result": "PASS"}, {"id": "item-3", "result": "FAIL"}])
    settle_fix_rounds(parent)
    by = {i["id"]: i for i in (parent.load() or RunRecord("x", "y")).items}
    assert by["item-2"]["closed"] == "Fixed in round 2"
    assert "closed" not in by["item-3"] and "fixRound" not in by["item-3"]  # asked again


def test_a_verify_that_did_not_answer_closes_nothing(repo: Path) -> None:  # noqa: F811
    parent = parked(repo)
    cmd_finding(repo, args(severity="major", file=["a.ts:1"], title="One"))
    verify_after(parent, [])
    settle_fix_rounds(parent)
    item = next(i for i in (parent.load() or RunRecord("x", "y")).items if i["id"] == "item-2")
    assert "closed" not in item


def test_the_final_verify_is_asked_to_recheck_each_owner_finding_until_it_passes() -> None:
    from factory_engine.stepkit.fake import FakeChange
    from factory_engine.stepkit.verify import owner_findings
    from tests.test_fix_round import grant
    from tests.test_stepkit import kit

    g = {**grant(1), "items": [{"review": "owner", "id": "item-2", "reason": "owner: major a.ts:1 x"},
                               {"review": "owner", "id": "item-3", "reason": "owner: major b.ts:1 y"},
                               {"review": "ux", "reason": "ux: nothing for the verify"}]}  # fmt: skip
    doc: dict[str, Any] = {"inputs": {"milestone": {"id": "M13"}, "scope": "final"}}
    k = kit(FakeChange([g]))
    assert owner_findings(doc, k) == [{"id": "item-2", "finding": "major a.ts:1 x"},
                                      {"id": "item-3", "finding": "major b.ts:1 y"}]  # fmt: skip
    doc["inputs"]["previous"] = {"owner": [{"id": "item-2", "result": "PASS"},
                                           {"id": "item-3", "result": "FAIL"}]}  # fmt: skip
    assert [c["id"] for c in owner_findings(doc, k)] == ["item-3"]
