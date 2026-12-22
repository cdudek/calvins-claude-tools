"""The visual check: a declared screen is measured at every viewport (fonts loaded, no text boxes
overlap, none clipped or outside the window, no page scroll) and "it mounts" is not a pass."""

from __future__ import annotations

import json
import shutil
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
    elif "innerText" in js:  # a state's `ready` poll
        print(json.dumps(json.dumps(st.get("reached", True))))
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


def test_an_inner_scroller_and_a_covered_text_are_named_and_fail() -> None:
    lines = v.judge("seq", 1280, 800, {**GOOD, "scrollers": ["div[grid] (content 400px in 200px)"],
                                       "covered": ['div "C3" covered by div']})  # fmt: skip
    text = "\n".join(lines)
    assert "scrolls inside its container, content hidden: div[grid] (content 400px" in text
    assert 'text covered: div "C3" covered by div' in text
    assert v.judge("seq", 1, 1, {**GOOD, "scrollers": [], "covered": []}) == []  # old shape holds


def test_the_scroll_opt_outs_reach_the_measure_script() -> None:
    assert '["[data-grid]"]' in v.measure_script([], "", ["[data-grid]"])
    assert "data-scroll-ok" in v.MEASURE


def test_states_are_additive_and_a_screen_without_them_is_unchanged() -> None:
    old = v.config({"screens": [{"name": "panel"}]})
    assert old and old["screens"][0]["states"] == [] and old["screens"][0]["scroll_ok"] == []
    cfg = v.config({"states": [{"name": "off", "go": "a()", "ready": "#o"}], "scroll_ok": [".a"],
                    "screens": [{"name": "p"}, {"name": "q", "scroll_ok": [".b"],
                                                "states": [{"name": "busy", "go": "b()", "ready": "#b"}]}]})  # fmt: skip
    assert cfg
    p, q = cfg["screens"]
    assert [s["name"] for s in p["states"]] == ["off"] and p["scroll_ok"] == [".a"]
    assert [s["name"] for s in q["states"]] == ["busy"] and q["scroll_ok"] == [".a", ".b"]


def test_a_malformed_state_or_scroll_ok_is_refused_by_name() -> None:
    for raw, word in (
        ({"screens": [{"name": "a", "states": [{"name": "x", "ready": "#x"}]}]}, "go"),
        ({"screens": [{"name": "a", "states": [{"name": "x", "go": "x()"}]}]}, "ready"),
        (
            {"screens": [{"name": "a", "states": [{"name": "../x", "go": "", "ready": "#x"}]}]},
            "name",
        ),
        (
            {"screens": [{"name": "a", "states": [{"name": "x", "go": "", "ready": "#x"}] * 2}]},
            "go",
        ),
        ({"states": "off", "screens": [{"name": "a"}]}, "states"),
        ({"scroll_ok": "x", "screens": [{"name": "a"}]}, "scroll_ok"),
    ):
        with pytest.raises(ValueError, match=word):
            v.config(raw)


def test_run_measures_each_state_of_a_screen_and_names_it_in_the_failure(tmp_path: Path) -> None:
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"w": 0, "by_width": {"1280": {**GOOD, "covered": ["h covered"]}}}))
    drv = tmp_path / "drv"
    drv.write_text(DRIVER.format(py=sys.executable, state=state))
    drv.chmod(drv.stat().st_mode | stat.S_IEXEC)
    cfg = v.config({"viewports": [[1280, 800]], "fonts": [],
                    "screens": [{"name": "app", "states": [{"name": "connecting", "go": "x()", "ready_text": "Connecting"}]}]})  # fmt: skip
    assert cfg
    out = tmp_path / "ev"
    lines = v.run(tmp_path, out, "http://127.0.0.1:1", str(drv), cfg)
    assert lines == ["Visual app @1280x800: text covered: h covered",
                     "Visual app [connecting] @1280x800: text covered: h covered"]  # fmt: skip
    assert (out / "app-1280x800.html").is_file() and (
        out / "app-connecting-1280x800.html"
    ).is_file()


def test_a_state_that_was_not_applied_fails_and_one_that_was_does_not(tmp_path: Path) -> None:
    state = tmp_path / "state.json"
    drv = tmp_path / "drv"
    drv.write_text(DRIVER.format(py=sys.executable, state=state))
    drv.chmod(drv.stat().st_mode | stat.S_IEXEC)
    cfg = v.config({"viewports": [[1280, 800]], "fonts": [],
                    "screens": [{"name": "app", "states": [{"name": "off", "go": "x()", "ready": "#b"}]}]})  # fmt: skip
    assert cfg
    never = "Visual app [off] @1280x800: the state was never reached: its `ready` matched nothing"
    for reached, lines in ((True, []), (False, [never])):
        state.write_text(json.dumps({"w": 0, "by_width": {"1280": GOOD}, "reached": reached}))
        assert v.run(tmp_path, tmp_path / "ev", "http://127.0.0.1:1", str(drv), cfg) == lines


FIXTURE = """<!doctype html><meta charset=utf-8><body style="margin:0;font:14px sans-serif">
<div id=grid %GRID% style="height:60px;width:300px;overflow:auto"><div style="height:300px">rows</div></div>
<div style="position:relative;height:40px"><span>C3</span>
  <div style="position:absolute;left:0;top:0;width:200px;height:40px;background:#fff"></div></div>
<div id=ok data-scroll-ok style="height:30px;width:300px;overflow:auto"><div style="height:90px">ok</div></div>
<p id=state>connected</p>
<script>window.off = () => { document.getElementById('state').textContent = 'offline';
  document.body.insertAdjacentHTML('beforeend', '<div style="width:50px;height:20px;background:#000;position:absolute;left:0;top:0"></div>'); };</script>"""


@pytest.mark.skipif(shutil.which("agent-browser") is None, reason="needs the agent-browser driver")
def test_the_real_page_measure_finds_the_inner_scroller_and_the_covered_text(
    tmp_path: Path,
) -> None:
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text(FIXTURE.replace("%GRID%", ""))
    server, origin = v.serve(site)
    try:
        cfg = v.config({"viewports": [[800, 600]], "fonts": [],
                        "screens": [{"name": "page", "states": [{"name": "offline", "go": "off()", "ready_text": "offline"}]}]})  # fmt: skip
        assert cfg
        lines = v.run(tmp_path, tmp_path / "ev", origin, "agent-browser", cfg)
        text = "\n".join(lines)
        assert "div#grid (content 300px in 60px)" in text  # named
        assert "data-scroll-ok" not in text and "div#ok" not in text  # opted in: not named
        assert 'span "C3" covered by div' in text
        assert "page [offline]" in text  # the state ran: its own black box now covers text
        assert "page [offline] @800x600: the state was never reached" not in text
        lost = {"name": "lost", "go": "", "ready": "#nope", "ready_text": ""}  # never applied
        cfg["screens"][0]["states"].append(lost)
        again = "\n".join(v.run(tmp_path, tmp_path / "ev3", origin, "agent-browser", cfg))
        assert "page [lost] @800x600: the state was never reached" in again
        cfg["screens"][0]["states"].pop()
        cfg["screens"][0]["scroll_ok"] = ["#grid"]
        assert "#grid" not in "\n".join(
            v.run(tmp_path, tmp_path / "ev2", origin, "agent-browser", cfg)
        )
    finally:
        server.terminate()
