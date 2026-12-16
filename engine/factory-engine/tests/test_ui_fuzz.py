"""`factory fuzz --ui` (2.5.0): Bombadil as code. Its subprocess and trace are faked; what is
checked is what code decides: the fingerprint, the NEW / PRE-EXISTING / FIXED buckets, the issue
dedupe, and that a tool failure is `invalid`, never `clean`."""

from __future__ import annotations

import hashlib
import json
import subprocess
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
    second = sandcastle.update(history, [a], "s2", "2026-12-08", {"ui"})
    assert [i["fingerprint"] for i in second["pre-existing"]] == [a["fingerprint"]]
    assert [i["fingerprint"] for i in second["fixed"]] == [b["fingerprint"]] and not second["new"]
    assert history[a["fingerprint"]]["first_seen"]["sha"] == "s1"
    assert history[a["fingerprint"]]["last_seen"]["sha"] == "s2"
    assert history[b["fingerprint"]]["status"] == "fixed"
    third = sandcastle.update(history, [a, b], "s3", "2026-12-15", {"ui"})
    assert [i["fingerprint"] for i in third["new"]] == [b["fingerprint"]]  # fixed and back: new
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
    assert argv[argv.index("--time-limit") + 1] == "20s" and argv[4].endswith("spec.ts")
    out.write_bytes(b"x")
    (state0,) = bomb.trace(out) or [None]
    assert state0 and state0["index"] == 1


# ---- the verdict: code decides from the trace ----


class FakeBomb:
    """exit code and trace per URL path; `trace` None is a missing trace."""

    def __init__(self, **per_path: tuple[int, list[dict[str, Any]] | None]) -> None:
        self.per, self.urls = per_path, []

    def test(self, url: str, out: Path, seconds: int) -> tuple[int, str]:
        self.urls.append(url)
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
    assert res.status == "findings" and len(res.findings) == 1 and "not trusted" in res.notes[0]


def test_each_start_url_gets_its_own_run_and_its_share_of_the_minutes(tmp_path: Path) -> None:
    bomb = FakeBomb(**{"/": (0, []), "/a": (0, []), "/b": (0, [])})
    res = run_ui(tmp_path, bomb, ["/b", "/a", "relative", "/a"])
    assert res.urls == ["/", "/a", "/b"] and bomb.urls == [
        f"http://127.0.0.1:5001{p}" for p in res.urls
    ]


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
    assert uifuzz.start_paths(tmp_path, {}, tmp_path / "home") == ["/", "/guest?topic=a"]
    assert uifuzz.start_paths(tmp_path, {"paths": ["/x"]}, tmp_path) == ["/", "/x"]  # config wins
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
    assert "## NEW (1)" in report and "(2x)" in report
    hist = json.loads((folder / "findings.json").read_text())["findings"]
    assert next(iter(hist.values()))["issue"] == "1"
    assert cmd(app_repo, FakeBomb(**{"/": (2, [over_state(1)])}), tracker) == 0
    assert len(tracker._rows) == 1  # noqa: SLF001 - pre-existing, and the issue is open
    assert "## PRE-EXISTING (1)" in next(folder.glob("*.md")).read_text()
    assert cmd(app_repo, FakeBomb(**{"/": (0, [state(0, "http://x/")])}), tracker) == 0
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
