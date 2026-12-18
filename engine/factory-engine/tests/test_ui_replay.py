"""The 360 px replay: a capture records its page path, every distinct path is loaded FRESH in a
session of its own at 360x800 (never the live test session), on the candidate and on the base, and
the ratchet decides per path."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from factory_engine.stepkit import hidden, proof, publish, shots, uicheck, uimeasure, uireplay
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.kit import Kit
from tests.test_hidden_tests import PASSING, store

# a driver that answers like agent-browser, one page state per `--session`; `site` maps a path to
# {"min": the width the page needs, "status": int, "redirect": path, "errors": [...]}; every call
# is logged as [session, command...]
DRIVER = r"""#!{py}
import json, sys
st = json.load(open("{state}"))
a = sys.argv[1:]
session = "live"
if a[:1] == ["--session"]:
    session, a = a[1], a[2:]
st["log"].append([session, *a])
me = st["sessions"].setdefault(session, {{"w": 1280, "path": "/live"}})
def save(): json.dump(st, open("{state}", "w"))
def page():
    p = st["site"].get(me["path"], {{"min": 0, "status": 404}})
    return me["path"] if "redirect" not in p else p["redirect"], p
if a[:2] == ["set", "viewport"]:
    me["w"] = int(a[2])
elif a[:1] == ["open"]:
    me["path"] = "/" + a[1].split("/", 3)[3]
elif a[:2] == ["eval", "--stdin"]:
    js = sys.stdin.read()
    path, p = page()
    if js.startswith("if (!window.axe)"):
        print(json.dumps(json.dumps({{"ready": True}})))
    elif "axe.run" in js:
        print(json.dumps("[]"))
    elif "responseStatus" in js:
        print(json.dumps(json.dumps({{"path": path, "status": p["status"],
                                      "over": me["w"] < p["min"]}})))
    else:
        print(json.dumps(json.dumps({{"width": me["w"], "height": 800, "path": path,
                                      "over": me["w"] < p["min"]}})))
elif a[:1] == ["errors"] and "--json" in a:
    print(json.dumps({{"success": True, "data": {{"errors": page()[1].get("errors", [])}}}}))
elif a[:1] in (["wait"], ["close"], ["errors"]):
    pass
elif a[:1] == ["screenshot"]:
    open(a[1], "wb").write(b"png")
else:
    save(); sys.exit(2)
save()
"""


def driver(tmp: Path, **site: dict[str, Any]) -> str:
    (tmp / "state.json").write_text(json.dumps({"site": site, "sessions": {}, "log": []}))
    f = tmp / "drv"
    f.write_text(DRIVER.format(py=sys.executable, state=tmp / "state.json"))
    f.chmod(f.stat().st_mode | stat.S_IEXEC)
    return str(f)


def calls(tmp: Path) -> list[list[str]]:
    return json.loads((tmp / "state.json").read_text())["log"]


def put(folder: Path, name: str, url: str | None, **kw: Any) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    doc = {"name": name, "url": url, "axe": [], "overflow": {"1280": False}, "exceptions": [], **kw}
    (folder / f"{name}.ui.json").write_text(json.dumps(doc))


def test_a_capture_records_the_page_path_never_the_origin(tmp_path: Path) -> None:
    drv = driver(tmp_path)
    state = json.loads((tmp_path / "state.json").read_text())
    state["sessions"]["live"] = {"w": 1280, "path": "/guestbook?topic=a"}
    state["site"] = {"/guestbook?topic=a": {"min": 0, "status": 200}}
    (tmp_path / "state.json").write_text(json.dumps(state))
    uimeasure.snapshot(tmp_path, "s", tmp_path, drv)
    assert json.loads((tmp_path / "s.ui.json").read_text())["url"] == "/guestbook?topic=a"


def test_every_distinct_path_is_loaded_fresh_at_360_and_768_and_closed(tmp_path: Path) -> None:
    drv = driver(tmp_path, **{"/a": {"min": 500, "status": 200}, "/b": {"min": 300, "status": 200}})
    folder = tmp_path / "shots"
    put(folder, "one", "/a")
    put(folder, "two", "/a")  # the same path as another state: measured once
    put(folder, "three", "/b")
    got = uireplay.replay(tmp_path, folder, "http://127.0.0.1:9", drv, "c0de")
    assert got["/a"]["overflow"] == {"360": True, "768": False}  # /a needs 500 px
    assert got["/b"]["overflow"] == {"360": False, "768": False}
    assert sorted(got) == ["/a", "/b"]
    log = calls(tmp_path)
    assert "live" not in {c[0] for c in log}  # the live session is never touched
    for path in ("/a", "/b"):
        mine = [c for c in log if c[1:] == ["open", f"http://127.0.0.1:9{path}"]]
        assert len(mine) == 2  # once per path and width, each in a session of its own
        for c, width in zip(mine, ("360", "768"), strict=True):
            session = [x for x in log if x[0] == c[0]]
            assert [x[1] for x in session][:2] == ["set", "open"]  # the viewport before the page
            assert session[0][1:] == ["set", "viewport", width, "800"]
            assert session[-1][1] == "close"
    assert json.loads((folder / "mobile.json").read_text())["sha"] == "c0de"


def test_a_404_or_a_redirect_marks_the_path_absent(tmp_path: Path) -> None:
    drv = driver(tmp_path, **{"/gone": {"min": 0, "status": 404},
                              "/old": {"min": 0, "status": 200, "redirect": "/new"},
                              "/here": {"min": 0, "status": 200}})  # fmt: skip
    folder = tmp_path / "shots"
    for n, p in (("g", "/gone"), ("o", "/old"), ("h", "/here")):
        put(folder, n, p)
    got = uireplay.replay(tmp_path, folder, "http://x:1", drv, "s")
    assert {p: m["absent"] for p, m in got.items()} == {"/gone": True, "/old": True, "/here": False}


def test_exceptions_at_load_are_recorded(tmp_path: Path) -> None:
    drv = driver(tmp_path, **{"/a": {"min": 0, "status": 200,
                                     "errors": [{"text": "TypeError: x http://127.0.0.1:5/a"}]}})  # fmt: skip
    put(tmp_path / "f", "s", "/a")
    got = uireplay.replay(tmp_path, tmp_path / "f", "http://127.0.0.1:5", drv, "s")
    assert got["/a"]["exceptions"] == ["TypeError: x <app>/a"]


def test_a_spent_budget_leaves_a_path_unmeasured_and_a_missing_driver_too(tmp_path: Path) -> None:
    drv = driver(tmp_path, **{"/a": {"min": 500, "status": 200}})
    folder = tmp_path / "f"
    put(folder, "s", "/a")
    (folder / uimeasure.LEDGER).write_text(str(uimeasure.TOTAL))
    got = uireplay.replay(tmp_path, folder, "http://x:1", drv, "s")
    assert not uireplay.measured(got["/a"]) and got["/a"]["skipped"] == "measurement budget spent"
    assert not calls(tmp_path)  # no browser was opened
    (folder / uimeasure.LEDGER).unlink()
    (folder / uireplay.MOBILE).unlink()
    got = uireplay.replay(tmp_path, folder, "http://x:1", "/nonexistent-driver", "s")
    assert got["/a"]["overflow"] == {"360": None, "768": None}


def test_a_replay_of_another_commit_is_never_this_commits(tmp_path: Path) -> None:
    drv = driver(tmp_path, **{"/a": {"min": 0, "status": 200}})
    put(tmp_path / "f", "s", "/a")
    uireplay.replay(tmp_path, tmp_path / "f", "http://x:1", drv, "old")
    assert uireplay.load(tmp_path / "f", "new") == {} and "/a" in uireplay.load(
        tmp_path / "f", "old"
    )


def measured(
    over: bool | None,
    absent: bool = False,
    exc: list[str] | None = None,
    tablet: bool | None = False,
) -> dict[str, Any]:
    return {"overflow": {"360": over, "768": tablet if over is not None else None},
            "exceptions": [] if exc is None and over is not None else exc,
            "absent": absent}  # fmt: skip


def test_the_ratchet_fails_only_on_overflow_the_base_does_not_have_for_that_path() -> None:
    pages = {"/a": ["s"]}
    judge = uicheck.judge_mobile
    assert judge({"/a": measured(True)}, {"/a": measured(False)}, pages)[0] == [
        "UI page /a (states s): new horizontal overflow at 360 px on a fresh load"
    ]
    assert judge({"/a": measured(True)}, {"/a": measured(True)}, pages) == ([], [])  # base had it
    assert judge({"/a": measured(False)}, {"/a": measured(False)}, pages) == ([], [])
    failures, reported = judge({"/a": measured(True)}, {"/a": measured(None)}, pages)
    assert not failures and "flagged for sampling" in reported[0]  # the base could not be measured
    assert judge({"/a": measured(False, exc=["Error: new"])},
                 {"/a": measured(False, exc=["Error: old"])}, pages)[0] == [
        "UI page /a (states s): new uncaught exception on load: Error: new"
    ]  # fmt: skip


def test_a_path_the_base_lacks_is_a_new_screen_and_fails_on_overflow() -> None:
    pages = {"/n": ["x", "y"]}
    want = ["UI page /n (states x, y): horizontal overflow at 360 px on a fresh load"]
    assert uicheck.judge_mobile({"/n": measured(True)}, {}, pages)[0] == want
    assert (
        uicheck.judge_mobile({"/n": measured(True)}, {"/n": measured(False, True)}, pages)[0]
        == want
    )
    assert uicheck.judge_mobile({"/n": measured(False)}, {}, pages) == ([], [])
    failures, reported = uicheck.judge_mobile(
        {"/n": measured(True)}, {}, pages, base_complete=False
    )
    assert not failures and "not known whether this page is new" in reported[0]


def test_an_unmeasurable_path_is_flagged_and_never_blocks() -> None:
    skipped = {
        "overflow": {"360": None, "768": None},
        "exceptions": None,
        "absent": False,
        "skipped": "measurement budget spent",
    }
    assert uicheck.judge_mobile({"/a": skipped}, {}, {"/a": ["s"]}) == (
        [], ["UI page /a (states s): not measured at 360/768 px (measurement budget spent); "
             "flagged for sampling"])  # fmt: skip
    failures, reported = uicheck.judge_mobile({}, {}, {"/a": ["s"]})  # the app never started
    assert not failures and "the driver gave no measurement" in reported[0]


def kit_at(tmp_path: Path) -> Kit:
    return Kit(cwd=tmp_path, shell=None, change=FakeChange(code="c0de"))  # type: ignore[arg-type]


def test_the_step_replays_the_candidate_and_ratchets_against_the_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_engine.stepkit import app

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    drv = driver(tmp_path, **{"/a": {"min": 500, "status": 200}, "/n": {"min": 400, "status": 200}})
    monkeypatch.setattr(proof, "drivers", lambda cwd: (drv,))
    started: list[str] = []
    monkeypatch.setattr(app, "begin", lambda ins, cwd: started.append("begin")
                        or {"app": {"url": "http://127.0.0.1:7/health", "port": 7}})  # fmt: skip
    monkeypatch.setattr(app, "end", lambda ins, cwd: started.append("end"))
    cand = proof.evidence_dir(tmp_path, "x") / "shots" / shots.key("c0de")
    put(cand, "s", "/a", sha="c0de")
    put(cand, "n", "/n", sha="c0de")
    base = uicheck.base_dir(tmp_path, "x")
    put(base, "s", "/a")
    uireplay_base = {"/a": measured(False)}
    (base / uireplay.MOBILE).write_text(json.dumps({"sha": "b4se", "paths": uireplay_base}))
    uicheck.write_manifest(base, "b4se", True, {"test-1": "ok"})
    out = uicheck.run_check({"inputs": {"change": {"slug": "x"}}}, kit_at(tmp_path))["output"]
    assert started == ["begin", "end"] and out["status"] == "failed" and out["pages"] == 2
    assert out["failures"] == [
        "UI page /a (states s): new horizontal overflow at 360 px on a fresh load",
        "UI page /n (states n): horizontal overflow at 360 px on a fresh load",
    ]
    assert uireplay.load(cand, "c0de")["/a"]["overflow"]["360"] is True  # for the PR table


def test_a_candidate_that_has_no_app_flags_its_pages_and_never_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_engine.stepkit import app

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(app, "begin", lambda ins, cwd: {"appError": "no start"})
    monkeypatch.setattr(app, "end", lambda ins, cwd: None)
    put(proof.evidence_dir(tmp_path, "x") / "shots" / shots.key("c0de"), "s", "/a", sha="c0de")
    out = uicheck.run_check({"inputs": {"change": {"slug": "x"}}}, kit_at(tmp_path))["output"]
    assert out["status"] == "clean" and out["flagged"][0].startswith(
        "UI page /a (states s): not measured"
    )


def test_the_base_run_replays_the_paths_its_own_captures_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_engine.stepkit import app

    drv = driver(
        tmp_path, **{"/a": {"min": 500, "status": 200}, "/gone": {"min": 0, "status": 404}}
    )
    monkeypatch.setattr(proof, "drivers", lambda cwd: (drv,))
    monkeypatch.setattr(
        app, "begin", lambda ins, cwd: {"app": {"url": "http://127.0.0.1:8/h", "port": 8}}
    )
    monkeypatch.setattr(app, "end", lambda ins, cwd: None)
    shot = tmp_path / "base"
    shot.mkdir()
    (shot / uireplay.MOBILE).write_text(json.dumps({"sha": "old", "paths": {"/stale": {}}}))

    def drive(todo: Any, env: Any, cwd: Any, *_: Any) -> list[dict[str, Any]]:
        put(shot, "s", "/a")  # what the base tests' FACTORY_SHOT calls leave
        put(shot, "g", "/gone")
        return []

    monkeypatch.setattr(hidden, "_drive", drive)
    hidden.broken_at_base(store(tmp_path, PASSING), {"start": "x"}, tmp_path, shot_dir=shot)
    seen = uireplay.load(shot)
    assert sorted(seen) == ["/a", "/gone"]  # the earlier base run's paths are gone
    assert seen["/a"]["overflow"]["360"] is True and seen["/gone"]["absent"] is True


def test_the_pr_table_has_a_360_768_px_fresh_load_column() -> None:
    mobile = {"/a": measured(True), "/b": measured(False), "/d": measured(False, tablet=True)}
    rows = publish.ui_lines({"s": {"url": "/a", "axe": [], "overflow": {"1280": False}, "exceptions": []},
                             "t": {"url": "/b", "axe": [], "overflow": {"1280": False}, "exceptions": []},
                             "u": {"url": "/c", "axe": [], "overflow": {"1280": False}, "exceptions": []},
                             "v": {"url": "/d", "axe": [], "overflow": {"1280": False}, "exceptions": []}},
                            mobile)  # fmt: skip
    assert (
        rows[0] == "| State | Axe violations | Overflow | Exceptions | 360 / 768 px (fresh load) |"
    )
    assert [r.rsplit("|", 2)[1].strip() for r in rows[2:]] == [
        "overflow 360 px", "none", "?", "overflow 768 px"]  # fmt: skip


def _base_with_a(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **site: dict[str, Any]
) -> list[Any]:
    from factory_engine.stepkit import app

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(proof, "drivers", lambda cwd: (driver(tmp_path, **site),))
    where: list[Any] = []
    monkeypatch.setattr(app, "begin", lambda ins, cwd: where.append(("begin", cwd, ins.get("milestone", {}).get("id")))
                        or {"app": {"url": "http://127.0.0.1:7/health", "port": 7}})  # fmt: skip
    monkeypatch.setattr(app, "end", lambda ins, cwd: where.append(("end", cwd)))
    base_root = tmp_path / "main"
    base_root.mkdir()
    monkeypatch.setattr(uicheck, "base_root", lambda cwd, sha: base_root if sha == "b4se" else None)
    cand = proof.evidence_dir(tmp_path, "x") / "shots" / shots.key("c0de")
    put(cand, "s", "/a", sha="c0de")
    put(cand, "n", "/n", sha="c0de")  # no base test opened /n
    base = uicheck.base_dir(tmp_path, "x")
    put(base, "s", "/a")
    (base / uireplay.MOBILE).write_text(
        json.dumps({"sha": "b4se", "paths": {"/a": measured(False)}})
    )
    uicheck.write_manifest(base, "b4se", True, {"test-1": "ok"})
    return where


def test_a_page_the_base_has_but_no_base_test_opened_is_not_new(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    where = _base_with_a(tmp_path, monkeypatch, **{"/a": {"min": 0, "status": 200},
                                                   "/n": {"min": 500, "status": 200}})  # fmt: skip
    out = uicheck.run_check({"inputs": {"change": {"slug": "x"}}}, kit_at(tmp_path))["output"]
    assert out["status"] == "clean" and out["failures"] == []  # the base overflows there too
    assert [w[0] for w in where] == ["begin", "end", "begin", "end"]
    assert (
        where[2][1] == tmp_path / "main" and where[2][2] == "base"
    )  # the base app, in the main checkout
    base = uireplay.load(uicheck.base_dir(tmp_path, "x"))
    assert (
        base["/n"]["overflow"]["360"] is True and base["/a"]["overflow"]["360"] is False
    )  # /a not measured twice


def test_a_page_the_base_answers_404_for_is_still_new(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # the same fake app answers both runs: /n is a 404 there, so the base does not have it
    _base_with_a(tmp_path, monkeypatch, **{"/a": {"min": 0, "status": 200},
                                           "/n": {"min": 500, "status": 404}})  # fmt: skip
    out = uicheck.run_check({"inputs": {"change": {"slug": "x"}}}, kit_at(tmp_path))["output"]
    assert uireplay.load(uicheck.base_dir(tmp_path, "x"))["/n"]["absent"] is True
    assert out["failures"] == [
        "UI page /n (states n): horizontal overflow at 360 px on a fresh load"
    ]


def test_the_base_app_is_not_started_when_every_page_was_measured_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    where = _base_with_a(tmp_path, monkeypatch, **{"/a": {"min": 0, "status": 200}})
    base = uicheck.base_dir(tmp_path, "x")
    (base / "mobile.json").write_text(json.dumps({"sha": "b4se", "paths": {
        "/a": measured(False), "/n": measured(False)}}))  # fmt: skip
    uicheck.run_check({"inputs": {"change": {"slug": "x"}}}, kit_at(tmp_path))
    assert [w[0] for w in where] == ["begin", "end"]  # the candidate's alone


def test_the_base_checkout_is_the_main_one_and_only_while_it_is_at_the_base_commit(
    tmp_path: Path,
) -> None:
    import subprocess

    def git(*a: str, cwd: Path = tmp_path / "main") -> str:
        return subprocess.run(["git", "-C", str(cwd), *a], capture_output=True, text=True,
                              check=True).stdout.strip()  # fmt: skip

    (tmp_path / "main").mkdir()
    git("init", "-q")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "base")
    sha = git("rev-parse", "HEAD")
    git("worktree", "add", "-q", str(tmp_path / "wt"))
    assert uicheck.base_root(tmp_path / "wt", sha) == (tmp_path / "main").resolve()
    assert (
        uicheck.base_root(tmp_path / "wt", "0" * 40) is None
        and uicheck.base_root(tmp_path, sha) is None
    )


def test_a_2_4_0_mobile_file_reads_as_the_360_px_and_768_is_not_known_there(tmp_path: Path) -> None:
    (tmp_path / "mobile.json").write_text(json.dumps({"sha": "s", "paths": {
        "/a": {"overflow": False, "exceptions": [], "absent": False},
        "/b": {"overflow": None, "exceptions": None, "absent": False}}}))  # fmt: skip
    got = uireplay.load(tmp_path, "s")
    assert got["/a"]["overflow"] == {"360": False} and uireplay.measured(got["/a"])
    assert not uireplay.measured(got["/b"])
    now = measured(True, tablet=True)
    failures, reported = uicheck.judge_mobile({"/a": now}, got, {"/a": ["s"]})
    assert failures == ["UI page /a (states s): new horizontal overflow at 360 px on a fresh load"]
    assert "overflows at 768 px, the base was not measured there" in reported[0]


def test_the_768_px_ratchet_is_per_width() -> None:
    pages = {"/a": ["s"]}
    judge = uicheck.judge_mobile
    got = judge({"/a": measured(False, tablet=True)}, {"/a": measured(False)}, pages)
    assert got[0] == ["UI page /a (states s): new horizontal overflow at 768 px on a fresh load"]
    assert judge({"/a": measured(False, tablet=True)}, {"/a": measured(False, tablet=True)},
                 pages) == ([], [])  # fmt: skip
    new = judge({"/n": measured(True, tablet=True)}, {}, {"/n": ["x"]})[0]
    assert [f.split(": ")[1] for f in new] == [
        "horizontal overflow at 360 px on a fresh load",
        "horizontal overflow at 768 px on a fresh load",
    ]


# ---- review findings of 2.5.0 (Codex) ----


def test_a_path_with_one_width_missing_is_not_clean_not_cached_and_shows_a_question_mark(
    tmp_path: Path,
) -> None:
    half = {"overflow": {"360": False, "768": None}, "exceptions": [], "absent": False}
    assert uicheck.judge_mobile({"/a": half}, {"/a": measured(False)}, {"/a": ["s"]}) == (
        [], ["UI page /a (states s): not measured at 768 px; flagged for sampling"])  # fmt: skip
    rows = publish.ui_lines({"s": {"url": "/a", "axe": [], "overflow": {}, "exceptions": []}},
                            {"/a": half})  # fmt: skip
    assert rows[2].endswith("| ? at 768 px |")
    drv = driver(tmp_path, **{"/a": {"min": 500, "status": 200}})
    folder = tmp_path / "f"
    put(folder, "s", "/a")
    (folder / "mobile.json").write_text(
        json.dumps(
            {
                "sha": "c0de",
                "paths": {"/a": {"overflow": {"360": False}, "exceptions": [], "absent": False}},
            }
        )
    )  # a 2.4.0 file: 360 only
    got = uireplay.replay(tmp_path, folder, "http://x:1", drv, "c0de")
    assert got["/a"]["overflow"] == {"360": True, "768": False}  # measured again, both widths


def test_a_redirect_at_one_width_does_not_hide_a_new_overflow_at_the_other(tmp_path: Path) -> None:
    drv = driver(tmp_path, **{"/a": {"min": 0, "status": 200}})
    put(tmp_path / "f", "s", "/a")
    base = {"overflow": {"360": None, "768": True}, "exceptions": [], "absent": True,
            "absent_at": {"360": True, "768": False}}  # fmt: skip
    now = {"overflow": {"360": False, "768": True}, "exceptions": [], "absent": False}
    assert uicheck.judge_mobile({"/a": now}, {"/a": base}, {"/a": ["s"]}) == ([], [])
    new360 = {**now, "overflow": {"360": True, "768": True}}  # a page at 360 the base never had
    failures, _ = uicheck.judge_mobile({"/a": new360}, {"/a": base}, {"/a": ["s"]})
    assert failures == ["UI page /a (states s): horizontal overflow at 360 px on a fresh load"]
    seen = uireplay.measure_path(drv, tmp_path, "http://x:1", "/a")
    assert seen["absent_at"] == {"360": False, "768": False}  # stored per width


def test_an_exception_seen_only_at_768_is_kept(tmp_path: Path) -> None:
    drv = driver(tmp_path, **{"/a": {"min": 0, "status": 200, "errors": [{"text": "Error: x"}]}})
    assert uireplay.measure_path(drv, tmp_path, "http://x:1", "/a")["exceptions"] == ["Error: x"]
    state = json.loads((tmp_path / "state.json").read_text())
    assert state["log"]  # both widths were opened, one session each


def test_a_legacy_360_only_base_does_not_make_an_old_768_exception_new(tmp_path: Path) -> None:
    now = {"overflow": {"360": False, "768": False}, "exceptions": ["Error: old at 768"],
           "absent": False}  # fmt: skip
    base = {"overflow": {"360": False}, "exceptions": [], "absent": False}  # 2.4.0: 360 only
    failures, reported = uicheck.judge_mobile({"/a": now}, {"/a": base}, {"/a": ["s"]})
    assert failures == [] and "not measured at every width" in reported[-1]
    full = {"overflow": {"360": False, "768": False}, "exceptions": [], "absent": False}
    assert uicheck.judge_mobile({"/a": now}, {"/a": full}, {"/a": ["s"]})[0] == [
        "UI page /a (states s): new uncaught exception on load: Error: old at 768"]  # fmt: skip


def test_a_retry_with_the_budget_spent_keeps_the_width_that_was_measured(tmp_path: Path) -> None:
    drv = driver(tmp_path, **{"/a": {"min": 500, "status": 200}})
    folder = tmp_path / "f"
    put(folder, "s", "/a")
    (folder / "mobile.json").write_text(json.dumps({"sha": "c0de", "paths": {"/a": {
        "overflow": {"360": True, "768": None}, "exceptions": [], "absent": False}}}))  # fmt: skip
    (folder / uimeasure.LEDGER).write_text(str(uimeasure.TOTAL))
    got = uireplay.replay(tmp_path, folder, "http://x:1", drv, "c0de")
    assert got["/a"]["overflow"] == {"360": True, "768": None} and got["/a"]["skipped"]
