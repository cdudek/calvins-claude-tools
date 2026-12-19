"""req-5: the ratchet. A state the base has fails only on what got worse; a new state only on
overflow or an uncaught exception; the base is measured by the run that checks the tests on it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from factory_engine.stepkit import hidden, proof, shots, uicheck, uimeasure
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


def test_a_base_that_cannot_be_compared_flags_instead_of_failing() -> None:
    now = {"n": ui(overflow={"360": True}, exceptions=["TypeError: x"], axe=[rule("label", 1)])}
    failures, flagged = uicheck.judge(now, {}, base_complete=False)
    assert failures == []
    assert flagged == ["UI state n: the base was not measured, so it is not known whether this "
                       "state is new; flagged for sampling (overflow at 360 px, 1 uncaught "
                       "exception, 1 accessibility violations)"]  # fmt: skip
    assert uicheck.judge(now, {}, base_complete=True)[0] != []  # a base that ran: the state is new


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
    uicheck.write_manifest(uicheck.base_dir(tmp_path, "x"), "b4se", True, {"test-1": "ok"})
    put(
        ev / "shots" / shots.key("c0de"),
        "s",
        {**ui(overflow={"360": True, "1280": False}), "sha": "c0de"},
    )
    put(ev / "shots" / shots.key("c0de"), "n", {**ui(axe=[rule("label", 1)]), "sha": "c0de"})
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
        lambda f, env, c=None, **kw: seen.append(env["FACTORY_SHOT"]) or real(f, env, c, **kw),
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
    assert rows[2:] == ["| a | 2 (4) | 360 px | 1 | ? |", "| b | ? | ? | ? | ? |"]
    assert publish.ui_lines({}) == []
    body = publish.pr_body("x", ui=rows)
    assert "\n## UI states\n| State |" in body


def test_a_malformed_measurement_is_unusable_not_an_error() -> None:
    from factory_engine.stepkit import publish

    rows = publish.ui_lines({"a": {"axe": [{"nodes": 1}, "x"], "overflow": {"1": 1},
                                   "exceptions": "boom"}})  # fmt: skip
    assert rows[2] == "| a | ? | ? | ? | ? |"
    assert uicheck.judge(
        {"a": {"axe": [{"nodes": 1}, "x"], "overflow": [], "exceptions": 3}}, {}
    ) == ([], [])


def stamped(sha: str = "c0de", **kw: Any) -> dict[str, Any]:
    return {**ui(**kw), "sha": sha}


def test_only_measurements_of_this_commit_decide_and_older_ones_are_flagged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    ev = proof.evidence_dir(tmp_path, "x") / "shots"
    put(uicheck.base_dir(tmp_path, "x"), "s", ui())
    uicheck.write_manifest(uicheck.base_dir(tmp_path, "x"), "b4se", True, {"test-1": "ok"})
    put(ev / shots.key("c0de"), "s", stamped("c0de"))
    put(ev / shots.key("c0de"), "old", stamped("0lder", exceptions=["Error: carried"]))
    put(ev / shots.key("0lder"), "gone", stamped("0lder"))
    out = uicheck.run_check({"inputs": {"change": {"slug": "x"}}}, kit_at(tmp_path))["output"]
    assert out["status"] == "clean" and out["states"] == 1 and out["sha"] == "c0de"
    assert out["baseSha"] == "b4se" and out["baseComplete"] is True
    assert out["flagged"] == [  # one line, however many states were carried
        "2 UI states were measured on an earlier commit (partial rerun): gone, old"
    ]


def test_an_unmeasured_state_is_flagged_not_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    ev = proof.evidence_dir(tmp_path, "x") / "shots" / shots.key("c0de")
    put(ev, "s", {"sha": "c0de", "axe": None, "overflow": {}, "exceptions": None,
                  "skipped": "measurement budget spent"})  # fmt: skip
    out = uicheck.run_check({"inputs": {"change": {"slug": "x"}}}, kit_at(tmp_path))["output"]
    assert out["status"] == "clean"
    assert out["flagged"] == [
        "UI state s: not measured (measurement budget spent); flagged for sampling"
    ]


def test_the_base_run_leaves_a_manifest_and_stamps_what_it_measured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_engine.stepkit import app

    monkeypatch.setattr(app, "begin", lambda ins, cwd: {"app": {"url": "http://x/", "port": 1}})
    monkeypatch.setattr(app, "end", lambda ins, cwd: None)
    shot = tmp_path / "base"
    shot.mkdir()
    hidden.broken_at_base(
        store(tmp_path, FAILING, PASSING), {"start": "x"}, tmp_path, shot_dir=shot
    )
    man = uicheck.base_manifest(shot)
    assert man["completed"] is True and man["tests"] == {"test-1": "ok", "test-2": "ok"}
    broken = store(tmp_path / "b", FAILING, "import time\nraise SystemExit(3)\n")
    hidden.broken_at_base(broken, {"start": "x"}, tmp_path, shot_dir=shot)  # fresh: replaced
    man = uicheck.base_manifest(shot)
    assert man["completed"] is False and man["tests"]["test-2"] == "unavailable"
    monkeypatch.setattr(app, "begin", lambda ins, cwd: {"appError": "no start"})
    hidden.broken_at_base(broken, {"start": "x"}, tmp_path, shot_dir=shot)
    assert uicheck.base_manifest(shot)["completed"] is False and not list(shot.glob("*.ui.json"))


def test_a_partial_rerun_keeps_the_other_tests_base_measurements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_engine.stepkit import app

    monkeypatch.setattr(app, "begin", lambda ins, cwd: {"app": {"url": "http://x/", "port": 1}})
    monkeypatch.setattr(app, "end", lambda ins, cwd: None)
    shot = tmp_path / "base"
    put(shot, "keep", ui())
    uicheck.write_manifest(shot, "b4se", True, {"test-1": "ok"})
    hidden.broken_at_base(store(tmp_path, PASSING), {"start": "x"}, tmp_path, shot_dir=shot,
                          fresh=False)  # fmt: skip
    assert (shot / "keep.ui.json").is_file()
    assert uicheck.base_manifest(shot)["tests"] == {"test-1": "ok"}


def test_ui_check_is_run_for_every_candidate_and_only_its_fix_turn_is_capped() -> None:
    from factory_engine.loader import SHIPPED, load_flow

    flow = load_flow(SHIPPED / "flows" / "release.yaml")
    steps = {s.id: s for s in flow.steps}
    assert steps["ui-check"].max_visits is None and steps["fix-ui"].max_visits == 1


def test_the_pr_table_lists_carried_states_with_their_commit_and_they_never_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_engine.stepkit import publish

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    root = proof.evidence_dir(tmp_path, "x") / "shots"
    put(root / shots.key("c0de"), "new", stamped("c0de"))
    put(root / shots.key("0lderc0de99"), "kept", stamped("0lderc0de99", overflow={"1280": True}))
    put(root / shots.key("c0de"), "again", stamped("0lderc0de99"))  # stamped by an older commit
    here = uimeasure.load(root / shots.key("c0de"))
    carried = uimeasure.carried(root, shots.key("c0de"), {"new"})
    assert sorted(carried) == ["again", "kept"] and carried["kept"]["carried"] == "0lderc0"
    rows = publish.ui_lines({"new": here["new"], **carried})
    assert [r.split(" | ")[0] for r in rows[2:]] == [
        "| again (from 0lderc0)",
        "| kept (from 0lderc0)",
        "| new",
    ]
    out = uicheck.run_check({"inputs": {"change": {"slug": "x"}}}, kit_at(tmp_path))["output"]
    assert out["status"] == "clean" and out["states"] == 1  # a carried measurement never blocks


# 2.8.0: ux.md against the DOM, and token / copy findings ratcheted against the base
UX = """## States
| Screen | State | Shown when | Copy | Covers |
|---|---|---|---|---|
| `/guestbook` | empty | no entries | "No entries yet" and `Sign the guestbook` | req-1 |
| `/guestbook` | error (load) | fetch fails | none (not testable) | req-1 |
| `/guestbook` | filled | has entries | the entries | req-1 |
"""


def test_a_states_quoted_copy_is_what_the_check_looks_for() -> None:
    from factory_engine.stepkit import design

    rows = design.ux_states(UX)
    assert rows[0]["copy"] == ["No entries yet", "Sign the guestbook"]
    assert rows[1]["copy"] == [] and rows[2]["copy"] == []  # prose names nothing to look for


def test_ux_copy_missing_from_the_page_fails_whatever_the_base_did() -> None:
    expected = {"s": ["No entries yet", "Sign the guestbook"]}
    page = {"s": {"text": "Guestbook\nno  ENTRIES\nyet\nbutton"}}
    assert uicheck.judge_spec(expected, page) == (
        ["UI state s: ux.md expects 'Sign the guestbook', not on the page"],
        [],
    )
    page = {"s": {"text": "NO entries yet\nSign   the guestbook"}}
    assert uicheck.judge_spec(expected, page) == ([], [])
    twice = {"s": {"text": "x"}, "s~2": {"text": "No entries yet Sign the guestbook"}}
    assert uicheck.judge_spec(expected, twice) == ([], [])
    unread = uicheck.judge_spec(expected, {"s": {"text": None}})
    assert unread[0] == [] and "not checked" in unread[1][0]
    assert uicheck.judge_spec(expected, {}) == ([], [])  # never captured: the PR flags it already


def style_doc(folder: Path, name: str, findings: list[str]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.style.json").write_text(
        json.dumps({"name": name, "elements": [], "findings": findings})
    )


def test_only_new_token_and_copy_findings_fail() -> None:
    old = {"s": {"button 'Go': no token: color rgb(1, 2, 3)"}}
    now = {"s": {"button 'Go': no token: color rgb(1, 2, 3)", "h1 'Hi': no token: font-size 31px"}}
    failures, reported = uicheck.judge_style(now, old)
    assert failures == ["UI state s: new h1 'Hi': no token: font-size 31px"]
    assert reported == ["UI state s: 1 token or copy findings the base already had; not blocking"]
    assert uicheck.judge_style(old, old)[0] == []
    # no base snapshot of the state, or an unmeasured base: reported, never failing
    assert uicheck.judge_style(now, {})[0] == [] and uicheck.judge_style(now, old, False)[0] == []


def test_the_step_fails_on_missing_ux_copy_and_new_style_findings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "changes" / "x").mkdir(parents=True)
    (tmp_path / "changes" / "x" / "ux.md").write_text(UX)
    cand = proof.evidence_dir(tmp_path, "x") / "shots" / shots.key("c0de")
    base = uicheck.base_dir(tmp_path, "x")
    put(base, "empty", ui())
    uicheck.write_manifest(base, "b4se", True, {"test-1": "ok"})
    put(cand, "empty", {**stamped(), "text": "No entries yet"})
    style_doc(base, "empty", ["[0] a: no token: color rgb(1, 1, 1)"])
    style_doc(cand, "empty", ["[4] a: no token: color rgb(1, 1, 1)", "[5] b: no token: gap 7px"])
    out = uicheck.run_check({"inputs": {"change": {"slug": "x"}}}, kit_at(tmp_path))["output"]
    assert out["status"] == "failed"
    assert out["failures"] == [
        "UI state empty: ux.md expects 'Sign the guestbook', not on the page",
        "UI state empty: new b: no token: gap 7px",
    ]
