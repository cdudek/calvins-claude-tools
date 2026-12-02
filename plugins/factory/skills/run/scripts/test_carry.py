"""0.22 A4 and B8: a plan revision carries the run's records (GAP-FIX and DECIDED log lines, DECIDED entries, fixes.md tasks) and check-plan fails one that drops them;
a requirement that names a file no task owns is flagged at plan time."""
import copy
import json
import subprocess
import sys

from test_check_plan import SCRIPT, VALID, git, run, write_plan

FIXES = "# Fixes\n\n```json fixes\n" + json.dumps({"milestones": [], "tasks": [{"id": "F1", "M": "M1", "covers": ["req-1"], "files": ["src/fix.ts"], "check": "true", "item": "requirement-4", "why": "w"}]}, indent=1) + "\n```\n"
LOG = "\n## Progress log\nGAP-FIX M1 round=1 files=a.tsx\nDECIDED M1 gap-round-1: the same file again\n"


def cp(*args):
    p = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True)
    return p.returncode, p.stdout


def revision_repo(tmp_path):
    """Branch `run` holds the plan with the run's records; the checkout holds a revision cut from the older plan (no records)."""
    git(tmp_path, "init", "-q", "-b", "main")
    sub = tmp_path / "changes" / "x"
    plan = copy.deepcopy(VALID)
    f = write_plan(sub, plan)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "owner plan")
    git(tmp_path, "switch", "-qc", "run")
    plan["milestones"][0]["tasks"][0]["files"].append("src/new.ts")
    plan["milestones"][0]["tasks"][0]["decided"] = [{"file": "src/new.ts", "req": "req-1", "why": "DECIDED the handler lives there"}]
    write_plan(sub, plan, log=LOG)
    (sub / "fixes.md").write_text(FIXES)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "run records")
    git(tmp_path, "switch", "-q", "main")
    return f


def test_a_revision_that_drops_the_run_records_fails_and_carry_puts_them_back(tmp_path):
    f = revision_repo(tmp_path)
    code, out = cp(str(f), "--revises", "run")
    assert code == 1 and "drops 2 run record(s)" in out and "drops 1 DECIDED entry" in out and "fixes.md drops 1 fix task(s), e.g. F1" in out and "--carry" in out, out
    code, out = cp(str(f), "--carry", "run")
    assert code == 0 and "CARRIED 2 log line(s), 1 DECIDED entr" in out and "1 fix task" in out, out
    plan = json.loads(f.read_text().split("```json factory\n", 1)[1].split("\n```", 1)[0])
    t1 = plan["milestones"][0]["tasks"][0]
    assert "src/new.ts" in t1["files"] and t1["decided"][0]["file"] == "src/new.ts"
    assert "GAP-FIX M1 round=1 files=a.tsx" in f.read_text() and "F1" in (f.parent / "fixes.md").read_text()
    assert cp(str(f), "--revises", "run")[0] == 0
    assert cp(str(f), "--carry", "run") == (0, "CARRIED 0 log line(s), 0 DECIDED entries, 0 fix task(s)\n")  # idempotent
    assert cp(str(f), "--fixes", str(f.parent / "fixes.md"))[0] == 0


def test_a_revision_without_records_to_carry_passes(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    f = write_plan(tmp_path / "changes" / "x", copy.deepcopy(VALID))
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "plan")
    assert cp(str(f), "--revises", "main")[0] == 0


def delta_plan(tmp_path, line, plan=None, *extra):
    plan = plan or copy.deepcopy(VALID)
    f = write_plan(tmp_path, plan)
    (tmp_path / "delta.md").write_text("# delta\n### ADDED Requirements\n" + line + "- req-2: When ..., the system shall ... [outcome-1]\n")
    return cp(str(f), *extra)


def test_a_requirement_naming_a_file_no_task_owns_is_flagged(tmp_path):
    code, out = delta_plan(tmp_path, "- req-1: When a, the system shall write `src/api/limits.ts` [outcome-1]\n")
    assert code == 1 and "requirement req-1 names src/api/limits.ts, which no task owns" in out, out
    plan = copy.deepcopy(VALID)
    plan["milestones"][0]["tasks"][0]["files"].append("src/api/limits.ts")
    assert delta_plan(tmp_path / "b", "- req-1: When a, the system shall write `src/api/limits.ts` [outcome-1]\n", plan)[0] == 0
    plan = copy.deepcopy(VALID)
    plan["milestones"][0]["mayTouch"] = ["src/api/*"]
    assert delta_plan(tmp_path / "c", "- req-1: When a, the system shall write `src/api/limits.ts` [outcome-1]\n", plan)[0] == 0


def test_the_flag_is_a_note_for_a_plan_that_is_already_approved(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    f = write_plan(tmp_path / "changes" / "x", copy.deepcopy(VALID))
    (tmp_path / "changes" / "x" / "delta.md").write_text("# delta\n### ADDED Requirements\n- req-1: When a, the system shall write `src/api/limits.ts` [outcome-1]\n- req-2: When b, the system shall c [outcome-1]\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "plan")
    sha = git(tmp_path, "rev-parse", "HEAD")
    code, out = cp(str(f), "--approved", sha)
    assert code == 0 and "PLAN NOTE requirement req-1 names src/api/limits.ts" in out, out


def test_goal_brief_checks_a_revision_only_when_the_owner_commit_moved(tmp_path):
    import importlib.util
    from pathlib import Path
    here = Path(__file__).parent
    mods = {}
    for name in ("goal-brief", "ledger"):
        spec = importlib.util.spec_from_file_location(name.replace("-", "_"), here / f"{name}.py")
        mods[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mods[name])
    f = revision_repo(tmp_path)
    main_sha, run_sha = git(tmp_path, "rev-parse", "main"), git(tmp_path, "rev-parse", "run")
    plan = json.loads(f.read_text().split("```json factory\n", 1)[1].split("\n```", 1)[0])
    gb = mods["goal-brief"]
    assert gb.revises(f, plan, run_sha) is False  # no launch yet: a first approval
    mods["ledger"].add(tmp_path, plan["change"], {"t": "launch", "kickoff": "k", "relaunch": "r", "owner": main_sha})
    assert gb.revises(f, plan, main_sha) is False and gb.revises(f, plan, run_sha) is True
