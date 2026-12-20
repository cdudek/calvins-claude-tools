"""A screen whose landmarks, named regions or sliders render with no size fails the UI check, base
or no base (r3: the Panel's seven slider sections were 0 px tall and every test still passed)."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

from factory_engine.stepkit import uicheck, uimeasure

DRIVER = r"""#!{py}
import json, sys
a = sys.argv[1:]
if a[:2] == ["eval", "--stdin"]:
    js = sys.stdin.read()
    if js.startswith("(() => { const out = [], q"):
        print(json.dumps(json.dumps({"collapsed": @COLLAPSED@})))
    elif js.startswith("if (!window.axe)"):
        print(json.dumps(json.dumps({"ready": True})))
    elif "axe.run" in js:
        print(json.dumps(json.dumps([])))
    else:
        print(json.dumps(json.dumps({"width": 1280, "height": 800, "over": False})))
elif a[:1] == ["errors"] and "--json" in a:
    print(json.dumps({"success": True, "data": {"errors": []}}))
elif a[:2] == ["errors", "--clear"]:
    pass
else:
    sys.exit(2)
"""


def driver(tmp: Path, collapsed: list[str]) -> str:
    f = tmp / "drv"
    f.write_text(
        DRIVER.replace("{py}", sys.executable).replace("@COLLAPSED@", json.dumps(collapsed))
    )
    f.chmod(f.stat().st_mode | stat.S_IEXEC)
    return str(f)


def test_the_capture_records_the_regions_that_have_no_size(tmp_path: Path) -> None:
    line = uimeasure.snapshot(
        tmp_path, "s1", tmp_path, driver(tmp_path, ["section[Oscillator] 1280x0"])
    )
    assert line.startswith("ui:")
    doc = json.loads((tmp_path / "s1.ui.json").read_text())
    assert doc["collapsed"] == ["section[Oscillator] 1280x0"]
    uimeasure.snapshot(tmp_path, "s2", tmp_path, driver(tmp_path, []))
    assert json.loads((tmp_path / "s2.ui.json").read_text())["collapsed"] == []


def state(**kw: object) -> dict:
    return {"axe": [], "overflow": {"1280": False}, "exceptions": [], **kw}


def test_a_collapsed_region_fails_the_state_with_or_without_a_base() -> None:
    now = {"panel": state(collapsed=["section[Oscillator] 1280x0"]), "ok": state(collapsed=[])}
    fails, _ = uicheck.judge(now, {}, base_complete=True)  # a state the base lacks
    assert fails == ["UI state panel: section[Oscillator] 1280x0 renders with no size"]
    # the base had it too: still a broken layout, no ratchet
    fails, _ = uicheck.judge(now, {"panel": state(collapsed=["section[Oscillator] 1280x0"])})
    assert len(fails) == 1 and "renders with no size" in fails[0]
    fails, _ = uicheck.judge(now, {}, base_complete=False)  # an unmeasured base is no excuse
    assert len(fails) == 1


def test_an_unmeasured_state_decides_nothing() -> None:
    assert uicheck.judge({"x": state()}, {}) == ([], [])  # an older measurement has no `collapsed`
    assert uimeasure.sanitize({"collapsed": "oops"})["collapsed"] is None
