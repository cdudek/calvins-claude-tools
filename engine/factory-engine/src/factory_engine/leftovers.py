"""What a worktree leaves behind when its task or milestone ends: processes started inside it (an
app, its helpers, a dev server, a test runner) and, once it is removed, its folder. A process is
"inside" by path only, never by name: its working directory or its program is in the worktree. It
is stopped only when the engine started it, which its environment says (`MARK`)."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from factory_engine.stepkit.kit import RealShell, Shell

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


def started(pid: int) -> str:
    """When the process `pid` started, "" when there is none: with it a noted number is known
    again. A number alone may be somebody else's by now, after a restart or once it was free."""
    try:
        return subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=60,
            env={**os.environ, "LC_ALL": "C"},
        ).stdout.strip()  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return ""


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


def working_folders() -> list[Path]:
    """The working directory of every process of this user; none when it cannot be read."""
    return [Path(p) for p in _cwds().values()]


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
def _unstoppable() -> Iterator[None]:
    """Hold SIGTERM back: the git started inside inherits the hold."""
    before = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, before)


def worktree_git(repo: Path, *args: str, shell: Shell | None = None) -> tuple[int, str]:
    """`git worktree <args>` in `repo`, for making and removing one: a stop cannot cut it off
    half way (SIGKILL still can), and `kit.TIMEOUT` ends one that hangs."""
    with _unstoppable():
        return (shell or RealShell()).run(["git", "worktree", *args], repo)


def reason(run: str) -> str:
    """Of the whole run, also when only its child `run` was taken up."""
    return f"factory run {run.partition('/')[0]} works from this folder"


def lock(folder: Path, run: str, shell: Shell | None = None) -> None:
    """Lock the linked worktree `folder` is in for `run`, so no clean-up removes it while the run
    lives (parked too). git refuses for the main checkout and for a worktree somebody locked
    already, whose reason stays: both are fine."""
    code, top = (shell or RealShell()).run(["git", "rev-parse", "--show-toplevel"], folder)
    if code == 0:
        worktree_git(folder, "lock", "--reason", reason(run), top.rstrip("\n"), shell=shell)


def unlock(
    repo: Path, run: str, only: Path | None = None, shell: Shell | None = None
) -> list[Path]:
    """Unlock the worktrees locked for `run` (or just `only`), wherever they are; never one with
    another reason. Returns them."""
    # shortcut: git cannot unlock "only if the reason is still this", so a lock somebody swaps in
    # between the list and the unlock goes too; matters only if locks are changed by programs
    code, said = worktree_git(repo, "list", "--porcelain", "-z", shell=shell)
    found, path = [], ""
    for line in said.split("\0") if code == 0 else []:
        if line.startswith("worktree "):
            path = line[len("worktree ") :]
        elif line == f"locked {reason(run)}" and (only is None or Path(path) == only.resolve()):
            if worktree_git(repo, "unlock", path, shell=shell)[0] == 0:
                found.append(Path(path))
    return found


def locked(repo: Path, path: Path) -> str | None:
    """The reason the worktree `path` is locked with ("" for none given), None when it is not."""
    code, said = worktree_git(repo, "list", "--porcelain", "-z")
    at = None
    for line in said.split("\0") if code == 0 else []:
        if line.startswith("worktree "):
            at = Path(line[len("worktree ") :])
        elif line.partition(" ")[0] == "locked" and at in (path, path.resolve()):
            return line.partition(" ")[2]
    return None


GONE = re.compile(r"\.gone-(\d+)$")  # the name of a folder whose delete has begun, and by whom


def delete(folder: Path) -> None:
    """Delete `folder`, also when folders in it are write-protected (a module cache)."""
    shutil.rmtree(folder, ignore_errors=True)
    if folder.exists():
        for top, _, _ in os.walk(folder, onerror=lambda e: None):
            try:
                os.chmod(top, 0o700)  # before the walk goes down into it
            except OSError:
                continue
        shutil.rmtree(folder, ignore_errors=True)


def drop(repo: Path, wt: Path) -> bool:
    """Remove the worktree `wt` with everything in it. It is renamed first: a delete of many
    gigabytes that is cut off leaves a folder that says so (`GONE`), never half a checkout under
    the name the next run looks for. One somebody locked stays. True when it is gone."""
    if locked(repo, wt) is not None:
        return False
    trash = wt.with_name(f"{wt.name}.gone-{os.getpid()}")
    try:
        if wt.exists():
            wt.rename(trash)
    except OSError:
        return False
    worktree_git(repo, "remove", "--force", "--", str(wt))  # its record: the folder is not there
    if trash.exists():
        delete(trash)
    return not trash.exists()


def _own_checkout(folder: Path) -> bool:
    """git, asked in `folder`, answers for `folder` itself: without its `.git` it would answer
    for the checkout around it."""
    said = subprocess.run(
        ["git", "-C", str(folder), "rev-parse", "--show-toplevel"], capture_output=True, text=True
    )
    try:  # the files, not their spelling: letter case, umlaut encoding, /System/Volumes/Data
        return said.returncode == 0 and os.path.samefile(said.stdout.strip(), folder)
    except OSError:
        return False


def why_no_git(folder: Path) -> str:
    """ "" when `folder` is a checkout git knows and finished making, else why not and what a
    person can do. The engine itself moves and deletes nothing there."""
    said = subprocess.run(
        ["git", "-C", str(folder), "rev-parse", "--path-format=absolute", "--git-path", "index"],
        capture_output=True, text=True, errors="replace",
    )  # fmt: skip
    if said.returncode:
        cause = said.stderr.strip()[-200:]
    elif not _own_checkout(folder):
        cause = "git does not know it as a worktree"
    elif not Path(said.stdout.strip()).is_file():
        cause = "it has no index, so git did not finish making it"
    else:
        return ""
    return (
        f"git cannot run in {folder}: {cause}. Nothing was moved or deleted. Move the folder "
        f"aside, then in the main checkout run `git worktree remove {shlex.quote(str(folder))}` "
        "(add `-f -f` if git keeps it locked). If the repository was moved or renamed, run "
        "`git worktree repair` instead."
    )


def refuse_unknown(folder: Path) -> None:
    """Raise `why_no_git` before an existing checkout is used."""
    if folder.exists() and (why := why_no_git(folder)):
        raise RuntimeError(why)


def git(cwd: Path, *args: str, **kw: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, errors="surrogateescape",
        **kw,
    )  # fmt: skip


def main_checkout(repo: Path) -> Path:
    said = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return Path(said.stdout.strip()).parent if said.returncode == 0 else repo


def untracked(folder: Path) -> list[str]:
    """The files in `folder` git neither tracks nor ignores."""
    said = git(folder, "ls-files", "-z", "--others", "--exclude-standard")
    return [f for f in said.stdout.split("\0") if f] if said.returncode == 0 else []


def _generated_file(main: Path) -> Path:
    return main / ".factory" / "state" / "generated.json"


def generated(main: Path) -> set[str]:
    try:
        return set(json.loads(_generated_file(main).read_text()))
    except (OSError, ValueError):
        return set()


def note_generated(folder: Path, before: Iterable[str] = ()) -> None:
    """`_note_generated`; what cannot be noted only keeps a folder longer, never fails a suite."""
    try:
        _note_generated(folder, before)
    except (OSError, ValueError):
        pass


def _note_generated(folder: Path, before: Iterable[str]) -> None:
    """A command of the project just ran in `folder`, where nobody edits: the untracked files that
    were not there `before` are its output. A folder that holds nothing else is noted as a whole,
    as the names in it may differ each time."""
    new = set(untracked(folder)) - set(before)
    if not new:
        return
    tracked = git(folder, "ls-files", "-z").stdout.split("\0")
    ours = {str(p) for f in tracked if f for p in Path(f).parents}
    tops: dict[str, list[str]] = {}
    for f in new:
        # the highest folder with nothing tracked in it
        top = next((str(p) for p in reversed(Path(f).parents) if str(p) not in {".", *ours}), "")
        tops.setdefault(top, []).append(f)
    found = set(tops.pop("", []))
    for files in tops.values():  # the deepest folder that holds them all
        found.add(os.path.commonpath(files) + "/" if len(files) > 1 else files[0])
    main = main_checkout(folder)
    path = _generated_file(main)
    if found <= (known := generated(main)):
        return
    # shortcut: two writers at once can lose one's note; the next run of the command makes it again
    path.parent.mkdir(parents=True, exist_ok=True)
    (path.parent / ".gitignore").write_text("*\n")
    part = path.with_name(f"{path.name}.{os.getpid()}")
    part.write_text(json.dumps(sorted(known | found), indent=1) + "\n")
    os.replace(part, path)


def is_output(name: str, known: set[str]) -> bool:
    return name in known or any(k.endswith("/") and name.startswith(k) for k in known)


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
    if not _own_checkout(wt):  # half made: a person decides, nothing in it is deleted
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
    set_aside(wt, [entry[3:] for entry in new], keep)
    return drop(repo, wt)


def set_aside(wt: Path, names: Iterable[str], keep: Path) -> None:
    """Move the files `names` of `wt` into `keep`."""
    for name in names:
        keep.mkdir(parents=True, exist_ok=True)
        (keep / ".gitignore").write_text("*\n")  # ignores itself
        to, n = keep / name, 0
        while to.exists():  # an earlier round's file of the same name stays
            to, n = keep / f"{name}.{n + 1}", n + 1
        to.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(wt / name, to)
