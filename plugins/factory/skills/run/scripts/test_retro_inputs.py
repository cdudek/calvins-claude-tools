import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_lists_transcripts_of_the_worktrees_and_the_ledger_digest(tmp_path):
    ledger = load("ledger", "ledger.py")
    repo = tmp_path / "app"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "main"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    for rec in ({"t": "fault", "id": "fault-1", "what": "step stalled", "cmd": "gate"}, {"t": "attempt", "kind": "builder", "M": "M1", "T": "T1", "n": 1},
                {"t": "attempt", "kind": "builder", "M": "M1", "T": "T1", "n": 2}, {"t": "open", "id": "stuck-1", "kind": "stuck", "what": "same step twice"}):
        ledger.add(repo, "2026-12-04-x", rec)
    config = tmp_path / "config"
    folder = config / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(repo.resolve()))
    folder.mkdir(parents=True)
    (folder / "abc.jsonl").write_text("{}\n")
    env = {**os.environ, "CLAUDE_CONFIG_DIR": str(config)}
    p = subprocess.run([sys.executable, str(HERE / "retro-inputs.py"), "2026-12-04-x", "--repo", str(repo)], capture_output=True, text=True, env=env)
    assert p.returncode == 0, p.stderr
    assert f"TRANSCRIPT {folder / 'abc.jsonl'}" in p.stdout
    assert "FAULT step stalled" in p.stdout and "STUCK stuck-1: same step twice" in p.stdout and "REPEAT builder M1 T1 x2" in p.stdout and "LEDGER attempt 2" in p.stdout
