"""A builder reads what the checker saw in plain words, and nothing of a hidden scenario."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine.change import Change
from factory_engine.loader import SHIPPED
from factory_engine.stepkit import simple, told, verify
from factory_engine.stepkit.fake import FakeChange
from tests.test_stepkit import kit

SPEC = "- req-1: An empty kit name is refused with the message `Name missing`, at most 64 characters.\n"
HIDDEN = [
    "milestone: M1\ncovers: req-1\nGiven a kit called `Boom Bap` with 17 pads\n"
    "When the user clears the name field and presses save twice\nThen fixtures/kit-a.json is kept"
]
GOOD = {"did": "I emptied the name of an existing kit and saved it.",
        "saw": "The kit was stored without a name and no message appeared.",
        "expected": "Saving is refused and the message `Name missing` is shown."}  # fmt: skip


@pytest.mark.parametrize("text", list(GOOD.values()) + ["A name of 65 characters was accepted."])
def test_plain_words_reach_the_builder(text: str) -> None:
    assert told.public(text, HIDDEN, SPEC, ["scenario-1", "kit-names"]) == text


@pytest.mark.parametrize(
    "text",
    [
        "I renamed the kit “Boom Bap” and saved.",  # its sample value
        "A kit with 17 pads lost its name.",  # its number
        "I opened fixtures/kit-a.json first.",  # its file
        "The user clears the name field and presses the button.",  # its sentence
        "Scenario 3 fails.", "The hidden check fails.", "It is the case of kit-names.",
        "1. open the kit 2. empty the name", "I opened it\nand saved it", "x" * 500, "",
    ],
)  # fmt: skip
def test_words_that_show_something_of_a_hidden_file_do_not(text: str) -> None:
    assert told.public(text, HIDDEN, SPEC, ["scenario-1", "kit-names"]) == ""


def checked(words: Any, secret: list[str], digest: str | None = "d") -> tuple[FakeChange, str]:
    change = FakeChange(holdout=digest)
    change.secret, change.spec = secret, SPEC
    row = {"id": "req-1", "result": "FAIL", "inputHash": "h", "observed": "17 pads of Boom Bap",
           "command": "open fixtures/kit-a.json", "forBuilder": words}  # fmt: skip
    exp = {"candidate": "abc", "holdoutDigest": digest,
           "requirements": [{"id": "req-1", "inputHash": "h"}]}  # fmt: skip
    chk = verify.report.Checked(rows={"req-1": row})
    log = verify.record_verify(kit(change), "M1", exp, chk, "c0de", "FAIL")  # type: ignore[arg-type]
    return change, log


def test_the_ledger_and_the_repair_hold_the_safe_words_only() -> None:
    change, _ = checked(GOOD, HIDDEN)
    row = next(r for r in change.records() if r.get("req") == "req-1")
    assert row["told"] == GOOD and row["observed"] == "" and row["command"] == ""
    said = told.feedback(change.records(), "M1", "c0de", "verify")
    assert "req-1" in said and all(x in said for x in GOOD.values())
    # a repair whose verify an older engine ran names no candidate: the last row's
    assert told.feedback(change.records(), "M1", None, "verify") == said
    # the release's repair says the same
    assert GOOD["saw"] in simple.verify_feedback(kit(change), {"id": "M1"})  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("words", "secret"),
    [
        ({**GOOD, "saw": "The 17 pads were gone."}, HIDDEN),  # one part gives it away
        ({"did": GOOD["did"]}, HIDDEN), (None, HIDDEN), ("text", HIDDEN),
        (GOOD, []),  # there are hidden files, and they cannot be read
    ],
)  # fmt: skip
def test_else_the_builder_gets_the_requirement_alone(words: Any, secret: list[str]) -> None:
    change, _ = checked(words, secret)
    said = told.feedback(change.records(), "M1", "c0de", "verify")
    assert said == "verify: requirement(s) req-1 fail. Fix the behaviour they describe."


def test_the_fix_steps_of_a_milestone_never_read_the_checkers_log() -> None:
    flow = (SHIPPED / "flows" / "milestone.yaml").read_text()
    assert "steps.verify.log" not in flow and flow.count("log: steps.verify.why") == 2


def test_the_hidden_text_is_all_of_the_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "scenario-1.md").write_text("one")
    (tmp_path / "tests" / "test-1.py").write_text("two")
    monkeypatch.setenv("FACTORY_HOLDOUTS", str(tmp_path))
    assert Change(tmp_path, "p", "a", "s").hidden_text() == ["one", "two"]

