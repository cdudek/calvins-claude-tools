"""One fixture per avoidable stop class from the 0.14.0 audit. Each drives the real scripts in a tiny git repo and asserts the path ends in DECIDE or OPEN
(a `NEXT:` line the coordinator can act on) and that the run continues: something is still runnable, or `done` says PARKED/SHIPPED. No test calls a model."""
import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / "plugins" / "factory" / "skills" / "run" / "scripts"
TS = SCRIPTS / "task-step.py"
TI = SCRIPTS / "test-integrity.sh"
SLUG = "2026-11-30-dead-ends"
P = f"changes/{SLUG}/plan.md"
PLAN = {"change": SLUG, "base": "main", "goalTurns": 12, "continueOnOpen": True, "requirements": ["req-1", "req-2"], "setup": "true",
        "milestones": [
            {"id": "M1", "layer": "backend", "covers": ["req-1", "req-2"], "mayTouch": ["src/extra/*"], "tasks": [
                {"id": "T1", "covers": ["req-1"], "files": ["src/a.ts"], "check": "true", "needs": [], "allowTestEdits": ["tests/a.test.ts"]},
                {"id": "T2", "covers": ["req-2"], "files": ["src/b.ts"], "check": "true", "needs": []}]},
            {"id": "M2", "layer": "backend", "covers": ["req-2"], "tasks": [
                {"id": "T3", "covers": ["req-2"], "files": ["src/c.ts"], "check": "true", "needs": []}]}]}


def gate_receipt(repo, ms="M1"):
    """The receipt of a passing gate for the milestone head, which release-merge and integrate require (the gate itself is tested in the plugin's own suite)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("ledger", SCRIPTS / "ledger.py")
    led = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(led)
    led.add(repo, SLUG, {"t": "gate", "M": ms, "codeSha": led.code_sha(repo, "HEAD")})


def git(cwd, *args, check=True):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.email=t@t", "-c", "user.name=t", *args], capture_output=True, text=True, check=check).stdout.strip()


def make(tmp_path, plan=None, files=None, env=None):
    """A repo on milestone/<slug>-M1 with the approved plan; returns (repo, owner sha)."""
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    base = {P: "# Plan\n\n```json factory\n" + json.dumps(plan or PLAN, indent=1) + "\n```\n\n## Progress log\n",
            f"changes/{SLUG}/delta.md": "### ADDED Requirements\n- req-1: When a, the system shall b [outcome-1]\n- req-2: When c, the system shall d [outcome-1]\n",
            f"changes/{SLUG}/intent.md": "- outcome-1: people do x\n", "README.md": "x\n", "tests/a.test.ts": "it('a', () => { expect(1).toBe(1) })\n", **(files or {})}
    for name, text in base.items():
        f = repo / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "plan")
    (repo / ".git/info/exclude").write_text(".worktrees/\n")
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-q", "origin", "main")
    sha = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "-qc", f"milestone/{SLUG}-M1")
    return repo, sha


def step(repo, sha, cmd, *args, ms=None, env=None):
    argv = [cmd, P, *([ms] if ms else []), *args, "--approved", sha]
    p = subprocess.run([sys.executable, str(TS), *argv], cwd=repo, capture_output=True, text=True, env=env)
    return p.returncode, p.stdout


def build(wt, name, text="x\n"):
    f = wt / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    git(wt, "add", "-A")
    git(wt, "commit", "-qm", f"build {name}")


def started(repo, sha, task):
    step(repo, sha, "target", ms="M1")
    assert step(repo, sha, "start", task, ms="M1")[0] == 0
    return repo / ".worktrees" / f"{SLUG}-M1-{task}"


def next_kind(out):
    line = next(ln for ln in out.splitlines() if ln.startswith("NEXT:"))
    return line.split()[1]


def still_runs(repo, sha, *wanted):
    """`runnable` lists the wanted tasks (the run goes on), or `done` ends PARKED/SHIPPED with its items listed."""
    out = step(repo, sha, "runnable")[1]
    return all(f"RUNNABLE {w}" in out for w in wanted), out


# 1. a file outside the plan: DECIDE, then the decision carries the task through -------------------------------

def one_next(out):
    nexts = [ln for ln in out.splitlines() if ln.startswith("NEXT:")]
    assert len(nexts) == 1, out  # exactly one next step, never two
    return nexts[0].split()[1]


def revise(repo, edit, msg="chore(factory): decided"):
    """Commit a change of the plan's json block on the milestone branch and return the commit."""
    text = (repo / P).read_text()
    a, b = text.index("```json factory\n") + len("```json factory\n"), text.index("\n```", text.index("```json factory"))
    plan = json.loads(text[a:b])
    edit(plan)
    (repo / P).write_text(text[:a] + json.dumps(plan, indent=1) + text[b:])
    git(repo, "add", P)
    git(repo, "commit", "-qm", msg)
    return git(repo, "rev-parse", "HEAD")


def test_a_file_outside_the_plan_is_decided_and_the_task_then_finishes(tmp_path):
    repo, sha = make(tmp_path)
    wt = started(repo, sha, "T1")
    build(wt, "src/a.ts")
    build(wt, "src/extra/helper.ts")
    code, out = step(repo, sha, "finish", "T1", ms="M1")
    assert code == 1 and "INTEGRITY FAIL outside task T1: src/extra/helper.ts" in out and one_next(out) == "DECIDE"
    assert "attempt" not in step(repo, sha, "items")[1] and still_runs(repo, sha, "M1 T2")[0]  # no builder retry was burned, the other task still runs

    def edit(plan):
        t1 = plan["milestones"][0]["tasks"][0]
        t1["files"].append("src/extra/helper.ts")
        t1["decided"] = [{"file": "src/extra/helper.ts", "req": "req-1", "why": "DECIDED the helper belongs to req-1"}]
    rev = revise(repo, edit)
    assert step(repo, sha, "decide", "--what", "helper file", "--why", "req-1 needs it", "--revision", rev, ms="M1")[0] == 0
    assert step(repo, sha, "refresh", ms="M1")[0] == 0
    code, out = step(repo, sha, "finish", "T1", ms="M1")
    assert code == 0 and "FINISH OK T1" in out, out


# 2. a test delete ------------------------------------------------------------------------------------------

def test_a_deleted_test_is_a_decide_and_a_protected_path_is_an_open_with_one_next_each(tmp_path):
    repo, sha = make(tmp_path)
    wt = started(repo, sha, "T1")
    build(wt, "src/a.ts")
    git(wt, "rm", "-q", "tests/a.test.ts")
    git(wt, "commit", "-qm", "delete a test")
    code, out = step(repo, sha, "finish", "T1", ms="M1")
    assert code == 1 and "the file is deleted" in out and one_next(out) == "DECIDE" and "removed: [cases]" in out
    assert still_runs(repo, sha, "M1 T2")[0]
    wt2 = started(repo, sha, "T2")
    build(wt2, "src/b.ts")
    build(wt2, ".github/workflows/ci.yml", "on: push\n")  # a protected path is never self-approved
    code, out = step(repo, sha, "finish", "T2", ms="M1")
    assert code == 1 and "CI config changed: .github/workflows/ci.yml" in out and one_next(out) == "OPEN"
    assert "--kind builder" not in out or "task-step.py open" in out


# 3. a gap plus a test change ------------------------------------------------------------------------------

def test_a_verifier_gap_runs_a_gap_round_and_a_spent_budget_opens_an_item(tmp_path):
    repo, sha = make(tmp_path)
    for t in ("T1", "T2"):
        step(repo, sha, "nochange", t, ms="M1")
    code = None
    for n in range(1, 7):
        rpt = repo / f"changes/{SLUG}/evidence/M1/verify-{n}.md"
        rpt.parent.mkdir(parents=True, exist_ok=True)
        head = git(repo, "rev-parse", "HEAD")
        rpt.write_text(f"Tested revision: {head}\nreq-1 | e | o | FAIL | gap src/extra/x.ts\nreq-2 | e | o | PASS | c\nVERDICT: FAIL\n")
        code, out = step(repo, sha, "verify", "--report", str(rpt.relative_to(repo)), ms="M1")
        assert code == 1 and next_kind(out) in ("RETRY", "OPEN")
        if next_kind(out) == "OPEN":
            break
    assert n == 6 and "NEXT: OPEN" in out and "--kind requirement" in out  # five gap rounds, then an item
    cmd = out.split("NEXT: OPEN ", 1)[1].split("\n")[0].split("; then ")[0]
    argv = [a for a in __import__("shlex").split(cmd)][2:]
    assert subprocess.run([sys.executable, str(TS), *argv], cwd=repo, capture_output=True, text=True).returncode == 0
    assert "requirement" in step(repo, sha, "items")[1]
    assert still_runs(repo, sha, "M2 T3")[0] or "DONE" in step(repo, sha, "done")[1]


def test_a_test_that_loses_an_assertion_is_a_decide_with_one_next(tmp_path):
    repo, sha = make(tmp_path)
    wt = started(repo, sha, "T1")
    build(wt, "src/a.ts")
    build(wt, "tests/a.test.ts", "it('a', () => {})\n")  # drops an assertion of an existing test: the add-only gate
    code, out = step(repo, sha, "finish", "T1", ms="M1")
    assert code == 1 and "assertions dropped" in out and one_next(out) == "DECIDE"
    assert still_runs(repo, sha, "M1 T2")[0]


# 4. a suite that is red on the base -----------------------------------------------------------------------

def test_a_suite_red_on_the_base_is_pre_existing_and_the_gate_goes_on(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["tests"] = {"suites": [{"name": "old", "cmd": "echo 'FAILED t::a'; exit 1"}, {"name": "unit", "cmd": "true"}]}
    repo, sha = make(tmp_path, plan)
    wt = started(repo, sha, "T1")
    build(wt, "src/a.ts")
    assert step(repo, sha, "finish", "T1", ms="M1")[0] == 0
    code, out = step(repo, sha, "gate", ms="M1")
    assert "GATE tests PRE-EXISTING old" in out and "GATE tests OK unit" in out and "GATE tests FAIL" not in out


# 5. the .factory refresh ----------------------------------------------------------------------------------

def test_a_factory_refresh_to_shipped_bytes_passes_and_a_hand_edit_is_an_open(tmp_path):
    home = tmp_path / "home"
    (home / ".factory").mkdir(parents=True)
    shipped = "shipped bytes\n"
    (home / ".factory" / "manifest.json").write_text(json.dumps({"task-step.py": [hashlib.sha256(shipped.encode()).hexdigest()]}))
    env = {**os.environ, "HOME": str(home)}

    def check(d, text):
        repo, sha = make(tmp_path / d, files={".factory/task-step.py": "old\n"})
        git(repo, "switch", "-qc", "task")
        (repo / ".factory/task-step.py").write_text(text)
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "refresh")
        p = subprocess.run(["bash", str(TI), str(repo), "main"], capture_output=True, text=True, env=env)
        return p.returncode, p.stdout
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    assert check("a", shipped) == (0, "INTEGRITY OK\n")
    code, out = check("b", "hand edited\n")
    assert code == 1 and "harness changed: .factory/task-step.py" in out and "NEXT: OPEN" in out


# 6. a security cap, leading to a retry in the next milestone ----------------------------------------------

def test_a_security_cap_opens_an_item_that_retries_in_a_later_milestone(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["milestones"][0]["risky"] = True
    plan["milestones"][0]["surface"] = [{"exposure": "list", "requirement": "req-1", "scenario": "s"}]
    repo, sha = make(tmp_path, plan)
    outs = [step(repo, sha, "review", "FAIL", "access-rule", ms="M1")[1] for _ in range(4)]
    assert "NEXT: OPEN" in outs[-1] and "--kind security" in outs[-1]
    cmd = outs[-1].split("NEXT: OPEN ", 1)[1].split("\n")[0]
    argv = __import__("shlex").split(cmd)[2:]
    assert subprocess.run([sys.executable, str(TS), *argv, "--retry", "M2"], cwd=repo, capture_output=True, text=True).returncode == 0
    out = step(repo, sha, "runnable")[1]
    assert "RUNNABLE M2 M2-gap" in out or "RUNNABLE M2 T3" in out, out


# 7. a credential missing for one task ---------------------------------------------------------------------

def test_a_missing_credential_holds_back_only_the_task_that_needs_it(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["preflight"] = [{"cmd": "test -f .cred", "neededBy": ["T2"]}]
    repo, sha = make(tmp_path, plan)
    code, out = step(repo, sha, "preflight")
    assert code == 1 and next_kind(out) == "RETRY"
    code, out = step(repo, sha, "preflight")
    assert code == 0 and "PREFLIGHT OPENED credential-1" in out
    ok, listing = still_runs(repo, sha, "M1 T1", "M2 T3")
    assert ok and "RUNNABLE M1 T2" not in listing, listing


# 8. owner-merge reconciliation ----------------------------------------------------------------------------

def gh_stub(tmp_path, view):
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    gh = bin_ / "gh"
    gh.write_text("#!/usr/bin/env python3\nimport json, sys\nr = json.load(open(%r))\nsys.stdout.write(json.dumps(r.get(' '.join(sys.argv[1:3]), '')))\n" % str(tmp_path / "gh.json"))
    gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
    (tmp_path / "gh.json").write_text(json.dumps(view))
    return {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}"}


def test_an_owner_merge_is_reconciled_from_the_real_merge_receipt(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["merge"] = "owner"
    plan.pop("continueOnOpen")  # without it the next milestone waits for this one's merge
    repo, sha = make(tmp_path, plan)
    for t in ("T1", "T2"):
        step(repo, sha, "nochange", t, ms="M1")
    rpt = repo / f"changes/{SLUG}/evidence/M1/verify.md"
    rpt.parent.mkdir(parents=True, exist_ok=True)
    head = git(repo, "rev-parse", "HEAD")
    rpt.write_text(f"Tested revision: {head}\nreq-1 | e | o | PASS | c\nreq-2 | e | o | PASS | c\nVERDICT: PASS\n")
    assert step(repo, sha, "verify", "--report", str(rpt.relative_to(repo)), ms="M1")[0] == 0
    gate_receipt(repo)
    view = {"number": 7, "url": "https://x/pr/7", "state": "OPEN", "headRefOid": head, "baseRefName": "main", "mergeStateStatus": "CLEAN", "mergeCommit": {"oid": "m" * 40}}
    env = gh_stub(tmp_path, {"pr view": view, "pr checks": [{"name": "ci", "bucket": "pass"}]})
    code, out = step(repo, sha, "release-merge", "--M", "M1", "--pr", "7", env=env)
    assert code == 0 and "HANDOFF https://x/pr/7" in out
    assert "owner-action" in step(repo, sha, "items")[1] and "RUNNABLE M2" not in step(repo, sha, "runnable", env=env)[1]  # M2 waits for the real merge
    env = gh_stub(tmp_path, {"pr view": {**view, "state": "MERGED"}})
    out = step(repo, sha, "runnable", env=env)[1]
    assert "RUNNABLE M2 T3" in out and "owner-action" not in step(repo, sha, "items", env=env)[1].replace("0 open", "")


# 9. nothing runnable ends PARKED --------------------------------------------------------------------------

def test_nothing_runnable_ends_parked_with_the_items_listed(tmp_path):
    repo, sha = make(tmp_path)
    step(repo, sha, "open", "--kind", "owner-action", "--what", "deploy to production", "--options", "Run it yourself|Drop it")
    step(repo, sha, "nochange", "T1", ms="M1")
    step(repo, sha, "nochange", "T2", ms="M1")
    step(repo, sha, "open", "--kind", "credential", "--cmd", "test -n \"$APP_SECRET\"", "--what", "no credential")  # a real secret stays the owner's; a file check would be an artifact line
    out = step(repo, sha, "runnable")[1]
    assert "RUNNABLE none" in out
    code, out = step(repo, sha, "done")
    assert code == 1 and "DONE PENDING verify" in out and "DONE PARKED" not in out  # a verification can still run, so the run does not park yet
    rpt = repo / f"changes/{SLUG}/evidence/M1/verify.md"
    rpt.parent.mkdir(parents=True, exist_ok=True)
    head = git(repo, "rev-parse", "HEAD")
    rpt.write_text(f"Tested revision: {head}\nreq-1 | e | o | PASS | c\nreq-2 | e | o | PASS | c\nVERDICT: PASS\n")
    assert step(repo, sha, "verify", "--report", str(rpt.relative_to(repo)), ms="M1")[0] == 0
    code, out = step(repo, sha, "done")
    assert code == 0 and "DONE PARKED" in out and "RELEASE owner-action" in out and "RELEASE credential-" in out and "DECISION 1" not in out, out  # a credential with no option is an action only the owner can take, never a question with `Owner decides`
