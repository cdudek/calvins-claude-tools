"""`factory top`: runs and the owner's open questions on one screen. The logic (rows, frames, keys)
is plain functions; the curses loop at the bottom only draws and reads keys."""

from __future__ import annotations

import curses
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from factory_engine import cli_owner, repos
from factory_engine.runs import (
    age,
    beyond,
    current_runs,
    events_of,
    list_runs,
    milestone_of,
    resume_command,
)

UP, DOWN, ENTER = 259, 258, (10, 13)  # curses.KEY_UP / KEY_DOWN, newline / return


def run_rows(repo: Path, now: float) -> list[dict[str, str]]:
    rows = []
    for run_id, rec in current_runs(list_runs(repo)):
        cost = sum(e.get("cost", 0.0) for e in events_of(repo, run_id))
        resume = resume_command(repo, run_id, rec)
        rows.append({
            "repo": repo.resolve().name, "run": run_id.split("/")[0],
            "milestone": milestone_of(run_id),
            "step": rec.current or "",
            "state": f"interrupted: {resume}"
            if resume
            else beyond(repo, run_id, rec) or rec.status,
            "age": age(now - rec.started) if rec.status not in ("done", "ready") else "",
            "cost": f"${cost:.2f}" if cost else "",
        })  # fmt: skip
    return rows


def collect(
    every: bool, repo: Path, now: float
) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    """Runs and open questions of this repo, or of every registered one."""
    runs: list[dict[str, str]] = []
    qs: list[dict[str, Any]] = []
    for r in repos.read() if every else [repo]:
        if (r / ".git").exists():
            runs += run_rows(r, now)
            qs += cli_owner._question_rows(r)
    return runs, qs


def recommended(q: dict[str, Any]) -> str:
    o = next((o for o in q["options"] if o["recommended"]), None)
    return o["label"] if o else ""


def fit(text: str, width: int) -> str:
    return text if len(text) <= width else text[: max(width - 1, 0)] + "…"[: width > 0]


def frame(
    runs: list[dict[str, str]], qs: list[dict[str, Any]], width: int, sel: int = 0,
    picking: bool = False, status: str = "",
) -> list[str]:  # fmt: skip
    """The screen as lines, each at most `width` characters. `sel` marks a question, `picking`
    lists that question's options."""
    out = [f"runs ({len(runs)})"]
    for r in runs:
        head = " ".join(x for x in (r["repo"], r["run"], r["milestone"]) if x)
        out.append(
            "  " + " · ".join(x for x in (head, r["step"], r["state"], r["age"], r["cost"]) if x)
        )
    out.append(f"questions ({len(qs)})")
    for i, q in enumerate(qs):
        mark = ">" if i == sel else " "
        rec = f" -> {recommended(q)}" if recommended(q) else ""
        out.append(f"{mark} {Path(q['repo']).name} {q['id']}: {q['text']}{rec}")
        if picking and i == sel:
            out += [f"    {n}) {o['label']}" for n, o in enumerate(q["options"], 1)]
    out.append(status or "up/down select  enter options  1-4 pick  r refresh  q quit")
    return [fit(ln, width) for ln in out]


@dataclass
class State:
    sel: int = 0
    picking: bool = False
    status: str = ""
    runs: list[dict[str, str]] = field(default_factory=list)
    qs: list[dict[str, Any]] = field(default_factory=list)


def key_action(key: int, st: State) -> tuple[str, int]:
    """(action, arg) for a keypress: select, open, pick, refresh, quit or noop."""
    if key in (ord("q"), 27):
        return ("quit", 0) if not st.picking or key == ord("q") else ("close", 0)
    if key == ord("r"):
        return "refresh", 0
    if key in (UP, DOWN) and st.qs:
        return "select", (-1 if key == UP else 1)
    if key in ENTER and st.qs:
        return "open", 0
    if st.picking and ord("1") <= key <= ord("4"):
        return "pick", key - ord("0")
    return "noop", 0


def apply(action: str, arg: int, st: State, answer: Any) -> bool:
    """Updates `st`; `answer(question, option)` records one, returns a status line. False: quit."""
    if action == "quit":
        return False
    if action == "close":
        st.picking = False
    elif action == "select":
        st.sel = (st.sel + arg) % len(st.qs)
        st.picking = False
    elif action == "open":
        st.picking = True
    elif action == "pick":
        q = st.qs[st.sel]
        if arg <= len(q["options"]):
            st.status, st.picking = answer(q, q["options"][arg - 1]), False
    return True


def record(q: dict[str, Any], option: dict[str, Any]) -> str:
    """Answers one question through the same function `factory answer` uses."""
    repo = Path(q["repo"])
    try:
        code = cli_owner.cmd_answer(
            repo, q["issue"] or q["run"], f"{q['id']}={option['key']}", q["digest"],
            cli_owner.tracker_for(repo)[0],
        )  # fmt: skip
    except (LookupError, OSError) as e:
        return f"error: {e}"
    return (f"answered {q['id']}={option['label']}; factory resume {q['issue'] or q['run']}"
            if code == 0 else f"refused {q['id']}: see `factory answer`")  # fmt: skip


def once(every: bool, repo: Path, width: int = 100, now: float | None = None) -> str:
    runs, qs = collect(every, repo, now or time.time())
    return "\n".join(frame(runs, qs, width))


def _loop(scr: Any, every: bool, repo: Path, interval: float) -> None:
    curses.curs_set(0)
    scr.timeout(int(interval * 1000))
    st = State()

    def refresh() -> None:
        st.runs, st.qs = collect(every, repo, time.time())
        st.sel = min(st.sel, max(len(st.qs) - 1, 0))

    refresh()
    while True:
        scr.erase()
        h, w = scr.getmaxyx()
        for y, ln in enumerate(frame(st.runs, st.qs, w - 1, st.sel, st.picking, st.status)[:h]):
            try:
                scr.addstr(y, 0, ln)
            except curses.error:  # a corner write on a tiny terminal
                pass
        key = scr.getch()
        if key == -1:  # the interval passed
            refresh()
            continue
        action, arg = key_action(key, st)
        if action == "refresh":
            refresh()
        elif not apply(action, arg, st, record):
            return
        elif action == "pick":
            refresh()


def cmd_top(repo: Path, every: bool, interval: float, plain: bool) -> int:
    if plain:
        print(once(every, repo))
        return 0
    curses.wrapper(_loop, every, repo, interval)
    return 0
