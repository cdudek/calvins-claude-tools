#!/usr/bin/env python3
"""The inputs of a run's retro, for the fresh agent that writes changes/<slug>/retro.md (references/retro.md).

Usage: python3 .factory/retro-inputs.py <slug> [--repo DIR]
Prints, read-only:
  TRANSCRIPT <path>      a Claude Code session transcript (JSONL) of this run: every worktree of the repo, files touched since the run's first ledger record
  LEDGER <type> <count>  how many records of each type the ledger holds
  FAULT <what>           each filed factory fault
  STUCK <what>           each item the run could not move
  REPEAT <step> x<n>     a task step (kind, M, T) attempted more than once
Nothing is stored.
"""
import argparse
import calendar
import collections
import importlib.util
import os
import re
import subprocess
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("ledger", HERE / "ledger.py")
ledger = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ledger)


def projects_dir():
    """Claude Code keeps transcripts under <config dir>/projects, the config dir being CLAUDE_CONFIG_DIR or the folder of that name in the home folder."""
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ("." + "claude")) / "projects"


def worktrees(repo):
    p = subprocess.run(["git", "-C", str(repo), "worktree", "list", "--porcelain"], capture_output=True, text=True)
    paths = [ln[9:] for ln in p.stdout.splitlines() if ln.startswith("worktree ")]
    return paths or [str(Path(repo).resolve())]


def transcripts(repo, since):
    """Transcript files of every worktree's project folder (Claude Code names it after the path, every non-alphanumeric character a dash), newest last."""
    found = []
    for wt in worktrees(repo):
        folder = projects_dir() / re.sub(r"[^A-Za-z0-9]", "-", wt)
        found += [f for f in folder.glob("*.jsonl") if f.stat().st_mtime >= since]
    return sorted(found, key=lambda f: f.stat().st_mtime)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("slug")
    ap.add_argument("--repo", default=".")
    a = ap.parse_args()
    recs = ledger.read(a.repo, a.slug)
    first = next((r["ts"] for r in recs if r.get("ts")), None)
    since = calendar.timegm(time.strptime(first, "%Y-%m-%dT%H:%M:%SZ")) - 3600 if first else 0
    for f in transcripts(a.repo, since):
        print(f"TRANSCRIPT {f}")
    for t, n in collections.Counter(r["t"] for r in recs).most_common():
        print(f"LEDGER {t} {n}")
    for r in recs:
        if r["t"] == "fault":
            print(f"FAULT {r.get('what', '')} (cmd: {r.get('cmd', '')})")
    for i in ledger.items(recs).values():
        if i["kind"] == "stuck":
            print(f"STUCK {i['id']}: {i.get('what', '')}")
    attempts = collections.Counter((r.get("kind"), r.get("M"), r.get("T")) for r in recs if r["t"] == "attempt")
    for (kind, m, t), n in attempts.items():
        if n > 1:
            print(f"REPEAT {kind} {m or ''} {t or ''} x{n}")


if __name__ == "__main__":
    main()
