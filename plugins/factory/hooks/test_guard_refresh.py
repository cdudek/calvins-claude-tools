"""guard-scenarios.py refreshes the .factory/ scripts of the checkout a Bash command runs from, so a run never executes stale copies."""
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).parent / "guard-scenarios.py"
HIDDEN = "scen" "arios"


def checkout(path):
    path.mkdir(parents=True)
    subprocess.run(["git", "-C", str(path), "init", "-q"], check=True)
    (path / ".factory").mkdir()
    (path / ".factory" / "task-step.py").write_text("old bytes\n")
    return path


def bash(cmd, cwd, home, **extra):
    env = {**os.environ, "HOME": str(home)}
    ev = {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(cwd), **extra}
    p = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(ev), capture_output=True, text=True, env=env)
    return p.returncode, (json.loads(p.stdout) if p.stdout.strip() else None)


def shipped():
    return (Path(__file__).parent.parent / "skills" / "run" / "scripts" / "task-step.py").read_bytes()


def test_a_script_call_in_a_worktree_refreshes_its_factory_folder(tmp_path):
    wt = checkout(tmp_path / "repo" / ".worktrees" / "m1")
    code, out = bash(f"python3 {wt}/.factory/task-step.py status", tmp_path, tmp_path / "home")
    assert code == 0 and (wt / ".factory" / "task-step.py").read_bytes() == shipped()
    hso = out["hookSpecificOutput"]
    assert "chore(factory): refresh scripts" in hso["additionalContext"] and "permissionDecision" not in hso


def test_a_relative_script_and_a_cd_form_refresh_from_the_right_checkout(tmp_path):
    a = checkout(tmp_path / "a")
    bash("python3 .factory/task-step.py status", a, tmp_path / "home")
    assert (a / ".factory" / "task-step.py").read_bytes() == shipped()
    b = checkout(tmp_path / "parent" / "b")
    bash(f"cd {b} && python3 .factory/task-step.py status", tmp_path / "parent", tmp_path / "home")
    assert (b / ".factory" / "task-step.py").read_bytes() == shipped()


def test_an_up_to_date_folder_is_silent_and_a_plain_command_touches_nothing(tmp_path):
    r = checkout(tmp_path / "r")
    bash("python3 .factory/task-step.py status", r, tmp_path / "home")
    assert bash("python3 .factory/task-step.py status", r, tmp_path / "home")[1] is None
    (r / ".factory" / "task-step.py").write_text("old bytes\n")
    assert bash("ls -la && cat README.md", r, tmp_path / "home")[1] is None
    assert (r / ".factory" / "task-step.py").read_text() == "old bytes\n"


def test_a_denied_command_syncs_nothing(tmp_path):
    r = checkout(tmp_path / "r")
    code, out = bash(f"cat ~/.factory/{HIDDEN}/x/a.md && python3 .factory/task-step.py status", r, tmp_path / "home", agent_type="factory:builder")
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert (r / ".factory" / "task-step.py").read_text() == "old bytes\n"


def test_a_merge_that_brings_old_bytes_back_is_fixed_by_the_next_command(tmp_path):
    r = checkout(tmp_path / "r")
    bash("python3 .factory/task-step.py update", r, tmp_path / "home")
    (r / ".factory" / "task-step.py").write_text("old bytes\n")  # what take_run_files leaves after an update merge
    bash("python3 .factory/task-step.py status", r, tmp_path / "home")
    assert (r / ".factory" / "task-step.py").read_bytes() == shipped()


def test_errors_in_the_refresh_never_break_the_hook(tmp_path):
    plain = tmp_path / "plain"
    (plain / ".factory").mkdir(parents=True)
    for cmd, cwd in ((f"python3 {tmp_path}/nope/.factory/x.py", tmp_path), ("python3 .factory/x.py", plain), ("python3 .factory/x.py", tmp_path / "gone")):
        code, out = bash(cmd, cwd, tmp_path / "home")
        assert code == 0 and out is None
