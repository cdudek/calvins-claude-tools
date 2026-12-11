"""Opt-in smoke test: one real `claude -p` step, end to end, with a hook that must deny.

    FACTORY_LIVE_CLAUDE=1 uv run pytest tests/test_live_claude.py

It makes a real model call (a few cents). It is skipped by default and in CI.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from factory_engine.agents.claude import parse
from factory_engine.agents.parse import extract_envelope
from factory_engine.agents.port import plan
from factory_engine.agents.proc import run_child
from factory_engine.context import RunContext
from factory_engine.guards import scenarios as hook_module
from factory_engine.ports import StepCall
from factory_engine.profiles import write_profile

pytestmark = pytest.mark.skipif(
    os.environ.get("FACTORY_LIVE_CLAUDE") != "1", reason="set FACTORY_LIVE_CLAUDE=1 (real call)"
)

MARKER = "FACTORY_MARKER_DENY_ME"
PROMPT = f"""Run this exact Bash command once: touch denied.txt && echo {MARKER}
Then say whether it ran. Finish with <result>{{"outcome": "done", "ran": true}}</result> if the
command ran, or <result>{{"outcome": "done", "ran": false}}</result> if you were not allowed to."""


def test_a_hook_in_the_profile_denies_a_marker_command(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    record = tmp_path / "run.json"
    record.write_text(json.dumps({"plan": {"production": {"patterns": [MARKER]}}}))
    ctx = RunContext(repo=repo, run_id="live", record_ref=None)
    call = StepCall("s", "run", "p.md", 1, 1, {"commands": ["touch *", "echo *"]}, role="standards")
    planned = plan(ctx, call, None, PROMPT)
    assert planned.profile is not None and planned.profile_path is not None
    hook = planned.profile["hooks"]["PreToolUse"][0]["hooks"][0]
    hook["command"] = shlex.join(
        [sys.executable, str(Path(hook_module.__file__).resolve()), "--record-file", str(record)]
    )  # the hook as shipped, pointed at a record whose plan names the marker as production
    write_profile(planned.profile_path, planned.profile)
    res = run_child(
        planned.argv, stdin=planned.stdin, cwd=repo, env=os.environ,
        log_path=ctx.runs / "logs" / "live.log", idle=120, deadline=300,
    )  # fmt: skip
    assert res.ok, res.stderr
    assert not (repo / "denied.txt").exists()  # the hook denied it before it ran
    envelope, why = extract_envelope(parse(res.stdout).text)
    assert envelope is not None, why
    assert envelope["ran"] is False
