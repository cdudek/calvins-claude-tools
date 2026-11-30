"""D8 of the 0.15.0 design: every FAIL and REFUSED path ends in a `NEXT:` line, and no instruction in a prompt tells the run to stop.
The hook's NEXT lines are tested in hooks/test_guard_*.py, goal-brief's BRIEF FAIL in test_goal_brief.py, task-step's in test_task_step.py."""
import copy
import re
import subprocess
import sys
from pathlib import Path

from test_check_plan import VALID, mutated, write_plan
from test_integrity import make

HERE = Path(__file__).parent
PLUGIN = HERE.parents[2]
CHECK = HERE / "check-plan.py"
INTEGRITY = HERE / "test-integrity.sh"


def fail_lines_have_next(out, fail):
    lines = out.splitlines()
    fails = [i for i, ln in enumerate(lines) if ln.startswith(fail)]
    assert fails, out
    for i in fails:
        assert i + 1 < len(lines) and lines[i + 1].startswith("NEXT: "), (lines[i], out)
    assert {lines[i + 1].split()[1] for i in fails} <= {"DECIDE", "OPEN", "RETRY", "FIX"}, out


def test_every_plan_fail_is_followed_by_a_next_line(tmp_path):
    cases = [lambda p: p.update(change="not-a-slug"), lambda p: p.update(spend="sometimes"), lambda p: p.update(production={"patterns": "x"}),
             lambda p: p.update(setup="vercel deploy --prod"), lambda p: p.update(preflight=[{"cmd": "true", "neededBy": ["nope"]}]),
             lambda p: p.update(continueOnOpen="yes"), lambda p: p.update(baselines={"a.json": "sideways"}),
             lambda p: p["milestones"][0]["tasks"][0].update(files=[]), lambda p: p["milestones"][1]["tasks"][0].update(needs=["T9"]),
             lambda p: p.update(requirements=["req-1"]), lambda p: p.update(merge="owner"), lambda p: p.update(ownerActions="deploy")]
    for i, fn in enumerate(cases):
        f = write_plan(tmp_path / str(i), mutated(fn))
        p = subprocess.run([sys.executable, str(CHECK), str(f)], capture_output=True, text=True)
        if p.returncode == 1:
            fail_lines_have_next(p.stdout, "PLAN FAIL")
    p = subprocess.run([sys.executable, str(CHECK), str(write_plan(tmp_path / "x", copy.deepcopy(VALID))), "--owner", "abc1234"], capture_output=True, text=True)
    assert p.returncode == 2 and "NEXT: FIX" in p.stderr
    p = subprocess.run([sys.executable, str(CHECK), str(tmp_path / "missing" / "plan.md")], capture_output=True, text=True)
    assert p.returncode == 1 and "\nNEXT: " in "\n" + p.stdout  # an unreadable plan is a FAIL with a next step too


def test_every_integrity_fail_is_followed_by_a_next_line(tmp_path):
    violations = [{"src/a.test.ts": "it.skip('a', () => {})\n"}, {".github/workflows/ci.yml": "changed\n"}, {".factory/goal-brief.py": "edited\n"},
                  {"package.json": "{\"scripts\": {\"test\": \"true\"}}\n"}, {"src/a.test.ts": "export const a = 1\n"}, {"specs/x.md": "spec\n"},
                  {"src/b.ts": "// eslint-disable-next-line\nexport const b = 2\n"}, {".fitness/baseline.json": "{\"a\": 1}\n"}]
    for i, edits in enumerate(violations):
        (tmp_path / str(i)).mkdir()
        code, out = make(tmp_path / str(i), edits)
        if code == 1:
            fail_lines_have_next(out, "INTEGRITY FAIL")
    p = subprocess.run(["bash", str(INTEGRITY)], capture_output=True, text=True)
    assert p.returncode != 0
    p = subprocess.run(["bash", str(INTEGRITY), str(tmp_path), "main", "plan.md", "--milestone", "M1"], capture_output=True, text=True)
    assert p.returncode == 2 and "NEXT: FIX" in p.stderr  # --milestone without --approved
    p = subprocess.run(["bash", str(INTEGRITY), str(tmp_path), "main", "plan.md", "--bogus"], capture_output=True, text=True)
    assert p.returncode == 2 and "NEXT: FIX" in p.stderr


# ---- the stop-word test --------------------------------------------------------------------------------------------

STOP = [re.compile(r"\bBLOCKED\b"), re.compile(r"\bHOLD\b"), re.compile(r"(?i)\bstop(?:s|ped)?\s+(?:the\s+(?:whole\s+)?run|everything|and ask)\b"), re.compile(r"(?i)\bends?\s+(?:the run\s+)?BLOCKED\b")]
# file (relative to the plugin) -> {matched text: why it may stay}. An allowlist entry is a decision somebody wrote down.
ALLOW = {
    "skills/run/references/board.md": {"BLOCKED": "documents how the board still reads the end states of 0.14.0 logs", "HOLD": "same: the 0.14.0 end states and `HOLD-MERGED` lines"},
    "skills/run/references/research.md": {"BLOCKED": "the why-document names the end states 0.15.0 retired", "HOLD": "same"},
}


def scanned():
    files = [PLUGIN / "skills/run/SKILL.md", PLUGIN / "skills/run/templates/kickoff.md", HERE / "goal-brief.py", HERE / "task-step.py", HERE / "check-plan.py", HERE / "test-integrity.sh", *(PLUGIN / "agents").glob("*.md"), *(PLUGIN / "skills/run/references").glob("*.md")]
    assert len(files) > 15
    return files


def test_no_prompt_or_reference_tells_the_run_to_stop_or_block():
    hits = []
    for f in scanned():
        rel = f.relative_to(PLUGIN).as_posix() if PLUGIN in f.parents else f"skills/run/scripts/{f.name}"
        allowed = ALLOW.get(rel, {})
        for rx in STOP:
            for m in rx.finditer(f.read_text(encoding="utf-8")):
                if m.group(0) not in allowed:
                    ln = f.read_text(encoding="utf-8")[:m.start()].count("\n") + 1
                    hits.append(f"{rel}:{ln}: {m.group(0)!r}")
    assert hits == [], "stop words (add a reasoned entry to ALLOW only when the file documents history):\n" + "\n".join(hits)


def test_the_generated_kickoff_and_goal_have_no_stop_words(tmp_path):
    from test_goal_brief import FULL, brief, plan_text, repo
    for i, top in enumerate(({}, {"hold": "owner restores billing", "integration": "integration/v1"}, {"merge": "owner", "integration": "integration/v1"}, {"preflight": ["command -v x"]})):
        plan, sha = repo(tmp_path / str(i), plan_text(FULL, **top))
        p = brief(plan, "--all", "--approved", sha)
        assert p.returncode == 0, p.stdout
        text = p.stdout + (plan.parent / "kickoff-all.md").read_text()
        for rx in STOP:
            assert not rx.search(text), (top, rx.pattern)


def test_the_allowlist_has_reasons_and_no_dead_entries():
    for rel, words in ALLOW.items():
        assert (PLUGIN / rel).is_file(), rel
        for word, why in words.items():
            assert why.strip() and word in (PLUGIN / rel).read_text(encoding="utf-8"), (rel, word)
