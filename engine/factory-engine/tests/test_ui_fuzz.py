"""`factory fuzz --ui` (2.5.0): Bombadil as code. Its subprocess and trace are faked; what is
checked is what code decides: the fingerprint, the NEW / PRE-EXISTING / FIXED buckets, the issue
dedupe, and that a tool failure is `invalid`, never `clean`."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from factory_engine.cli_verify import cmd_fuzz
from factory_engine.stepkit import bombadil, sandcastle, uifuzz
from factory_engine.stepkit.bombadil import Bombadil, BombadilError
from factory_engine.trackers import FakeTracker
from factory_engine.trackers.port import TrackerError

# ---- the trace of `bombadil trace <file> --json` ----


def state(
    index: int, url: str, *violations: tuple[str, str, list[dict[str, Any]]]
) -> dict[str, Any]:
    return {"index": index, "metadata": {"action": None, "state": {"url": url}, "violations": [
        {"name": n, "violation": {"Always": {"violation": {"False": {
            "time": 1, "condition": cond, "snapshots": snaps}}}}}
        for n, cond, snaps in violations]}}  # fmt: skip


def snap(name: str, value: Any) -> dict[str, Any]:
    return {"index": 0, "name": name, "value": value, "time": 1}


OVER = ("noHorizontalOverflow", "() => (overflow.current ?? 0) <= 1")
EXC = ("noUncaughtExceptions", "() => uncaughtExceptions.current.every(...)")


def over_state(i: int, url: str = "http://127.0.0.1:5001/a?x=1", px: int = 984) -> dict[str, Any]:
    return state(i, url, (*OVER[:1], OVER[1], [snap("overflow", px)]))


# ---- fingerprint, severity, grouping ----


def test_a_fingerprint_drops_digits_hex_ids_timestamps_and_the_origin() -> None:
    a = sandcastle.fingerprint("noUncaughtExceptions", "/item/12", "Uncaught Error: x 12345 at "
                               "2026-12-16T10:00:00Z http://127.0.0.1:5001/a.js:8:7")  # fmt: skip
    b = sandcastle.fingerprint("noUncaughtExceptions", "/item/99", "Uncaught Error: x 987 at "
                               "2027-01-02T01:02:03.123Z http://127.0.0.1:6002/a.js:9:1")  # fmt: skip
    assert a == b
    assert a != sandcastle.fingerprint("noUncaughtExceptions", "/other", "Uncaught Error: x")
    assert a != sandcastle.fingerprint("noHorizontalOverflow", "/item/12", "Uncaught Error: x")
    assert sandcastle.fingerprint("p", "/a?x=1", "m") == sandcastle.fingerprint("p", "/a", "m")
    assert sandcastle.normalise("deadbeef12 id 7") == "id"


def test_the_trace_rows_become_findings_with_the_path_without_query_or_origin() -> None:
    rows = bombadil.violations([over_state(3), state(4, "http://x/ok"), over_state(9, px=990)])
    assert [(r["property"], r["path"], r["index"]) for r in rows] == [
        ("noHorizontalOverflow", "/a", 3), ("noHorizontalOverflow", "/a", 9)]  # fmt: skip
    assert rows[0]["detail"] == "overflow = 984" and rows[0]["condition"] == OVER[1]


def test_one_bug_seen_many_times_is_one_item_with_a_count_and_the_first_action() -> None:
    found = sandcastle.from_trace(bombadil.violations([over_state(9, px=900), over_state(3, px=901),
                                                       over_state(5, px=902)]), "run-0.bin")  # fmt: skip
    (item,) = sandcastle.group(found)
    assert (
        item["count"] == 3 and item["first_seen_action_index"] == 3 and item["trace"] == "run-0.bin"
    )
    assert item["severity"] == "low" and item["title"] == "noHorizontalOverflow on /a"


@pytest.mark.parametrize("prop, detail, want", [
    ("noUncaughtExceptions", "", "high"),
    ("noHttpErrorCodes", "responseStatus = 503", "high"),
    ("noHttpErrorCodes", "responseStatus = 404", "medium"),
    ("noUnhandledPromiseRejections", "", "medium"),
    ("noHorizontalOverflow", "overflow = 3", "low"),
])  # fmt: skip
def test_severity(prop: str, detail: str, want: str) -> None:
    assert sandcastle.severity(prop, detail) == want


# ---- buckets ----


def item(prop: str, path: str, msg: str = "m", source: str = "ui") -> dict[str, Any]:
    (got,) = sandcastle.group([{"property": prop, "path": path, "condition": msg, "detail": "",
                                "source": source}])  # fmt: skip
    return got


def test_buckets_new_pre_existing_and_fixed() -> None:
    a, b = item("noUncaughtExceptions", "/a"), item("noHorizontalOverflow", "/b")
    history: dict[str, dict[str, Any]] = {}
    first = sandcastle.update(history, [a, b], "s1", "2026-12-01", {"ui"})
    assert [i["fingerprint"] for i in first["new"]] == [a["fingerprint"], b["fingerprint"]]
    for h in history.values():
        h["pending"] = False  # filed: the tracker confirmed an issue
    second = sandcastle.update(history, [a], "s2", "2026-12-08", {"ui"})
    assert [i["fingerprint"] for i in second["pre-existing"]] == [a["fingerprint"]]
    assert [i["fingerprint"] for i in second["fixed"]] == [b["fingerprint"]] and not second["new"]
    assert history[a["fingerprint"]]["first_seen"]["sha"] == "s1"
    assert history[a["fingerprint"]]["last_seen"]["sha"] == "s2"
    assert history[b["fingerprint"]]["status"] == "fixed"
    third = sandcastle.update(history, [a, b], "s3", "2026-12-15", {"ui"})
    assert [i["fingerprint"] for i in third["new"]] == [b["fingerprint"]]  # fixed and back: new
    assert history[b["fingerprint"]]["first_seen"]["sha"] == "s1"  # the first discovery stays
    assert [i["fingerprint"] for i in third["pre-existing"]] == [a["fingerprint"]]


def test_a_bug_the_base_run_also_has_is_pre_existing_not_new() -> None:
    a, b = item("noUncaughtExceptions", "/a"), item("noHorizontalOverflow", "/b")
    got = sandcastle.update({}, [a, b], "s", "d", {"ui"}, base={a["fingerprint"]})
    assert [i["fingerprint"] for i in got["pre-existing"]] == [a["fingerprint"]]
    assert [i["fingerprint"] for i in got["new"]] == [b["fingerprint"]]


def test_a_source_that_did_not_run_keeps_its_findings_open() -> None:
    ag = item("agent:x", "", "broken", "agent")
    history: dict[str, dict[str, Any]] = {}
    sandcastle.update(history, [ag], "s1", "d", {"agent"})
    got = sandcastle.update(history, [], "s2", "d", {"ui"})  # only the UI fuzz ran
    assert not got["fixed"] and history[ag["fingerprint"]]["status"] == "open"


def test_the_report_lists_counts_then_new_first_worst_first() -> None:
    low, high = item("noHorizontalOverflow", "/b"), item("noUncaughtExceptions", "/a")
    old = {"fingerprint": "f00", "title": "gone", "severity": "medium", "count": 0}
    text = sandcastle.report(
        {"ref": "v1", "sha": "a" * 40, "minutes": 5, "urls": ["/", "/a"]},
        {"new": [low, high], "pre-existing": [], "fixed": [old]}, ["/c: exit 1"],
    )  # fmt: skip
    assert text.index("## NEW (2)") < text.index("## PRE-EXISTING (0)") < text.index("## FIXED (1)")
    assert text.index("noUncaughtExceptions on /a") < text.index("noHorizontalOverflow on /b")
    assert "| NEW | 1 | 0 | 1 | 2 |" in text and "- /c: exit 1" in text and "/, /a" in text


# ---- issue dedupe ----


def test_an_issue_is_filed_once_per_fingerprint_while_it_is_open() -> None:
    t, a = FakeTracker(), item("noUncaughtExceptions", "/a")
    history = {a["fingerprint"]: {"issue": None}}

    def body(i: dict[str, Any]) -> str:
        return f"x\n{sandcastle.LINE} {i['fingerprint']}\n"

    def title(i: dict[str, Any]) -> str:
        return i["title"]

    filed, _ = sandcastle.file_issues(t, history, [a], body, title)
    assert len(filed) == 1 and len(t._rows) == 1  # noqa: SLF001
    assert sandcastle.file_issues(t, history, [a], body, title)[0] == []  # still open: no 2nd
    t.close(history[a["fingerprint"]]["issue"])
    assert len(sandcastle.file_issues(t, history, [a], body, title)[0]) == 1  # closed: filed again
    t._rows["2"].body = "no fingerprint line"  # noqa: SLF001
    assert len(sandcastle.file_issues(t, history, [a], body, title)[0]) == 1  # not our issue


# ---- the installer ----


def test_the_binary_is_downloaded_verified_cached_and_a_wrong_sha_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blob = b"#!/bin/sh\necho bombadil\n"
    monkeypatch.setattr(
        bombadil, "asset", lambda: ("bombadil-test", hashlib.sha256(blob).hexdigest())
    )
    calls: list[str] = []

    def fetch(url: str, dest: Path) -> None:
        calls.append(url)
        dest.write_bytes(blob)

    got = bombadil.ensure(tmp_path, fetch)
    assert (
        got == tmp_path / "bombadil-test"
        and got.read_bytes() == blob
        and got.stat().st_mode & 0o100
    )
    assert calls == [
        "https://github.com/antithesishq/bombadil/releases/download/v0.8.1/bombadil-test"
    ]
    assert bombadil.ensure(tmp_path, fetch) == got and len(calls) == 1  # reused, not fetched
    got.write_bytes(b"tampered")
    assert bombadil.ensure(tmp_path, fetch) == got and got.read_bytes() == blob  # fetched again
    with pytest.raises(BombadilError, match="pinned"):
        bombadil.ensure(tmp_path / "bad", lambda u, d: d.write_bytes(b"other"))
    assert not list((tmp_path / "bad").iterdir())  # nothing half-installed is kept


def test_every_pinned_release_asset_has_a_sha_and_the_version_is_the_trialled_one() -> None:
    assert bombadil.VERSION == "0.8.1"
    assert all(len(sha) == 64 for _, sha in bombadil.ASSETS.values())
    assert "@antithesishq/bombadil" in bombadil.SPEC.read_text()
    spec = bombadil.SPEC.read_text()
    assert "noHorizontalOverflow" in spec and "noConsoleErrors" not in spec.replace(
        "minus `noConsoleErrors`", ""
    )


def test_the_command_line_and_the_trace_are_read_the_way_bombadil_prints_them(
    tmp_path: Path,
) -> None:
    seen: list[list[str]] = []

    def run(argv: list[str], **kw: Any) -> Any:
        seen.append(argv)
        if argv[1] == "trace":
            lines = "\n".join(json.dumps(s) for s in [over_state(1)])
            return SimpleNamespace(returncode=0, stdout=lines + "\n", stderr="")
        return SimpleNamespace(returncode=2, stdout="out", stderr="err")

    out = tmp_path / "run.bin"
    bomb = Bombadil(Path("/bin/bombadil"), run)
    assert bomb.trace(out) is None  # no file, no trace
    assert bomb.test("http://h/a", out, 20) == (2, "outerr")
    argv = seen[0]
    assert argv[:4] == ["/bin/bombadil", "browser", "test", "http://h/a"] and "--headless" in argv
    assert argv[argv.index("--width") + 1] == "1440"
    bomb.test("http://h/a", out, 20, width=360)
    assert seen[1][seen[1].index("--width") + 1] == "360"
    assert argv[argv.index("--time-limit") + 1] == "20s" and argv[4].endswith("spec.ts")
    out.write_bytes(b"x")
    (state0,) = bomb.trace(out) or [None]
    assert state0 and state0["index"] == 1


# ---- the verdict: code decides from the trace ----


class FakeBomb:
    """exit code and trace per URL path; `trace` None is a missing trace."""

    def __init__(self, **per_path: tuple[int, list[dict[str, Any]] | None]) -> None:
        self.per, self.urls, self.specs, self.widths = per_path, [], [], []

    def test(self, url: str, out: Path, seconds: int, spec: Path, width: int) -> tuple[int, str]:
        self.urls.append(url)
        self.widths.append(width)
        self.specs.append(spec)
        return self.per[url.split("5001")[1]][0], "tail text"

    def trace(self, out: Path) -> list[dict[str, Any]] | None:
        n = len(self.urls) - 1
        return self.per[self.urls[n].split("5001")[1]][1]


def run_ui(tmp_path: Path, bomb: FakeBomb, paths: list[str]) -> uifuzz.UiResult:
    (tmp_path / ".factory").mkdir(exist_ok=True)
    (tmp_path / ".factory" / "factory.yaml").write_text(
        "ui:\n  fuzz:\n    paths: " + json.dumps(paths) + "\n"
    )

    @contextmanager
    def served(*a: Any) -> Iterator[str]:
        yield "http://127.0.0.1:5001"

    return uifuzz.run(tmp_path, tmp_path, 1, tmp_path / "out", bomb, served)  # type: ignore[arg-type]


def test_violations_in_the_trace_count_even_when_the_exit_code_was_zero(tmp_path: Path) -> None:
    res = run_ui(tmp_path, FakeBomb(**{"/": (0, [over_state(2)])}), [])
    assert res.status == "findings" and res.findings[0]["property"] == "noHorizontalOverflow"


def test_a_clean_trace_with_exit_zero_is_clean(tmp_path: Path) -> None:
    res = run_ui(tmp_path, FakeBomb(**{"/": (0, [state(0, "http://x/")])}), [])
    assert (res.status, res.findings, res.notes) == ("clean", [], [])


def test_exit_one_and_a_missing_trace_are_invalid_never_clean(tmp_path: Path) -> None:
    errored = run_ui(tmp_path, FakeBomb(**{"/": (1, [state(0, "http://x/")])}), [])
    assert errored.status == "invalid" and "exit 1" in errored.notes[0]
    missing = run_ui(tmp_path, FakeBomb(**{"/": (0, None)}), [])
    assert missing.status == "invalid" and "no readable trace" in missing.notes[0]
    odd = run_ui(tmp_path, FakeBomb(**{"/": (2, [state(0, "http://x/")])}), [])
    assert odd.status == "invalid" and "no violation in the trace" in odd.notes[0]


def test_an_errored_run_keeps_the_violations_it_saw_and_says_it_is_not_trusted(
    tmp_path: Path,
) -> None:
    res = run_ui(tmp_path, FakeBomb(**{"/": (1, [over_state(2)])}), [])
    assert res.status == "invalid" and len(res.findings) == 2  # failure wins; one per width kept
    assert "not trusted" in res.notes[0]


def test_each_start_url_gets_its_own_run_and_its_share_of_the_minutes(tmp_path: Path) -> None:
    bomb = FakeBomb(**{"/a": (0, []), "/b": (0, [])})
    res = run_ui(tmp_path, bomb, ["/b", "/a", "relative", "/a"])
    assert res.urls == ["/b", "/a"]  # the named paths, in order, no `/` added
    assert bomb.urls == [f"http://127.0.0.1:5001{p}" for p in res.urls for _ in (1, 2)]
    assert bomb.widths == [1440, 360] * 2  # the desktop width, then the phone


def test_the_desktop_width_is_configurable_and_the_phone_pass_stays(tmp_path: Path) -> None:
    assert uifuzz.viewports({}) == [1440, 360]
    assert uifuzz.viewports({"width": 1280}) == [1280, 360]
    assert uifuzz.viewports({"width": 360}) == [360]
    assert uifuzz.viewports({"width": "wide"}) == [1440, 360]


def test_an_app_that_does_not_start_is_invalid(tmp_path: Path) -> None:
    @contextmanager
    def broken(*a: Any) -> Iterator[str]:
        raise uifuzz.UiFuzzError("start: `x` exit 1")
        yield ""

    res = uifuzz.run(tmp_path, tmp_path, 1, tmp_path / "o", FakeBomb(), broken)  # type: ignore[arg-type]
    assert res.status == "invalid" and "start" in res.notes[0]


# ---- start URLs and the production commands ----


def test_start_urls_come_from_the_recorded_states_without_the_absent_ones(tmp_path: Path) -> None:
    shots = tmp_path / "changes" / "c" / "evidence" / "shots" / "abc"
    shots.mkdir(parents=True)
    for name, url in (("one", "/guest?topic=a"), ("two", "/gone"), ("three", "/guest?topic=a")):
        (shots / f"{name}.ui.json").write_text(json.dumps({"name": name, "url": url, "axe": [],
                                                          "overflow": {}, "exceptions": []}))  # fmt: skip
    (shots / "mobile.json").write_text(json.dumps({"sha": "s", "paths": {
        "/gone": {"overflow": False, "absent": True}}}))  # fmt: skip
    assert uifuzz.start_paths(tmp_path, {}, tmp_path / "home") == ["/guest?topic=a"]
    assert uifuzz.start_paths(tmp_path, {"paths": ["/x"]}, tmp_path) == ["/x"]  # config wins
    assert uifuzz.start_paths(tmp_path / "none", {}, tmp_path) == ["/"]


def test_a_repo_with_build_and_start_is_fuzzed_in_production_mode(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {
        "dev": "next dev", "build": "next build", "start": "next start"}}))  # fmt: skip
    (tmp_path / "pnpm-lock.yaml").write_text("")
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "factory.yaml").write_text(
        "start: pnpm dev -p $PORT\nhealth: http://127.0.0.1:$PORT/up\n"
    )
    setup, start, health = uifuzz.commands(tmp_path, tmp_path, {})
    assert setup == ["pnpm install --frozen-lockfile", "pnpm run build"]
    assert start == "pnpm run start" and health == "http://127.0.0.1:$PORT/up"
    (tmp_path / "node_modules").mkdir()
    assert uifuzz.commands(tmp_path, tmp_path, {})[0] == ["pnpm run build"]
    assert uifuzz.commands(tmp_path, tmp_path, {"start": "node s.js", "build": "make"})[:2] == (
        ["make"], "node s.js")  # fmt: skip


def test_a_repo_with_no_app_to_start_says_so(tmp_path: Path) -> None:
    with pytest.raises(uifuzz.UiFuzzError, match="no app to fuzz"):
        uifuzz.commands(tmp_path, tmp_path, {})


# ---- the command ----


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, text=True, check=True).stdout.strip()  # fmt: skip


@pytest.fixture
def app_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "a.txt").write_text("a\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "base")

    @contextmanager
    def served(*a: Any) -> Iterator[str]:
        yield "http://127.0.0.1:5001"

    monkeypatch.setattr(uifuzz, "serve", served)
    return tmp_path


def cmd(repo: Path, bomb: FakeBomb, tracker: FakeTracker, **kw: Any) -> int:
    return cmd_fuzz(repo, "HEAD", 1, tracker=tracker, ui=True, bomb=bomb, **kw)  # type: ignore[arg-type]


def test_fuzz_ui_files_a_new_finding_once_and_weekly_reruns_do_not_refile(
    app_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tracker, bomb = FakeTracker(), FakeBomb(**{"/": (2, [over_state(4), over_state(8)])})
    assert cmd(app_repo, bomb, tracker) == 0
    (row,) = tracker._rows.values()  # noqa: SLF001
    assert row.title.endswith("noHorizontalOverflow on /a") and "fuzz-fingerprint: " in row.body
    folder = app_repo / ".factory" / "fuzz"
    report = next(folder.glob("*.md")).read_text()
    assert "## NEW (1)" in report and "(4x)" in report  # 2 states at each of the 2 widths
    hist = json.loads((folder / "findings.json").read_text())["findings"]
    assert next(iter(hist.values()))["issue"] == "1"
    assert cmd(app_repo, FakeBomb(**{"/": (2, [over_state(1)])}), tracker) == 0
    assert len(tracker._rows) == 1  # noqa: SLF001 - pre-existing, and the issue is open
    assert "## PRE-EXISTING (1)" in next(folder.glob("*.md")).read_text()
    on_a = state(0, "http://127.0.0.1:5001/a")  # the page the finding was on, now clean
    assert cmd(app_repo, FakeBomb(**{"/": (0, [on_a])}), tracker) == 0
    assert "FIXED (1)" in next(folder.glob("*.md")).read_text()
    assert "1 FIXED" in capsys.readouterr().out


def test_fuzz_ui_base_run_makes_a_bug_both_have_pre_existing(app_repo: Path) -> None:
    tracker = FakeTracker()
    both = FakeBomb(**{"/": (2, [over_state(4)])})
    assert cmd(app_repo, both, tracker, base="HEAD") == 0
    assert len(tracker._rows) == 0  # noqa: SLF001 - the base has it: pre-existing, not filed
    assert "## PRE-EXISTING (1)" in next((app_repo / ".factory" / "fuzz").glob("*.md")).read_text()


def test_fuzz_ui_that_could_not_run_is_invalid_exit_one_and_changes_no_history(
    app_repo: Path,
) -> None:
    tracker = FakeTracker()
    assert cmd(app_repo, FakeBomb(**{"/": (1, [state(0, "http://x/")])}), tracker) == 1
    assert not (app_repo / ".factory" / "fuzz" / "findings.json").exists() and not tracker._rows  # noqa: SLF001
    assert "## Invalid" in next((app_repo / ".factory" / "fuzz").glob("*.md")).read_text()


def test_a_repo_property_file_is_added_to_the_vendored_spec(tmp_path: Path) -> None:
    plain = FakeBomb(**{"/": (0, [])})
    run_ui(tmp_path, plain, [])
    assert set(plain.specs) == {bombadil.SPEC}
    props = tmp_path / ".factory" / "ui-properties.ts"
    props.write_text("export const mine = 1;\n")
    own = FakeBomb(**{"/": (0, [])})
    run_ui(tmp_path, own, [])
    text = own.specs[0].read_text()
    assert set(own.specs) == {own.specs[0]} != {bombadil.SPEC} and f'"{bombadil.SPEC}"' in text
    assert f'"{props.resolve()}"' in text


def test_a_page_with_nothing_to_act_on_is_not_an_error_and_the_spec_judges_html_only(
    tmp_path: Path,
) -> None:
    class Idle:
        def test(self, *a: Any) -> tuple[int, str]:
            return 1, "Waiting Error: no actions available"

        def trace(self, out: Path) -> list[dict[str, Any]]:
            return [state(0, "http://x/")]

    res = uifuzz.UiResult("clean")
    uifuzz.one(Idle(), "http://x/", "/", tmp_path / "t.bin", 10, res)  # type: ignore[arg-type]
    assert res.notes == [] and res.findings == []
    assert 'contentType === "text/html"' in bombadil.SPEC.read_text()


# ---- review findings of 2.5.0 (Codex): one test each ----


def _fuzz_cfg(repo: Path, paths: list[str]) -> None:
    (repo / ".factory").mkdir(exist_ok=True)
    (repo / ".factory" / "factory.yaml").write_text(
        "ui:\n  fuzz:\n    paths: " + json.dumps(paths) + "\n"
    )


def _history(repo: Path) -> dict[str, Any]:
    return json.loads((repo / ".factory" / "fuzz" / "findings.json").read_text())["findings"]


def test_a_tool_failure_beside_a_violation_is_never_exit_zero(app_repo: Path) -> None:
    _fuzz_cfg(app_repo, ["/a", "/b"])
    tracker = FakeTracker()
    bomb = FakeBomb(**{"/a": (2, [over_state(1)]), "/b": (1, [state(0, "http://x/b")])})
    assert cmd(app_repo, bomb, tracker) == 1  # not 0: /b failed
    assert len(tracker._rows) == 1  # noqa: SLF001 - what /a showed is still filed
    assert "## Invalid" in next((app_repo / ".factory" / "fuzz").glob("*.md")).read_text()


def test_an_error_record_ending_the_trace_makes_the_run_invalid_and_fixes_nothing(
    app_repo: Path,
) -> None:
    _fuzz_cfg(app_repo, ["/a"])
    tracker = FakeTracker()
    assert cmd(app_repo, FakeBomb(**{"/a": (2, [over_state(1)])}), tracker) == 0
    stalled = {"action": None, "error": {"kind": "failed", "message": "browser stalled"}}
    page = state(0, "http://127.0.0.1:5001/a")
    res = run_ui(app_repo, FakeBomb(**{"/a": (2, [page, stalled])}), ["/a"])
    assert res.status == "invalid" and "browser stalled" in res.notes[0]
    assert cmd(app_repo, FakeBomb(**{"/a": (2, [page, stalled])}), tracker) == 1
    assert next(iter(_history(app_repo).values()))["status"] == "open"  # not FIXED


def test_a_base_run_that_failed_defers_new_instead_of_filing(app_repo: Path) -> None:
    _fuzz_cfg(app_repo, ["/a"])

    class BaseFails(FakeBomb):
        def test(
            self, url: str, out: Path, seconds: int, spec: Path, width: int
        ) -> tuple[int, str]:
            code, text = super().test(url, out, seconds, spec, width)
            return (1, "boom") if len(self.urls) > 2 else (code, text)  # the 3rd call is the base

    tracker = FakeTracker()
    assert cmd(app_repo, BaseFails(**{"/a": (2, [over_state(1)])}), tracker, base="HEAD") == 1
    assert (
        not tracker._rows
        and not (app_repo / ".factory/fuzz/findings.json").exists()
        or (  # noqa: SLF001
            not _history(app_repo)
        )
    )
    assert "## DEFERRED (1)" in next((app_repo / ".factory" / "fuzz").glob("*.md")).read_text()


def test_a_finding_is_fixed_only_where_the_run_looked() -> None:
    a = item("noUncaughtExceptions", "/checkout")
    history: dict[str, dict[str, Any]] = {}
    sandcastle.update(history, [a], "s1", "d", {"ui"})
    kept = sandcastle.update(history, [], "s2", "d", {"ui"}, covered={"ui": {"/login@1440"}})
    assert not kept["fixed"] and history[a["fingerprint"]]["status"] == "open"
    gone = sandcastle.update(history, [], "s3", "d", {"ui"}, covered={"ui": {"/checkout@1440"}})
    assert [i["fingerprint"] for i in gone["fixed"]] == [a["fingerprint"]]


def test_a_start_only_configuration_has_no_build_step(tmp_path: Path) -> None:
    setup, start, _ = uifuzz.commands(tmp_path, tmp_path, {"start": "node server.js"})
    assert (setup, start) == ([], "node server.js")


def test_a_failed_filing_is_retried_on_the_next_run(app_repo: Path) -> None:
    _fuzz_cfg(app_repo, ["/a"])

    class Flaky(FakeTracker):
        down = True

        def create(self, title: str, body: str) -> str:
            if self.down:
                raise TrackerError("503")
            return super().create(title, body)

    tracker = Flaky()
    assert cmd(app_repo, FakeBomb(**{"/a": (2, [over_state(1)])}), tracker) == 2
    tracker.down = False
    assert cmd(app_repo, FakeBomb(**{"/a": (2, [over_state(1)])}), tracker) == 0
    assert len(tracker._rows) == 1  # noqa: SLF001 - the retry filed it, it was not PRE-EXISTING


def test_an_open_issue_with_the_fingerprint_is_found_without_the_local_id() -> None:
    a = item("noUncaughtExceptions", "/a")
    line = f"{sandcastle.LINE} {a['fingerprint']}"
    t = FakeTracker()
    t.create("fuzz abc: x", f"text\n{line}\n")
    fresh: dict[str, dict[str, Any]] = {a["fingerprint"]: {"issue": None}}
    assert sandcastle.file_issues(t, fresh, [a], lambda i: line, lambda i: "t")[0] == []
    assert fresh[a["fingerprint"]]["issue"] == "1" and len(t._rows) == 1  # noqa: SLF001

    class Down(FakeTracker):
        def get(self, issue_id: str) -> Any:
            raise TrackerError("timeout")

    d = Down()
    again = {a["fingerprint"]: {"issue": "9"}}
    filed, problems = sandcastle.file_issues(d, again, [a], lambda i: line, lambda i: "t")
    assert filed == [] and len(problems) == 1 and not d._rows  # noqa: SLF001 - never created


def test_one_bug_with_other_input_ids_or_build_hashes_is_one_fingerprint() -> None:
    def fp(msg: str) -> str:
        return sandcastle.fingerprint("noUncaughtExceptions", "/a", msg)

    at = "\\n    at (http://127.0.0.1:{p}/_next/static/chunks/{h}.js:19:35)"
    apple = 'Uncaught Error: no fruit "apple"' + at.format(p=5001, h="0be2m-9337k7c")
    pear = 'Uncaught Error: no fruit "pear"' + at.format(p=6002, h="1xz9q-7712abc")
    assert fp(apple) == fp(pear)
    one = "Uncaught Error: gone 123e4567-e89b-12d3-a456-426614174000"
    two = "Uncaught Error: gone 9f8b7a6c-1d2e-4f3a-b4c5-d6e7f8a9b0c1"
    assert fp(one) == fp(two)
    # the property read stays: two different bugs are two items
    assert fp("TypeError (reading 'count')") != fp("TypeError (reading 'name')")


def test_other_routes_and_other_http_status_classes_are_other_fingerprints() -> None:
    h = sandcastle.fingerprint
    assert h("p", "/v1/help", "m") != h("p", "/v2/help", "m")
    assert h("p", "/item/12", "m") == h("p", "/item/99", "m")  # an id segment is one route
    err = "noHttpErrorCodes"
    assert h(err, "/a", "responseStatus = 404") != h(err, "/a", "responseStatus = 503")
    assert h(err, "/a", "responseStatus = 502") == h(err, "/a", "responseStatus = 503")


def test_a_run_that_fails_before_writing_does_not_read_an_older_trace(tmp_path: Path) -> None:
    class Dies:
        def test(self, *a: Any) -> tuple[int, str]:
            return 127, "cannot start"

        def trace(self, out: Path) -> list[dict[str, Any]] | None:
            return [over_state(1)] if out.is_file() else None

    trace = tmp_path / "run-0-1440.bin"
    trace.write_bytes(b"the first invocation of the same day")
    res = uifuzz.UiResult("clean")
    uifuzz.one(Dies(), "http://x/", "/", trace, 10, res)  # type: ignore[arg-type]
    assert res.findings == [] and "no readable trace" in res.notes[0]


def test_a_timeout_kills_the_whole_tree_even_a_child_in_its_own_session(tmp_path: Path) -> None:
    child = "import subprocess,time;subprocess.Popen(['sleep','4242'],start_new_session=True);time.sleep(60)"
    with pytest.raises(subprocess.TimeoutExpired):
        bombadil.run_group([sys.executable, "-c", child], timeout=2)
    ps = subprocess.run(["ps", "-A", "-o", "command="], capture_output=True, text=True).stdout
    assert not [ln for ln in ps.splitlines() if ln.startswith("sleep 4242")]


def test_a_bad_health_url_never_leaves_the_server_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_engine.stepkit import app

    assert "not an http" in str(app.launch(tmp_path, "sleep 40", "nope", 5, tmp_path / "l"))

    def boom(*a: Any, **k: Any) -> Any:
        raise ValueError("unknown url type")

    monkeypatch.setattr(app.urllib.request, "urlopen", boom)
    with pytest.raises(ValueError):
        app.launch(tmp_path, "sleep 41", "http://127.0.0.1:1/", 5, tmp_path / "l")
    ps = subprocess.run(["ps", "-A", "-o", "command="], capture_output=True, text=True).stdout
    assert not [ln for ln in ps.splitlines() if ln.startswith("sleep 41")]


def test_two_installs_never_share_a_part_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blob = b"#!/bin/sh\n"
    monkeypatch.setattr(bombadil, "asset", lambda: ("b-test", hashlib.sha256(blob).hexdigest()))
    parts: list[Path] = []

    def inner(url: str, dest: Path) -> None:
        parts.append(dest)
        dest.write_bytes(blob)

    def outer(url: str, dest: Path) -> None:
        parts.append(dest)
        bombadil.ensure(tmp_path, inner)  # a second run on a cold cache, mid-download
        dest.write_bytes(blob)

    bombadil.ensure(tmp_path, outer)
    assert parts[0] != parts[1] and (tmp_path / "b-test").read_bytes() == blob


def test_a_group_replay_keeps_each_traces_own_action_index() -> None:
    rows = bombadil.violations([over_state(19), over_state(3)])
    first = sandcastle.from_trace(rows[:1], "run-0.bin") + sandcastle.from_trace(
        rows[1:], "run-1.bin"
    )
    (got,) = sandcastle.group(first)
    assert (got["first_seen_action_index"], got["trace"]) == (3, "run-1.bin")


def test_start_paths_include_pages_only_mobile_json_recorded(tmp_path: Path) -> None:
    shots = tmp_path / "changes" / "c" / "evidence" / "shots" / "abc"
    shots.mkdir(parents=True)
    (shots / "mobile.json").write_text(json.dumps({"sha": "s", "paths": {
        "/only-here": {"overflow": {"360": False, "768": False}, "absent": False},
        "/gone": {"overflow": {"360": None, "768": None}, "absent": True}}}))  # fmt: skip
    assert uifuzz.start_paths(tmp_path, {}, tmp_path / "home") == ["/only-here"]
    eight = [f"/p{n}" for n in range(8)]
    assert uifuzz.start_paths(tmp_path, {"paths": eight}, tmp_path) == eight  # none is lost to `/`


def test_the_vendored_spec_keeps_a_run_inside_a_form_and_types_plain_words() -> None:
    spec = bombadil.SPEC.read_text()
    assert 'closest("form")' in spec and "export const defaultActions" in spec
    assert "PressKey: { code: 9 }" in spec and 'Regexp: "[a-z]' in spec  # Tab, short plain words


# ---- review findings of 2.7.0 (Codex): one test each ----


def test_a_base_run_is_trusted_only_for_the_pages_and_widths_it_visited() -> None:
    f = [{"property": "noUncaughtExceptions", "path": "/checkout", "condition": "c", "detail": "",
          "source": "ui", "width": 360}]  # fmt: skip
    (it,) = sandcastle.group(f)
    base = {"x"}  # not found there
    deferred = sandcastle.update({}, [it], "s", "d", {"ui"}, base, base_covered={"ui": {"/@360"}})
    assert [i["fingerprint"] for i in deferred["deferred"]] == [it["fingerprint"]]
    assert not deferred["new"]
    for seen in ({"/checkout@1440"}, set()):  # another width, or nothing: still not looked at
        again = sandcastle.update({}, [it], "s", "d", {"ui"}, base, base_covered={"ui": seen})
        assert again["deferred"] and not again["new"]
    looked = sandcastle.update(
        {}, [it], "s", "d", {"ui"}, base, base_covered={"ui": {"/checkout@360"}}
    )
    assert [i["fingerprint"] for i in looked["new"]] == [it["fingerprint"]]


def test_the_agent_is_never_new_against_a_base_with_or_without_ui() -> None:
    from factory_engine import cli_verify

    assert cli_verify._defer(None, None) == set()
    assert cli_verify._defer("main", None) == {"agent", "ui"}  # the base run failed
    assert cli_verify._defer("main", set()) == {"agent"}  # `--base` alone: no base agent run


def test_a_run_that_stopped_for_lack_of_actions_visits_nothing_and_closes_nothing() -> None:
    class Idle:
        def test(self, *a: Any) -> tuple[int, str]:
            return 1, "Waiting Error: no actions available"

        def trace(self, out: Path) -> list[dict[str, Any]]:
            return [state(0, "http://x/a")]

    res = uifuzz.UiResult("clean")
    uifuzz.one(Idle(), "http://x/a", "/a", Path("/nonexistent/t.bin"), 10, res, width=360)  # type: ignore[arg-type]
    assert res.visited == set() and res.notes == []
    ok = FakeBomb(**{"/a": (0, [state(0, "http://127.0.0.1:5001/a")])})
    got = uifuzz.UiResult("clean")
    uifuzz.one(ok, "http://127.0.0.1:5001/a", "/a", Path("/nonexistent/t.bin"), 10, got, width=360)  # type: ignore[arg-type]
    assert got.visited == {"/a@360"}


def test_a_desktop_visit_never_closes_a_mobile_finding() -> None:
    f = [{"property": "noHorizontalOverflow", "path": "/checkout", "condition": "c", "detail": "",
          "source": "ui", "width": 360}]  # fmt: skip
    (it,) = sandcastle.group(f)
    history: dict[str, dict[str, Any]] = {}
    sandcastle.update(history, [it], "s1", "d", {"ui"})
    kept = sandcastle.update(history, [], "s2", "d", {"ui"}, covered={"ui": {"/checkout@1440"}})
    assert not kept["fixed"]
    gone = sandcastle.update(history, [], "s3", "d", {"ui"}, covered={"ui": {"/checkout@360"}})
    assert len(gone["fixed"]) == 1


def test_an_issue_of_another_repository_with_the_same_fingerprint_is_not_adopted() -> None:
    a = item("noHorizontalOverflow", "/")
    line = f"{sandcastle.LINE} {a['fingerprint']}"
    t = FakeTracker()
    t.create("fuzz: other app", f"x\n{line}\n{sandcastle.REPO_LINE} git@h:org/other.git\n")

    def body(i: dict[str, Any]) -> str:
        return f"x\n{line}\n{sandcastle.REPO_LINE} git@h:org/mine.git\n"

    h: dict[str, dict[str, Any]] = {a["fingerprint"]: {"issue": None}}
    filed, _ = sandcastle.file_issues(t, h, [a], body, lambda i: "t", "git@h:org/mine.git")
    assert len(filed) == 1 and len(t._rows) == 2  # noqa: SLF001 - its own issue, not the other's
    again, _ = sandcastle.file_issues(t, h, [a], body, lambda i: "t", "git@h:org/mine.git")
    assert again == []  # and then it finds its own


def test_a_second_fuzz_of_the_repository_refuses_and_history_is_merged(app_repo: Path) -> None:
    folder = app_repo / ".factory" / "fuzz"
    with sandcastle.locked(folder):
        assert cmd(app_repo, FakeBomb(**{"/": (0, [])}), FakeTracker()) == 2
        with pytest.raises(sandcastle.FuzzBusy, match="another fuzz is running"):
            with sandcastle.locked(folder):
                pass
    with sandcastle.locked(folder):  # released with the first run
        sandcastle.save(folder, {"a": {"status": "open"}})
        sandcastle.save(folder, {"b": {"status": "open"}})  # a run that never saw "a"
    assert set(json.loads((folder / "findings.json").read_text())["findings"]) == {"a", "b"}


def test_the_spec_types_into_email_number_tel_and_url_fields_too() -> None:
    spec = bombadil.SPEC.read_text()
    for kind in ('case "email"', 'case "number"', 'case "tel"', 'case "url"'):
        assert kind in spec


def test_an_exception_echoing_input_has_one_fingerprint_in_bombadils_own_format() -> None:
    def found(word: str) -> str:
        msg = f'Uncaught Error: no fruit "{word}"\n    at (http://127.0.0.1:5001/_next/a.js:1:2)'
        st = state(
            0, "http://x/a", ("noUncaughtExceptions", "c", [snap("uncaughtExceptions", [msg])])
        )
        (it,) = sandcastle.group(sandcastle.from_trace(bombadil.violations([st])))
        return str(it["fingerprint"])

    assert found("apple") == found("pear")


def test_a_set_state_failure_after_create_is_retried_without_a_second_issue() -> None:
    class Flaky(FakeTracker):
        down = True

        def set_state(self, issue_id: str, state: Any) -> None:
            if self.down:
                raise TrackerError("503")
            super().set_state(issue_id, state)

    a, t = item("noUncaughtExceptions", "/a"), Flaky()
    line = f"{sandcastle.LINE} {a['fingerprint']}"
    h: dict[str, dict[str, Any]] = {a["fingerprint"]: {"issue": None, "pending": True}}
    _, problems = sandcastle.file_issues(t, h, [a], lambda i: line, lambda i: "t")
    assert problems and h[a["fingerprint"]]["issue"] == "1" and h[a["fingerprint"]]["pending"]
    t.down = False
    sandcastle.file_issues(t, h, [a], lambda i: line, lambda i: "t")
    assert len(t._rows) == 1 and t.get("1").state == "ready"  # noqa: SLF001
    assert not h[a["fingerprint"]]["pending"] and "ready_pending" not in h[a["fingerprint"]]


def test_a_rerun_of_the_same_day_keeps_the_first_runs_traces(app_repo: Path) -> None:
    _fuzz_cfg(app_repo, ["/a"])
    assert cmd(app_repo, FakeBomb(**{"/a": (2, [over_state(1)])}), FakeTracker()) == 0
    assert cmd(app_repo, FakeBomb(**{"/a": (2, [over_state(1)])}), FakeTracker()) == 0
    (day,) = [d for d in (app_repo / ".factory" / "fuzz").iterdir() if d.is_dir()]
    assert len([d for d in day.iterdir() if d.is_dir()]) == 2  # a folder per run
    hist = next(iter(_history(app_repo).values()))
    assert hist["widths"] == [360, 1440]


def test_stop_never_waits_without_an_end(monkeypatch: pytest.MonkeyPatch) -> None:
    from factory_engine.stepkit import app

    killed: list[int] = []
    monkeypatch.setattr(app.os, "waitpid", lambda pid, flags: (0, 0))  # a child that never exits
    monkeypatch.setattr(app.os, "kill", lambda pid, sig: killed.append(sig))
    monkeypatch.setattr(app.time, "sleep", lambda s: None)
    app._reap(4242, wait=True)
    assert killed == [app.signal.SIGKILL]
