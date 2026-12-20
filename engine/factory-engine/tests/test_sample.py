"""`factory sample`, `factory miss` and the sample lines of `factory metrics`: a faked gh and a
faked tracker."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from factory_engine import metrics, sample
from factory_engine.trackers import FakeTracker

BODY = "## What\n- x\n\n## Proof\n- **req-1:** builder `t` pass\n- **Risk release:** light (small)\n\n## Why\n- y\n"


def pr(
    n: int, merged: str, labels: list[str] | None = None, paths: list[str] | None = None
) -> dict[str, Any]:
    return {"number": n, "title": f"change {n}", "url": f"https://github.com/o/r/pull/{n}",
            "mergedAt": f"{merged}T10:00:00Z", "body": BODY,
            "labels": [{"name": x} for x in labels or ["factory:sample"]],
            "files": [{"path": p} for p in paths or ["engine/a/b.py", "README.md"]]}  # fmt: skip


class FakeGh:
    def __init__(self, prs: list[dict[str, Any]]) -> None:
        self.prs, self.calls = prs, []  # type: ignore[var-annotated]

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        self.calls.append(argv)
        if argv[:3] == ["gh", "pr", "list"]:
            return 0, json.dumps(self.prs)
        if argv[:3] == ["gh", "pr", "view"]:
            return 0, json.dumps(next(p for p in self.prs if str(p["number"]) == argv[3]))
        return 0, ""


def today(back: int = 0) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(time.time() - back * 86400))


def test_pending_skips_sampled_and_old_newest_first(tmp_path: Path) -> None:
    gh = FakeGh([pr(1, today(3)), pr(2, today(1)), pr(3, today(2), ["factory:sample", "factory:sampled"]),
                 pr(4, today(90))])  # fmt: skip
    rows = sample.pending(tmp_path, 30, gh)
    assert [r["number"] for r in rows] == [2, 1]
    assert rows[0]["tier"].endswith("light (small)") and rows[0]["paths"][0] == "engine/a/b.py"
    assert len(rows[0]["proof"]) == 2


def test_sample_writes_sheet_self_ignored(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    gh = FakeGh([pr(2, today(1))])
    assert sample.cmd_sample(tmp_path, 30, None, False, gh) == 0
    out = capsys.readouterr().out
    assert (
        "https://github.com/o/r/pull/2" in out and "light (small)" in out and "engine/a/b.py" in out
    )
    d = tmp_path / ".factory" / "sample"
    assert (d / f"{time.strftime('%Y-%m-%d', time.gmtime())}.md").read_text().strip() == out.strip()
    assert (d / ".gitignore").read_text() == "*\n"


def test_miss_files_ready_issue_with_default_level(tmp_path: Path) -> None:
    gh, tr = FakeGh([pr(2, today(1))]), FakeTracker()
    sample.cmd_miss(tmp_path, "2", "unused import left in the module", None, None, tr, gh)
    issue = tr.get("1")
    assert (
        issue.title.endswith("[Check] - unused import left in the module")
        and issue.state == "ready"
    )
    assert "https://github.com/o/r/pull/2" in issue.body and "**Level:** lint (" in issue.body


def test_miss_level_fallback_and_prose_needs_reason(tmp_path: Path) -> None:
    gh, tr = FakeGh([pr(2, today(1))]), FakeTracker()
    assert sample.suggest("the button looks odd")[0] == "test"
    with pytest.raises(sample.SampleError, match="--reason"):
        sample.cmd_miss(tmp_path, "2", "tone is off", "prose", None, tr, gh)
    sample.cmd_miss(tmp_path, "2", "tone is off", "prose", "taste", tr, gh)
    assert "Why no check can catch it:** taste" in tr.get("1").body


def test_done_labels_and_metrics(tmp_path: Path) -> None:
    gh, tr = FakeGh([pr(2, today(1)), pr(5, today(1), paths=["engine/a/c.py"])]), FakeTracker()
    sample.cmd_miss(tmp_path, "2", "null not handled", None, None, tr, gh)
    sample.cmd_miss(tmp_path, "5", "race on retry", None, None, tr, gh)
    sample.cmd_sample(tmp_path, 30, "2", False, gh)
    sample.cmd_sample(tmp_path, 30, "5", True, gh)
    assert ["gh", "pr", "edit", "2", "--add-label", "factory:sampled"] in gh.calls
    s = sample.stats(tmp_path)
    assert (s["sampled"], s["clean"], s["misses"]) == (2, 1, 2)
    assert s["byLevel"] == {"types": 1, "runtime": 1}
    assert s["byArea"] == {"engine/a": 2, "(root)": 1}
    data = {"runs": [], "totals": {}, "sample": s}
    assert "misses per level: runtime 1, types 1" in "\n".join(sample.render(s))
    assert data["sample"] is s and callable(metrics.render)


# ---- the standards reviewer's `could-be-a-check` lines ----

REPORT = (
    "Reviewed.\n"
    "could-be-a-check | Every handler declares its access | a custom eslint rule\n"
    "could-be-a-check | no default exports | eslint import/no-default-export\n"
    "not a line | x | y\n"
)


def test_could_be_a_check_lines_are_filed_once_per_standard(tmp_path: Path) -> None:
    from factory_engine.trackers import FakeTracker

    tracker = FakeTracker()
    first = sample.file_could_be_checks(tmp_path, REPORT, tracker)
    assert len(first) == 2 and len(tracker._rows) == 2  # noqa: SLF001
    rows = list(tracker._rows.values())  # noqa: SLF001
    assert rows[0].title.endswith("[Check] - Every handler declares its access")
    assert all(r.state == "ready" for r in rows) and "custom eslint rule" in rows[0].body
    again = sample.file_could_be_checks(tmp_path, REPORT.upper().replace("COULD", "could"), tracker)
    assert again == [] and len(tracker._rows) == 2  # noqa: SLF001  # the same standards: no repeat


def test_could_be_a_check_record_lives_under_the_shared_repository_root(tmp_path: Path) -> None:
    import subprocess

    def git(cwd: Path, *a: str) -> None:
        subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                       capture_output=True, check=True)  # fmt: skip

    main = tmp_path / "main"
    main.mkdir()
    git(main, "init", "-q", "-b", "main")
    (main / "a").write_text("x")
    git(main, "add", "-A")
    git(main, "commit", "-qm", "b")
    first, second = tmp_path / "wt1", tmp_path / "wt2"
    git(main, "worktree", "add", "-q", "--detach", str(first))
    git(main, "worktree", "add", "-q", "--detach", str(second))
    tracker = FakeTracker()
    assert len(sample.file_could_be_checks(first, REPORT, tracker)) == 2
    assert sample.file_could_be_checks(second, REPORT, tracker) == []  # another disposable checkout
    assert (main / ".factory" / "sample" / "log.jsonl").is_file()  # the log weekly reads
    assert not (first / ".factory" / "sample" / "log.jsonl").exists()
