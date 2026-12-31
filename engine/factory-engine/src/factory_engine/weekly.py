"""`factory weekly [--repo]`: the Friday learning pass (owner 2026-12-14), an Orca automation.

It stops with one line when nothing is new since the last report. Otherwise it chains the existing
commands (prune, the sweep with its verify upkeep, metrics, improve), files the top 5 patterns as
tracker issues (a pattern whose issue is still open is never filed twice), proves the closure of
every closed "Add a check" or pattern issue (closing PR found via gh, the repo shared check run with
its test files applied: red on the miss commit, green on main), and
writes `docs/factory-learning/weekly/<date>.md` plus one tracker issue that points at it. Code
decides everything here; the only agent work is inside the sweep. An optional
`weekly.screen:` command in factory.yaml is printed, never run. State (the last report, the issues
filed) is `.factory/weekly/state.json`.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

import yaml

from factory_engine import board, close, improve, metrics, prune, sample
from factory_engine.runs import list_runs
from factory_engine.settings import settings_file
from factory_engine.stepkit.kit import RealShell, Shell, json_head
from factory_engine.trackers import IssueNotFound, Tracker, TrackerError

TOP = 5
STAMP = "%Y-%m-%dT%H:%M:%SZ"


def _state_path(repo: Path) -> Path:
    return repo / ".factory" / "weekly" / "state.json"


def _load(repo: Path) -> dict[str, Any]:
    try:
        return {"proved": [], "filed": {}, **json.loads(_state_path(repo).read_text())}
    except (OSError, ValueError):
        return {"last": 0.0, "filed": {}, "proved": []}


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
    tracker: Tracker, rows: list[dict[str, Any]], state: dict[str, Any], out: Callable[[str], Any],
    repo: str = "",
) -> list[str]:  # fmt: skip
    """File the top 5 patterns, skipping a pattern whose issue is still open."""
    filed: dict[str, str] = state["filed"]
    lines = []
    for p in rows[:TOP]:
        if (old := filed.get(p["key"])) is not None:
            try:
                if not tracker.get(old).closed:
                    lines.append(f"open already: {old} {p['key']}")
                    continue
            except IssueNotFound:
                pass  # the issue is gone: file it again
            except TrackerError as e:
                lines.append(f"unknown whether {old} is open: {p['key']} ({e})")
                continue
        level = sample.suggest(p["key"])[0]
        ev = "\n".join(f"- **{e['run']}:** {e['where']}: {e['quote']}" for e in p["evidence"][:5])
        body = (
            f"{board.mark_of('weekly-pattern', repo, p['key'])}\n"
            f"## Pattern\n\n- **Key:** `{p['key']}`\n- **Class:** {p['class']}\n"
            f"- **Score:** {p['score']} ({p['count']} occurrence(s))\n"
            f"- **Runs:** {', '.join(p['runs'])}\n- **Check level:** {level}\n\n"
            f"## Evidence\n\n{ev}\n"
        )
        try:
            make = partial(tracker.create, f"Weekly pattern: {p['key']}", body)
            issue, _ = board.once(tracker, body, make)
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
        return str(json_head(text)["mergeCommit"]["oid"]) if rc == 0 else None
    except (ValueError, KeyError, TypeError):
        return None


def _in_worktree(
    shell: Shell, repo: Path, name: str, rev: str, overlay: list[str], base: str, cmd: str
) -> tuple[int | None, str]:
    """(exit code, output) of `cmd` at `rev`; the code is None when the check could not be set up
    (checkout or overlay failed), so it never reads as a verdict."""
    wt = Path(tempfile.mkdtemp(prefix="factory-weekly-")) / name
    try:
        if shell.run(["git", "worktree", "add", "--detach", str(wt), rev], repo)[0] != 0:
            return None, f"could not check out {rev}"
        if overlay:  # the check does not exist on the miss commit yet: bring it over from main
            rc, text = shell.run(["git", "checkout", base, "--", *overlay], wt)
            if rc != 0:
                return None, f"could not apply the check files at {rev}: {text[-200:]}"
        from factory_engine.gate_run import heavy_slot

        with heavy_slot(repo, "a weekly check"):
            return shell.run(["sh", "-c", cmd], wt)
    finally:
        shell.run(["git", "worktree", "remove", "--force", str(wt)], repo)
        shutil.rmtree(wt.parent, ignore_errors=True)


TEST_FILE = re.compile(
    r"(^|/)(tests?|__tests__|spec|specs)/|(^|/)test_[^/]*$|_test\.|\.(test|spec)\.|"
    r"(^|/)(ruff|\.?eslint|\.?stylelint|biome|\.?prettier|mypy|tsconfig|\.?flake8)[^/]*$|lint"
)


def shared_check(repo: Path) -> str:
    """The repo's own check command, the one CI and the factory gate run: `check:` in
    .factory/factory.yaml, else `scripts/ci-local --cheap` (the gate's CI script), else the suites
    of the newest run's plan (`tests.suites[].cmd`, what the gate runs). "" when none is found."""
    try:
        doc = yaml.safe_load((settings_file(repo)).read_text())
    except (OSError, yaml.YAMLError):
        doc = None
    if isinstance(doc, dict) and isinstance(doc.get("check"), str) and doc["check"].strip():
        return str(doc["check"]).strip()
    if (repo / "scripts" / "ci-local").is_file():
        return "scripts/ci-local --cheap"
    for _, rec in reversed(list_runs(repo)):
        suites = ((rec.plan or {}).get("tests") or {}).get("suites") or []
        if cmds := [str(x["cmd"]) for x in suites if isinstance(x, dict) and x.get("cmd")]:
            return " && ".join(cmds)
    return ""


def closing_pr(shell: Shell, repo: Path, issue: str) -> dict[str, Any] | None:
    """The merged PR that closes `issue`: it says so in closingIssuesReferences or names the issue
    in its body (`#<id>` or the id itself, as a whole word)."""
    fields = "number,body,files,mergeCommit,closingIssuesReferences"
    rc, text = shell.run(["gh", "pr", "list", "--state", "merged", "--limit", "100", "--json",
                          fields], repo)  # fmt: skip
    try:
        prs = json.loads(text) if rc == 0 else []
    except ValueError:
        return None
    named = re.compile(rf"(?<![\w-])#?{re.escape(issue)}(?![\w-])")
    for pr in prs:
        refs = {str(r.get("number")) for r in pr.get("closingIssuesReferences") or []}
        if issue in refs or named.search(pr.get("body") or ""):
            return dict(pr)
    return None


def _prove(repo: Path, shell: Shell, base: str, sha: str, files: list[str], cmd: str) -> tuple[
    bool, int | None, str, int | None, str
]:  # fmt: skip
    rc_miss, text_miss = _in_worktree(shell, repo, "wt-miss", sha, files, base, cmd)
    rc_main, text_main = _in_worktree(shell, repo, "wt-main", base, [], base, cmd)
    ran = rc_miss is not None and rc_main is not None  # both revisions must have run the check
    return ran and rc_miss != 0 and rc_main == 0, rc_miss, text_miss, rc_main, text_main


def _candidates(repo: Path, last: float, tracker: Tracker | None, state: dict[str, Any]) -> Any:
    """(issue, override, miss pr): explicit checks recorded since `last`, then the closed
    `Add a check` and weekly-pattern issues not proved yet."""
    recs = _log(repo)
    seen: set[str] = set()
    for c in (r for r in recs if r.get("t") == "check" and _epoch(r["at"]) > last):
        seen.add(c["issue"])
        yield c["issue"], c, next((m.get("pr") for m in recs if m.get("issue") == c["issue"]), None)
    misses = {  # a standards-review `could-be-a-check` issue closes like a miss, with no sampled PR
        m["issue"]: m.get("pr") for m in recs if m.get("t") in ("miss", "could-be-a-check")
        and m.get("issue")
    }  # fmt: skip
    for issue in [*misses, *state["filed"].values()]:
        if issue in seen or issue in state["proved"] or tracker is None:
            continue
        seen.add(issue)
        try:
            if tracker.get(issue).closed:
                yield issue, None, misses.get(issue)
        except TrackerError:
            continue


def _outstanding(
    repo: Path, last: float, shell: Shell, tracker: Tracker | None, state: dict[str, Any]
) -> bool:
    """A closed issue whose closure is not proved yet and that can be (an explicit check, or a
    merged PR naming it): the tracker moved, though no run or log line did."""
    return any(
        override is not None or closing_pr(shell, repo, issue) is not None
        for issue, override, _ in _candidates(repo, last, tracker, state)
    )


def closures(
    repo: Path, last: float, shell: Shell, tracker: Tracker | None, state: dict[str, Any]
) -> list[dict[str, Any]]:
    """Prove each new check: red on the commit that had the miss, green on main. The command is the
    repo's shared check, run with the closing PR's test and lint-config files applied; an explicit
    `factory check-added` record overrides both."""
    base = improve._base(shell, repo)
    shared = shared_check(repo)
    out: list[dict[str, Any]] = []
    for issue, override, pr in _candidates(repo, last, tracker, state):
        closing = None if override else closing_pr(shell, repo, issue)
        if override is None and closing is None:
            continue  # closed, but no PR names it: try again next week
        cmd = override["cmd"] if override else shared
        files = (override.get("files") or []) if override else [
            f["path"] for f in closing.get("files") or [] if TEST_FILE.search(f["path"])  # type: ignore[union-attr]
        ]  # fmt: skip
        sha = _merge_commit(shell, repo, pr) if pr is not None else None
        if sha is None and closing is not None:  # no sampled PR: the parent of the fix is the miss
            sha = f"{(closing.get('mergeCommit') or {}).get('oid', '')}^"
        if not cmd or not sha or sha == "^":
            why = "no shared check command" if not cmd else "no miss commit found"
            out.append({"issue": issue, "ok": False, "why": why})
            continue
        ok, rc_miss, text_miss, rc_main, text_main = _prove(repo, shell, base, sha, files, cmd)
        if rc_miss is None or rc_main is None:  # setup error: no verdict, the issue is untouched
            err = text_miss if rc_miss is None else text_main
            out.append({"issue": issue, "ok": False, "why": f"could not run the check: {err}"})
            continue
        if not ok and tracker is not None:
            why = (
                f"closure check failed: on the miss commit it {'failed' if rc_miss else 'passed'}"
                f" (want fail), on main it {'passed' if rc_main == 0 else 'failed'} (want pass)"
                f"\n\n```\n{(text_main if rc_main else text_miss)[-800:]}\n```"
            )
            try:
                tracker.comment(issue, why)
                tracker.set_state(issue, "ready")
            except TrackerError:
                pass
        if ok:  # only a proof stays proved: a failed or unavailable check is tried again
            state["proved"].append(issue)
        out.append({"issue": issue, "ok": ok})
    return out


def screen_line(repo: Path) -> str:
    """`weekly.screen:` in factory.yaml: a command the owner runs by hand, never run here."""
    try:
        doc = yaml.safe_load((settings_file(repo)).read_text())
    except (OSError, yaml.YAMLError):
        return ""
    cmd = (doc.get("weekly") or {}).get("screen") if isinstance(doc, dict) else None
    cmd = cmd if isinstance(cmd, str) else ""
    return f"screen (run it by hand): {cmd.strip()}" if cmd.strip() else ""


def report_md(date: str, since: str, parts: dict[str, Any]) -> str:
    cl = parts["closures"]
    proven = [
        f"- {c['issue']}: {'pass' if c['ok'] else 'FAIL'}"
        + (f" ({c['why']})" if c.get("why") else "")
        for c in cl
    ] or ["- none"]
    return "\n".join([
        f"# Weekly report {date}", "", f"- **Since:** {since}",
        f"- **Patterns filed:** {len(parts['filed'])}",
        f"- **Closures proven:** {sum(1 for c in cl if c['ok'])} of {len(cl)}", "",
        "## Housekeeping", "", *[f"- {x}" for x in parts["prune"]],
        f"- **Sweep:** {parts['sweep']}", "", "## Scorecard", "", "```", parts["metrics"], "```",
        "", "## Patterns", "", *[f"- {x}" for x in parts["filed"] or ["none"]], "",
        "## Closures", "", *proven, "",
        *(["## Screen", "", parts["screen"], ""] if parts["screen"] else []),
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
    if tracker is None:
        from factory_engine.cli_go import open_tracker

        tracker = open_tracker(repo)
    if tracker is not None:  # a release that merged since the last pass closes its issues
        for line in close.sweep(repo, tracker, shell):
            out(f"close: {line}")
    if not _new_data(repo, last) and not _outstanding(repo, last, shell, tracker, state):
        out(f"weekly: nothing new since {since}")
        return 0
    if sweep_fn is None:
        from factory_engine.sweep import cmd_sweep

        sweep_fn = cmd_sweep
    date = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d")
    pruned: list[str] = []
    try:
        prune.prune(repo, True, now, pruned.append)
    except OSError as e:
        out(f"weekly: {e}")
        return 2
    sweep_rc = sweep_fn(repo)
    data = metrics.collect(repo, last or None, shell)
    rows = improve.write_report(repo, improve.collect(repo, last or None, shell, now), date)
    if tracker is None:
        out("weekly: no tracker to file in; the report holds the patterns")
    proofs = closures(repo, last, shell, tracker, state)  # before filing: a refiled pattern
    # replaces its old id
    filed = _file_patterns(tracker, rows, state, out, repo.resolve().name) if tracker else []
    parts: dict[str, Any] = {
        "prune": pruned,
        "sweep": "ok" if sweep_rc == 0 else f"failed ({sweep_rc})",
        "metrics": metrics.render(data),
        "filed": filed,
        "closures": proofs,
        "screen": screen_line(repo),
    }
    path = repo / "docs" / "factory-learning" / "weekly" / f"{date}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(report_md(date, since, parts))
    rel = path.relative_to(repo)
    if tracker is not None:
        try:
            text = (
                f"{board.mark_of('weekly-report', repo.resolve().name, str(last))}\n"
                f"## Report\n\n- **File:** `{rel}`\n- **Patterns filed:** {len(filed)}\n"
                f"- **Closures proven:** {sum(1 for c in proofs if c['ok'])} of {len(proofs)}\n"
            )
            make = partial(tracker.create, f"Factory weekly report {date}", text)
            board.once(tracker, text, make)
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
    if parts["screen"]:
        out(parts["screen"])
    return 0
