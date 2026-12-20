"""r3: the UX verifier saw the Panel's sliders at 0 px and no app shell, called both "already so
before this change", and ran on one milestone of thirteen. Code now keeps its verdict honest: a row
about a file this run added is a FAIL, boards that cannot render are named, and the mounted page is
measured whatever the verifier answered."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest

from factory_engine.stepkit import boards, proof, review
from factory_engine.stepkit.fake import FakeChange, FakeShell
from tests.test_stepkit import doc, kit

PASS = {"check": "states", "verdict": "PASS", "evidence": "ok"}
SHELL = {"check": "design-fidelity", "screen": "App shell", "verdict": "OUT-OF-SCOPE",
         "file": "src/app/App.tsx", "evidence": "App.tsx skips AppFrame/AppHeader; unchanged since M12"}  # fmt: skip


def test_an_out_of_scope_row_about_a_file_this_run_added_is_a_fail(tmp_path: Path) -> None:
    new = FakeShell({"git cat-file": (1, "")})  # the plan's base has no such file
    res = review.ux_eval(doc({"checks": [PASS, SHELL]}), kit(FakeChange(), new, tmp_path))
    assert res["outcome"] == "findings" and "src/app/App.tsx" in res["log"]
    assert "items" not in res or not res["items"]  # not an owner item: a builder gets it
    assert any(c[:3] == ["git", "cat-file", "-e"] and c[3].endswith(":src/app/App.tsx")
               for c in new.calls)  # fmt: skip
    # the file was on the base: it really was already so, and stays the owner's
    old = review.ux_eval(doc({"checks": [PASS, SHELL]}), kit(FakeChange(), FakeShell(), tmp_path))
    assert old["outcome"] == "passed" and len(old["items"]) == 1


def board(tmp: Path, with_support: bool) -> None:
    (tmp / "docs/design").mkdir(parents=True)
    (tmp / "docs/design/Main.dc.html").write_text(
        '<html><body><div>{{name}}</div><script src="./support.js"></script></body></html>'
    )
    if with_support:
        (tmp / "docs/design/support.js").write_text("")
    (tmp / "changes/chg").mkdir(parents=True)
    (tmp / "changes/chg/delta.md").write_text(
        "| board | screen |\n| docs/design/Main.dc.html | Main |\n"
    )


def test_boards_that_cannot_render_block_the_design_fidelity_pass(tmp_path: Path) -> None:
    board(tmp_path, with_support=False)
    (bad,) = boards.problems(tmp_path, boards.board_files(tmp_path, "chg"))
    assert "docs/design/Main.dc.html" in bad and "./support.js" in bad and "1 `{{...}}`" in bad
    fidelity = {"check": "design-fidelity", "verdict": "PASS", "evidence": "matches"}
    res = review.ux_eval(doc({"checks": [PASS, fidelity]}, change={"slug": "chg"}),
                         kit(FakeChange(), tmp=tmp_path))  # fmt: skip
    assert res["outcome"] == "environment"  # never a pass
    reasons = " ".join(i["reason"] for i in res["items"])
    assert "design boards cannot render" in reasons and "was PASS: matches" in reasons
    board_row = [i for i in res["items"] if "design-boards" in i["reason"]]
    assert len(board_row) == 1


def test_boards_with_their_runtime_are_compared_normally(tmp_path: Path) -> None:
    board(tmp_path, with_support=True)
    assert boards.problems(tmp_path, boards.board_files(tmp_path, "chg")) == []
    res = review.ux_eval(doc({"checks": [PASS]}, change={"slug": "chg"}),
                         kit(FakeChange(), tmp=tmp_path))  # fmt: skip
    assert res["outcome"] == "passed"


DRIVER = """#!{py}
import json, sys
a = sys.argv[1:]
if a[:1] == ["--session"]:
    a = a[2:]
if a[:2] == ["eval", "--stdin"]:
    sys.stdin.read()
    print(json.dumps(json.dumps({"collapsed": @COLLAPSED@})))
elif a[:1] == ["errors"] and "--json" in a:
    print(json.dumps({"success": True, "data": {"errors": []}}))
"""


def mounted(tmp: Path, monkeypatch: pytest.MonkeyPatch, collapsed: list[str]) -> None:
    f = tmp / "drv"
    f.write_text(
        DRIVER.replace("{py}", sys.executable).replace("@COLLAPSED@", json.dumps(collapsed))
    )
    f.chmod(f.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(proof, "drivers", lambda cwd: (str(f),))
    state = tmp / "changes/chg/evidence/M1/app.json"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({"pid": 0, "url": "http://127.0.0.1:4317/"}))


def test_the_mounted_page_is_measured_whatever_the_verifier_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mounted(tmp_path, monkeypatch, ["section[Oscillator] 1280x0", "header 0x0"])
    res = review.ux_eval(doc({"checks": [PASS]}, change={"slug": "chg"}),
                         kit(FakeChange(), tmp=tmp_path))  # fmt: skip
    assert res["outcome"] == "findings"
    assert (
        "layout: at http://127.0.0.1:4317/, rendered with no size: section[Oscillator]"
        in res["log"]
    )
    assert not (tmp_path / "changes/chg/evidence/M1/app.json").exists()  # the app is stopped after


def test_a_page_that_is_whole_passes_and_an_unreachable_one_decides_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mounted(tmp_path, monkeypatch, [])
    ok = review.ux_eval(doc({"checks": [PASS]}, change={"slug": "chg"}),
                        kit(FakeChange(), tmp=tmp_path))  # fmt: skip
    assert ok["outcome"] == "passed"
    monkeypatch.setattr(proof, "drivers", lambda cwd: ("/nonexistent/driver",))
    mounted_state = tmp_path / "changes/chg/evidence/M1/app.json"
    mounted_state.parent.mkdir(parents=True, exist_ok=True)
    mounted_state.write_text(json.dumps({"pid": 0, "url": "http://127.0.0.1:1/"}))
    again = review.ux_eval(doc({"checks": [PASS]}, change={"slug": "chg"}),
                           kit(FakeChange(), tmp=tmp_path))  # fmt: skip
    assert again["outcome"] == "passed"
