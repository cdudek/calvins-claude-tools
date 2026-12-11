#!/usr/bin/env python3
"""A stand-in for `claude` and `codex`: records what it was started with and answers like the
real CLI would. Behaviour comes from the environment: FAKE_RECORD (a folder), FAKE_REPLY (the
text of the final message), FAKE_SLEEP, FAKE_EXIT; probe.txt in FAKE_RECORD lists paths to look
for while running.
"""

import json
import os
import sys
import time
from pathlib import Path

name = Path(sys.argv[0]).name
argv = sys.argv[1:]
stdin = sys.stdin.read()
rec = Path(os.environ["FAKE_RECORD"])
settings = None
if "--settings" in argv:
    settings = Path(argv[argv.index("--settings") + 1]).read_text()
probe_file = rec / "probe.txt"  # paths to look for; not in the environment
probe = (
    {p: os.path.exists(p) for p in probe_file.read_text().split()} if probe_file.exists() else {}
)
n = len(list(rec.glob("*.json")))
(rec / f"{n:03d}-{name}.json").write_text(
    json.dumps(
        {
            "tool": name,
            "argv": argv,
            "env": dict(os.environ),
            "stdin": stdin,
            "settings": settings,
            "cwd": os.getcwd(),
            "probe": probe,
        }
    )
)
if os.environ.get("FAKE_SLEEP"):
    print("working", flush=True)
    time.sleep(float(os.environ["FAKE_SLEEP"]))
reply = os.environ.get("FAKE_REPLY", '<result>{"outcome": "done"}</result>')
if name == "claude":
    sid = "sess-" + str(n)
    print(json.dumps({"type": "system", "subtype": "init", "session_id": sid, "model": "fake"}))
    print(
        json.dumps(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": reply,
                "session_id": sid,
                "total_cost_usd": 0.01,
                "usage": {"input_tokens": 3, "output_tokens": 4},
            }
        )
    )
else:
    print(json.dumps({"type": "thread.started", "thread_id": "thr-" + str(n)}))
    print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": reply}}))
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 5, "output_tokens": 6}}))
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
