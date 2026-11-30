#!/usr/bin/env python3
"""SessionStart hook: keep <repo>/.factory/ equal to the plugin's own scripts, so the model never reads and rewrites them.
Runs in the session's cwd repo only when it already uses the factory (a `changes/*/plan.md` or a `.factory/` folder).
Copies check-plan.py, goal-brief.py, task-step.py, ledger.py, compare.py, spec-patch.py, scrub.sh, factory-status.py, test-integrity.sh and the kickoff template (as kickoff.md) when their bytes differ,
and prints one line when it changed something. It also writes a hash manifest, <HOME>/.factory/manifest.json ({file: [sha256, ...]}, newest last), which test-integrity.sh reads
so a commit that only sets .factory/* to shipped bytes passes the protected-path check. A running run keeps its scripts: on a milestone/<slug>-<M> branch whose ledger has a `launch`
record and no release or final handoff yet, nothing is copied (the manifest is still written). A repo that still has the pre-0.3.0 folder (named in migrate-name.py) is left alone and told the one migration command.
Never fails the session: any error prints nothing and exits 0.
"""
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(os.environ.get("CLAUDE_PLUGIN_ROOT") or Path(__file__).resolve().parent.parent)
RUN = ROOT / "skills" / "run"
FILES = {"check-plan.py": RUN / "scripts" / "check-plan.py", "goal-brief.py": RUN / "scripts" / "goal-brief.py",
         "task-step.py": RUN / "scripts" / "task-step.py", "factory-status.py": RUN / "scripts" / "factory-status.py",
         "ledger.py": RUN / "scripts" / "ledger.py", "compare.py": RUN / "scripts" / "compare.py", "spec-patch.py": RUN / "scripts" / "spec-patch.py", "scrub.sh": RUN / "scripts" / "scrub.sh",
         "test-integrity.sh": RUN / "scripts" / "test-integrity.sh",
         "kickoff.md": RUN / "templates" / "kickoff.md"}


def old_dir():
    """The pre-0.3.0 folder name, owned by the migration script."""
    spec = importlib.util.spec_from_file_location("migrate_name", RUN / "scripts" / "migrate-name.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.OLD_DIR


def toplevel(cwd):
    p = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    return Path(p.stdout.strip()) if p.returncode == 0 and p.stdout.strip() else None


def write_manifest():
    """<HOME>/.factory/manifest.json: for every shipped file the sha256 of each version this machine has shipped (newest last, five at most)."""
    home = Path(os.environ.get("HOME") or Path.home())
    path = home / ".factory" / "manifest.json"
    try:
        old = json.loads(path.read_text())
    except (OSError, ValueError):
        old = {}
    new = {}
    for name, src in FILES.items():
        h = hashlib.sha256(src.read_bytes()).hexdigest()
        known = [x for x in old.get(name, []) if x != h] if isinstance(old.get(name), list) else []
        new[name] = (known + [h])[-5:]
    if new != old:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(new, indent=1) + "\n")


def run_in_progress(repo):
    """True on a milestone/<slug>-<M> branch whose ledger has a `launch` record and no release or final handoff record: copying scripts now would change a running run's tools."""
    branch = subprocess.run(["git", "-C", str(repo), "symbolic-ref", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    m = re.fullmatch(r"milestone/(\d{4}-\d{2}-\d{2}-[a-z0-9]+(?:-[a-z0-9]+)*)-M\d+[a-z]?", branch)
    if not m:
        return False
    p = subprocess.run(["git", "-C", str(repo), "cat-file", "blob", f"refs/factory/{m.group(1)}/ledger:ledger.jsonl"], capture_output=True, text=True)
    recs = []
    for line in p.stdout.splitlines():
        try:
            recs.append(json.loads(line))
        except ValueError:
            pass
    over = any((r.get("t") == "merged" and r.get("kind") == "release") or (r.get("t") == "handoff" and r.get("final")) for r in recs)
    return any(r.get("t") == "launch" for r in recs) and not over


def sync(cwd):
    """Returns the message to print, or ''."""
    repo = toplevel(cwd)
    if repo is None:
        return ""
    old = old_dir()
    if (repo / old).exists():
        return (f"factory: this repo still has {old}/. Run once: python3 {RUN / 'scripts' / 'migrate-name.py'} {repo} "
                f"(and with --home for the old home folder), then start a new session.")
    if not (repo / ".factory").is_dir() and not any((repo / "changes").glob("*/plan.md")):
        return ""
    try:
        write_manifest()
    except OSError:
        pass  # the manifest only loosens a check; never fail the session for it
    if run_in_progress(repo):
        return ""
    dest = repo / ".factory"
    changed = []
    for name, src in FILES.items():
        data = src.read_bytes()
        target = dest / name
        if not target.exists() or target.read_bytes() != data:
            dest.mkdir(exist_ok=True)
            target.write_bytes(data)
            changed.append(name)
    return f"factory: updated .factory/ ({', '.join(changed)}); commit it on the change branch." if changed else ""


def main():
    try:
        raw = sys.stdin.read() if not sys.stdin.isatty() else ""
        cwd = (json.loads(raw).get("cwd") if raw.strip() else None) or os.getcwd()
        msg = sync(cwd)
        if msg:
            print(msg)
    except Exception:  # a hook must never break a session
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
