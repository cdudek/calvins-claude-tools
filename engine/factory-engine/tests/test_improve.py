"""L1: `factory improve` ranks patterns from fixture run folders; `--propose` drafts fixes with a
fake agent and a fake `gh`, and code enforces the paths and the cited evidence."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from factory_engine import improve, ledger
from factory_engine.cli import main
from factory_engine.ports import Result, StepCall
from factory_engine.questions import ANSWERED
from factory_engine.record import RunRecord
from factory_engine.stepkit.kit import RealShell
from factory_engine.store import GitRefStore

NOW = 1_800_000_000.0
DAY = 86400.0
URL = "https://github.com/o/r/pull/9"
FINDING = {"file": "src/mod/a.ts", "line": 4, "message": "no access declared",
           "rule": "core STR-6: Every operation declares its access", "severity": "major"}  # fmt: skip


def git(repo: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@x",
           "GIT_COMMITTER_NAME": "a", "GIT_COMMITTER_EMAIL": "a@x"}  # fmt: skip
    p = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, env=env
    )
    return p.stdout.strip()


class FakeGh:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        if argv[0] != "gh":
            return RealShell().run(argv, cwd)
        self.calls.append(argv)
        return (0, URL) if argv[1:3] in (["pr", "create"], ["pr", "merge"]) else (1, "gh: no")


class FakeAgent:
    def __init__(
        self, edit: dict[str, str], cites: list[str] | None, out: dict[str, Any] | None = None
    ) -> None:
        self.edit, self.cites, self.out = edit, cites, out or {}
        self.calls: list[StepCall] = []

    def run(self, call: StepCall) -> Result:
        self.calls.append(call)
        for name, text in self.edit.items():
            path = Path(call.cwd or ".") / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return Result(output={"summary": "Add the rule. It stops the finding.",
                              "evidenceRuns": self.cites or [], **self.out}, log="ok")  # fmt: skip


def run(repo: Path, rid: str, age_days: float, **kw: Any) -> None:
    rec = RunRecord(run_id=rid, flow="change", status="done", started=NOW - age_days * DAY, **kw)
    GitRefStore(repo, rid).init(rec)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", str(origin))
    repo = tmp_path / "app"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "AGENTS.md").write_text("# rules\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "origin", "main")
    item = {"id": "item-1", "step": "standards", "reason": "major x", "finding": FINDING}
    run(repo, "r1", 1, items=[item, {**item, "id": "item-2"}])
    run(repo, "r2", 2, items=[item], outcomes={"fix-suites": "exhausted", "gate": "passed"})
    run(
        repo,
        "r3",
        3,
        items=[
            {
                "id": "i",
                "step": "standards",
                "finding": {**FINDING, "rule": "x: y", "severity": "minor", "file": "docs/b.md"},
                "reason": "m",
            }
        ],
    )
    run(repo, "old", 60, outcomes={"fix-suites": "exhausted"})
    ledger.add(repo, "r1", {"t": "nochange", "M": "M1", "T": "gap"})
    ledger.add(repo, "r1", {"t": "verify", "M": "M1", "req": "req-1", "result": "PASS"})
    ledger.add(repo, "r2", {"t": "verify", "M": "M1", "req": "req-2", "result": "UNPROVEN"})
    return repo


def keys(repo: Path, since: float | None = None) -> list[improve.Pattern]:
    return improve.collect(repo, since, FakeGh(), NOW)


def test_keys_class_and_order(repo: Path) -> None:
    pats = keys(repo)
    by = {p.key: p for p in pats}
    top = "finding|standards|core STR-6|src/mod/*.ts"
    assert pats[0].key == top  # 3 occurrences x weight 3 beats everything else
    assert by[top].cls == "repo" and len(by[top].signals) == 3 and by[top].runs == ["r1", "r2"]
    assert (
        by["exhausted|fix-suites"].cls == "factory" and len(by["exhausted|fix-suites"].signals) == 2
    )
    assert "finding|standards|x|docs/*.md" in by  # a minor finding is its own, lighter pattern
    assert by["verdict|UNPROVEN"].signals[0].where == "M1 req-2"
    assert "nochange|fix" in by and not any(k.startswith("verdict|PASS") for k in by)
    assert [p.score for p in pats] == sorted((p.score for p in pats), reverse=True)


def test_recency_and_since(repo: Path) -> None:
    pats = {p.key: p for p in keys(repo)}
    recent = pats["finding|standards|x|docs/*.md"].score  # 1 x 1 + recency
    assert 1.0 < recent < 3.0
    older = {p.key: p for p in keys(repo, NOW - 30 * DAY)}  # `old` (60 days) drops out
    assert len(older["exhausted|fix-suites"].signals) == 1
    assert older["exhausted|fix-suites"].runs == ["r2"]


def test_conflict_item_and_owner_answer_and_park(repo: Path) -> None:
    reason = 'plan contradicts repo rule: "r" (docs/ADR.md) vs plan "p" [M1/T1]: why'
    q_park = {
        "id": "stop-1",
        "kind": "stop",
        "status": ANSWERED,
        "answer": "a",
        "text": "Take M1 up again?",
        "step": "build",
    }
    q_ans = {"id": "d-1", "kind": "decision", "status": ANSWERED, "answer": "b", "text": "Which?"}
    run(
        repo,
        "r4",
        0,
        items=[{"id": "i", "step": "plan", "reason": reason}],
        questions=[q_park, q_ans],
    )
    by = {p.key: p for p in keys(repo)}
    assert by["conflict|docs/ADR.md"].cls == "repo"
    assert by["park|build"].cls == "factory" and by["owner|decision"].cls == "factory"
    assert by["conflict|docs/ADR.md"].signals[0].quote.startswith("plan contradicts")


def test_report_files(repo: Path) -> None:
    assert main(["improve", "--repo", str(repo), "--json"]) == 0
    d = repo / ".factory" / "improve"
    (js,) = d.glob("report-*.json")
    (md,) = d.glob("report-*.md")
    rows = json.loads(js.read_text())
    assert rows[0]["rank"] == 1 and rows[0]["runs"] == ["r1", "r2"] and rows[0]["count"] == 3
    assert {"run", "where", "quote"} <= set(rows[0]["evidence"][0])
    text = md.read_text()
    assert "src/mod/a.ts:4: no access declared" in text and "`exhausted|fix-suites`" in text
    assert "r1" in text and "**Score:**" in text


def rows_of(repo: Path) -> list[dict[str, Any]]:
    return improve.write_report(repo, keys(repo), "2027-01-01") and json.loads(
        (repo / ".factory/improve/report-2027-01-01.json").read_text()
    )


def test_repo_proposal_is_a_pr_on_its_own_branch_armed_for_auto_merge(repo: Path) -> None:
    gh = FakeGh()
    agent = FakeAgent({"AGENTS.md": "# rules\n- declare access\n"}, ["r1"])
    out = improve.propose(repo, rows_of(repo), 1, "2027-01-01", agent, gh)
    assert out == [f"finding|standards|core STR-6|src/mod/*.ts: PR {URL}, merging when CI is green"]
    create, merge = gh.calls
    assert create[:3] == ["gh", "pr", "create"] and "--draft" not in create  # a draft cannot merge
    pushed = git(repo, "rev-parse", "factory-improve/2027-01-01-1")
    assert merge == ["gh", "pr", "merge", URL, "--squash", "--auto", "--match-head-commit", pushed]
    body = create[create.index("--body") + 1]
    assert "r1, r2" in body and "**Score:**" in body and "src/mod/a.ts:4" in body
    assert git(repo, "ls-remote", "--heads", "origin", "factory-improve/2027-01-01-1")
    assert agent.calls[0].role == "builder" and agent.calls[0].inputs["editOnly"] == list(
        improve.EDITABLE
    )
    assert "worktree" not in git(repo, "worktree", "list").replace("factory-improve", "")


@pytest.mark.parametrize(
    ("edit", "cites", "why"),
    [
        (
            {"src/mod/a.ts": "x", "AGENTS.md": "y"},
            ["r1"],
            "outside the allowed paths: src/mod/a.ts",
        ),
        ({"AGENTS.md": "y"}, ["nope"], "cites none"),
        ({"AGENTS.md": "y"}, [], "cites none"),
        ({}, ["r1"], "changed nothing"),
    ],
)
def test_a_bad_proposal_makes_no_pr_and_no_branch(
    repo: Path, edit: dict[str, str], cites: list[str], why: str
) -> None:
    gh = FakeGh()
    out = improve.propose(repo, rows_of(repo), 1, "2027-01-01", FakeAgent(edit, cites), gh)
    assert why in out[0]
    assert gh.calls == [] and git(repo, "ls-remote", "--heads", "origin", "factory-improve/*") == ""


def test_path_ok_blocks_escapes() -> None:
    assert improve.path_ok("AGENTS.md") and improve.path_ok("docs/standards/x.md")
    assert improve.path_ok("pkg/AGENTS.md")
    assert not improve.path_ok("src/a.ts") and not improve.path_ok("docs/../src/a.ts")
    assert not improve.path_ok("/etc/AGENTS.md") and not improve.path_ok(".github/workflows/ci.yml")


def test_factory_pattern_gets_a_written_proposal_and_no_pr(repo: Path) -> None:
    rows = [r for r in rows_of(repo) if r["key"] == "exhausted|fix-suites"]
    gh = FakeGh()
    agent = FakeAgent(
        {}, ["r2"], {"proposal": "Raise the fix budget.", "diff": "--- a/f.yaml\n+++ b/f.yaml"}
    )
    out = improve.propose(repo, rows, 1, "2027-01-01", agent, gh)
    path = repo / ".factory" / "improve" / "proposals" / "2027-01-01-1.md"
    assert out == [f"exhausted|fix-suites: proposal {path}"]
    text = path.read_text()
    assert "Raise the fix budget." in text and "```diff" in text and "r2" in text
    assert gh.calls == [] and agent.calls[0].role == "improver"
    assert git(repo, "status", "--porcelain", "--", "AGENTS.md") == ""


def test_factory_proposal_must_cite_evidence(repo: Path) -> None:
    rows = [r for r in rows_of(repo) if r["key"] == "exhausted|fix-suites"]
    out = improve.propose(repo, rows, 1, "2027-01-01", FakeAgent({}, ["zzz"]), FakeGh())
    assert "cites none" in out[0]
    assert not (repo / ".factory" / "improve" / "proposals").exists()


# ---- a check in the repo's own tooling, accepted only if it catches the evidence ----

RULE = "import sys\nsys.exit(1 if 'BAD' in open('src.txt').read() else 0)\n"


def with_check(repo: Path) -> str:
    """The repo's check command, a bad commit it should catch, and main left clean."""
    (repo / ".factory").mkdir(exist_ok=True)
    (repo / ".factory" / "factory.yaml").write_text(
        "checks:\n  - command: python3 tests/check_rule.py\n"
    )
    (repo / "src.txt").write_text("fine\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "check wiring")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-q", "-b", "bad")
    (repo / "src.txt").write_text("BAD\n")
    git(repo, "commit", "-qam", "the bad change")
    bad = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    return bad


def test_auto_merge_false_leaves_the_improve_pr_to_the_owner(repo: Path) -> None:
    (repo / ".factory").mkdir(exist_ok=True)
    (repo / ".factory" / "factory.yaml").write_text("autoMerge: false\n")
    gh = FakeGh()
    agent = FakeAgent({"AGENTS.md": "# rules\n- declare access\n"}, ["r1"])
    out = improve.propose(repo, rows_of(repo), 1, "2027-01-01", agent, gh)
    assert out == [f"finding|standards|core STR-6|src/mod/*.ts: PR {URL}"]
    assert [c[:3] for c in gh.calls] == [["gh", "pr", "create"]]


def test_a_check_that_fails_on_the_evidence_and_passes_on_base_is_proposed(repo: Path) -> None:
    bad = with_check(repo)
    gh = FakeGh()
    agent = FakeAgent({"tests/check_rule.py": RULE}, ["r1"], {"badRef": bad})
    out = improve.propose(repo, rows_of(repo), 1, "2027-01-01", agent, gh)
    assert out == [f"finding|standards|core STR-6|src/mod/*.ts: PR {URL}, merging when CI is green"]


@pytest.mark.parametrize("rule", ["import sys\nsys.exit(0)\n", "import sys\nsys.exit(1)\n"])
def test_a_check_that_misses_the_evidence_or_fails_on_base_is_dropped(
    repo: Path, rule: str
) -> None:
    bad = with_check(repo)
    gh = FakeGh()
    agent = FakeAgent({"tests/check_rule.py": rule}, ["r1"], {"badRef": bad})
    out = improve.propose(repo, rows_of(repo), 1, "2027-01-01", agent, gh)
    assert "check rejected" in out[0] and gh.calls == []


def test_a_check_with_no_evidence_ref_is_dropped(repo: Path) -> None:
    with_check(repo)
    agent = FakeAgent({"tests/check_rule.py": RULE}, ["r1"])
    out = improve.propose(repo, rows_of(repo), 1, "2027-01-01", agent, FakeGh())
    assert "check rejected" in out[0] and "badRef" in out[0]


def test_lint_config_and_test_paths_are_allowed_code_is_not() -> None:
    assert improve.path_ok("eslint.config.mjs") and improve.path_ok("tests/test_rule.py")
    assert improve.path_ok("ruff.toml") and improve.path_ok("web/biome.json")
    assert not improve.path_ok("src/app.ts") and not improve.path_ok("package.json")


def test_the_agent_may_edit_every_path_the_post_edit_validation_accepts(repo: Path) -> None:
    from fnmatch import fnmatchcase

    agent = FakeAgent({"AGENTS.md": "# rules\n"}, ["r1"])
    improve.propose(repo, rows_of(repo), 1, "2027-01-01", agent, FakeGh())
    edit_only = agent.calls[0].inputs["editOnly"]
    accepted = ["AGENTS.md", "docs/x.md", "tests/test_orders.py", "pkg/tests/a.py",
                "src/test_orders.py", "web/orders.test.ts", "ruff.toml", "web/biome.json",
                "e2e/a.spec.ts", "pkg/orders_test.go"]  # fmt: skip
    assert all(improve.path_ok(p) for p in accepted)
    assert all(any(fnmatchcase(p, g) for g in edit_only) for p in accepted)
    assert not any(fnmatchcase("src/app.ts", g) for g in edit_only)
