"""The visual check: a declared screen is measured at every viewport (fonts loaded, no text boxes
overlap, none clipped or outside the window, no page scroll) and "it mounts" is not a pass."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest

from factory_engine.stepkit import visualcheck as v

GOOD = {"missing": [], "faces": 3, "texts": 40, "overlaps": [], "clipped": [], "outside": [],
        "scrolls": False}  # fmt: skip

# a driver that answers like agent-browser: `eval` prints the canned measurement of the viewport
DRIVER = r"""#!{py}
import json, sys
a = sys.argv[1:]
if a[:1] == ["--session"]:
    a = a[2:]
st = json.load(open("{state}"))
if a[:2] == ["set", "viewport"]:
    st["w"] = int(a[2]); json.dump(st, open("{state}", "w"))
elif a[:2] == ["eval", "--stdin"]:
    js = sys.stdin.read()
    if "document.fonts" in js:
        print(json.dumps(json.dumps(st["by_width"][str(st["w"])])))
elif a[:1] == ["screenshot"]:
    open(a[1], "wb").write(b"png")
"""


def test_a_clean_measurement_has_no_failure_and_a_missing_one_is_never_a_pass() -> None:
    assert v.judge("panel", 1280, 800, GOOD) == []
    assert "not measured" in v.judge("panel", 1280, 800, None)[0]


def test_each_defect_is_named_with_the_screen_and_viewport() -> None:
    bad = {**GOOD, "missing": ["Inter"], "overlaps": ["a x b"], "clipped": ["c cut off"],
           "outside": ["bar"], "scrolls": True}  # fmt: skip
    lines = v.judge("panel", 1440, 900, bad)
    assert all(ln.startswith("Visual panel @1440x900: ") for ln in lines)
    text = "\n".join(lines)
    for word in ("fonts not loaded: Inter", "overlaps: a x b", "clipped: c cut off",
                 "outside the window: bar", "page scrolls"):  # fmt: skip
        assert word in text


def test_many_findings_are_capped_with_a_count() -> None:
    lines = v.judge("s", 1, 1, {**GOOD, "overlaps": [f"p{i}" for i in range(10)]})
    assert len(lines) == v.MAX_LINES + 1 and "4 more" in lines[-1]


def test_the_measure_script_carries_the_declared_fonts() -> None:
    assert '["Barlow Condensed", "Inter"]' in v.measure_script(["Barlow Condensed", "Inter"])


def test_config_defaults_and_refusals() -> None:
    assert v.config(None) is None
    cfg = v.config({"screens": [{"name": "panel"}]})
    assert cfg and cfg["viewports"] == [(1280, 800), (1440, 900), (1600, 1000)]
    for raw, word in (
        ({"screens": []}, "screens"),
        ({"screens": [{"nope": 1}]}, "name"),
        ({"screens": [{"name": "a"}], "viewports": [[1280]]}, "viewports"),
        ({"screens": [{"name": "a"}], "fonts": "Inter"}, "fonts"),
        ("x", "mapping"),
    ):
        with pytest.raises(ValueError, match=word):
            v.config(raw)


def test_run_measures_every_screen_at_every_viewport_and_saves_the_evidence(tmp_path: Path) -> None:
    state = tmp_path / "state.json"
    bad = {**GOOD, "overlaps": ["MOD x BEND"]}
    state.write_text(json.dumps({"w": 0, "by_width": {"1280": bad, "1440": GOOD}}))
    drv = tmp_path / "drv"
    drv.write_text(DRIVER.format(py=sys.executable, state=state))
    drv.chmod(drv.stat().st_mode | stat.S_IEXEC)
    cfg = v.config({"viewports": [[1280, 800], [1440, 900]], "fonts": ["Inter"],
                    "screens": [{"name": "panel"}, {"name": "presets"}]})  # fmt: skip
    assert cfg
    out = tmp_path / "evidence"
    lines = v.run(tmp_path, out, "http://127.0.0.1:1", str(drv), cfg)
    assert lines == [
        "Visual panel @1280x800: text overlaps: MOD x BEND",
        "Visual presets @1280x800: text overlaps: MOD x BEND",
    ]
    for stem in ("panel-1280x800", "panel-1440x900", "presets-1280x800", "presets-1440x900"):
        assert (out / f"{stem}-app.png").is_file() and (out / f"{stem}.html").is_file()


def test_a_repo_without_a_visual_block_is_not_measured(tmp_path: Path) -> None:
    from factory_engine import config

    assert config.load_visual(tmp_path) is None


def _kit(tmp_path: Path) -> object:
    from factory_engine.stepkit.fake import FakeChange
    from factory_engine.stepkit.kit import Kit

    return Kit(cwd=tmp_path, change=FakeChange())


def test_ui_check_fails_a_declared_repo_on_a_measured_defect_and_when_the_app_will_not_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_engine.stepkit import app, uicheck

    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "factory.yaml").write_text("visual:\n  screens:\n    - name: panel\n")
    kit = _kit(tmp_path)
    monkeypatch.setattr(app, "end", lambda *a, **k: None)
    monkeypatch.setattr(app, "begin", lambda *a, **k: {"appError": "port busy"})
    got = uicheck.visual_failures({}, kit, "chg")  # type: ignore[arg-type]
    assert got and "did not start" in got[0] and "port busy" in got[0]
    monkeypatch.setattr(app, "begin", lambda *a, **k: {"app": {"url": "http://127.0.0.1:9/x"}})
    monkeypatch.setattr(v, "run", lambda *a, **k: ["Visual panel @1280x800: text overlaps: a x b"])
    assert uicheck.visual_failures({}, kit, "chg") == [  # type: ignore[arg-type]
        "Visual panel @1280x800: text overlaps: a x b"
    ]


def test_the_release_sends_a_visual_failure_to_three_fix_turns_and_then_parks() -> None:
    from factory_engine.loader import SHIPPED, load_flow

    steps = {s.id: s for s in load_flow(SHIPPED / "flows" / "release.yaml").steps}
    assert steps["ui-check"].next["visual"] == "fix-visual"
    fix = steps["fix-visual"]
    assert fix.max_visits == 3 and fix.on_exhausted == "park" and fix.next["exhausted"] == "park"
    assert steps["fix-ui"].max_visits == 1  # an ordinary UI failure still goes on to the reviews


def test_the_milestone_gates_a_ui_milestone_on_the_visual_check_before_it_ships() -> None:
    from factory_engine.loader import SHIPPED, load_flow

    steps = {s.id: s for s in load_flow(SHIPPED / "flows" / "milestone.yaml").steps}
    assert steps["ux"].next["passed"] == "visual"
    assert steps["visual"].next == {"clean": "ship", "visual": "fix-visual", "invalid": "ship"}
    fix = steps["fix-visual"]
    assert fix.max_visits == 3 and fix.on_exhausted == "park" and fix.next["done"] == "suites"


def test_the_visual_step_is_clean_for_a_repo_that_declares_nothing(tmp_path: Path) -> None:
    from factory_engine.stepkit import uicheck

    doc = {"inputs": {"change": {"slug": "x"}}}
    out = uicheck.run_visual(doc, _kit(tmp_path))["output"]  # type: ignore[arg-type]
    assert out["status"] == "clean" and out["failures"] == []
    assert uicheck.evaluate_visual({"output": {"status": "visual"}}, None)["outcome"] == "visual"  # type: ignore[arg-type]


def test_a_release_with_no_hidden_test_still_runs_ui_check_and_so_the_visual_check() -> None:
    from factory_engine.loader import SHIPPED, load_flow

    steps = {s.id: s for s in load_flow(SHIPPED / "flows" / "release.yaml").steps}
    assert steps["hidden-tests"].next["none"] == "ui-check"


def test_a_screen_whose_ready_selector_matches_nothing_fails_instead_of_passing_on_the_wrong_page() -> (
    None
):
    assert "did not appear" in v.judge("panel", 1280, 800, {**GOOD, "there": False})[0]
    assert v.judge("panel", 1280, 800, {**GOOD, "there": True}) == []
    assert '"main[aria-label=Panel]"' in v.measure_script([], "main[aria-label=Panel]")


def test_the_release_checks_stop_their_app_though_their_inputs_carry_no_milestone() -> None:
    from factory_engine.stepkit import uicheck

    assert uicheck.owned({"change": {}})["milestone"] == {"id": "M"}
    mine = {"milestone": {"id": "M3"}}
    assert uicheck.owned(mine) is mine  # a milestone's own inputs are untouched
