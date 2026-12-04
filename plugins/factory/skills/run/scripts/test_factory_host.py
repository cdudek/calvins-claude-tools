import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).parent / "factory-host.py"


def fake(tmp_path, name, body):
    p = tmp_path / name
    p.write_text("#!/bin/sh\n" + body + "\n")
    p.chmod(0o755)
    return str(p)


def host(tmp_path, *args, claude=None, orca=None, pane=False):
    env = {**os.environ, "FACTORY_HOME": str(tmp_path / "fh"), "FACTORY_CLAUDE_BIN": claude or str(tmp_path / "missing"), "FACTORY_ORCA_BIN": orca or str(tmp_path / "missing")}
    env.pop("ORCA_PANE_KEY", None)
    if pane:
        env["ORCA_PANE_KEY"] = "p1"
    p = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=env)
    assert p.returncode == 0, p.stderr
    return p.stdout.strip()


def agents(tmp_path, rows):
    return fake(tmp_path, "claude", f"echo '{json.dumps(rows)}'")


def test_lead_none_without_registration_and_after_clear(tmp_path):
    c = agents(tmp_path, [{"name": "lead", "state": "idle"}])
    assert host(tmp_path, "lead", claude=c) == "LEAD none"
    host(tmp_path, "lead", "register", "lead")
    assert json.loads((tmp_path / "fh/lead.json").read_text())["name"] == "lead"
    assert host(tmp_path, "lead", claude=c) == "LEAD lead"
    host(tmp_path, "lead", "clear")
    assert host(tmp_path, "lead", claude=c) == "LEAD none"


def test_lead_none_when_session_gone_or_dead(tmp_path):
    host(tmp_path, "lead", "register", "lead")
    assert host(tmp_path, "lead", claude=agents(tmp_path, [{"name": "other", "state": "idle"}])) == "LEAD none"
    assert host(tmp_path, "lead", claude=agents(tmp_path, [{"name": "lead", "state": "exited"}])) == "LEAD none"
    assert host(tmp_path, "lead", claude=agents(tmp_path, [{"name": "lead", "state": "busy"}])) == "LEAD lead"


def test_lead_none_on_any_error(tmp_path):
    host(tmp_path, "lead", "register", "lead")
    assert host(tmp_path, "lead") == "LEAD none"  # claude missing
    assert host(tmp_path, "lead", claude=fake(tmp_path, "bad", "echo not json")) == "LEAD none"
    assert host(tmp_path, "lead", claude=fake(tmp_path, "boom", "exit 3")) == "LEAD none"


def test_card_runs_the_host_cli_only_inside_the_host(tmp_path):
    log = tmp_path / "log"
    o = fake(tmp_path, "orca", f'echo "$@" >> {log}')
    assert host(tmp_path, "card", "building", "--text", "M1 T2", orca=o) == ""
    assert not log.exists()  # no ORCA_PANE_KEY
    assert host(tmp_path, "card", "building", "--text", "M1 T2", orca=o, pane=True) == ""
    assert host(tmp_path, "card", "parked", "--text", "2 open", orca=o, pane=True) == ""
    lines = log.read_text().splitlines()
    assert lines[0] == "worktree set --worktree active --comment M1 T2 --workspace-status in-progress --json"
    assert lines[1] == "worktree set --worktree active --comment 2 open --workspace-status in-review --unread --json"


def test_card_never_fails(tmp_path):
    assert host(tmp_path, "card", "shipped", orca=str(tmp_path / "nope"), pane=True) == ""
    assert host(tmp_path, "card", "shipped", orca=fake(tmp_path, "orca", "exit 9"), pane=True) == ""
    assert host(tmp_path, "card", "bogus", pane=True) == ""


def test_a_park_sends_decisions_to_a_live_lead_and_to_the_dialog_otherwise(tmp_path, monkeypatch):
    import test_task_step as T
    repo, sha = T.milestone_repo(tmp_path / "r")
    T.pw(repo, sha, "open", "--kind", "credential", "--cmd", "test -f .cred", "--what", "no credential")
    monkeypatch.setenv("FACTORY_HOME", str(tmp_path / "fh"))
    monkeypatch.setenv("FACTORY_CLAUDE_BIN", agents(tmp_path, [{"name": "boss", "state": "idle"}]))
    assert "NEXT: ASK" in T.pw(repo, sha, "done")[1]  # no lead registered
    (tmp_path / "fh").mkdir()
    (tmp_path / "fh/lead.json").write_text(json.dumps({"name": "boss"}))
    out = T.pw(repo, sha, "done")[1]
    assert "NEXT: LEAD send D1..D1 to the lead session boss with SendMessage" in out and "NEXT: ASK" not in out, out
