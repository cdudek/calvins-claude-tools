import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).parent / "stop-park-dialog.py"
PARK = "DELIVERED 3/9\nDONE PARKED 2 open (2 decisions)\nDECISION 1 (x): q? | options: a) one | b) two\nCONTINUE to continue"
ASK = {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "name": "AskUserQuestion", "input": {}}]}}


def result(text):
    return {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": text}]}}


def stop(tmp_path, *entries, factory=True, active=False):
    repo = tmp_path / "repo"
    (repo / (".factory" if factory else "x")).mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    t = tmp_path / "t.jsonl"
    t.write_text("\n".join(json.dumps(e) for e in entries) + "\n")
    p = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps({"cwd": str(repo), "transcript_path": str(t), "stop_hook_active": active}), capture_output=True, text=True)
    return json.loads(p.stdout) if p.stdout.strip() else None


def test_blocks_a_park_with_decisions_and_no_dialog(tmp_path):
    out = stop(tmp_path, result(PARK))
    assert out["decision"] == "block" and "AskUserQuestion" in out["reason"]


def test_allows_after_a_dialog(tmp_path):
    assert stop(tmp_path, result(PARK), ASK) is None


def test_blocks_again_when_the_run_parks_a_second_time(tmp_path):
    assert stop(tmp_path, result(PARK), ASK, result("DONE CONTINUE 1 runnable"), result(PARK))["decision"] == "block"


def test_allows_without_decision_lines_or_when_not_parked(tmp_path):
    assert stop(tmp_path, result("DONE PARKED 1 open (1 waiting)\nWAITING x")) is None
    assert stop(tmp_path, result("DONE SHIPPED merge=abc")) is None
    assert stop(tmp_path, result(PARK), result("DONE CONTINUE 1 runnable")) is None


def test_allows_outside_a_factory_repo_and_when_the_stop_hook_is_active(tmp_path):
    assert stop(tmp_path, result(PARK), factory=False) is None
    assert stop(tmp_path, result(PARK), active=True) is None


def test_a_message_to_the_lead_counts_as_handled(tmp_path):
    send = {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "name": "SendMessage", "input": {}}]}}
    assert stop(tmp_path, result(PARK), send) is None
    assert stop(tmp_path, result(PARK), send, result("DONE CONTINUE 1 runnable"), result(PARK))["decision"] == "block"
