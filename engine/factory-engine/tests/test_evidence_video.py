"""req-10 and req-11: videos and contact sheets on the evidence branch, and `evidence-prune`."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory_engine import cli_evidence
from factory_engine.stepkit import publish
from factory_engine.stepkit.fake import FakeChange
from tests.test_ui_proof import _GhLess, git, kit


def make_repo(tmp_path: Path) -> tuple[Path, Path]:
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
    return origin, repo


def row(path: str, **more: Any) -> dict[str, Any]:
    return {"t": "evidence", "req": "req-1", "state": "saved", "flag": "on", "capture": path, "result": "PASS",
            "observed": "toast: Saved", "sideEffect": {"command": "q", "observed": "1 row"},
            **more}  # fmt: skip


def test_video_and_sheet_go_to_the_evidence_branch_and_the_proof_row_links_them(
    tmp_path: Path,
) -> None:
    from factory_engine.stepkit.kit import RealShell

    origin, repo = make_repo(tmp_path)
    (repo / "a.webm").write_bytes(b"v")
    (repo / "a-sheet.png").write_bytes(b"s")  # the sheet agent-browser saved beside the video
    k = kit(FakeChange(recs=[row("a.webm")]), None, repo)
    k.shell = _GhLess(RealShell())
    proof: list[str] = []
    assert publish.publish_gallery(k, "x", k.change.records(), "c0de", proof) == []
    sha = git(origin, "rev-parse", "factory/evidence/x").strip()
    assert sorted(git(origin, "ls-tree", "--name-only", sha).split()) == [
        "video-01-a.webm", "video-01-sheet.png"]  # fmt: skip
    (line,) = proof
    assert line.startswith("- **req-1 / saved / on:** ![sheet](https://github.com/o/r/blob/")
    assert (
        "[video](" in line
        and "end state: `toast: Saved`" in line
        and "side effect: `1 row`" in line
    )


def test_a_video_over_the_cap_is_not_pushed_and_the_row_says_so(tmp_path: Path) -> None:
    vids = [{"row": row("a.webm"), "src": tmp_path / "a.webm", "size": 30 * 1048576}]
    (line,) = publish.video_lines(vids, str, 12)
    assert "video not published (30 MB, cap 20 MB)" in line and "[video]" not in line


def test_sheets_past_the_image_cap_are_links() -> None:
    vids = [{"row": row("a"), "sheet_name": "s", "name": "v", "size": 1}]
    assert "![sheet]" not in publish.video_lines(vids, str, 0)[0]
    assert "[sheet](s)" in publish.video_lines(vids, str, 0)[0]


class Gh:
    def __init__(self, prs: dict[str, dict[str, Any]], branches: list[str]) -> None:
        self.prs, self.branches, self.calls = prs, branches, []  # type: ignore[var-annotated]

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        self.calls.append(argv)
        if argv[:2] == ["git", "ls-remote"]:
            return 0, "".join(f"abc\trefs/heads/factory/evidence/{b}\n" for b in self.branches)
        if argv[:3] == ["gh", "pr", "list"]:
            pr = self.prs.get(argv[argv.index("--head") + 1].removeprefix("release/"))
            return 0, json.dumps([pr] if pr else [])
        return 0, ""


def test_prune_keeps_open_and_unsampled_young_and_deletes_the_rest(tmp_path: Path) -> None:
    now = datetime(2026, 12, 20, tzinfo=UTC)
    prs = {
        "open": {"state": "OPEN", "labels": []},
        "young": {"state": "MERGED", "mergedAt": "2026-12-18T00:00:00Z", "labels": []},
        "old": {"state": "MERGED", "mergedAt": "2026-12-01T00:00:00Z", "labels": []},
        "read": {"state": "CLOSED", "closedAt": "2026-12-19T00:00:00Z",
                 "labels": [{"name": "factory:sampled"}]},
    }  # fmt: skip
    sh = Gh(prs, ["gone", "old", "open", "read", "young"])
    folder = tmp_path / "changes" / "old" / "evidence"
    folder.mkdir(parents=True)
    out = cli_evidence.prune(tmp_path, shell=sh, now=now)
    assert [ln.split(",")[0] for ln in out] == [
        "gone: kept", "old: deleted", "open: kept", "read: deleted", "young: kept"]  # fmt: skip
    deleted = [c[-1] for c in sh.calls if c[:3] == ["git", "push", "origin"]]
    assert deleted == ["factory/evidence/old", "factory/evidence/read"] and not folder.exists()


def test_dry_run_deletes_nothing(tmp_path: Path) -> None:
    sh = Gh({"old": {"state": "MERGED", "mergedAt": "2026-01-01T00:00:00Z", "labels": []}}, ["old"])
    (tmp_path / "changes" / "old" / "evidence").mkdir(parents=True)
    out = cli_evidence.prune(tmp_path, dry_run=True, shell=sh)
    assert out[0].startswith("old: would delete")
    assert not [c for c in sh.calls if c[:2] == ["git", "push"]]
    assert (tmp_path / "changes" / "old" / "evidence").exists()


def test_no_remote_means_no_lines(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    assert cli_evidence.prune(tmp_path) == []


def test_a_failed_later_row_never_replaces_the_passing_recording(tmp_path: Path) -> None:
    (tmp_path / "a.webm").write_bytes(b"v")
    (tmp_path / "b.webm").write_bytes(b"v")
    k = kit(FakeChange(recs=[row("a.webm"), row("b.webm", result="FAIL")]), None, tmp_path)
    assert [v["src"].name for v in publish.video_items(k, k.change.records())] == ["a.webm"]


def test_prune_follows_the_recorded_pr_not_the_release_branch_name(tmp_path: Path) -> None:
    class ByNumber(Gh):
        def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
            if argv[:3] == ["gh", "pr", "view"]:
                self.calls.append(argv)
                return 0, json.dumps({"state": "CLOSED", "closedAt": "2026-12-19T00:00:00Z",
                                      "labels": [{"name": "factory:sampled"}]})  # fmt: skip
            return super().run(argv, cwd)

    sh = ByNumber({}, ["feat"])  # no PR from release/feat: it came from an integration branch
    evi = tmp_path / "changes" / "feat" / "evidence"
    evi.mkdir(parents=True)
    (evi / publish.PR_FILE).write_text('{"number": 42}')
    out = cli_evidence.prune(tmp_path, shell=sh, now=datetime(2026, 12, 20, tzinfo=UTC))
    assert out[0].startswith("feat: deleted")
    assert ["gh", "pr", "view", "42"] == sh.calls[1][:4]


def test_an_explicit_default_state_supersedes_an_earlier_row_that_omitted_it(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.webm").write_bytes(b"v")
    (tmp_path / "b.webm").write_bytes(b"v")
    k = kit(
        FakeChange(recs=[row("a.webm", state=None), row("b.webm", state="default")]), None, tmp_path
    )
    assert [v["src"].name for v in publish.video_items(k, k.change.records())] == ["b.webm"]
