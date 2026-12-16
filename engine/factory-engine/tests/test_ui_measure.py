"""req-4: `<name>.ui.json` at every FACTORY_SHOT: axe, overflow, uncaught exceptions. A capture
never raises and never counts console errors."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest

from factory_engine.stepkit import shots, uimeasure

# a driver that answers like agent-browser: `eval --stdin` by what the script asks for, `errors`,
# `set viewport`; its state (the viewport, the page's wideness) lives in a json file
DRIVER = r"""#!{py}
import json, sys
st = json.load(open("{state}"))
a = sys.argv[1:]
def save(): json.dump(st, open("{state}", "w"))
if a[:2] == ["eval", "--stdin"]:
    js = sys.stdin.read()
    if js.startswith("if (!window.axe)"):
        print(json.dumps(json.dumps({{"ready": True}})))
    elif "axe.run" in js:
        print(json.dumps(json.dumps(st["axe"])))
    else:
        w = st["width"]
        print(json.dumps(json.dumps({{"width": w, "height": 800, "over": w < st["min"]}})))
elif a[:1] == ["errors"] and "--json" in a:
    print(json.dumps({{"success": True, "data": {{"errors": st["errors"]}}}}))
elif a[:2] == ["errors", "--clear"]:
    st["errors"] = []; save()
elif a[:2] == ["set", "viewport"]:
    st.setdefault("resized", []).append(int(a[2])); save()
    st["width"] = int(a[2])
elif a[:1] == ["screenshot"]:
    open(a[1], "wb").write(b"png")
else:
    sys.exit(2)
"""


def driver(tmp: Path, **state: object) -> str:
    st = {"width": 1280, "min": 1000, "axe": [], "errors": [], **state}
    (tmp / "state.json").write_text(json.dumps(st))
    f = tmp / "drv"
    f.write_text(DRIVER.format(py=sys.executable, state=tmp / "state.json"))
    f.chmod(f.stat().st_mode | stat.S_IEXEC)
    return str(f)


def read(tmp: Path, name: str) -> dict:
    return json.loads((tmp / f"{name}.ui.json").read_text())


def test_axe_ships_inside_the_engine() -> None:
    assert uimeasure.AXE.is_file() and uimeasure.AXE.stat().st_size > 100_000
    assert (uimeasure.AXE.parent / "LICENSE").is_file()
    assert "if (!window.axe)" in uimeasure.axe_script()


def test_a_state_is_measured_at_its_own_width_and_the_page_is_never_resized(tmp_path: Path) -> None:
    drv = driver(tmp_path, axe=[{"id": "image-alt", "impact": "critical", "nodes": 2}],
                 errors=[{"text": "TypeError: x is not a function\n  at app.js:1"}])  # fmt: skip
    line = uimeasure.snapshot(tmp_path, "s", tmp_path, drv)
    doc = read(tmp_path, "s")
    assert doc["axe"] == [{"id": "image-alt", "impact": "critical", "nodes": 2}]
    assert doc["overflow"] == {"1280": False}  # the page is 1000 px wide: no overflow at 1280
    assert doc["exceptions"] == ["TypeError: x is not a function"]
    assert doc["width"] == 1280 and "restored" not in doc
    st = json.loads((tmp_path / "state.json").read_text())
    assert "resized" not in st  # a capture inside a hidden test never changes the page
    assert st["errors"] == []  # read once
    assert line == "ui: axe 2, overflow none, exceptions 1"


def test_overflow_is_the_current_width_only(tmp_path: Path) -> None:
    uimeasure.snapshot(tmp_path, "s", tmp_path, driver(tmp_path, min=2000))
    assert read(tmp_path, "s")["overflow"] == {"1280": True}
    assert "resized" not in json.loads((tmp_path / "state.json").read_text())


def test_no_driver_leaves_unknowns_and_never_raises(tmp_path: Path) -> None:
    line = uimeasure.snapshot(tmp_path, "s", tmp_path, str(tmp_path / "missing"))
    doc = read(tmp_path, "s")
    assert doc["axe"] is None and doc["exceptions"] is None and doc["overflow"] == {}
    assert line == "ui: axe ?, overflow none, exceptions ?"


def test_exceptions_are_distinct_first_lines() -> None:
    raw = [{"text": "Error: a\n at x"}, {"text": "Error: a\n at y"}, {"text": ""}, "Error: b"]
    assert uimeasure.exceptions_of(raw) == ["Error: a", "Error: b"]
    assert uimeasure.exceptions_of("nope") == []


def test_capture_writes_the_ui_file_and_ui_only_skips_the_pictures(tmp_path: Path) -> None:
    drv = driver(tmp_path)
    out = shots.capture("one", tmp_path, tmp_path, drv)
    assert "screenshot" in out and "ui: axe 0" in out
    assert (tmp_path / "one.png").is_file() and (tmp_path / "one.ui.json").is_file()
    shots.capture("two", tmp_path, tmp_path, drv, ui_only=True)
    assert (tmp_path / "two.ui.json").is_file() and not (tmp_path / "two.png").exists()
    assert shots.command(tmp_path, tmp_path, "d", ui_only=True).endswith("--ui-only")
    assert "--ui-only" not in shots.command(tmp_path, tmp_path, "d")
    assert shots.main(["--cwd", str(tmp_path), "--dir", str(tmp_path), "--driver", drv,
                       "--ui-only", "three"]) == 0  # fmt: skip
    assert set(uimeasure.load(tmp_path)) == {"one", "two", "three"}


def test_load_skips_what_it_cannot_read(tmp_path: Path) -> None:
    (tmp_path / "bad.ui.json").write_text("{")
    (tmp_path / "ok.ui.json").write_text(json.dumps({"name": "ok", "axe": []}))
    assert list(uimeasure.load(tmp_path)) == ["ok"]


def test_a_malformed_axe_answer_is_unmeasured_and_never_raises(tmp_path: Path) -> None:
    drv = driver(tmp_path, axe=[{"impact": "x"}, "oops", {"id": "a", "nodes": "many"}])
    line = uimeasure.snapshot(tmp_path, "s", tmp_path, drv)
    assert read(tmp_path, "s")["axe"] is None and line.startswith("ui: axe ?")


def test_load_renders_a_malformed_sidecar_as_unmeasured(tmp_path: Path) -> None:
    (tmp_path / "a.ui.json").write_text(json.dumps(
        {"name": "a", "axe": [{"nodes": 1}, 5], "overflow": [1], "exceptions": "x"}))  # fmt: skip
    (tmp_path / "b.ui.json").write_text(json.dumps({"name": "b", "axe": [{"id": "r", "nodes": 2}]}))
    got = uimeasure.load(tmp_path)
    assert got["a"]["axe"] is None and got["a"]["overflow"] == {} and got["a"]["exceptions"] is None
    assert got["b"]["axe"] == [{"id": "r", "impact": None, "nodes": 2}]


def test_the_apps_run_specific_origin_is_not_part_of_an_exception() -> None:
    a = uimeasure.exceptions_of(["TypeError: failed to fetch http://127.0.0.1:41234/api/x"])
    b = uimeasure.exceptions_of(["TypeError: failed to fetch http://127.0.0.1:50002/api/x"])
    assert a == b == ["TypeError: failed to fetch <app>/api/x"]
    assert uimeasure.exceptions_of(["Error at https://cdn.example.com/x"]) == [
        "Error at https://cdn.example.com/x"
    ]


def test_every_sidecar_names_the_commit_that_produced_it(tmp_path: Path) -> None:
    shots.capture("s", tmp_path, tmp_path, driver(tmp_path), sha="abc123")
    assert read(tmp_path, "s")["sha"] == "abc123"
    assert "--sha abc123" in shots.command(tmp_path, tmp_path, "d", sha="abc123")


def test_a_second_visit_of_one_name_in_a_test_keeps_the_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setenv("FACTORY_SCRATCH", str(scratch))
    drv = driver(tmp_path, axe=[{"id": "label", "impact": "x", "nodes": 1}])
    uimeasure.snapshot(tmp_path, "test-1", tmp_path, drv)
    (tmp_path / "state.json").write_text(json.dumps({"width": 1280, "min": 1000, "axe": [],
                                                      "errors": []}))  # fmt: skip
    uimeasure.snapshot(tmp_path, "test-1", tmp_path, drv)
    assert read(tmp_path, "test-1")["axe"][0]["id"] == "label"  # the first state is kept
    assert read(tmp_path, "test-1~2")["axe"] == []
    monkeypatch.setenv("FACTORY_SCRATCH", str(tmp_path / "other"))  # the next test starts at 1
    (tmp_path / "other").mkdir()
    uimeasure.snapshot(tmp_path, "test-1", tmp_path, drv)
    assert not (tmp_path / "test-1~3.ui.json").exists()


def test_one_budget_covers_every_capture_of_a_run_and_the_rest_are_unmeasured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(uimeasure, "TOTAL", 0.5)
    (tmp_path / ".ui-budget").write_text("0.6")
    line = uimeasure.snapshot(tmp_path, "s", tmp_path, driver(tmp_path))
    doc = read(tmp_path, "s")
    assert doc["axe"] is None and doc["exceptions"] is None and doc["overflow"] == {}
    assert "budget" in doc["skipped"] and "skipped" in line
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    uimeasure.snapshot(tmp_path, "t", fresh, driver(tmp_path))
    assert float((fresh / ".ui-budget").read_text()) > 0  # what a measurement took is booked


def test_capture_time_is_booked_for_the_test_that_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setenv("FACTORY_SCRATCH", str(scratch))
    assert shots.main(["--cwd", str(tmp_path), "--dir", str(tmp_path), "--driver",
                       driver(tmp_path), "x"]) == 0  # fmt: skip
    assert (
        uimeasure.captured_seconds(scratch) > 0 and uimeasure.captured_seconds(tmp_path / "no") == 0
    )
