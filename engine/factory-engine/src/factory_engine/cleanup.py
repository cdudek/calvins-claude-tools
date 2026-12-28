"""What a run made on this disk goes as soon as nothing needs it: the worktree of a milestone that
is done and landed, every folder of a run that is over, and its temp folders. `clear` does it at the
start of a run (for what a crash left), after each milestone and at the end; `factory clean` does it
on demand for the finished runs of a repository.

Nothing that exists only there is lost. The branches stay. A folder goes only when each of its files
is committed, ignored by git, or build output: a file the project's own commands write in a checkout
nobody edits (`leftovers.note_generated`). Any other folder stays and is named once."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from factory_engine import ledger, leftovers, repos
from factory_engine.leftovers import generated, git, is_output, main_checkout
from factory_engine.record import RunRecord
from factory_engine.runs import current_runs, list_runs
from factory_engine.schema import DONE
from factory_engine.stepkit import receipts
from factory_engine.store import GitRefStore

Runs = list[tuple[str, RunRecord]]
EVIDENCE = Path(".factory") / "verify-evidence"


# ---- what would be lost ----


def unsaved(main: Path, folder: Path) -> list[str] | None:
    """The files of `folder` that exist nowhere else; None when it cannot be told."""
    known = generated(main)
    if not leftovers.why_no_git(folder):
        if not git(folder, "for-each-ref", "--count=1", "--contains", "HEAD",
                    "refs/heads", "refs/remotes").stdout.strip():  # fmt: skip
            return ["commits that are on no branch"]
        said = git(folder, "status", "--porcelain", "-z", "--untracked-files=all")
        if said.returncode:
            return None
        entries = [e for e in said.stdout.split("\0") if e]
        return [e[3:] for e in entries if not (e.startswith("?? ") and is_output(e[3:], known))]
    if not any(p.is_symlink() or not p.is_dir() for p in folder.rglob("*")):
        return []  # empty folders: what an interrupted removal left
    # git lost its record of this folder, so it is asked from outside, with an index of nothing
    with tempfile.TemporaryDirectory() as tmp:
        outside = {**os.environ, "GIT_DIR": str(main / ".git"), "GIT_WORK_TREE": str(folder),
                   "GIT_INDEX_FILE": str(Path(tmp) / "index")}  # fmt: skip
        said = git(folder, "ls-files", "-z", "--others", "--exclude-standard", env=outside)
        files = [f for f in said.stdout.split("\0") if f and not is_output(f, known)]
        if said.returncode or any("\n" in f for f in files):
            return None
        blobs = git(folder, "hash-object", "--stdin-paths", env=outside, input="\n".join(files))
    have = git(main, "rev-list", "--objects", "--branches", "--remotes")
    if blobs.returncode or have.returncode:
        return None
    committed = {line.split(" ", 1)[0] for line in have.stdout.splitlines()}
    hashes = blobs.stdout.split()
    if len(hashes) != len(files):
        return None
    return [f for f, sha in zip(files, hashes, strict=True) if sha not in committed]


# ---- the folders of a run ----


@dataclass
class Plan:
    """What a clean-up would do: folders that go, and those that stay, each with its reason."""

    go: list[tuple[Path, str]] = field(default_factory=list)  # folder, its milestone (or release)
    stay: dict[str, str] = field(default_factory=dict)


def _keys(run: str, runs: Runs) -> list[str]:
    root = dict(runs).get(run)
    ids = [str(m["id"]) for m in (root.plan.get("milestones") or [] if root else []) if "id" in m]
    return list(dict.fromkeys([
        *ids, *(i.partition("/")[2] for i, _ in runs if i.startswith(f"{run}/")), "release",
    ]))  # fmt: skip


def folders(repo: Path, run: str, runs: Runs) -> list[tuple[Path, str]]:
    """Every folder the engine made for `run` under a `.worktrees` of this repository, with the
    milestone it is of: its checkout, its tasks', its baseline, and any whose delete was cut off.
    A folder that is gone while git still has its record is among them."""
    said = git(repo, "worktree", "list", "--porcelain", "-z").stdout.split("\0")
    listed = [Path(x[len("worktree ") :]) for x in said if x.startswith("worktree ")]
    found = {p for p in listed if p.parent.name == ".worktrees"}
    for top in {repo.resolve(), *listed}:
        found |= {p for p in (top / ".worktrees").glob(f"{run}-*") if p.is_dir()}
    others = tuple(f"{i}-" for i, _ in runs if "/" not in i and i.startswith(f"{run}-"))
    keys = _keys(run, runs)
    out = []
    for path in sorted(found):
        name = leftovers.GONE.sub("", path.name)
        if not name.startswith(f"{run}-") or name.startswith(others) or path.is_symlink():
            continue
        rest = name[len(run) + 1 :]
        # the longest id wins: `M1-2` is a milestone of its own, not a task of `M1`
        mine = [k for k in keys if rest == k or (k != "release" and rest.startswith(f"{k}-"))]
        if mine and not repo.resolve().is_relative_to(path.resolve()):
            out.append((path, max(mine, key=len)))
    return out


def _driven(rec: RunRecord | None) -> bool:
    """Another process works on it."""
    lease = rec.lease if rec else {}
    here = (lease.get("machine") or repos.machine()) == repos.machine()
    mine = here and lease.get("pid") == os.getpid()
    return bool(lease) and not mine and repos.lease_alive(lease)


def landed(key: str, path: Path, recs: list[dict[str, Any]]) -> bool:
    """The milestone's merge stands in the ledger and holds everything `path` is at."""
    if not receipts.merged(recs, key):
        return False
    if path.exists() and leftovers.why_no_git(path):
        return True  # no checkout any more, so at nothing: `unsaved` looks at each file of it
    row = [r for r in recs if r.get("t") == "merged" and r.get("M") == key][-1]
    merged = str(row.get("headSha") or row.get("sha") or "")
    return bool(merged) and git(path, "merge-base", "--is-ancestor", "HEAD", merged).returncode == 0


def plan(repo: Path, run: str, runs: Runs, over: bool) -> Plan:
    """What of `run` can go now. `over`: the run is, so all of it, else only what landed. The last
    milestone that is done stays until then: the release works in its checkout."""
    out, recs, main = Plan(), ledger.read(repo, run), main_checkout(repo)
    by_id = dict(runs)
    done = [k for k in _keys(run, runs)
            if k != "release" and (r := by_id.get(f"{run}/{k}")) and r.status == DONE]  # fmt: skip
    for path, key in folders(repo, run, runs):
        if by_gone := leftovers.GONE.search(path.name):
            if int(by_gone[1]) == os.getpid() or not repos.lease_alive({"pid": by_gone[1]}):
                out.go.append((path, key))
            continue
        if _driven(by_id.get(f"{run}/{key}")):
            continue
        if not path.exists():
            out.go.append((path, key))
            continue
        own = path.name == f"{run}-{key}"
        if not over and (
            key not in done or (own and key == done[-1]) or not landed(key, path, recs)
        ):
            continue
        reason = leftovers.locked(repo, path)
        if reason is not None and reason != leftovers.reason(run):
            out.stay[str(path)] = f"somebody locked it ({reason or 'no reason given'})"
        elif (left := unsaved(main, path)) is None:
            out.stay[str(path)] = "git cannot say what in it is committed"
        elif left:
            more = f" and {len(left) - 3} more" if len(left) > 3 else ""
            out.stay[str(path)] = f"not committed: {', '.join(left[:3])}{more}"
        else:
            out.go.append((path, key))
    return out


# ---- a milestone's own state, for when it is taken up again ----


def _state_store(main: Path, name: str) -> Path:
    return main / ".factory" / "state" / "milestones" / name


def save_state(main: Path, wt: Path) -> None:
    """Keep the milestone's recorded target and tasks. Not what `setup` left: a new folder has
    nothing installed, so setup must run there again."""
    for f in (wt / ".factory" / "state").glob("*.json"):
        try:
            state = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(state, dict):
            to = _state_store(main, wt.name) / f.name
            to.parent.mkdir(parents=True, exist_ok=True)
            (main / ".factory" / "state" / ".gitignore").write_text("*\n")
            to.write_text(json.dumps({k: v for k, v in state.items() if k != "setup"}) + "\n")


def restore_state(repo: Path, wt: Path) -> None:
    """Bring back what `save_state` kept, into the folder made anew."""
    kept = _state_store(main_checkout(repo), wt.name)
    to = wt / ".factory" / "state"
    for f in kept.glob("*.json"):
        if not (to / f.name).exists():
            to.mkdir(parents=True, exist_ok=True)
            (to / ".gitignore").write_text("*\n")
            shutil.copy(f, to / f.name)


def remove(repo: Path, run: str, path: Path) -> bool:
    """Remove one folder `plan` let go. True when it is gone."""
    if leftovers.GONE.search(path.name):
        leftovers.delete(path)
        return not path.exists()
    main = main_checkout(repo)
    if path.exists():
        leftovers.stop_in_worktree(repo, path)
        save_state(main, path)
        if (path / EVIDENCE).is_dir():  # the worktree goes, the proof stays
            shutil.copytree(path / EVIDENCE, main / EVIDENCE / path.name, dirs_exist_ok=True)
    leftovers.unlock(repo, run, path)
    return leftovers.drop(repo, path)


def clear(repo: Path, run_id: str, over: bool = False) -> None:
    """Remove what `run_id`'s run no longer needs and name what has to stay, each once. Never
    fails the run: what could not go now is tried again at the next call."""
    run = run_id.split("/")[0]
    try:
        clear_temp(run, repo)
        runs = list_runs(repo)
        root = dict(runs).get(run)
        if root is None:
            return
        todo = plan(repo, run, runs, over)
        gone = [str(path) for path, _ in todo.go if remove(repo, run, path)]
        if gone:
            print(f"{run}: removed {len(gone)} folder(s) nothing needs any more")
        named = root.issue.get("keptFolders") or {}
        for path, why in todo.stay.items():
            if path not in named:
                print(f"{run}: kept {path}: {why}")
        now = {p: w for p, w in (named | todo.stay).items() if Path(p).exists()}
        if now != named:
            GitRefStore(repo, run).update(lambda r: r.issue.update(keptFolders=now))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as e:
        print(f"{run}: the clean-up did not finish ({e}); the next start tries again")


# ---- temp folders ----

OWNER = "factory-owner.json"
# what an engine that did not yet mark its temp folders called them, as `tempfile` completes them
UNMARKED = re.compile(
    r"(factory-(api|base|base-checks|bugbase|candidate|checks|ci|heavy|hidden|holdout|improve|"
    r"improve-check|local-ci|ready|squawk|weekly)-|factory-scrub\.|fac-)[a-z0-9_]{8}"
)
STALE = 12 * 3600.0  # no engine command runs as long


_mine: dict[str, Any] = {"runs": 0}  # this process's temp folder, and how many runs use it
_mine_lock = threading.Lock()


@contextmanager
def own_temp(repo: Path, run_id: str) -> Iterator[None]:
    """Everything this process puts in the temp folder goes into one folder that says whose it
    is, and that folder goes at the end. A killed process leaves it to the run's next start."""
    with _mine_lock:
        if not _mine["runs"]:
            _mine["before"] = tempfile.tempdir
            # a short name: a unix socket below it may have about 100 characters in all
            _mine["top"] = Path(tempfile.mkdtemp(prefix="fac-"))
            owner = {"run": run_id.split("/")[0], "repo": str(repo), "lease": repos.lease()}
            (_mine["top"] / OWNER).write_text(json.dumps(owner))
            tempfile.tempdir = str(_mine["top"])
        _mine["runs"] += 1
    try:
        yield
    finally:
        with _mine_lock:
            _mine["runs"] -= 1
            if not _mine["runs"]:
                tempfile.tempdir = _mine["before"]
                _drop_temp(_mine["top"])


def _drop_temp(top: Path) -> None:
    """Delete a temp folder and git's record of the worktrees in it."""
    records = []
    for dot in [*top.glob(".git"), *top.glob("*/.git"), *top.glob("*/*/.git")]:
        if dot.is_file() and (m := re.match(r"gitdir: (.+)/worktrees/[^/]+$", dot.read_text())):
            records.append((Path(m[1]).parent, dot.parent))
    leftovers.delete(top)
    for repo, wt in records:
        if repo.is_dir():
            leftovers.worktree_git(repo, "remove", "--force", "--", str(wt))


def _temp_places() -> set[Path]:
    """Where temp folders of any session of this user are: `$TMPDIR` differs per session."""
    places = {Path(tempfile.gettempdir()), Path("/tmp")}
    try:
        places.add(Path(os.confstr(65537) or "/tmp"))  # _CS_DARWIN_USER_TEMP_DIR
    except (ValueError, OSError):
        pass
    return {p.resolve() for p in places if p.is_dir()}


def _marked() -> Iterator[tuple[Path, dict[str, Any]]]:
    for place in _temp_places():
        for f in place.glob(f"fac-*/{OWNER}"):
            try:
                if f.stat().st_uid == os.getuid():
                    yield f.parent, json.loads(f.read_text())
            except (OSError, ValueError):
                continue


def clear_temp(run: str, repo: Path) -> None:
    """The temp folders of this run's processes that are no more."""
    for top, owner in _marked():
        if owner.get("run") == run and main_checkout(Path(str(owner.get("repo")))) == main_checkout(
            repo
        ):
            if not repos.lease_alive(owner.get("lease") or {"pid": 0}):
                _drop_temp(top)


def dead_temp(now: float | None = None) -> list[Path]:
    """Every temp folder an engine left on this machine: marked ones whose process is gone, and
    unmarked ones nothing has touched for twelve hours and no process works in."""
    out = [t for t, o in _marked() if not repos.lease_alive(o.get("lease") or {"pid": 0})]
    old = []
    for place in _temp_places():
        for p in place.iterdir():
            try:
                if not UNMARKED.fullmatch(p.name) or p.is_symlink() or not p.is_dir():
                    continue
                if p.stat().st_uid != os.getuid() or (p / OWNER).exists():
                    continue
                last = max(x.lstat().st_mtime for x in [p, *p.iterdir()])
            except OSError:
                continue
            if (now or time.time()) - last > STALE:
                old.append(p)
    busy = leftovers.working_folders() if old else []  # none at all: it cannot be told
    old = [p for p in old if busy and not any(b.is_relative_to(p) for b in busy)]
    return sorted([*out, *old])


# ---- `factory clean` ----


def add_parsers(sub: Any) -> None:
    p = sub.add_parser("clean", help="list the folders finished runs left; --apply removes them")
    p.add_argument("--repo", default=".")
    p.add_argument("--apply", action="store_true", help="remove what is listed")


def _size(paths: list[Path]) -> dict[Path, int]:
    """Kilobytes on the disk of each."""
    out = {}
    for p in paths:
        said = subprocess.run(["du", "-sk", str(p)], capture_output=True, text=True).stdout
        out[p] = int(said.split()[0]) if said.strip() else 0
    return out


def _human(kb: float) -> str:
    for unit in ("KB", "MB", "GB"):
        if kb < 1024 or unit == "GB":
            break
        kb /= 1024
    return f"{kb:.1f} {unit}"


def cmd_clean(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    runs = list_runs(repo)
    current = {i for i, _ in current_runs(runs)}
    go: list[tuple[str, Path]] = []
    for run, rec in runs:
        busy = any(_driven(r) for i, r in runs if i.split("/")[0] == run)
        if "/" in run or busy or not (rec.status == DONE or run not in current):
            continue
        todo = plan(repo, run, runs, over=True)
        go += [(run, path) for path, _ in todo.go]
        for path, why in todo.stay.items():
            print(f"  stays  {path}: {why}")
    temp = dead_temp()
    size = _size([p for _, p in go if p.exists()] + temp)
    for _, folder in go:
        print(f"{_human(size.get(folder, 0)):>9}  {folder}")
    if temp:
        print(f"{_human(sum(size[t] for t in temp)):>9}  {len(temp)} temp folder(s) of engines "
              "that are gone")  # fmt: skip
    total = _human(sum(size.values()))
    if not args.apply:
        print(f"{total} in {len(go) + len(temp)} folder(s). Nothing was removed: "
              "`factory clean --apply` removes them")  # fmt: skip
        return 0
    failed = [path for run, path in go if not remove(repo, run, path)]
    for top in temp:
        _drop_temp(top)
    failed += [t for t in temp if t.exists()]
    for left in failed:
        print(f"could not remove {left}")
    print(f"removed {len(go) + len(temp) - len(failed)} folder(s), up to {total}")
    return 1 if failed else 0
