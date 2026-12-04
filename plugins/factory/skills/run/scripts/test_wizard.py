"""templates/wizard.sh: the helpers the agent builds a wizard from. Each test appends its own stages below the STAGES marker and runs the script with answers from a file."""
import subprocess
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "wizard.sh"
MARK = "# ---- STAGES ----"


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), "-c", "user.email=t@t", "-c", "user.name=t", *args], check=True, capture_output=True)


def wizard(tmp_path, stages, answer="s3cret\n"):
    head = TEMPLATE.read_text().split(MARK)[0]
    script = tmp_path / "w.sh"
    script.write_text(head + MARK + "\n" + stages + "\n")
    (tmp_path / "answer").write_text(answer)  # every prompt reads the first line of this file
    p = subprocess.run(["bash", str(script)], cwd=tmp_path, capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "WIZARD_TTY": str(tmp_path / "answer")})
    return p.returncode, p.stdout + p.stderr


def repo(tmp_path, ignore=".env\n", track=False):
    git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text(ignore)
    if track:
        (tmp_path / ".env").write_text("OLD=1\n")
        git(tmp_path, "add", "-f", ".env")


def test_template_is_valid_bash_and_runs_with_no_stages(tmp_path):
    assert subprocess.run(["bash", "-n", str(TEMPLATE)]).returncode == 0
    code, out = wizard(tmp_path, "preflight_done\nfinish")
    assert code == 0 and "Close the item with:" in out and "task-step.py" in out


def test_secret_is_hidden_written_to_an_ignored_env_file_and_replaced_not_duplicated(tmp_path):
    repo(tmp_path)
    (tmp_path / ".env").write_text("A=1\nTOKEN=old\n")
    code, out = wizard(tmp_path, 'stage "Token"\nask_secret TOKEN "Token:"\nwrite_env .env TOKEN TOKEN\nwrite_env .env OTHER TOKEN\nfinish')
    assert code == 0 and "s3cret" not in out, out
    assert (tmp_path / ".env").read_text() == "A=1\nTOKEN=s3cret\nOTHER=s3cret\n"


def test_write_env_refuses_a_tracked_file_and_an_unignored_one(tmp_path):
    repo(tmp_path, track=True)
    code, out = wizard(tmp_path, 'ask_secret TOKEN "Token:"\nwrite_env .env TOKEN TOKEN')
    assert code == 1 and "tracked by git" in out and "s3cret" not in (tmp_path / ".env").read_text()
    other = tmp_path / "b"
    other.mkdir()
    repo(other, ignore="")
    code, out = wizard(other, 'ask_secret TOKEN "Token:"\nwrite_env .env TOKEN TOKEN')
    assert code == 1 and "not git-ignored" in out and not (other / ".env").exists()


def test_set_secret_pipes_the_value_in_on_stdin_after_a_yes_and_stops_on_a_no(tmp_path):
    stages = 'ask_secret TOKEN "Token:"\nprintf %s "$TOKEN" | set_secret tee out.txt\nfinish'
    code, out = wizard(tmp_path, stages, answer="y\n")  # the first line answers the secret prompt and the confirm alike
    assert code == 0 and (tmp_path / "out.txt").read_text() == "y" and "(value from stdin)" in out
    other = tmp_path / "b"
    other.mkdir()
    code, out = wizard(other, stages, answer="n\n")
    assert code == 1 and "Stopped" in out and not (other / "out.txt").exists()


def test_preflight_prints_every_missing_check_with_its_fix_and_stops_before_any_stage(tmp_path):
    code, out = wizard(tmp_path, 'check "tool a" "false" "install a"\ncheck "tool b" "true" "install b"\ncheck "tool c" "false" "install c"\npreflight_done\nstage "never"')
    assert code == 1 and "fix: install a" in out and "fix: install c" in out and "install b" not in out and "never" not in out


def test_run_shows_the_command_and_a_no_stops(tmp_path):
    code, out = wizard(tmp_path, 'run touch made', answer="n\n")
    assert code == 1 and "touch made" in out and not (tmp_path / "made").exists()
    code, out = wizard(tmp_path, 'run touch made', answer="y\n")
    assert code == 0 and (tmp_path / "made").exists()
