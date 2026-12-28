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


# Hidden tests as the writer returns them: Python files that reach the app over HTTP. The app is
# `python3 -m http.server` in the release checkout, so a file the builder adds is a route.
PASSING = (
    "import os, urllib.request\n"
    "urllib.request.urlopen(os.environ['FACTORY_APP_URL'] + '/').read()\n"
)
NEEDS_LIMIT = (  # fails until the builder's fix turn writes the limit into src/limit.js
    "import os, urllib.error, urllib.request\n"
    "try:\n"
    "    body = urllib.request.urlopen(os.environ['FACTORY_APP_URL'] + '/src/limit.js').read()\n"
    "except urllib.error.HTTPError as e:\n"  # absent on the base commit: a failing check, no crash
    "    print('FACTORY-OBSERVED: GET /src/limit.js answered', e.code)\n"
    "    raise SystemExit(1)\n"
    "if b'429' not in body:\n"
    "    print('FACTORY-OBSERVED: GET /src/limit.js answered 200 and the body lacks the limit')\n"
    "    raise SystemExit(1)\n"
)
NEEDS_EXTRA = (  # fails until the fix turn edits src/extra.js: a file the builder made, not listed
    "import os, urllib.error, urllib.request\n"
    "try:\n"
    "    body = urllib.request.urlopen(os.environ['FACTORY_APP_URL'] + '/src/extra.js').read()\n"
    "except urllib.error.HTTPError as e:\n"  # absent on the base commit: a failing check, no crash
    "    print('FACTORY-OBSERVED: GET /src/extra.js answered', e.code)\n"
    "    raise SystemExit(1)\n"
    "if b'429' not in body:\n"
    "    print('FACTORY-OBSERVED: GET /src/extra.js answered 200 and the body lacks the limit')\n"
    "    raise SystemExit(1)\n"
)


def needs(name: str) -> str:  # fails until a fix round writes the limit into src/<name>.js
    return NEEDS_EXTRA.replace("extra", name)


BROKEN = "def broken(:\n"
LIMIT = "module.exports = (n) => (n > 5 ? 429 : 201);\n"


def answer(*codes: str) -> dict[str, Any]:
    tests = [{"requirement": f"the form answers 429 on the sixth post ({n})", "surface": "http",
              "covers": ["ac-1"], "code": c} for n, c in enumerate(codes, 1)]  # fmt: skip
    return {
        "scenarios": [{"text": "POST six times: the sixth is a 429"}],
        "statesNone": "the issue names no state",
        "tests": tests,
    }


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

    def __init__(
        self,
        writer: dict[str, Any] | None,
        buggy: bool = False,
        extra: bool = False,
        refuse: bool = False,
        rounds: tuple[str, ...] = (),
        broken: tuple[str, ...] = (),
    ) -> None:
        self.broken = broken or rounds  # files src/<name>.js the build leaves failing
        self.rounds = rounds  # files src/<name>.js the build leaves broken; fix round i mends [i]
        self.writer = writer
        self.refuse = refuse  # the fix turn changes nothing, as the real builder did in w40
        self.issues: list[Any] = []  # the issue each fix turn's brief carried
        self.extra = extra  # the builder also made src/extra.js, which change.md does not list
        self.kind = "api" if extra else "other"  # a typed requirement files a `proof` record
        self.buggy = buggy  # the first build forgets the limit; a hidden-test fix turn adds it
        self.calls: list[str] = []
        self.told: list[str] = []  # what each hidden-test fix turn was told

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
        if call.inputs.get("kind") == "hidden":  # the fix turn: the missing route
            self.told.append(str(call.inputs.get("log")))
            self.issues.append(call.inputs.get("issue"))
            if self.refuse:
                return Result(output={"status": "built", "notes": "out of M1's scope"})
            if self.broken:
                i = len(self.told) - 1
                name = self.rounds[i] if i < len(self.rounds) else f"noise{i}"
                (wt / "src" / f"{name}.js").write_text(LIMIT if i < len(self.rounds) else "// x\n")
                git(wt, "add", "-A")
                git(wt, "commit", "-qm", f"fix: round {i + 1}\n\nreq-1")
                return Result(output={"evidence": []})
            (wt / "src" / ("extra.js" if self.extra else "limit.js")).write_text(LIMIT)
            if self.extra:  # and a piece the build left out entirely: a new file in a new subfolder
                (wt / "src" / "sub").mkdir()
                (wt / "src" / "sub" / "added.js").write_text(LIMIT)
            git(wt, "add", "-A")
            if git(wt, "status", "--porcelain"):
                git(wt, "commit", "-qm", "fix: answer limit\n\nreq-1")
            return Result(output={"evidence": []})
        for name, text in {
            f"changes/{SLUG}/change.md": CHANGE_MD.replace(
                "req-1:", f"req-1 [{self.kind}; ac: ac-1]:", 1
            ),
            "src/limit.js": LIMIT.replace("429", "200") if self.buggy else LIMIT,
            "tests/limit.test.js": "// req-1\n",
            **({"src/extra.js": LIMIT.replace("429", "200")} if self.extra else {}),
            **{f"src/{n}.js": LIMIT.replace("429", "200") for n in self.broken},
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
        return Result(output={"testedRevision": exp["candidate"],
                              "holdoutDigest": exp["holdoutDigest"], "requirements": rows})  # fmt: skip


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
    """The light walks, side by side: each is ten seconds of real git, so they share the clock."""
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
        mp.setattr("factory_engine.questions.take_default", lambda r, q: False)  # parks wait
        jobs = {
            "written": Scripted(answer(PASSING, PASSING)),
            "fixed": Scripted(answer(PASSING, NEEDS_LIMIT), buggy=True),
            "extra": Scripted(answer(PASSING, NEEDS_EXTRA), buggy=True, extra=True),
            "writer-error": Scripted(answer(PASSING, BROKEN)),
            "refused": Scripted(None),
            "progress": Scripted(
                answer(PASSING, *(needs(n) for n in "abc")), rounds=("a", "b", "c")
            ),
            "stalled": Scripted(
                answer(PASSING, needs("a"), needs("b")), rounds=(), broken=("a", "b")
            ),
            "refuses": Scripted(answer(PASSING, NEEDS_LIMIT), buggy=True, refuse=True),
        }
        repos = {name: make_repo(root, f"app-{name}") for name in jobs}
        with ThreadPoolExecutor(len(jobs)) as pool:
            done = {n: pool.submit(walk, repos[n], a) for n, a in jobs.items()}
            return {n: f.result() for n, f in done.items()}


def test_a_light_change_walks_from_the_issue_to_the_release_pr(walks: dict[str, Walk]) -> None:
    w = walks["written"]
    assert (w.rec.status, w.code) == ("done", 0), (w.rec.reason, w.agent.calls)
    body = w.gh("gh.body")  # the release step opened the PR
    assert "## Proof" in body and "**req-1:**" in body
    assert "hidden test test-1:** PASS" in body and "hidden test test-2:** PASS" in body
    assert "**Final check:** code-run, 2 tests" in body
    assert "pr merge" in w.gh("gh.log")  # ci-paths says ship: armed for auto-merge
    assert "planner" not in w.agent.calls  # the light path has no planner
    assert "verifier" not in w.agent.calls  # and no agent final check: code ran the hidden tests


def test_a_failing_hidden_test_gets_one_fix_turn_and_only_it_runs_again(
    walks: dict[str, Walk],
) -> None:
    w = walks["fixed"]
    assert (w.rec.status, w.code) == ("done", 0), (w.rec.reason, w.agent.calls)
    assert w.agent.calls.count("builder") == 2 and "verifier" not in w.agent.calls
    [told] = w.agent.told  # what the builder was told: the requirement and the status code only
    assert "sixth post" in told and "answered 200 and the body lacks" in told
    assert "urlopen" not in told and "test-2" not in told and "b'429'" not in told
    body = w.gh("gh.body")
    assert "hidden test test-1:** PASS" in body and "hidden test test-2:** PASS" in body
    assert "pr merge" in w.gh("gh.log")  # a fixed failure is no reason to hold the merge


def test_a_fix_turn_may_edit_a_file_the_session_built_and_no_agent_checks_the_release(
    walks: dict[str, Walk],
) -> None:
    w = walks["extra"]  # a typed requirement (a `proof` record) with builder proof, one fix turn
    assert (w.rec.status, w.code) == ("done", 0), (w.rec.reason, w.agent.calls)
    assert w.agent.calls.count("builder") == 2 and "verifier" not in w.agent.calls
    body = w.gh("gh.body")
    assert "hidden test test-2:** PASS" in body and "FAIL" not in body.split("## Proof")[1]
    assert "pr merge" in w.gh("gh.log")


def test_a_test_broken_on_the_base_gets_one_repair_turn_and_is_dropped_before_the_build(
    walks: dict[str, Walk],
) -> None:
    w = walks["writer-error"]
    assert (w.rec.status, w.code) == ("done", 0), (w.rec.reason, w.agent.calls)
    # the answer and one repair turn; the kept test passes on the base, but the writer never called
    # its requirement new, so there is no rewrite (the PR flags it for sampling instead)
    assert w.agent.calls.count("holdout-writer") == 2
    body = w.gh("gh.body")
    assert "## Before merge" not in body and "hidden test test-1:** PASS" in body
    assert "test-2" not in body and "pr merge" in w.gh("gh.log")  # dropped, not parked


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
    data = (  # the issue names a migration: the design step runs first, then the planner
        "## Data model\n```mermaid\nerDiagram\n  INVOICE ||--o{ LINE : has\n```\n"
        "## Decision\nChose a new table over a JSON column because it can be queried.\n"
        "## Migration plan\n1. Add the table. Rollback: drop it.\n"
    )
    planner = FakeAgent({"documents": {"data": data}}, good())
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("HOME", str(tmp_path / "home"))
        code = cli_plan.plan_issue(
            repo, str(tmp_path / "issue.md"), HEAVY, defs, agent=planner, out=lines.append
        )
    assert code == 0 and len(planner.calls) == 2, lines
    assert planner.calls[0].inputs["parts"] == ["data"]  # the design, decided before the plan
    assert planner.calls[1].inputs["design"]["documents"]["data"] == data
    assert any(ln.startswith("approve it by running") for ln in lines)
    assert GitRefStore(repo, HEAVY).load() is None  # nothing went GO: a person approves


def test_a_fix_turn_that_changes_nothing_parks_with_its_own_reason_and_got_the_issue(
    walks: dict[str, Walk],
) -> None:
    w = walks["refuses"]  # w40: the parked reason was a note about other milestones, not this
    assert w.rec.status == "park", (w.rec.status, w.agent.calls)
    # req-10: a fix that changed nothing is a round without progress; two in a row park the run
    assert "no progress in 2 consecutive fix rounds" in w.rec.reason
    assert "no other milestone" not in w.rec.reason
    assert w.agent.issues and "rate limit" in str(w.agent.issues[0]).lower()


def test_the_loop_keeps_fixing_on_partial_progress_until_the_tests_pass(
    walks: dict[str, Walk],
) -> None:
    w = walks["progress"]  # three failing tests, one mended per round: passes on round 3
    assert (w.rec.status, w.code) == ("done", 0), (w.rec.reason, w.agent.calls)
    assert w.agent.calls.count("builder") == 4  # the build and three fix rounds
    body = w.gh("gh.body")
    assert "fix round 1: 2 failing, 1 newly passing" in body
    assert (
        "fix round 3: 0 failing, 1 newly passing" in body
        and "FAIL" not in body.split("## Proof")[1]
    )


def test_two_rounds_without_a_newly_passing_test_stop_the_line_and_park(
    walks: dict[str, Walk],
) -> None:
    w = walks["stalled"]
    assert w.rec.status == "park", (w.rec.status, w.agent.calls)
    assert w.agent.calls.count("builder") == 3  # the build and exactly two fix rounds
    assert "stop the line" in w.rec.reason and "sixth post" in w.rec.reason
