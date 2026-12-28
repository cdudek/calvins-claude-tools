"""What a worktree leaves behind when its task or milestone ends: processes started inside it (an
app, its helpers, a dev server, a test runner) and, once it is removed, its folder. A process is
"inside" by path only, never by name: its working directory or its program is in the worktree. It
is stopped only when the engine started it, which its environment says (`MARK`)."""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from factory_engine.stepkit.kit import KEEP_FDS, RealShell, Shell

WAIT = 60.0  # for the git an earlier engine left making a worktree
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
    the hold, so a stop cannot leave half a checkout. SIGKILL still can."""
    before = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, before)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, errors="replace"
    )


def _own_checkout(folder: Path) -> bool:
    """git, asked in `folder`, answers for `folder` itself: without its `.git` it would answer
    for the checkout around it."""
    said = _git(folder, "rev-parse", "--show-toplevel")
    return said.returncode == 0 and Path(said.stdout.strip()).resolve() == folder.resolve()


def _healthy(folder: Path) -> bool:
    """Its own checkout, with the index git writes when the checkout is done."""
    if not _own_checkout(folder):
        return False
    index = _git(folder, "rev-parse", "--path-format=absolute", "--git-path", "index")
    return Path(index.stdout.strip()).is_file()


def why_no_git(folder: Path) -> str:
    """Why `folder` cannot be used as a checkout, "" when it can."""
    if _healthy(folder):
        return ""
    said = _git(folder, "rev-parse", "--git-dir")
    if said.returncode:
        cause = said.stderr.strip()[-200:]
    elif not _own_checkout(folder):
        cause = "git does not know it as a worktree"
    else:
        cause = "it has no index, so git did not finish making it"
    return f"git cannot run in {folder}: {cause}"


def _main_checkout(repo: Path) -> Path:
    """The main checkout, as the repo's own git names it. Raises when that git does not answer
    for `repo` itself: nothing is made or moved on the word of a repository around it."""
    common = _git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    path = Path(common.stdout.strip())
    if not _own_checkout(repo) or common.returncode or not path.is_absolute():
        raise RuntimeError(why_no_git(repo) or f"git cannot run in {repo}")
    return path.parent


def _note(main: Path, wt: Path) -> tuple[Path, Path]:
    """(note, lock) of the creation of `wt`, in the run state of the main checkout."""
    folder = main / ".factory" / "state" / "making"
    return folder / f"{wt.name}.json", folder / f"{wt.name}.lock"


def _noted(note: Path, wt: Path) -> bool:
    try:
        return bool(json.loads(note.read_text())["path"] == str(wt.resolve()))
    except (OSError, ValueError, KeyError, TypeError):
        return False


@contextmanager
def _locked(lock: Path, wt: Path) -> Iterator[int]:
    """The lock the git that makes `wt` holds for as long as it runs, also after its engine died."""
    with lock.open("a") as held:
        end = time.monotonic() + WAIT
        said = False
        while True:
            try:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise RuntimeError(
                        f"git is still making {wt}: resume when it has ended"
                    ) from None
                if not said:
                    print(f"factory: waiting for the git still making {wt}", file=sys.stderr)
                    said = True
                time.sleep(0.2)
        yield held.fileno()


def add_worktree(
    repo: Path, wt: Path, args: list[str], start: str, shell: Shell | None = None
) -> tuple[int, str]:
    """`git worktree add <args>`, noted first. The note stays until git reports success: it is the
    only proof `check_worktree` accepts that a broken folder is half made."""
    argv = ["git", "-C", str(repo), "worktree", "add", "-q", *args]
    shell = shell or RealShell()
    try:
        note, lock = _note(_main_checkout(repo), wt)
    except RuntimeError:
        return shell.run(argv, repo)  # no repository to keep a note in: git says what is wrong
    note.parent.mkdir(parents=True, exist_ok=True)
    (note.parent / ".gitignore").write_text("*\n")  # ignores itself
    with _locked(lock, wt) as fd:
        tmp = note.with_suffix(".tmp")
        tmp.write_text(json.dumps({"path": str(wt.resolve()), "args": args, "start": start}))
        tmp.replace(note)
        keep = KEEP_FDS.set((fd,))
        try:
            with unstoppable():
                code, out = shell.run(argv, repo)  # `kit.TIMEOUT` ends a hang
        finally:
            KEEP_FDS.reset(keep)
        listed = _git(repo, "worktree", "list", "--porcelain").stdout.splitlines()
        if code == 0 or not (wt.exists() or f"worktree {wt.resolve()}" in listed):
            note.unlink(missing_ok=True)
            lock.unlink(missing_ok=True)  # a daemon git left keeps the old file
    return code, out


def drop_worktree(repo: Path, wt: Path, force: int = 1) -> None:
    """`git worktree remove` of this one path, never a prune of the whole repository. A missing
    folder loses its record only; `force` 2 also when git left the record locked."""
    with unstoppable():
        RealShell().run(
            [
                "git",
                "-C",
                str(repo),
                "worktree",
                "remove",
                *["--force"] * force,
                "--",
                str(wt.resolve()),
            ]
        )


def _refuse_unknown(wt: Path) -> None:
    """Without the engine's note, a folder git does not know stays where it is."""
    if wt.exists() and (why := why_no_git(wt)):
        raise RuntimeError(
            f"{why}. The engine has no note of making it, so nothing was moved "
            "(after moving the repository: `git worktree repair`)"
        )


def check_worktree(repo: Path, wt: Path) -> bool:
    """Before `wt` is used or made: a folder an interrupted `add_worktree` left broken is moved
    into `.factory/kept`, never deleted. Any other folder git does not know raises and stays.
    True when the folder is whole but its creation never reported back: treat it as fresh."""
    if wt.resolve().parent.name != ".worktrees":
        return False
    try:
        main = _main_checkout(repo)
    except RuntimeError:
        if wt.exists():
            raise
        return False  # nothing here to move; making it says what is wrong
    note, lock = _note(main, wt)
    if not _noted(note, wt):
        if not wt.exists():
            drop_worktree(repo, wt)  # deleted outside git: its stale record goes
        _refuse_unknown(wt)
        return False
    with _locked(lock, wt):
        if not _noted(note, wt):  # the one waited for reported back and took its note along
            _refuse_unknown(wt)
            return False
        whole = wt.exists() and _healthy(wt)
        if wt.exists() and not whole:
            kept = main / ".factory" / "kept"
            kept.mkdir(parents=True, exist_ok=True)
            (kept / ".gitignore").write_text("*\n")  # ignores itself
            to, n = kept / f"{wt.name}-half-made", 0
            while to.exists():
                to, n = kept / f"{wt.name}-half-made.{n + 1}", n + 1
            shutil.move(wt, to)
            if (to / ".git").is_file():  # else git there would act on the new worktree
                (to / ".git").rename(to / ".git-was")
            print(f"factory: {wt} was a half-made worktree, moved to {to}", file=sys.stderr)
        if not wt.exists():
            drop_worktree(repo, wt, force=2)
        note.unlink(missing_ok=True)
        lock.unlink(missing_ok=True)
    return whole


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
    drop_worktree(repo, wt)
    if wt.exists() and not (wt / ".git").exists():  # git let it go: what is left is debris
        shutil.rmtree(wt, ignore_errors=True)
    return not wt.exists()
