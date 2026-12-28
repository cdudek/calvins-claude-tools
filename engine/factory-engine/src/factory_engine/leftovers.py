"""What a worktree leaves behind when its task or milestone ends: processes started inside it (an
app, its helpers, a dev server, a test runner) and, once it is removed, its folder. A process is
"inside" by path only, never by name: its working directory or its program is in the worktree. It
is stopped only when the engine started it, which its environment says (`MARK`)."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

MARK = "FACTORY_STARTED"  # in the environment of everything the engine starts, and theirs


def mark() -> None:
    """Every process started from now on is the engine's."""
    os.environ[MARK] = "1"


def _marked(pids: set[int]) -> set[int]:
    """The ones of `pids` whose environment carries `MARK`: /proc, else `ps e`. One whose
    environment cannot be read counts as not marked, so it is left running."""
    # shortcut: macOS shows no environment of a system binary (SIP), so an orphaned `sleep` or
    # `/bin/bash` stays; record process groups at spawn if such leftovers matter
    want = f"{MARK}=1"
    if Path("/proc/self/environ").exists():
        found = set()
        for pid in pids:
            try:
                if want.encode() in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0"):
                    found.add(pid)
            except OSError:
                continue
        return found
    try:
        said = subprocess.run(
            ["ps", "eww", "-o", "pid=,command=", "-p", ",".join(map(str, sorted(pids)))],
            capture_output=True, text=True, errors="replace", timeout=60,
        ).stdout  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return set()
    return {int(w[0]) for ln in said.splitlines() if (w := ln.split()) and want in w[1:]}


def _cwds() -> dict[int, str]:
    """pid -> working directory, of this user's processes: /proc, else lsof."""
    out: dict[int, str] = {}
    if Path("/proc/self/cwd").exists():
        for entry in Path("/proc").iterdir():
            try:
                out[int(entry.name)] = os.readlink(entry / "cwd")
            except (ValueError, OSError):
                continue
        return out
    try:
        said = subprocess.run(
            ["lsof", "-a", "-w", "-n", "-P", "-u", str(os.getuid()), "-d", "cwd", "-Fpn"],
            capture_output=True, text=True, errors="replace", timeout=60,
        ).stdout  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return out
    pid = 0
    for ln in said.splitlines():
        if ln.startswith("p"):
            pid = int(ln[1:])
        elif ln.startswith("n") and pid:
            out[pid] = ln[1:]
    return out


def _table() -> dict[int, tuple[int, str, str]]:
    """pid -> (parent, terminal, command) of every process."""
    try:
        said = subprocess.run(
            ["ps", "-axww", "-o", "pid=,ppid=,tty=,command="],
            capture_output=True, text=True, errors="replace", timeout=60,
        ).stdout  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return {}
    table: dict[int, tuple[int, str, str]] = {}
    for ln in said.splitlines():
        parts = ln.split(None, 3)
        if len(parts) == 4:
            table[int(parts[0])] = (int(parts[1]), parts[2], parts[3])
    return table


def _ours(table: dict[int, tuple[int, str, str]]) -> set[int]:
    """This process and its parents."""
    ours: set[int] = set()
    pid = os.getpid()
    while pid > 1 and pid not in ours:
        ours.add(pid)
        pid = table.get(pid, (0, "", ""))[0]
    return ours


def inside(root: Path) -> list[int]:
    """The processes the engine started inside `root`: marked, or below one that is. Never this
    process or one of its parents, and never one on another terminal than ours."""
    table = _table()
    ours = _ours(table)
    ttys = {"?", "??", table.get(os.getpid(), (0, "??", ""))[1]}
    roots = {f"{root.absolute()}{os.sep}", f"{root.resolve()}{os.sep}"}
    cwds = _cwds()

    def within(path: str) -> bool:
        return any(f"{path}{os.sep}".startswith(r) for r in roots)

    def lineage(pid: int) -> set[int]:
        seen: set[int] = set()
        while pid > 1 and pid not in seen:
            seen.add(pid)
            pid = table.get(pid, (0, "", ""))[0]
        return seen

    found = {
        p: lineage(p)
        for p, (_, tty, command) in table.items()
        if p > 1 and p not in ours and tty in ttys
        and (within(cwds.get(p, "")) or any(command.startswith(r) for r in roots))
    }  # fmt: skip
    marked = _marked(set().union(*found.values())) if found else set()
    return [p for p, line in found.items() if line & marked]


def _signal(pids: Iterable[int], sig: int) -> list[int]:
    """Send `sig` to each; the ones that were there to take it."""
    there = []
    for pid in pids:
        try:
            os.kill(pid, sig)
            there.append(pid)
        except (ProcessLookupError, PermissionError):
            continue
    return there


def _end(found: list[int], grace: float) -> list[int]:
    """Ask `found` to end and wait: those still there."""
    left, end = _signal(found, signal.SIGTERM), time.monotonic() + grace
    while left and time.monotonic() < end:
        time.sleep(0.1)
        for pid in left:
            try:
                os.waitpid(pid, os.WNOHANG)  # our own child stays a zombie until collected
            except ChildProcessError:
                pass
        left = _signal(left, 0)
    return left


def stop(root: Path, grace: float = 5.0) -> list[int]:
    """End every process started inside `root`: ask, wait, then kill. Returns their pids."""
    found = inside(root)
    if _end(found, grace):
        _signal(inside(root), signal.SIGKILL)  # only what is still inside: a pid can be reused
    return found


def stop_tree(pid: int, grace: float = 5.0) -> list[int]:
    """End `pid` and every process below it (also those in sessions of their own: they are read
    while their parents still live). Never this process or one of its parents."""
    table = _table()
    found = [pid]
    for parent in found:  # grows as it goes: the whole tree
        found += [p for p, (up, _, _) in table.items() if up == parent and p not in found]
    found = [p for p in found if p not in _ours(table)]
    _signal(_end(found, grace), signal.SIGKILL)
    return found


def folders_of(own: Path, key: str, run: str, runs: Iterable[str]) -> list[Path]:
    """The checkout `own` of `run`'s child `key` and its task checkouts beside it. A release has
    none; a milestone's `<own>-*` may also name a run whose id starts like this one, one of `runs`,
    which keeps its folders."""
    if key == "release":
        return [own]
    other = tuple(f"{r}-" for r in runs if r.startswith(f"{run}-"))
    tasks = sorted(own.parent.glob(f"{own.name}-*"))
    return [own, *(p for p in tasks if not p.name.startswith(other))]


def stop_in_worktree(repo: Path, path: Path | None) -> None:
    """`stop`, only for a folder under a `.worktrees` that does not hold the checkout `repo`
    (which may be a worktree itself)."""
    if path and path.exists() and path.resolve().parent.name == ".worktrees":
        if not repo.resolve().is_relative_to(path.resolve()):
            stop(path)


@contextmanager
def unstoppable() -> Iterator[None]:
    """Hold SIGTERM back while git makes or removes a worktree: the git started inside inherits
    the hold, so a stop cannot leave half a checkout. SIGKILL still can; `set_aside_half_made`
    is what recovers then."""
    before = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, before)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, errors="replace"
    )


def why_no_git(folder: Path) -> str:
    """Why git cannot run in `folder`, "" when it can."""
    said = _git(folder, "rev-parse", "--git-dir")
    return f"git cannot run in {folder}: {said.stderr.strip()[-200:]}" if said.returncode else ""


def _own_checkout(folder: Path) -> bool:
    """git, asked in `folder`, answers for `folder` itself: without its `.git` it would answer
    for the checkout around it."""
    said = _git(folder, "rev-parse", "--show-toplevel")
    return said.returncode == 0 and Path(said.stdout.strip()).resolve() == folder.resolve()


def set_aside_half_made(repo: Path, wt: Path) -> None:
    """Before `wt` is used again: a worktree git does not really know (the engine was stopped
    while git made or removed it) is moved into `.factory/kept`, never deleted, so the caller
    makes it again from its branch. Any other git failure raises, naming the folder."""
    if not wt.exists() or wt.resolve().parent.name != ".worktrees":
        return
    own = _own_checkout(wt)
    # git writes the index when the checkout is done
    index = _git(wt, "rev-parse", "--path-format=absolute", "--git-path", "index").stdout.strip()
    if own and Path(index).exists():
        return
    dot = wt / ".git"
    lost = not dot.exists() or (
        dot.is_file() and not (wt / dot.read_text().removeprefix("gitdir:").strip()).exists()
    )
    if not (own or lost):
        raise RuntimeError(why_no_git(wt) or f"git cannot run in {wt}: it is not its own checkout")
    common = _git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    kept = Path(common).parent / ".factory" / "kept"
    kept.mkdir(parents=True, exist_ok=True)
    (kept / ".gitignore").write_text("*\n")  # ignores itself
    to, n = kept / f"{wt.name}-half-made", 0
    while to.exists():
        to, n = kept / f"{wt.name}-half-made.{n + 1}", n + 1
    _git(repo, "worktree", "unlock", str(wt))  # a killed `add` stays locked, and prune skips it
    shutil.move(wt, to)
    if (to / ".git").is_file():  # else git there would act on the new worktree
        (to / ".git").rename(to / ".git-was")
    _git(repo, "worktree", "prune")
    print(f"factory: {wt} was a half-made worktree, moved to {to}", file=sys.stderr)


def beyond(entries: Iterable[str], setup: Iterable[str]) -> list[str]:
    """The `git status -z` entries that setup did not leave. A state file an older engine wrote
    holds its first line stripped."""
    left = set(setup)
    return [e for e in entries if e not in left and e.strip() not in left]


def remove_worktree(repo: Path, wt: Path, keep: Path, setup: Iterable[str] = ()) -> bool:
    """Stop what runs in `wt`, move its uncommitted new files into `keep` (not the ones `setup`
    left, as `git status` named them), and remove it with its folder. A worktree with changed
    tracked files or a nested repository stays, so no work is lost. True when it is gone."""
    stop_in_worktree(repo, wt)
    if not _own_checkout(wt):  # half made: not ours to judge, `set_aside_half_made` keeps it
        return False
    said = subprocess.run(
        ["git", "-C", str(wt), "status", "--porcelain", "-z", "--untracked-files=all"],
        capture_output=True, text=True, errors="surrogateescape",
    )  # fmt: skip
    if said.returncode:
        return False
    new = beyond([e for e in said.stdout.split("\0") if e], setup)
    # a changed tracked file, or a folder git does not look into (a repository of its own)
    if any(not e.startswith("?? ") or e.endswith("/") for e in new):
        return False
    for entry in new:
        name = entry[3:]
        keep.mkdir(parents=True, exist_ok=True)
        (keep / ".gitignore").write_text("*\n")  # ignores itself
        to, n = keep / name, 0
        while to.exists():  # an earlier round's file of the same name stays
            to, n = keep / f"{name}.{n + 1}", n + 1
        to.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(wt / name, to)
    with unstoppable():
        _git(repo, "worktree", "remove", "--force", "--", str(wt))
    if wt.exists() and not (wt / ".git").exists():  # git let it go: what is left is debris
        shutil.rmtree(wt, ignore_errors=True)
    return not wt.exists()
