"""req-5: the ratchet. A state the base has fails only on what got worse; a new state only on
overflow or an uncaught exception; the base is measured by the run that checks the tests on it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from factory_engine.stepkit import hidden, proof, shots, uicheck
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.kit import Kit
from tests.test_flows import SHIPPED_OK, run
from tests.test_flows import hidden as hidden_outcomes
from tests.test_hidden_tests import FAILING, PASSING, store


def ui(**kw: Any) -> dict[str, Any]:
    return {"axe": [], "overflow": {"1280": False, "360": False}, "exceptions": [], **kw}


def rule(rule_id: str, nodes: int) -> dict[str, Any]:
    return {"id": rule_id, "impact": "serious", "nodes": nodes}


def test_a_state_the_base_has_fails_only_on_what_got_worse() -> None:
    base = {"s": ui(axe=[rule("image-alt", 1)], overflow={"1280": False, "360": True},
                    exceptions=["Error: old"])}  # fmt: skip
    same = {"s": ui(axe=[rule("image-alt", 1)], overflow={"1280": False, "360": True},
                    exceptions=["Error: old"])}  # fmt: skip
    assert uicheck.judge(same, base) == ([], [])
    worse = {"s": ui(axe=[rule("image-alt", 2), rule("label", 1)],
                     overflow={"1280": True, "360": True}, exceptions=["Error: old", "Error: new"])}  # fmt: skip
    failures, reported = uicheck.judge(worse, base)
    assert reported == [  # more elements of a rule the base had: repeated rows, report only
        "UI state s: accessibility rule image-alt on 2 elements, the base had 1; not blocking"
    ]
    assert failures == [
        "UI state s: new horizontal overflow at 1280 px",
        "UI state s: new uncaught exception: Error: new",
        "UI state s: new accessibility violation label (1 elements, the base had 0)",
    ]


def test_a_new_state_fails_on_overflow_or_an_exception_and_only_reports_axe() -> None:
    new = {"n": ui(axe=[rule("label", 3)])}
    assert uicheck.judge(new, {}) == (
        [],
        ["UI state n: 3 accessibility violations (label); a new state, not blocking"],
    )
    bad = {"n": ui(overflow={"360": True}, exceptions=["TypeError: x"])}
    assert uicheck.judge(bad, {})[0] == [
        "UI state n: horizontal overflow at 360 px",
        "UI state n: uncaught exception: TypeError: x",
    ]


def test_what_could_not_be_measured_decides_nothing() -> None:
    base = {"s": {"axe": None, "overflow": {}, "exceptions": None}}
    now = {"s": ui(axe=[rule("label", 9)], overflow={"360": True}, exceptions=["Error: z"])}
    assert uicheck.judge(now, base) == ([], [])
    assert uicheck.judge({"s": {"axe": None, "overflow": {}, "exceptions": None}}, {}) == ([], [])


def kit_at(tmp_path: Path) -> Kit:
    return Kit(cwd=tmp_path, shell=None, change=FakeChange(code="c0de"))  # type: ignore[arg-type]


def put(folder: Path, name: str, doc: dict[str, Any]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.ui.json").write_text(json.dumps({"name": name, **doc}))


def test_the_step_reads_the_candidate_and_the_base_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    ev = proof.evidence_dir(tmp_path, "x")
    put(uicheck.base_dir(tmp_path, "x"), "s", ui())
    put(ev / "shots" / shots.key("c0de"), "s", ui(overflow={"360": True, "1280": False}))
    put(ev / "shots" / shots.key("c0de"), "n", ui(axe=[rule("label", 1)]))
    doc = {"inputs": {"change": {"slug": "x"}}}
    out = uicheck.run_check(doc, kit_at(tmp_path))["output"]
    assert out["status"] == "failed" and out["states"] == 2 and out["baseStates"] == 1
    assert out["failures"] == ["UI state s: new horizontal overflow at 360 px"]
    assert out["feedback"] == "- UI state s: new horizontal overflow at 360 px"
    assert len(out["flagged"]) == 1 and out["flagged"][0].startswith("UI state n:")
    assert uicheck.evaluate({"output": out}, kit_at(tmp_path))["outcome"] == "failed"
    clean = uicheck.run_check({"inputs": {"change": {"slug": "none"}}}, kit_at(tmp_path))
    assert clean["output"]["status"] == "clean" and clean["output"]["states"] == 0


def test_the_base_run_measures_the_base_and_names_the_tests_that_fail_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_engine.stepkit import app

    monkeypatch.setattr(app, "begin", lambda ins, cwd: {"app": {"url": "http://x/", "port": 1}})
    monkeypatch.setattr(app, "end", lambda ins, cwd: None)
    seen: list[str] = []
    real = hidden.run_one
    monkeypatch.setattr(
        hidden,
        "run_one",
        lambda f, env, c=None: seen.append(env["FACTORY_SHOT"]) or real(f, env, c),
    )
    shot = tmp_path / "base"
    shot.mkdir()
    (shot / "stale.ui.json").write_text("{}")
    failed: set[str] = set()
    files = store(tmp_path, FAILING, PASSING)
    hidden.broken_at_base(files, {"start": "x"}, tmp_path, shot_dir=shot, failed=failed)
    assert failed == {"test-1"} and not (shot / "stale.ui.json").exists()
    assert all(s.endswith("--ui-only") or "--ui-only" in s for s in seen)


def test_a_ui_failure_gets_one_fix_turn_then_the_checks_run_again() -> None:
    out = {**SHIPPED_OK, "suites": ["passed"] * 2, "hidden-tests": hidden_outcomes("passed", "passed"),
           "ui-check": [{"outcome": "failed", "output": {"status": "failed"}},
                        {"outcome": "clean", "output": {"status": "clean"}}],
           "fix-ui": ["done"]}  # fmt: skip
    rec, path = run("release", {"harden": ["clean"], **out})
    assert rec.status == "done", rec.reason
    assert path[:9] == ["risk", "harden", "suites", "hidden-tests", "ui-check", "fix-ui", "suites",
                        "hidden-tests", "ui-check"]  # fmt: skip


def test_a_ui_check_still_failing_after_its_one_fix_turn_goes_on_to_the_reviews() -> None:
    bad = {"outcome": "failed", "output": {"status": "failed"}}
    out = {**SHIPPED_OK, "suites": ["passed"] * 2, "hidden-tests": hidden_outcomes("passed", "passed"),
           "ui-check": [bad, bad], "fix-ui": ["done"]}  # fmt: skip
    rec, path = run("release", {"harden": ["clean"], **out})
    assert rec.status == "done", rec.reason
    assert "release-pr" in path and path.count("fix-ui") == 1


def test_the_pr_shows_a_row_per_state_with_axe_overflow_and_exceptions() -> None:
    from factory_engine.stepkit import publish

    rows = publish.ui_lines({
        "a": ui(axe=[rule("label", 3), rule("image-alt", 1)], overflow={"1280": False, "360": True},
                exceptions=["Error: x"]),
        "b": {"axe": None, "overflow": {}, "exceptions": None},
    })  # fmt: skip
    assert rows[2:] == ["| a | 2 (4) | 360 px | 1 |", "| b | ? | ? | ? |"]
    assert publish.ui_lines({}) == []
    body = publish.pr_body("x", ui=rows)
    assert "\n## UI states\n| State |" in body


def test_a_malformed_measurement_is_unusable_not_an_error() -> None:
    from factory_engine.stepkit import publish

    rows = publish.ui_lines({"a": {"axe": [{"nodes": 1}, "x"], "overflow": {"1": 1},
                                   "exceptions": "boom"}})  # fmt: skip
    assert rows[2] == "| a | ? | ? | ? |"
    assert uicheck.judge({"a": {"axe": [{"nodes": 1}, "x"], "overflow": [], "exceptions": 3}}, {}) == ([], [])
