import json
from pathlib import Path

from factory_engine.stepkit import baseline


def snap(name="home-empty", text="Hi", token="space-4", order=0, extra=()):
    els = [{"role": "heading", "name": "Title", "text": text, "order": order,
            "styles": {"spacing": {"value": "16px", "token": token},
                       "color": {"value": "#fff", "token": None}}}, *extra]  # fmt: skip
    return {"name": name, "sha": "abc", "elements": els, "findings": []}


def put(d: Path, s):
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{s['name']}.style.json").write_text(json.dumps(s))


def test_snapshots_and_style_for(tmp_path):
    put(tmp_path, snap())
    (tmp_path / "bad.style.json").write_text("{")
    assert list(baseline.snapshots(tmp_path)) == ["home-empty"]
    st = baseline.style_for(tmp_path, "home", "empty")
    assert st and "sha" not in st and st["elements"][0]["text"] == "Hi"
    assert baseline.style_for(tmp_path, "home", "full") is None
    boards = baseline.with_styles([{"screen": "home", "state": "empty"}], tmp_path)
    assert boards[0]["style"]["name"] == "home-empty"


def test_write_baseline_is_stable_and_sha_free(tmp_path):
    first = baseline.write_baseline(tmp_path, {"home-empty": snap()})
    text = (tmp_path / first[0]).read_text()
    assert first == [".factory/ui-baseline/home-empty.style.json"] and "abc" not in text
    assert "space-4" in text and "#fff" in text
    baseline.write_baseline(tmp_path, {"home-empty": {**snap(), "sha": "other"}})
    assert (tmp_path / first[0]).read_text() == text


def test_diff(tmp_path):
    baseline.write_baseline(tmp_path, {"home-empty": snap()})
    assert baseline.diff(tmp_path, {"home-empty": snap()}, set()) == []
    new = snap(text="Hello", token="space-8", order=1,
               extra=[{"role": "button", "name": "Go", "order": 2}])  # fmt: skip
    got = baseline.diff(tmp_path, {"home-empty": new}, set())
    assert "home-empty: heading 'Title' text 'Hi' -> 'Hello'" in got
    assert "home-empty: heading 'Title' order 0 -> 1" in got
    assert "home-empty: heading 'Title' spacing space-4 -> space-8" in got
    assert "home-empty: button 'Go' element absent -> added" in got
    assert baseline.diff(tmp_path, {"home-empty": new}, {"home"}) == []  # screen is named
    assert baseline.diff(tmp_path, {"cart-empty": new}, set()) == []  # no baseline yet
    gone = {"name": "home-empty", "elements": []}
    assert "home-empty: heading 'Title' element present -> removed" in baseline.diff(
        tmp_path, {"home-empty": gone}, set()
    )


def test_deviations_validate_record_and_gallery():
    ok = {"board": "b.png", "element": "Title", "property": "color", "expected": "a", "actual": "b"}
    assert baseline.deviation_problems({}) == []
    assert baseline.deviation_problems({"deviations": [ok]}) == []
    assert baseline.deviation_problems({"deviations": "x"})
    assert baseline.deviation_problems({"deviations": [{**ok, "property": "pixels"}]})
    assert baseline.deviation_problems({"deviations": [{"board": "b.png"}]})
    assert baseline.deviations_record({"deviations": []}) is None
    rec = baseline.deviations_record({"deviations": [ok]})
    assert rec and rec["t"] == "deviations"
    proof = {"t": "proof", "boards": [{"board": "b.png", "screen": "home", "state": "empty"}]}
    got = baseline.gallery_deviations([proof, rec])
    assert got == {("home", "empty"): ["Title color: expected a, actual b"]}
    assert baseline.gallery_deviations([]) == {}
