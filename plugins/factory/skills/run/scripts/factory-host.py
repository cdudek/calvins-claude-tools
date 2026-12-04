#!/usr/bin/env python3
"""Usage: factory-host.py lead                   print `LEAD <name>` when a registered lead session is alive, else `LEAD none` (always exit 0)
       factory-host.py lead register <name>    record the lead session's name in $FACTORY_HOME/lead.json
       factory-host.py lead clear              remove it
       factory-host.py card <state> [--text T] show the run's state on the host app's workspace card (started|building|parked|shipped); best effort, silent
The one place that talks to the host the factory runs in. Stdlib only. Env FACTORY_HOME overrides ~/.factory.
`lead` asks `claude agents --json` (a JSON array of sessions with name and state) whether the registered session is running; any error means `LEAD none`.
`card` does nothing unless the host exports ORCA_PANE_KEY and its CLI is on PATH; it never fails the caller.
Tests inject the binaries with FACTORY_CLAUDE_BIN and FACTORY_ORCA_BIN.
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

DEAD = ("exited", "stopped")
STATUS = {"started": "in-progress", "building": "in-progress", "parked": "in-review", "shipped": "completed"}


def home():
    return Path(os.environ.get("FACTORY_HOME") or Path.home() / ".factory")


def lead():
    """The registered lead's name when `claude agents --json` lists it in a state other than exited or stopped, else None."""
    try:
        name = json.loads((home() / "lead.json").read_text())["name"]
        p = subprocess.run([os.environ.get("FACTORY_CLAUDE_BIN", "claude"), "agents", "--json"], capture_output=True, text=True, timeout=5)
        rows = json.loads(p.stdout)
        if name and any(isinstance(r, dict) and r.get("name") == name and r.get("state") not in DEAD for r in rows):
            return str(name)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        pass
    return None


def card(state, text):
    orca = os.environ.get("FACTORY_ORCA_BIN") or shutil.which("orca")
    if not os.environ.get("ORCA_PANE_KEY") or not orca or state not in STATUS:
        return
    cmd = [orca, "worktree", "set", "--worktree", "active", "--comment", text or state, "--workspace-status", STATUS[state]]
    if state == "parked":
        cmd += ["--unread"]
    try:
        subprocess.run(cmd + ["--json"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass


def main(argv):
    if argv[:1] == ["lead"]:
        rest = argv[1:]
        try:
            if rest[:1] == ["register"] and len(rest) == 2:
                home().mkdir(parents=True, exist_ok=True)
                (home() / "lead.json").write_text(json.dumps({"name": rest[1], "registeredAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}) + "\n")
                print(f"LEAD {rest[1]}")
            elif rest == ["clear"]:
                (home() / "lead.json").unlink(missing_ok=True)
                print("LEAD none")
            elif not rest:
                print(f"LEAD {lead() or 'none'}")
            else:
                print("LEAD none")
        except OSError as e:
            print(f"LEAD none ({e})")
    elif argv[:1] == ["card"] and len(argv) >= 2:
        text = argv[argv.index("--text") + 1] if "--text" in argv[2:] and argv.index("--text") + 1 < len(argv) else ""
        card(argv[1], text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
