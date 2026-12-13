"""The dry walk: a tiny real git repo, `factory plan --issue` on the light path, then the whole run
through the shipped flows with every agent a scripted fake and `gh` a script on PATH. Real git,
real step code, real receipts: only the model and the network are faked. A contract between two
parts that nobody checked (a plan with no `setup`, a step output its schema rejects, an outcome no
flow routes) fails here instead of in a live run."""

from __future__ import annotations

import os
import stat
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from factory_engine import cli_go, cli_owner, cli_plan, portset
from factory_engine.cli_owner import cmd_run_issue
from factory_engine.loader import SHIPPED, load_stepdefs
from factory_engine.ports import Result, StepCall
from factory_engine.record import RunRecord
from factory_engine.store import GitRefStore, MemoryStore
from factory_engine.trackers import FakeTracker, TrackerConfig

SLUG = "rate-limit"
ISSUE = "# Rate limit the form\n\nAnswer 429 when a client posts more than 5 times a minute.\n"
CHANGE_MD = """# Change: rate-limit
## Problem
Rate limit the form.
## Requirements
- req-1: When a client posts more than 5 times a minute, the system shall answer 429.
## Files
- `src/limit.js`
- `tests/limit.test.js`
## Check
`test -f src/limit.js`
"""
PROFILE = """tracker:
  type: github
checks:
  - command: "test -f package.json"
start: "python3 -m http.server $PORT"
health: "http://127.0.0.1:$PORT/"
"""
FAKE_GH = """#!/usr/bin/env bash
# a gh that records what it was asked and answers like a clean, open PR
D="$(git rev-parse --path-format=absolute --git-common-dir)"  # per repo: two walks run at once
echo "$@" >> "$D/gh.log"
case "$1 $2" in
  "pr create")
    while [ $# -gt 0 ]; do
      if [ "$1" = "--body" ]; then printf '%s' "$2" > "$D/gh.body"; fi
      if [ "$1" = "--head" ]; then printf '%s' "$2" > "$D/gh.head"; fi
      shift
    done
    echo "https://github.test/o/r/pull/1" ;;
  "pr view") printf '{"number":1,"url":"https://github.test/o/r/pull/1","state":"OPEN","headRefOid":"%s","headRefName":"%s","baseRefName":"main","baseRefOid":"x","mergeStateStatus":"CLEAN","mergeCommit":null,"isDraft":false,"autoMergeRequest":null}' "$(git rev-parse HEAD)" "$(cat "$D/gh.head")" ;;
  "pr checks") echo "[]" ;;
  "pr list") echo "[]" ;;
  *) ;;
esac
"""


def git(repo: Path, *args: str) -> str:
    p = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
        capture_output=True, text=True,
    )  # fmt: skip
    assert p.returncode == 0, p.stdout + p.stderr
    return p.stdout.strip()


class Scripted:
    """The agent port: answers by role, never starts a model. `writer` is what the hidden-check
    writer returns (None: no JSON, twice); `calls` is every role asked, in order."""

    def __init__(self, writer: dict[str, Any] | None) -> None:
        self.writer = writer
        self.calls: list[str] = []

    def run(self, call: StepCall) -> Result:
        role = call.role or call.name
        self.calls.append(role)
        if role == "holdout-writer":
            return Result(output=self.writer, log="" if self.writer else "no JSON answer")
        if role == "builder":
            return self.build(call)
        if role == "verifier":
            return self.verify(call)
        return Result(log=f"the dry walk has no answer for `{role}`")

    def build(self, call: StepCall) -> Result:
        wt = Path(call.inputs["worktree"])
        for name, text in {
            f"changes/{SLUG}/change.md": CHANGE_MD,
            "src/limit.js": "module.exports = (n) => (n > 5 ? 429 : 201);\n",
            "tests/limit.test.js": "// req-1\n",
        }.items():
            (wt / name).parent.mkdir(parents=True, exist_ok=True)
            (wt / name).write_text(text)
        git(wt, "add", "-A")
        if git(wt, "status", "--porcelain"):
            git(wt, "commit", "-qm", "feat: rate limit\n\nreq-1")
        evidence = [{"req": "req-1", "command": "test -f src/limit.js", "observed": "ok",
                     "result": "PASS"}]  # fmt: skip
        return Result(output={"evidence": evidence})

    def verify(self, call: StepCall) -> Result:
        exp = call.inputs["expected"]
        rows = [{"id": r["id"], "result": "PASS", "inputHash": r["inputHash"],
                 "candidate": exp["candidate"], "command": "test -f src/limit.js",
                 "observed": "ok"} for r in exp["requirements"]]  # fmt: skip
        hidden = [{"id": f"scenario-{n}", "result": "PASS"}
                  for n, _ in enumerate((self.writer or {}).get("scenarios", []), 1)]  # fmt: skip
        return Result(output={"testedRevision": exp["candidate"],
                              "holdoutDigest": exp["holdoutDigest"], "requirements": rows,
                              "scenarios": hidden})  # fmt: skip


RECORDS: dict[tuple[Path, str], MemoryStore] = {}


def in_memory(repo: Path, slug: str) -> MemoryStore:
    """A run record kept in memory (the walk is about the steps, not git refs: 70 updates of the
    ref store are 6 of the walk's 16 seconds). The GO record is read from git once."""
    mem = RECORDS.setdefault((repo, slug), MemoryStore())
    if mem.load() is None and (real := GitRefStore(repo, slug).load()) is not None:
        mem.init(real)
    return mem


def make_repo(root: Path, name: str) -> Path:
    """A tiny app: a package.json and a lockfile, a profile, a remote on disk."""
    origin, repo = root / f"{name}.git", root / name
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    for file, text in {
        "package.json": '{"name": "demo", "version": "1.0.0"}\n',
        "package-lock.json": "{}\n",
        "ARCHITECTURE.md": "# Architecture\n\nOne module: src/.\n",
        ".gitignore": "node_modules/\n.factory/runs/\n.factory/plans/\n",
        ".factory/factory.yaml": PROFILE,
        ".github/ci-paths.json": '{"rules": [{"paths": ["*"], "tier": "ship", "run": "all"}]}\n',
        "src/index.js": "module.exports = 1;\n",
    }.items():
        (repo / file).parent.mkdir(parents=True, exist_ok=True)
        (repo / file).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "origin", "main")
    git(repo, "fetch", "-q", "origin")
    git(repo, "branch", "--set-upstream-to=origin/main", "main")
    return repo


@dataclass
class Walk:
    repo: Path
    agent: Scripted
    code: int
    rec: RunRecord

    def gh(self, name: str) -> str:
        return (self.repo / ".git" / name).read_text()


def walk(repo: Path, agent: Scripted) -> Walk:
    """plan (light) -> GO -> run, all through the shipped code; returns the finished record."""
    (repo.parent / f"{repo.name}-issue.md").write_text(ISSUE)
    tracker = FakeTracker(author="owner")
    TRACKERS[repo] = tracker
    defs = load_stepdefs(SHIPPED / "steps")
    lines: list[str] = []
    issue = str(repo.parent / f"{repo.name}-issue.md")
    assert cli_plan.plan_issue(repo, issue, SLUG, defs, out=lines.append) == 0, lines
    code = cmd_run_issue(
        repo, "1", defs=defs, tracker=tracker, cfg=TrackerConfig(type="github", owner="owner"),
        agent=agent,
    )  # fmt: skip
    rec = RECORDS[(repo, SLUG)].load()
    assert rec is not None
    return Walk(repo, agent, code, rec)


TRACKERS: dict[Path, FakeTracker] = {}


@pytest.fixture(scope="module")
def walks(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Walk]:
    """Both light walks, side by side: each is ten seconds of real git, so they share the clock."""
    root = tmp_path_factory.mktemp("dry")
    bin_dir = root / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(FAKE_GH)
    # the lockfile's install command (`npm ci`) is stubbed: it only has to leave a file behind
    (bin_dir / "npm").write_text(
        "#!/usr/bin/env bash\nmkdir -p node_modules && touch node_modules/.ok\n"
    )
    for tool in ("gh", "npm"):
        (bin_dir / tool).chmod((bin_dir / tool).stat().st_mode | stat.S_IEXEC)
    with pytest.MonkeyPatch.context() as mp:
        (root / "home").mkdir()
        mp.setenv("HOME", str(root / "home"))
        mp.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
        mp.setattr(cli_owner, "GitRefStore", in_memory)
        mp.setattr(portset, "GitRefStore", in_memory)
        mp.setattr(cli_go, "open_tracker", lambda repo: TRACKERS[repo])
        jobs = {
            "written": Scripted({"scenarios": [{"text": "POST six times: the sixth is a 429"}]}),
            "refused": Scripted(None),
        }
        repos = {name: make_repo(root, f"app-{name}") for name in jobs}
        with ThreadPoolExecutor(len(jobs)) as pool:
            done = {n: pool.submit(walk, repos[n], a) for n, a in jobs.items()}
            return {n: f.result() for n, f in done.items()}


def test_a_light_change_walks_from_the_issue_to_the_release_pr(walks: dict[str, Walk]) -> None:
    w = walks["written"]
    assert (w.rec.status, w.code) == ("done", 0), (w.rec.reason, w.agent.calls)
    body = w.gh("gh.body")  # the release step opened the PR
    assert "## Proof" in body and "**req-1:**" in body and "hidden check scenario-1" in body
    assert "pr merge" in w.gh("gh.log")  # ci-paths says ship: armed for auto-merge
    assert "planner" not in w.agent.calls  # the light path has no planner


def test_a_writer_that_fails_twice_still_releases_with_the_note_and_no_auto_merge(
    walks: dict[str, Walk],
) -> None:
    w = walks["refused"]
    assert (w.rec.status, w.code) == ("done", 0), (w.rec.reason, w.agent.calls)
    assert w.agent.calls.count("holdout-writer") == 2
    assert "hidden checks: writer failed" in w.gh("gh.body")
    assert "pr merge" not in w.gh("gh.log")  # no hidden checks ran: the owner merges it


def test_an_issue_naming_a_high_tier_kind_parks_for_approval(tmp_path: Path) -> None:
    from tests.test_plan import RULE, FakeAgent, good
    from tests.test_plan import SLUG as HEAVY

    repo = make_repo(tmp_path, "app-high")
    (repo / "AGENTS.md").write_text(f"# Rules\n\n- {RULE}\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "rules")
    (tmp_path / "issue.md").write_text("# Add a billing migration\n\nMove invoices.\n")
    defs = load_stepdefs(SHIPPED / "steps")
    lines: list[str] = []
    planner = FakeAgent(good())
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("HOME", str(tmp_path / "home"))
        code = cli_plan.plan_issue(
            repo, str(tmp_path / "issue.md"), HEAVY, defs, agent=planner, out=lines.append
        )
    assert code == 0 and len(planner.calls) == 1, lines
    assert any(ln.startswith("approve it by running") for ln in lines)
    assert GitRefStore(repo, HEAVY).load() is None  # nothing went GO: a person approves
