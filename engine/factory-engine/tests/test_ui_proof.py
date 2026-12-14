"""The proof layer: kinds in change.md, the code proof check against the builder's transcript,
the final check taking only gaps and boards, and the PR gallery."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from factory_engine import light
from factory_engine.stepkit import proof, publish, verify
from factory_engine.stepkit.fake import FakeChange, FakeShell
from tests.test_light_path import evidence
from tests.test_stepkit import M1, SHA, accepted, doc, kit
from tests.test_ui_proof_helpers import log_of, strict

CHANGE_MD = """# Change: x
## Problem
Login.
## Requirements
- req-1 [ui-flow; states: empty, error]: When the form is empty, the system shall show a hint.
- req-2 [bugfix]: When a name has a dot, the system shall save it.
- req-3: When a client posts once, the system shall answer 201.
## Boards
- `boards/login.png`: login, error
- `boards/old.png`: dropped: the owner removed the banner
## Files
- `src/a.ts`
## Check
`make check`
"""
DOCTOR = ("agent-browser doctor", "ok")
OPEN = ("agent-browser open http://localhost:3000/login", "ok")


def shot(d: Path, state: str) -> tuple[str, str]:
    (d / f"{state}.png").write_bytes(b"png")
    return (f"agent-browser screenshot {d}/{state}.png", "saved")


# ---- change.md ----


def test_kinds_states_and_boards_are_parsed() -> None:
    n = light.parse(CHANGE_MD)
    assert n.kinds == {"req-1": "ui-flow", "req-2": "bugfix"} and n.kind("req-3") == "other"
    assert n.states == {"req-1": ["empty", "error"]}
    assert n.boards == {
        "boards/login.png": "login, error",
        "boards/old.png": "dropped: the owner removed the banner",
    }
    assert n.requirements["req-1"].startswith("When the form") and n.problems() == []


def test_an_old_change_md_without_kinds_loads_as_other() -> None:
    n = light.parse(
        "## Requirements\n- req-1: When x, the system shall y.\n## Files\n- `a`\n## Check\n`c`\n"
    )
    assert n.kind("req-1") == "other" and n.boards == {} and n.problems() == []


@pytest.mark.parametrize(
    "text", ["- req-1 [pixel]: x", "## Boards\n- `b.png`: login", "## Boards\n- `b.png`: dropped:"]
)
def test_an_unknown_kind_and_an_unmapped_board_are_refused_with_words(text: str) -> None:
    body = text if text.startswith("##") else f"## Requirements\n{text}"
    body = body if "## Requirements" in body else "## Requirements\n- req-1: x\n" + body
    assert light.parse(body).problems()[0]


# ---- the code proof check, per kind ----


def check(kind: str, runs: list[tuple[str, str]], tmp: Path, **extra: Any) -> proof.Fit:
    md = f"## Requirements\n- req-1 [{kind}{extra.get('tag', '')}]: x\n{extra.get('boards', '')}"
    notes = light.parse(md)
    ev = {"req": "req-1", "command": extra.get("command", "run"), "result": "PASS",
          "observed": extra.get("observed", "ok")}  # fmt: skip
    seen = proof.check(notes, [ev], runs, tmp)
    return strict(seen, "req-1")


def test_ui_flow_needs_a_doctor_line_a_capture_and_a_proof_per_state(tmp_path: Path) -> None:
    # the old rule (any `doctor` command, one screenshot per state) is gone: see test_lauren_proof
    (tmp_path / "a.webm").write_bytes(b"v")
    doctor = ("factory doctor --port 1", "DOCTOR OK abc123def456\n")
    runs = [doctor, ("agent-browser record start a.webm", "ok"),
            ("agent-browser get text .state", "state shown"),
            ("agent-browser network route http://x/api --abort", "ok"), ("agent-browser click @e1", "ok"),
            ("agent-browser eval 1", "done"), ("agent-browser reload", "ok"),
            ("agent-browser get text p", "saved"), ("agent-browser record stop", "ok")]  # fmt: skip
    se = {"command": "agent-browser get text p", "observed": "saved"}
    so = {"command": "agent-browser get text .state", "observed": "state shown"}
    ev = {"req": "req-1", "command": "agent-browser eval 1", "observed": "done", "result": "PASS",
          "capture": "a.webm", "sideEffect": se, "stateObserved": so}  # fmt: skip
    notes = light.parse("## Requirements\n- req-1 [ui-flow; states: empty, error]: x\n")
    why = strict(
        proof.check(notes, [{**ev, "state": "empty"}], runs, tmp_path, cfg={}), "req-1"
    ).why
    assert why == "no proof from state error"
    both = [{**ev, "state": "empty"}, {**ev, "state": "error"}]
    assert strict(proof.check(notes, both, runs, tmp_path, cfg={}), "req-1").ok
    old = [("agent-browser doctor", "ok"), *runs[1:]]
    assert not strict(proof.check(notes, both, old, tmp_path, cfg={}), "req-1").ok


def test_bugfix_needs_the_repro_failing_then_a_fix_commit_then_passing(tmp_path: Path) -> None:
    red, green = ("pytest t.py", "1 failed"), ("pytest t.py", "1 passed")
    commit = ("git commit -m fix", "done")
    ok = check("bugfix", [red, commit, green], tmp_path, command="pytest t.py")
    assert ok.ok
    assert (
        "never showed"
        in check("bugfix", [green, commit, green], tmp_path, command="pytest t.py").why
    )
    assert "fix commit" in check("bugfix", [red, green], tmp_path, command="pytest t.py").why


def test_api_and_cli_need_the_real_command_and_its_output(tmp_path: Path) -> None:
    ran = [("curl /x", '{"ok":1}')]
    assert check("api", ran, tmp_path, command="curl /x", observed='{"ok":1}').ok
    assert not check("api", [("curl /x", "")], tmp_path, command="curl /x").ok
    # the observed text must be in that run's output (w60: claimed, never shown)
    bad = check("api", ran, tmp_path, command="curl /x", observed="status 201")
    assert not bad.ok and "observed" in bad.why
    ui = check("ui-flow", [DOCTOR, OPEN], tmp_path, command=OPEN[0], observed="logged in")
    assert not ui.ok and "observed" in ui.why
    assert not check("cli", [("other", "out")], tmp_path, command="tool --x").ok


def test_data_needs_a_write_then_a_read_back(tmp_path: Path) -> None:
    write, read = ("curl -X POST /items -d a=1", "201"), ("curl /items", "a=1")
    assert check("data", [write, read], tmp_path).ok
    assert not check("data", [read, write], tmp_path).ok


def test_perf_needs_two_measurements(tmp_path: Path) -> None:
    one, two = (
        ("agent-browser vitals --json", "lcp 3.1s"),
        ("agent-browser vitals --json", "lcp 1.2s"),
    )
    assert check("perf", [one, two], tmp_path).ok and not check("perf", [one, one], tmp_path).ok


def test_design_needs_every_board_mapped_and_a_screenshot_per_mapped_state(tmp_path: Path) -> None:
    boards = "## Boards\n- `b/login.png`: login, error\n- `b/x.png`: dropped: owner said so\n"
    ok = check("design", [shot(tmp_path, "error")], tmp_path, boards=boards)
    assert "vision" in ok.why  # its own rule holds: the final check compares the pair
    assert "no screenshot" in check("design", [DOCTOR], tmp_path, boards=boards).why
    assert "mapped" in check("design", [DOCTOR], tmp_path).why  # no boards listed at all
    bad = "## Boards\n- `b/login.png`: login\n"
    assert "mapped" in check("design", [shot(tmp_path, "login")], tmp_path, boards=bad).why


def test_a_kind_without_a_transcript_is_a_gap_and_other_always_fits(tmp_path: Path) -> None:
    notes = light.parse(CHANGE_MD)
    evs = [{"req": r, "command": "c", "result": "PASS"} for r in notes.requirements]
    got = proof.check(notes, evs, None, tmp_path)
    assert [r for r, f in got.fits.items() if f.ok] == ["req-3"]
    assert proof.check(notes, [], [], tmp_path).gaps()["req-3"] == "no builder PASS evidence"


# ---- missing proof goes to the final check ----


def world(tmp: Path, runs: list[tuple[str, str]], md: str = CHANGE_MD) -> None:
    (tmp / "changes" / "x").mkdir(parents=True)
    (tmp / "changes" / "x" / "change.md").write_text(md)
    logs = tmp / ".factory" / "runs" / "x" / "logs"
    logs.mkdir(parents=True)
    (logs / "build-v1-i1-T1-run.log").write_text(log_of(runs))


def final(
    tmp: Path, recs: list[dict[str, Any]], covers: tuple[str, ...] = ("req-1", "req-2", "req-3")
) -> tuple[dict[str, Any], FakeChange]:
    t = {"id": "T1", "covers": list(covers), "files": ["a.py"]}
    m1 = {**M1, "covers": list(covers), "tasks": [t]}
    leg = FakeChange(recs=[accepted("M1", "T1"), *recs])
    k = kit(leg, FakeShell({"git rev-parse": (0, SHA + "\n")}), tmp)
    return verify.prepare(doc(milestones=[m1], milestone=m1, scope="final", tier="normal"), k), leg


def evs(*reqs: str) -> list[dict[str, Any]]:
    return [{**evidence(r), "command": "pytest t.py"} for r in reqs]


def test_proof_that_fits_is_carried_and_proof_that_does_not_is_unverified_without_an_agent(
    tmp_path: Path,
) -> None:
    runs = [("pytest t.py", "1 passed")]  # req-2 is a bugfix: the repro never failed
    world(
        tmp_path,
        runs,
        CHANGE_MD.split("## Boards")[0].replace("[ui-flow; states: empty, error]", ""),
    )
    out, leg = final(tmp_path, evs("req-1", "req-2", "req-3"))
    assert out["skip"] is True  # the light path has no agent final check
    rows = {r["id"]: (r["result"], r.get("label")) for r in out["output"]["requirements"]}
    assert rows == {"req-1": ("PASS", "builder"), "req-2": ("UNVERIFIED", None),
                    "req-3": ("PASS", "builder")}  # fmt: skip
    assert any(r.get("t") == "proof" for r in leg.recs)


def test_boards_with_a_screenshot_are_compared_by_the_final_check_never_carried(
    tmp_path: Path,
) -> None:
    md = "## Requirements\n- req-1 [design]: x\n## Boards\n- `b/login.png`: login, error\n"
    world(tmp_path, [shot(tmp_path, "error")], md)
    (tmp_path / "changes" / "x" / "evidence").mkdir()  # a design proof needs its style snapshot
    (tmp_path / "changes" / "x" / "evidence" / "login-error.style.json").write_text(
        '{"name": "login-error", "elements": [{"index": 0}]}'
    )
    out, _ = final(tmp_path, evs("req-1"), ("req-1",))
    ins = out["output"]["inputs"]
    assert "skip" not in out and ins["expected"]["recheck"] == ["req-1"]
    [board] = ins["proof"]["boards"]
    assert board["board"] == "b/login.png" and board["appScreenshot"].endswith("error.png")
    assert "vision" in ins["proof"]["gaps"]["req-1"]


def test_an_old_plan_without_change_md_is_carried_as_before(tmp_path: Path) -> None:
    out, _ = final(tmp_path, evs("req-1", "req-2", "req-3"))
    assert out["skip"] is True


# ---- the gallery ----


def items(n: int) -> list[dict[str, Any]]:
    return [{"req": "req-1", "screen": f"s{i}", "state": "error", "board": f"b{i}", "app": f"a{i}",
             "board_name": f"{i}-board.png", "app_name": f"{i}-app.png"} for i in range(n)]  # fmt: skip


def test_gallery_rows_show_board_and_app_side_by_side_with_deviations_flagged() -> None:
    rows = publish.gallery_lines(
        items(1), lambda n: f"https://x/{n}", {"req-1": "board b0: no hint"}
    )
    assert rows[2].startswith(
        "| s0, error **deviation:** board b0: no hint | ![board](https://x/0-board.png)"
    )
    assert rows[2].endswith("| ![app](https://x/0-app.png) |")


def test_gallery_shows_at_most_twelve_images_and_links_the_rest() -> None:
    rows = "\n".join(publish.gallery_lines(items(8), lambda n: n, {}))
    assert rows.count("![") == 12 and rows.count("](") == 16


def test_a_missing_app_screenshot_is_a_deviation() -> None:
    it = [{"screen": "s", "state": "e", "board": "b", "board_name": "1-board.png", "app": None}]
    assert "no app screenshot" in publish.gallery_lines(it, str, {})[2]


def git(cwd: Path, *argv: str) -> str:
    return subprocess.run(
        ["git", *argv], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout


def test_publish_gallery_pushes_an_orphan_branch_and_links_the_commit(tmp_path: Path) -> None:
    from factory_engine.stepkit.kit import RealShell

    origin, repo = tmp_path / "o.git", tmp_path / "r"
    git(tmp_path, "init", "-q", "--bare", str(origin))
    git(tmp_path, "init", "-q", "-b", "main", str(repo))
    git(repo, "remote", "add", "origin", str(origin))
    git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "i",
    )
    (tmp_path / "app.png").write_bytes(b"app")
    (tmp_path / "board.png").write_bytes(b"board")
    rec = {"t": "proof", "boards": [{"req": "req-1", "screen": "login", "state": "error",
           "boardImage": str(tmp_path / "board.png"), "appScreenshot": str(tmp_path / "app.png")}],
           "shots": {}}  # fmt: skip
    k = kit(FakeChange(recs=[rec]), None, repo)
    k.shell = RealShell()
    k.shell = _GhLess(k.shell)
    lines = publish.publish_gallery(k, "x", k.change.records(), "c0de")
    sha = git(origin, "rev-parse", "factory/evidence/x").strip()
    assert f"/blob/{sha}/01-board-board.png?raw=true" in lines[2] and "github.com/o/r" in lines[2]
    assert sorted(git(origin, "ls-tree", "--name-only", sha).split()) == [
        "01-app-app.png", "01-board-board.png"]  # fmt: skip
    assert git(repo, "branch", "--list", "factory/evidence/x") == ""


def test_publish_gallery_twice_adds_a_file_to_the_existing_branch(tmp_path: Path) -> None:
    from factory_engine.stepkit.kit import RealShell

    origin, repo = tmp_path / "o.git", tmp_path / "r"
    git(tmp_path, "init", "-q", "--bare", str(origin))
    git(tmp_path, "init", "-q", "-b", "main", str(repo))
    git(repo, "remote", "add", "origin", str(origin))
    git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "i",
    )
    (tmp_path / "a.png").write_bytes(b"a")
    (tmp_path / "b.png").write_bytes(b"b")

    def publish_with(*shots: str) -> list[str]:
        recs = [{"t": "proof", "boards": [], "shots": {s: str(tmp_path / s) for s in shots}}]
        k = kit(FakeChange(recs=recs), None, repo)
        k.shell = _GhLess(RealShell())
        return publish.publish_gallery(k, "x", recs, "c0de")

    first = publish_with("a.png")
    second = publish_with("a.png", "b.png")
    assert first and second and not any("not published" in x for x in first + second)
    sha = git(origin, "rev-parse", "factory/evidence/x").strip()
    assert len(git(origin, "ls-tree", "--name-only", sha).split()) == 2
    assert git(repo, "for-each-ref", "refs/factory") == ""


def test_publish_gallery_of_files_the_branch_already_holds_is_published(tmp_path: Path) -> None:
    """PR 566: the second publish said 'not published: nothing to commit, working tree clean'."""
    from factory_engine.stepkit.kit import RealShell

    origin, repo = tmp_path / "o.git", tmp_path / "r"
    git(tmp_path, "init", "-q", "--bare", str(origin))
    git(tmp_path, "init", "-q", "-b", "main", str(repo))
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty",
        "-m", "i")  # fmt: skip
    (tmp_path / "a.png").write_bytes(b"a")
    recs = [{"t": "proof", "boards": [], "shots": {"a.png": str(tmp_path / "a.png")}}]

    def publish_once() -> list[str]:
        k = kit(FakeChange(recs=recs), None, repo)
        k.shell = _GhLess(RealShell())
        return publish.publish_gallery(k, "x", recs, "c0de")

    first, again = publish_once(), publish_once()
    assert first and again and not any("not published" in x for x in first + again)
    sha = git(origin, "rev-parse", "factory/evidence/x").strip()
    assert f"/blob/{sha}/" in "\n".join(again)


class _GhLess:
    """gh is not available here: answer the repo name from a fake remote."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        if argv[:2] == ["gh", "repo"]:
            return 0, "o/r\n"
        return self.inner.run(argv, cwd)


def test_no_screenshots_means_no_gallery_section() -> None:
    assert publish.publish_gallery(kit(FakeChange(), None, Path(".")), "x", [], "c") == []
    assert "## Gallery" not in publish.pr_body("x")
    assert "## Gallery\n| a |" in publish.pr_body("x", gallery=["| a |"])
