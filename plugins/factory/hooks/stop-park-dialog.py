#!/usr/bin/env python3
"""Stop hook for factory runs: a park with owner questions must end in AskUserQuestion dialogs, or in a SendMessage to the lead session.
Blocks the stop in a repo with .factory/ when the last `task-step.py done` output in the transcript is `DONE PARKED` with `DECISION` lines
and no AskUserQuestion or SendMessage call came after it (answered or not, one dialog or one message to the lead is enough). Allows when stop_hook_active is true (no loop), outside factory repos,
and on any read problem (fails open).
"""
import json
import os
import re
import subprocess
import sys

REASON = ("`done` printed DONE PARKED with owner DECISION lines and no dialog was shown. Show every DECISION now in AskUserQuestion dialogs "
          "(at most 4 questions per call, one option per letter, the recommended option first and labelled \"(Recommended)\", the consequence in each option description, "
          "a command the owner must run verbatim in the option description). "
          "When `done` printed `NEXT: LEAD`, send them to that session with SendMessage instead. NEXT: ASK AskUserQuestion, then `python3 .factory/task-step.py answers --choose \"D1=b,...\" --approved <sha>`, then run `done` again in this session.")


def pending(path):
    """True when the last `DONE <word>` output has the park shape (DONE PARKED plus DECISION lines) and no AskUserQuestion or SendMessage tool_use followed it."""
    state = False
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict) or e.get("isSidechain"):
                continue
            c = (e.get("message") or {}).get("content")
            for b in [c] if isinstance(c, str) else [b for b in c or [] if isinstance(b, dict)]:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    if b.get("name") in ("AskUserQuestion", "SendMessage"):
                        state = False
                    continue
                if e.get("type") != "user":
                    continue
                t = b if isinstance(b, str) else b.get("content", b.get("text", ""))
                text = t if isinstance(t, str) else " ".join(x.get("text", "") for x in t or [] if isinstance(x, dict))
                dones = re.findall(r"^DONE (\w+)", text, re.M)
                if dones:
                    state = dones[-1] == "PARKED" and bool(re.search(r"^DECISION \d+ ", text, re.M))
    return state


def decide(event):
    if event.get("stop_hook_active") or not event.get("transcript_path"):
        return None
    try:
        top = subprocess.run(["git", "-C", str(event.get("cwd") or "."), "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=5).stdout.strip()
        if top and os.path.isdir(os.path.join(top, ".factory")) and pending(event["transcript_path"]):
            return {"decision": "block", "reason": REASON}
    except (OSError, subprocess.SubprocessError, TypeError, AttributeError):
        pass
    return None


if __name__ == "__main__":
    try:
        event = json.loads(sys.stdin.read())
        result = decide(event) if isinstance(event, dict) else None
    except ValueError:
        result = None
    if result:
        print(json.dumps(result))
