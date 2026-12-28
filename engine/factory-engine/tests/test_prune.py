"""L6: expiry on stored state, `factory prune` (a human applies it, history is never deleted) and
`factory sweep` (the whole repo at HEAD, findings as a report, nothing changed)."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from factory_engine import ledger, prune, sweep
from factory_engine.cli import main
from factory_engine.config import SchemaError, load_memory
from factory_engine.ports import Result, StepCall
from factory_engine.stepkit.findings import findings_of
from factory_engine.tasks import items as task_items

DAY = 86400.0
NOW = time.time()
SLUG = "chg"


def git(cwd: Path, *args: str) -> str:
    p = subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return p.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.ts").write_text("one\ntwo\nthree\n")
    (tmp_path / "AGENTS.md").write_text("# rules\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "base")
    return tmp_path


def stamp(days_ago: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - days_ago * DAY))


def put(repo: Path, *recs: dict[str, Any]) -> list[dict[str, Any]]:
    return ledger.append(repo, SLUG, lambda _: list(recs))


def put_raw(repo: Path, *recs: dict[str, Any]) -> None:
    """Records exactly as given, with their own `ts` (a ledger written long ago)."""
    old = ledger.read(repo, SLUG)
    rows = [*old, *({"n": len(old) + i + 1, **r} for i, r in enumerate(recs))]
    text = "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)
    assert ledger._write(repo, SLUG, ledger.head(repo, SLUG), text)


def lines(repo: Path, apply: bool = False) -> list[str]:
    out: list[str] = []
    prune.prune(repo, apply, now=NOW, out=out.append)
    return out


def write_yaml(root: Path, text: str) -> None:
    (root / ".factory").mkdir(exist_ok=True)
    (root / ".factory" / "factory.yaml").write_text(text)


# ---- expiry is stamped on write ----


def test_a_note_expires_in_30_days_and_an_open_item_never_by_default(repo: Path) -> None:
    note, item = put(
        repo, {"t": "decide", "what": "use pnpm"}, {"t": "open", "id": "i1", "what": "x"}
    )
    assert prune.epoch(note["expires"]) - prune.epoch(note["ts"]) == 30 * DAY
    assert "expires" not in item
    assert load_memory(repo)["noteDays"] == 30 and load_memory(repo)["itemDays"] is None


def test_the_days_are_configurable(repo: Path) -> None:
    write_yaml(repo, "memory: {noteDays: 5, itemDays: 90, noteTypes: [decide]}\n")
    note, item, other = put(
        repo, {"t": "decide"}, {"t": "open", "id": "i1", "what": "x"}, {"t": "handoff"}
    )
    assert prune.epoch(note["expires"]) - prune.epoch(note["ts"]) == 5 * DAY
    assert prune.epoch(item["expires"]) - prune.epoch(item["ts"]) == 90 * DAY
    assert "expires" not in other  # not a note any more


@pytest.mark.parametrize("text", ["memory: {noteDays: 0}\n", "memory: {bogus: 1}\n", "memory: 3\n"])
def test_a_bad_memory_section_is_refused_by_prune_but_never_stops_a_write(
    repo: Path, text: str
) -> None:
    write_yaml(repo, text)
    with pytest.raises(SchemaError):
        load_memory(repo)
    (rec,) = put(repo, {"t": "decide"})  # the ledger still takes the write
    assert rec["t"] == "decide"


# ---- what prune finds ----


def test_notes_past_their_expiry_are_listed_and_fresh_ones_are_not(repo: Path) -> None:
    put_raw(
        repo,
        {"t": "decide", "what": "own date, past", "ts": stamp(9), "expires": stamp(1)},
        {"t": "decide", "what": "own date, future", "ts": stamp(9), "expires": stamp(-5)},
        {"t": "decided", "what": "old ledger, no expires", "ts": stamp(40)},
        {"t": "handoff", "ts": stamp(3)},
    )
    found = {f.n: f for f in prune.scan(repo, SLUG, ledger.read(repo, SLUG), NOW)}
    assert set(found) == {1, 3} and all(f.why == prune.EXPIRED for f in found.values())


def test_an_open_item_expires_only_when_item_days_is_set(repo: Path) -> None:
    old = {"t": "open", "id": "i1", "what": "x", "ts": stamp(400)}
    put_raw(repo, old)
    assert prune.scan(repo, SLUG, ledger.read(repo, SLUG), NOW) == []
    write_yaml(repo, "memory: {itemDays: 30}\n")
    (f,) = prune.scan(repo, SLUG, ledger.read(repo, SLUG), NOW)
    assert (f.n, f.why) == (1, prune.EXPIRED)


def test_open_items_whose_code_is_gone_are_found(repo: Path) -> None:
    put(
        repo,
        {"t": "open", "id": "a", "file": "src/gone.ts", "what": "w1"},
        {"t": "open", "id": "b", "file": "src/a.ts", "line": 9, "what": "w2"},
        {"t": "open", "id": "c", "file": "src/a.ts", "line": 3, "what": "w3"},
        {"t": "open", "id": "d", "finding": {"file": "src/gone.ts", "line": 1}, "what": "w4"},
        {"t": "open", "id": "e", "what": "cites no code"},
    )
    found = prune.scan(repo, SLUG, ledger.read(repo, SLUG), NOW)
    assert [(f.n, f.why) for f in found] == [(1, prune.GONE), (2, prune.GONE), (4, prune.GONE)]
    assert "src/a.ts has no line 9 at HEAD" in found[1].detail


def test_code_git_cannot_read_is_not_gone(repo: Path) -> None:
    put(repo, {"t": "open", "id": "a", "file": "src/a.ts", "line": 3, "what": "w"})
    blob = git(repo, "rev-parse", "HEAD:src/a.ts")
    (repo / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
    assert prune.scan(repo, SLUG, ledger.read(repo, SLUG), NOW) == []


def test_ledgers_git_cannot_list_are_an_error_not_nothing_to_prune(tmp_path: Path) -> None:
    with pytest.raises(OSError, match="cannot list"):
        prune.prune(tmp_path / "gone")


def test_a_broken_ledger_ref_is_an_error_too(repo: Path) -> None:
    put(repo, {"t": "open", "id": "a", "what": "w"})
    (repo / ".git" / "refs" / "factory" / "other").mkdir()
    (repo / ".git" / "refs" / "factory" / "other" / "ledger").write_text("junk\n")
    with pytest.raises(OSError, match="cannot list"):
        prune.slugs(repo)


def test_a_cited_file_is_a_path_not_a_pattern(repo: Path) -> None:
    (repo / ":odd.py").write_text("x\n")
    git(repo, "--literal-pathspecs", "add", ":odd.py")
    git(repo, "commit", "-qm", "odd")
    assert prune.code_gone(repo, ":odd.py", None) == ""


def test_a_resolved_item_is_left_alone(repo: Path) -> None:
    put(repo, {"t": "open", "id": "a", "file": "src/gone.ts"}, {"t": "resolve", "id": "a"})
    assert prune.scan(repo, SLUG, ledger.read(repo, SLUG), NOW) == []


def test_duplicate_open_items_keep_the_first(repo: Path) -> None:
    same = {
        "t": "open",
        "kind": "security",
        "M": "M1",
        "file": "src/a.ts",
        "line": 2,
        "what": "xss",
    }
    put(
        repo,
        {**same, "id": "a"},
        {**same, "id": "b"},
        {**same, "id": "c", "line": 1},  # another place: not a duplicate
        {**same, "id": "d", "what": "csrf"},  # another finding: not a duplicate
    )
    (f,) = prune.scan(repo, SLUG, ledger.read(repo, SLUG), NOW)
    assert (f.n, f.why) == (2, prune.DUPLICATE) and "repeats #1" in f.detail


# ---- the command ----


def test_a_dry_run_prints_and_writes_nothing(repo: Path) -> None:
    put(repo, {"t": "open", "id": "a", "file": "src/gone.ts", "what": "w"})
    before = ledger.read(repo, SLUG)
    out = lines(repo)
    assert out[0] == f"{SLUG} #1 open: code-gone: a: src/gone.ts is not at HEAD"
    assert "would be pruned" in out[-1]
    assert ledger.read(repo, SLUG) == before


def test_apply_prints_first_then_writes_pruned_records_and_keeps_the_history(repo: Path) -> None:
    put_raw(
        repo,
        {"t": "open", "id": "a", "file": "src/gone.ts", "what": "w", "ts": stamp(1)},
        {"t": "open", "id": "b", "file": "src/a.ts", "what": "kept", "ts": stamp(1)},
        {"t": "decided", "what": "old", "ts": stamp(60)},
    )
    out = lines(repo, apply=True)
    assert out[0].startswith(f"{SLUG} #1 open: code-gone") and out[1].startswith(f"{SLUG} #3")
    assert out[2] == "writing 2 `pruned` record(s); the records stay in the ledger"
    recs = ledger.read(repo, SLUG)
    assert len(recs) == 5  # nothing was deleted
    assert [(r["of"], r["why"], r["was"]) for r in recs if r["t"] == "pruned"] == [
        (1, "code-gone", "open"), (3, "expired", "decided"),
    ]  # fmt: skip
    assert [r["id"] for r in ledger.unresolved(recs)] == ["b"]  # the readers skip a pruned item
    assert [r["id"] for r in task_items(recs)] == ["b"]
    assert lines(repo, apply=True) == ["nothing to prune"]  # and it is done only once


def test_nothing_is_pruned_across_changes_it_does_not_name(repo: Path) -> None:
    ledger.append(repo, "other", lambda _: [{"t": "open", "id": "z", "file": "src/gone.ts"}])
    put(repo, {"t": "open", "id": "a", "file": "src/a.ts"})
    out = lines(repo, apply=True)
    assert out[0].startswith("other #1") and not any(o.startswith(SLUG) for o in out[:-1])
    assert [r["t"] for r in ledger.read(repo, SLUG)] == ["open"]


def test_the_cli_runs_prune(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    put(repo, {"t": "open", "id": "a", "file": "src/gone.ts", "what": "w"})
    assert main(["prune", "--repo", str(repo)]) == 0
    assert "code-gone" in capsys.readouterr().out
    assert main(["prune", "--repo", str(repo), "--apply"]) == 0
    assert [r["t"] for r in ledger.read(repo, SLUG)] == ["open", "pruned"]


# ---- the sweep ----

STD = {
    "findings": [
        {
            "severity": "major",
            "file": "src/a.ts",
            "line": 2,
            "message": "dup of b.ts",
            "rule": {"id": "R1", "file": "AGENTS.md", "line": 1},
        },
        {"severity": "nit", "file": "src/a.ts", "message": "naming"},
    ],
    "report": "standards report body",
}
ARCH = {"stale": ["Modules"], "missing": ["use of redis"], "report": "architecture report body"}


class FakeAgent:
    def __init__(self, std: dict[str, Any], arch: dict[str, Any]) -> None:
        self.out = {"standards": std, "architecture-check": arch}
        self.calls: list[StepCall] = []

    def run(self, call: StepCall) -> Result:
        self.calls.append(call)
        return Result(output=self.out[call.step], log="ok")


def test_the_sweep_writes_a_report_from_the_findings(repo: Path) -> None:
    agent = FakeAgent(STD, ARCH)
    assert sweep.cmd_sweep(repo, issue=True, agent=agent, now=NOW) == 0
    date = time.strftime("%Y-%m-%d", time.gmtime(NOW))
    text = (repo / ".factory" / "sweeps" / f"{date}.md").read_text()
    assert f"# Drift sweep {date}" in text and "## Standards findings (2)" in text
    assert "major src/a.ts:2 dup of b.ts" in text
    assert "- Modules" in text and "- use of redis" in text
    assert "standards report body" in text and "architecture report body" in text
    assert "Nothing was changed" in text
    issue = (repo / ".factory" / "sweeps" / f"{date}-issue.md").read_text()
    assert "Standards: major src/a.ts:2 dup of b.ts" in issue and "naming" not in issue
    assert "Architecture document is stale: Modules" in issue
    assert "Decision without an ADR: use of redis" in issue


def test_the_sweep_runs_both_reviews_on_the_whole_repo_and_changes_nothing(repo: Path) -> None:
    agent = FakeAgent(STD, ARCH)
    head = git(repo, "rev-parse", "HEAD")
    assert sweep.cmd_sweep(repo, agent=agent, now=NOW) == 0
    assert [c.step for c in agent.calls] == ["standards", "architecture-check"]
    assert all(c.inputs["scope"] == "repo" for c in agent.calls)
    assert git(repo, "rev-parse", "HEAD") == head
    assert git(repo, "status", "--porcelain", "--", ".", ":!.factory") == ""  # no evidence left
    assert git(repo, "branch", "--list") == "* main"  # no branch, no PR


def test_a_clean_sweep_says_so_and_writes_no_issue(repo: Path) -> None:
    agent = FakeAgent({"findings": [], "report": "ok"},
                      {"stale": [], "missing": [], "report": "current"})  # fmt: skip
    assert sweep.cmd_sweep(repo, issue=True, agent=agent, now=NOW) == 0
    folder = repo / ".factory" / "sweeps"
    assert [p.name for p in folder.iterdir()] == [
        f"{time.strftime('%Y-%m-%d', time.gmtime(NOW))}.md"
    ]
    assert "No drift found" in next(folder.iterdir()).read_text()


def test_the_report_and_issue_text_are_built_from_findings_alone() -> None:
    found = {"standards": findings_of(STD), "stale": ["A"], "missing": [], "reports": {}}
    text = sweep.report("2026-12-12", "a" * 40, found)
    assert "`aaaaaaaaaaaa`" in text and "- A" in text and "decisions without an ADR (0)" in text
    assert sweep.issue_text("2026-12-12", found).splitlines()[0].startswith("# Fix the drift")


def test_the_sweep_flow_is_valid_and_uses_the_release_steps() -> None:
    from factory_engine.loader import SHIPPED, load_merged, load_stepdefs
    from factory_engine.validator import validate_file

    defs = load_stepdefs(SHIPPED / "steps")
    path = SHIPPED / "flows" / "sweep.yaml"
    assert validate_file(path, defs) == []
    uses = {s.id: s.uses for s in load_merged(path)[0].steps}
    assert uses == {
        "standards": "standards-review",
        "architecture-check": "architecture-check",
        "maintain-verify": "maintain-verify",  # the verify skill's upkeep, skipped without one
    }
