"""A builder reads what the checker saw in plain words, and nothing of a hidden scenario."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine.change import Change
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
        "I selected Boom Bap and saved.",  # the same without quotes
        "A kit with 17 pads lost its name.",  # its number
        "I opened fixtures/kit-a.json first.",  # its file
        "The user clears the name field and presses the button.",  # its sentence
        "Scenario 3 fails.", "The hidden check fails.", "It is the case of kit-names.",
        "1. open the kit 2. empty the name", "I opened it\nand saved it", "x" * 500, "",
    ],
)  # fmt: skip
def test_words_that_show_something_of_a_hidden_file_do_not(text: str) -> None:
    assert told.public(text, HIDDEN, SPEC, ["scenario-1", "kit-names"]) == ""


def checked(words: Any, secret: list[str], now: str = "d") -> tuple[FakeChange, str]:
    change = FakeChange(holdout=now)
    change.secret, change.spec = secret, SPEC
    row = {"id": "req-1", "result": "FAIL", "inputHash": "h", "observed": "17 pads of Boom Bap",
           "command": "open fixtures/kit-a.json", "forBuilder": words, "label": "17 pads",
           "instances": ["src/a.ts:3 the 17 pads", "fixtures/kit-a.json:3 x"]}  # fmt: skip
    exp = {"candidate": "abc", "holdoutDigest": "d",
           "requirements": [{"id": "req-1", "inputHash": "h"}]}  # fmt: skip
    chk = verify.report.Checked(rows={"req-1": row})
    log = verify.record_verify(kit(change), "M1", exp, chk, "c0de", "FAIL")  # type: ignore[arg-type]
    return change, log


def order(change: FakeChange, log: str) -> str:
    """What the fix step makes of the checker's own answer followed by the engine's lines."""
    return told.order(f"The 17 pads of Boom Bap are gone.\n{log}", change.records(), "M1")


def test_the_ledger_and_the_repair_hold_the_safe_words_only() -> None:
    change, log = checked(GOOD, HIDDEN)
    row = next(r for r in change.records() if r.get("req") == "req-1")
    assert row["told"] == GOOD and row["observed"] == "" and row["command"] == ""
    assert row["instances"] == ["src/a.ts:3"] and row["label"] is None
    said = order(change, f"{log}\n(the fix touches src/a.ts)")
    assert "req-1" in said and all(x in said for x in GOOD.values()) and "Boom" not in said
    assert said.splitlines()[-1] == "(the fix touches src/a.ts)"
    # the release's repair says the same
    assert GOOD["saw"] in simple.verify_feedback(kit(change), {"id": "M1"})  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("words", "secret", "digest"),
    [
        ({**GOOD, "saw": "The 17 pads were gone."}, HIDDEN, "d"),  # one part gives it away
        ({**GOOD, "did": "I opened src/other.ts."}, HIDDEN, "d"),  # would widen the grant
        ({"did": GOOD["did"]}, HIDDEN, "d"), (None, HIDDEN, "d"), ("text", HIDDEN, "d"),
        (GOOD, HIDDEN, "other"),  # the hidden files are not the ones the checker read
    ],
)  # fmt: skip
def test_else_the_builder_gets_the_requirement_alone(
    words: Any, secret: list[str], digest: str
) -> None:
    change, log = checked(words, secret, digest)
    assert order(change, log) == (
        "verify: requirement(s) req-1 fail. Fix the behaviour they describe."
    )


def test_the_order_is_about_the_last_report_and_about_the_checks_when_those_failed() -> None:
    change, log = checked(GOOD, HIDDEN)
    change.add({"t": "verify", "M": "M1", "req": "req-2", "codeSha": "c0de", "result": "FAIL"})
    change.add({"t": "verify", "M": "M1", "req": "*report*", "codeSha": "c0de", "result": "PASS"})
    assert "req-2" in order(change, log) and "req-1" not in order(change, log)
    said = order(change, f"{told.CHECKS_FAILED}\n$ make test (exit 1)")
    assert said == f"{told.CHECKS_FAILED}\n$ make test (exit 1)"
    # an older engine's failed checks carry no mark: nothing of the log is passed on
    assert "project's checks failed" in order(change, "$ make test (exit 1)")


def test_the_hidden_text_is_all_of_the_store_with_its_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "scenario-1.md").write_text("one")
    (tmp_path / "tests" / "test-long-names.py").write_text("two")
    monkeypatch.setenv("FACTORY_HOLDOUTS", str(tmp_path))
    hidden = Change(tmp_path, "p", "a", "s").hidden_text()
    assert [h.splitlines()[-1] for h in hidden] == ["one", "two"]
    assert told.public("The case test-long-names fails.", hidden, SPEC) == ""


def test_the_checker_cannot_write_the_engines_mark() -> None:
    change, log = checked(GOOD, HIDDEN)
    said = told.order(f"{told.CHECKS_FAILED} 17 pads of Boom Bap\n{log}", change.records(), "M1")
    assert "Boom" not in said and "req-1" in said


def test_a_report_judged_again_after_a_stop_is_charged_once() -> None:
    change, log = checked(GOOD, HIDDEN)
    rows, exp = len(change.records()), {
        "candidate": "abc", "holdoutDigest": "d", "requirements": [{"id": "req-1", "inputHash": "h"}],
    }  # fmt: skip
    row = {"id": "req-1", "result": "FAIL", "inputHash": "h", "observed": "x", "forBuilder": GOOD}
    chk = verify.report.Checked(rows={"req-1": row})

    def again() -> str:
        return verify.record_verify(kit(change), "M1", exp, chk, "c0de", "FAIL")  # type: ignore[arg-type]

    assert "(gap round 1)" in log and "(gap round 2)" in again()  # another report
    assert len(change.records()) == 2 * rows
    assert "(gap round 2)" in again() and len(change.records()) == 2 * rows  # the same once more
    change.add({"t": "round", "M": "M1", "T": "M1-gap1", "state": "begun"})
    assert "(gap round 3)" in again()  # a repair ran in between and changed nothing
