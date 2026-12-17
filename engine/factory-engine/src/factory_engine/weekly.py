"""`factory weekly [--repo]`: the Friday learning pass (owner 2026-12-14), an Orca automation.

It stops with one line when nothing is new since the last report. Otherwise it chains the existing
commands (prune, the sweep with its verify upkeep, metrics, improve), files the top 5 patterns as
tracker issues (a pattern whose issue is still open is never filed twice), proves every check
added since the last report (it must fail on the commit that had the miss and pass on main), and
writes `docs/factory-learning/weekly/<date>.md` plus one tracker issue that points at it. Code
decides everything here; the only agent work is inside the sweep. The hello screen is not run: its
command is printed. State (the last report, the issues filed) is `.factory/weekly/state.json`.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory_engine import improve, metrics, prune, sample
from factory_engine.runs import list_runs
from factory_engine.stepkit.kit import RealShell, Shell
from factory_engine.trackers import Tracker, TrackerError

TOP = 5
HELLO_SCREEN = (
    "hello screen (run it by hand, not run here): 3 factory runs and 1 plain-agent run on the "
    "hello case in ~/.factory/eval, compared with the last report on pass rate, time and rule "
    "breaks"
)
STAMP = "%Y-%m-%dT%H:%M:%SZ"


def _state_path(repo: Path) -> Path:
    return repo / ".factory" / "weekly" / "state.json"


def _load(repo: Path) -> dict[str, Any]:
    try:
        return dict(json.loads(_state_path(repo).read_text()))
    except (OSError, ValueError):
        return {"last": 0.0, "filed": {}}


def _log(repo: Path) -> list[dict[str, Any]]:
    path = repo / ".factory" / "sample" / "log.jsonl"
    return [json.loads(x) for x in path.read_text().splitlines()] if path.is_file() else []


def _epoch(stamp: str) -> float:
    return datetime.strptime(stamp, STAMP).replace(tzinfo=UTC).timestamp()


def _new_data(repo: Path, last: float) -> bool:
    roots = (r for i, r in list_runs(repo) if "/" not in i)
    return any(r.started > last for r in roots) or any(
        _epoch(r["at"]) > last for r in _log(repo) if r.get("at")
    )


def _file_patterns(
    tracker: Tracker, rows: list[dict[str, Any]], state: dict[str, Any], out: Callable[[str], Any]
) -> list[str]:
    """File the top 5 patterns, skipping a pattern whose issue is still open."""
    filed: dict[str, str] = state["filed"]
    lines = []
    for p in rows[:TOP]:
        if (old := filed.get(p["key"])) is not None:
            try:
                if not tracker.get(old).closed:
                    lines.append(f"open already: {old} {p['key']}")
                    continue
            except TrackerError:
                pass  # the issue is gone: file it again
        level = sample.suggest(p["key"])[0]
        ev = "\n".join(f"- **{e['run']}:** {e['where']}: {e['quote']}" for e in p["evidence"][:5])
        body = (
            f"## Pattern\n\n- **Key:** `{p['key']}`\n- **Class:** {p['class']}\n"
            f"- **Score:** {p['score']} ({p['count']} occurrence(s))\n"
            f"- **Runs:** {', '.join(p['runs'])}\n- **Check level:** {level}\n\n"
            f"## Evidence\n\n{ev}\n"
        )
        try:
            issue = tracker.create(f"Weekly pattern: {p['key']}", body)
            tracker.set_state(issue, "ready")
        except TrackerError as e:
            out(f"weekly: could not file {p['key']}: {e}")
            continue
        filed[p["key"]] = issue
        lines.append(f"filed {issue}: {p['key']}")
    return lines


def _merge_commit(shell: Shell, repo: Path, pr: Any) -> str | None:
    rc, text = shell.run(["gh", "pr", "view", str(pr), "--json", "mergeCommit"], repo)
    try:
        return str(json.loads(text)["mergeCommit"]["oid"]) if rc == 0 else None
    except (ValueError, KeyError, TypeError):
        return None


def _in_worktree(
    shell: Shell, repo: Path, name: str, rev: str, overlay: list[str], base: str, cmd: str
) -> tuple[int, str]:
    wt = Path(tempfile.mkdtemp(prefix="factory-weekly-")) / name
    try:
        if shell.run(["git", "worktree", "add", "--detach", str(wt), rev], repo)[0] != 0:
            return 127, f"could not check out {rev}"
        if overlay:  # the check does not exist on the miss commit yet: bring it over from main
            shell.run(["git", "checkout", base, "--", *overlay], wt)
        return shell.run(["sh", "-c", cmd], wt)
    finally:
        shell.run(["git", "worktree", "remove", "--force", str(wt)], repo)
        shutil.rmtree(wt.parent, ignore_errors=True)


def closures(
    repo: Path, last: float, shell: Shell, tracker: Tracker | None
) -> list[dict[str, Any]]:
    """Prove each check added since `last`: red on the miss commit, green on main."""
    recs = _log(repo)
    base = improve._base(shell, repo)
    out: list[dict[str, Any]] = []
    for c in (r for r in recs if r.get("t") == "check" and _epoch(r["at"]) > last):
        miss = next((m for m in recs if m.get("t") == "miss" and m.get("issue") == c["issue"]), {})
        sha = _merge_commit(shell, repo, miss["pr"]) if "pr" in miss else None
        if sha is None:
            out.append({"issue": c["issue"], "ok": False, "why": "no miss commit found"})
            continue
        files = c.get("files") or []
        rc_miss, text_miss = _in_worktree(shell, repo, "wt-miss", sha, files, base, c["cmd"])
        rc_main, text_main = _in_worktree(shell, repo, "wt-main", base, [], base, c["cmd"])
        ok = rc_miss != 0 and rc_main == 0
        if not ok and tracker is not None:
            why = (
                f"closure check failed: on the miss commit it {'failed' if rc_miss else 'passed'}"
                f" (want fail), on main it {'passed' if rc_main == 0 else 'failed'} (want pass)"
                f"\n\n```\n{(text_main if rc_main else text_miss)[-800:]}\n```"
            )
            try:
                tracker.comment(c["issue"], why)
                tracker.set_state(c["issue"], "ready")
            except TrackerError:
                pass
        out.append({"issue": c["issue"], "ok": ok})
    return out


def report_md(date: str, since: str, parts: dict[str, Any]) -> str:
    cl = parts["closures"]
    proven = [f"- {c['issue']}: {'pass' if c['ok'] else 'FAIL'}" for c in cl] or ["- none"]
    return "\n".join([
        f"# Weekly report {date}", "", f"- **Since:** {since}",
        f"- **Patterns filed:** {len(parts['filed'])}",
        f"- **Closures proven:** {sum(1 for c in cl if c['ok'])} of {len(cl)}", "",
        "## Housekeeping", "", *[f"- {x}" for x in parts["prune"]],
        f"- **Sweep:** {parts['sweep']}", "", "## Scorecard", "", "```", parts["metrics"], "```",
        "", "## Patterns", "", *[f"- {x}" for x in parts["filed"] or ["none"]], "",
        "## Closures", "", *proven, "", "## Hello screen", "", HELLO_SCREEN, "",
    ])  # fmt: skip


def cmd_weekly(
    repo: Path, tracker: Tracker | None = None, shell: Shell | None = None,
    now: float | None = None, sweep_fn: Callable[[Path], int] | None = None,
    out: Callable[[str], Any] = print,
) -> int:  # fmt: skip
    now = time.time() if now is None else now
    shell = shell or RealShell()
    state = _load(repo)
    last = float(state["last"])
    since = datetime.fromtimestamp(last, UTC).strftime("%Y-%m-%d") if last else "never"
    if not _new_data(repo, last):
        out(f"weekly: nothing new since {since}")
        return 0
    if sweep_fn is None:
        from factory_engine.sweep import cmd_sweep

        sweep_fn = cmd_sweep
    date = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d")
    pruned: list[str] = []
    prune.prune(repo, True, now, pruned.append)
    sweep_rc = sweep_fn(repo)
    data = metrics.collect(repo, last or None, shell)
    rows = improve.write_report(repo, improve.collect(repo, last or None, shell, now), date)
    if tracker is None:
        from factory_engine.cli_go import open_tracker

        tracker = open_tracker(repo)
    if tracker is None:
        out("weekly: no tracker to file in; the report holds the patterns")
    filed = _file_patterns(tracker, rows, state, out) if tracker else []
    proofs = closures(repo, last, shell, tracker)
    parts = {"prune": pruned, "sweep": "ok" if sweep_rc == 0 else f"failed ({sweep_rc})",
             "metrics": metrics.render(data), "filed": filed, "closures": proofs}  # fmt: skip
    path = repo / "docs" / "factory-learning" / "weekly" / f"{date}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(report_md(date, since, parts))
    rel = path.relative_to(repo)
    if tracker is not None:
        try:
            tracker.create(
                f"Factory weekly report {date}",
                f"## Report\n\n- **File:** `{rel}`\n- **Patterns filed:** {len(filed)}\n"
                f"- **Closures proven:** {sum(1 for c in proofs if c['ok'])} of {len(proofs)}\n",
            )
        except TrackerError as e:
            out(f"weekly: could not file the report issue: {e}")
    state["last"] = now
    _state_path(repo).parent.mkdir(parents=True, exist_ok=True)
    _state_path(repo).write_text(json.dumps(state, indent=1, sort_keys=True) + "\n")
    for line in (*pruned, f"sweep: {parts['sweep']}", *filed):
        out(line)
    for c in proofs:
        out(f"closure {c['issue']}: {'pass' if c['ok'] else 'FAIL'}")
    out(f"wrote {rel}")
    out(HELLO_SCREEN)
    return 0
