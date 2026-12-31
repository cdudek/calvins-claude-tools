"""The app a checker drives: launch, doctor and cleanup in code, one port per checkout.

`launch` picks a free localhost port, runs the repo's own start command in its checkout with
`$PORT` filled in (and `PORT` in the env), in its own process group, and waits until the health
URL answers below 500 (doctor: the process is alive and the app is usable, not a sleep). `stop`
kills the group `launch` made and nothing else. The start command and health URL come from the
plan or `.factory/factory.yaml`; `none: <reason>` means the repo has no app (a CLI, a library).

A verifier or builder visit gets its app from `begin` (inputs `app` or `appError`) and `end` runs
when the visit is over, whatever the agent did (the executor for a step, `native` for a builder):
the pid lives in a file under the change's evidence folder, so the stop works from another process.
"""

from __future__ import annotations

import json
import os
import re
import signal
import socket
import subprocess
import time
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from factory_engine import leftovers
from factory_engine.node_pin import node_env
from factory_engine.settings import settings_file
from factory_engine.stepkit.kit import Kit, inputs, write_evidence

HEALTH_TIMEOUT = 60.0
_MISSING = re.compile(r"(\S+): (?:command )?not found")


@dataclass
class App:
    url: str
    port: int
    pid: int
    log: Path


def tail(text: str, n: int = 6) -> str:
    return " | ".join(ln.strip() for ln in text.strip().splitlines()[-n:]) or "no output"


def failure(piece: str, cmd: str, rc: int, text: str) -> str:
    miss = _MISSING.findall(text)
    what = f" (missing tool: {miss[-1]})" if rc == 127 and miss else ""
    return f"{piece}: `{cmd}` exit {rc}{what}: {tail(text)}"


def repo_config(root: Path) -> dict[str, Any]:
    file = settings_file(root)
    raw = yaml.safe_load(file.read_text()) if file.is_file() else None
    return raw if isinstance(raw, dict) else {}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def named(start: str, health: str, root: Path) -> tuple[str, str]:
    """The start command and health URL the repo's `.factory/factory.yaml` names when it names both
    (the owner's proven launch: env, private database), else the plan's, else whichever the
    profile has; ("", "") when the plan says `none: <reason>` (the repo has no app). A plan's
    `pnpm dev` is a guess that cannot boot an app that needs env in a fresh checkout."""
    if start.strip().lower().startswith("none:"):
        return "", ""
    cfg = repo_config(root)
    if cfg.get("start") and cfg.get("health"):
        return str(cfg["start"]), str(cfg["health"])
    return start or str(cfg.get("start") or ""), health or str(cfg.get("health") or "")


def launch(
    checkout: Path, start: str, health: str, timeout: float, log: Path,
    env: Mapping[str, str] | None = None,
) -> App | str:  # fmt: skip
    """Start the app, wait for it to be usable. Returns the running App, or one failure line.
    `env` is the child's environment (default: this process's); a failed start kills the whole
    process group, also what a start script backgrounded before it exited."""
    port = free_port()
    cmd, url = start.replace("$PORT", str(port)), health.replace("$PORT", str(port))
    if urlsplit(url).scheme not in ("http", "https"):
        return f"start: the health URL `{url}` is not an http(s) URL"  # before anything is started
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("w") as out:
        proc = subprocess.Popen(
            ["bash", "-c", cmd], cwd=checkout, stdout=out, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env={**node_env(os.environ if env is None else env, checkout), "PORT": str(port)},
            start_new_session=True,
        )  # fmt: skip
    try:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if (rc := proc.poll()) is not None:
                _kill_group(proc.pid)
                return failure("start", cmd, rc, log.read_text())
            try:
                with urllib.request.urlopen(url, timeout=2) as r:  # noqa: S310
                    if r.status < 500:
                        return App(url, port, proc.pid, log)
            except OSError:
                time.sleep(0.2)
    except BaseException:  # whatever went wrong while waiting, the server is not left running
        _kill_group(proc.pid)
        proc.wait()
        raise
    _kill_group(proc.pid)
    proc.wait()
    return f"start: `{cmd}` did not answer {url} in {timeout:.0f} s: {tail(log.read_text())}"


def _kill_group(pgid: int) -> None:
    """SIGKILL every process left in the group `launch` made, whether or not its leader is gone."""
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def stop(pid: int) -> None:
    """Kill the process group `launch` made for `pid`, and nothing else."""
    try:
        if os.getpgid(pid) != pid:  # not a group leader we made: not ours
            return
        os.killpg(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return _reap(pid, wait=True)  # macOS: EPERM when the leader already exited (a zombie)
    for sig in (None, signal.SIGKILL):
        try:
            if sig:
                os.killpg(pid, sig)
            for _ in range(50):
                _reap(pid)
                os.killpg(pid, 0)  # raises once the group is gone (macOS: EPERM for a zombie)
                time.sleep(0.1)
        except (ProcessLookupError, PermissionError):
            return _reap(pid, wait=True)  # exited between the reap and the check: collect it now


def _reap(pid: int, wait: bool = False) -> None:
    """Collect `pid` when it is our exited child, so it no longer looks alive. `wait` allows it a
    few seconds (the group is known to be gone), then kills it: never a wait without an end."""
    for _ in range(50 if wait else 1):
        try:
            if os.waitpid(pid, os.WNOHANG)[0] or not wait:
                return
        except ChildProcessError:
            return
        time.sleep(0.1)
    if wait:
        try:
            os.kill(pid, signal.SIGKILL)
            time.sleep(0.2)
            os.waitpid(pid, os.WNOHANG)
        except OSError:
            pass


# ---- one verifier visit ----


DIRT_FILE = "dirt.json"


def _state(ins: dict[str, Any], cwd: Path) -> tuple[str, Path]:
    slug = str((ins.get("change") or {}).get("slug") or "change")
    ms = str((ins.get("milestone") or {}).get("id") or "M")
    rel = f"changes/{slug}/evidence/{ms}"
    return rel, cwd / rel / "app.json"


def end(ins: dict[str, Any], cwd: Path) -> None:
    """Stop the app this visit's `begin` started, if any. Safe to call twice."""
    if not isinstance(ins.get("milestone"), dict):
        return
    file = _state(ins, cwd)[1]
    try:
        record = json.loads(file.read_text())
        pid = int(record.get("pid") or 0)
        dirt = _dirt(record.get("dirt"))
    except (OSError, ValueError, AttributeError):
        return
    if pid > 1 and record.get("started") and leftovers.started(pid) == record["started"]:
        stop(pid)
    restore_rewrites(
        cwd, dirt
    )  # the app's rewrite must not outlive the visit (a merge would refuse)
    file.unlink(missing_ok=True)  # `dirt.json` stays: later checks still need to know the rewrite


def begin(ins: dict[str, Any], cwd: Path, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """The inputs an agent gets: `app` (url, port, log) when code started and checked the app in
    its checkout `cwd`, `appError` (one line) when it could not, nothing when the repo has no
    app. Never blocks the step: the agent runs either way."""
    end(ins, cwd)  # a visit that died before its end left its app behind
    start, health = named(str(ins.get("start") or ""), str(ins.get("health") or ""), cwd)
    if not start:
        return {}
    if not health:
        return {"appError": f"start: `{start}` has no health URL to wait for"}
    rel, file = _state(ins, cwd)
    write_evidence(cwd, f"{rel}/app.json", "{}")  # also keeps the folder out of git
    was = tracked_dirty(cwd)
    got = launch(cwd, start, health, HEALTH_TIMEOUT, file.with_name("app.log"), env)
    if isinstance(got, str):
        return {"appError": got}
    from factory_engine.cli_doctor import check  # a late import: cli_doctor imports this module

    if bad := check(got.port, cwd, dirty=False):  # mid-build the tree is dirty by design
        stop(got.pid)
        return {"appError": bad}
    # what the start rewrote (a dev server touching AGENTS.md), with the content it left there
    dirt = {p: blob(cwd, p) for p in sorted(tracked_dirty(cwd) - was)}
    file.write_text(json.dumps({"pid": got.pid, "started": leftovers.started(got.pid),
                                "port": got.port, "url": got.url, "dirt": dirt}))  # fmt: skip
    if dirt:  # survives `end`: the record that tells an exact rewrite from the builder's edit
        keep = file.with_name(DIRT_FILE)
        old = _dirt(_load(keep))
        keep.write_text(json.dumps({**{p: sorted(h for h in hs if h) for p, hs in old.items()},
                                    **{p: [h] for p, h in dirt.items()}}))  # fmt: skip
    return {"app": {"url": got.url, "port": got.port, "log": str(got.log)}}


def _git(cwd: Path, *args: str) -> str:
    p = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    return p.stdout if p.returncode == 0 else ""


def head(cwd: Path) -> str:
    return _git(cwd, "rev-parse", "HEAD").strip()


def tracked_dirty(cwd: Path) -> set[str]:
    """The tracked files that differ from HEAD (`git status --porcelain`, untracked left out)."""
    out = _git(cwd, "status", "--porcelain", "--untracked-files=no")
    return {ln[3:].split(" -> ")[-1].strip('"') for ln in out.splitlines() if len(ln) > 3}


def restore_app_dirt(cwd: Path, dirtied: set[str], since: str, keep: Callable[[str], bool]) -> None:
    """Put back the tracked files the app start dirtied (`dirtied`, recorded right after the start)
    and the builder never committed since `since` nor chose to touch (`keep`): a dev server that
    rewrites AGENTS.md is not the builder's change. Nothing else is touched."""
    committed = set(_git(cwd, "diff", "--name-only", since, "HEAD").splitlines())
    still = tracked_dirty(cwd)
    back = sorted(p for p in dirtied & still if p not in committed and not keep(p))
    if back:
        _git(cwd, "restore", "--staged", "--worktree", "--source=HEAD", "--", *back)


def blob(cwd: Path, path: str) -> str:
    """The git blob id of `path` as it is on disk now (empty when the file is gone)."""
    f = cwd / path
    return _git(cwd, "hash-object", "--", path).strip() if f.is_file() else ""


def _load(file: Path) -> Any:
    try:
        return json.loads(file.read_text())
    except (OSError, ValueError):
        return None


def _dirt(raw: Any) -> dict[str, set[str | None]]:
    """A `dirt` record as path -> the blob ids the app's rewrite left there. The old shape (a list
    of paths) has no content to compare: its value is `None`, which matches anything."""
    if isinstance(raw, dict):
        return {str(p): {h} if isinstance(h, str) else {str(x) for x in h or []}
                for p, h in raw.items()}  # fmt: skip
    if isinstance(raw, list):
        return {str(p): {None} for p in raw}
    return {}


def recorded_dirt(cwd: Path, *homes: Path) -> dict[str, set[str | None]]:
    """The tracked files an app start recorded as its own dirt, each with the content ids of its
    rewrite (`dirt` of any `changes/*/evidence/*/app.json`, or `dirt.json` kept after the visit,
    under `cwd` or `homes`)."""
    recorded: dict[str, set[str | None]] = {}
    for root in (cwd, *homes):
        for name in ("app.json", DIRT_FILE):
            for f in root.glob(f"changes/*/evidence/*/{name}"):
                raw = _load(f)
                for p, hs in _dirt(raw.get("dirt") if name == "app.json" and isinstance(raw, dict)
                                   else raw).items():  # fmt: skip
                    recorded.setdefault(p, set()).update(hs)
    return recorded


def is_rewrite(blob_id: str, known: set[str | None]) -> bool:
    """`blob_id` is exactly what the app's start left (a record with no content matches any)."""
    return None in known or blob_id in known


def restore_rewrites(cwd: Path, dirt: dict[str, set[str | None]]) -> list[str]:
    """Put back the tracked files that are still exactly the app's rewrite, and nothing else: a
    file whose content is the builder's own edit stays. The worktree alone goes back (to what the
    index holds) unless the index holds the rewrite too. Returns the files restored."""
    done: list[str] = []
    for p in sorted(dirt.keys() & tracked_dirty(cwd)):
        if not is_rewrite(blob(cwd, p), dirt[p]):
            continue
        staged = _git(cwd, "rev-parse", f":{p}").strip()
        if is_rewrite(staged, dirt[p]) and staged != _git(cwd, "rev-parse", f"HEAD:{p}").strip():
            _git(cwd, "restore", "--staged", "--worktree", "--source=HEAD", "--", p)
        else:
            _git(cwd, "restore", "--worktree", "--", p)
        done.append(p)
    return done


def restore_recorded_dirt(cwd: Path, *homes: Path) -> list[str]:
    """Before the engine merges or checks out in `cwd`: put back the tracked files that an app
    start recorded as its own dirt and that are still exactly that rewrite, so a dev server's
    rewrite never blocks the merge. Any other content is never touched. Returns the files
    restored."""
    return restore_rewrites(cwd, recorded_dirt(cwd, *homes))


def ux_key(c: dict[str, Any]) -> tuple[Any, Any]:
    """A ux row's identity: where it was checked (screen, else file) and which check."""
    return (c.get("screen") or c.get("file") or "", c.get("check"))


def ux_split(previous: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The last ux report's rows as (recheck, carried): FAIL and BLOCKED are re-checked, PASS and
    OUT-OF-SCOPE carry. Nothing to re-check means the previous report does not apply."""
    rows = [c for c in (previous or {}).get("checks") or [] if isinstance(c, dict)]
    recheck = [c for c in rows if c.get("verdict") in ("FAIL", "BLOCKED")]
    return (
        (recheck, [c for c in rows if c.get("verdict") in ("PASS", "OUT-OF-SCOPE")])
        if recheck
        else ([], [])
    )


def prepare(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """The prepare phase of a checker that has no request to build (ux-verifier)."""
    ins = inputs(doc)
    got = begin(ins, kit.cwd)
    from factory_engine.stepkit import boards

    slug = str((ins.get("change") or {}).get("slug") or "change")
    approved = (ins.get("change") or {}).get("approved")
    if bad := boards.problems(kit.cwd, boards.board_files(kit.cwd, slug, approved)):
        got["boardProblems"] = bad  # the verifier is told, and code writes the BLOCKED rows itself
    if recheck := ux_split(ins.get("previous"))[0]:  # a later visit: only the failures again
        got["recheck"] = [
            {k: c[k] for k in ("check", "verdict", "evidence", "file", "screen") if k in c}
            for c in recheck
        ]
    return {"output": {"inputs": got}, "log": got.get("appError", "")}
