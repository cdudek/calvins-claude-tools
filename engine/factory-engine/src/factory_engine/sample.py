"""The owner's sampling loop: read a sampled PR, turn every miss into a check.

`factory sample` lists merged `factory:sample` PRs not yet `factory:sampled` and writes the same
as a sheet; `factory miss` files an `Add a check: ...` issue (ready, so `factory plan --issue`
takes it); `factory sample --done` closes a PR's review. Misses and reviews are kept in
`.factory/sample/log.jsonl` (self-ignored, local to the owner's machine) for `factory metrics`.
The ladder (Lauren Tan): lint, then types, then a test, then a runtime check, prose last.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from collections import Counter
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

from factory_engine import board, naming
from factory_engine.stepkit.kit import RealShell, Shell
from factory_engine.stepkit.publish import SAMPLE_LABEL, section
from factory_engine.trackers import Tracker

SAMPLED_LABEL = "factory:sampled"
LEVELS = ("lint", "types", "test", "runtime", "prose")  # cheapest first
HINTS = {
    "lint": r"unused|naming|import|style|format|forbidden|banned|pattern|deprecated|todo|debug",
    "types": r"\btype|null|none\b|optional|signature|enum|schema|field|typo in (a )?key",
    "test": r"wrong output|regress|edge case|returns|off.by.one|empty|behaviou?r|broke|should have",
    "runtime": r"production|timeout|race|permission|at runtime|invariant|concurren|data.dependent",
}
PR_FIELDS = "number,title,url,mergedAt,body,labels,files"


class SampleError(Exception):
    pass


def shared_root(repo: Path) -> Path:
    """The repository's main checkout (the git common dir's parent), also when `repo` is one of its
    disposable worktrees; `repo` itself when git does not say."""
    p = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True, text=True,
    )  # fmt: skip
    return Path(p.stdout.strip()).parent if p.returncode == 0 and p.stdout.strip() else repo


def _dir(repo: Path) -> Path:
    d = repo / ".factory" / "sample"
    d.mkdir(parents=True, exist_ok=True)
    (d / ".gitignore").write_text("*\n")  # the sheets and the log stay on this machine
    return d


def _gh(shell: Shell, repo: Path, *args: str) -> Any:
    code, out = shell.run(["gh", *args], repo)
    if code != 0:
        raise SampleError(f"gh {' '.join(args[:2])} failed: {out.strip()[:300]}")
    try:
        return json.loads(out) if out.strip() else None
    except ValueError:
        raise SampleError(f"gh {' '.join(args[:2])} printed no JSON") from None


def area(path: str) -> str:
    """The area a path sits in: its first two folders, `(root)` for a file at the top."""
    parts = path.split("/")[:-1]
    return "/".join(parts[:2]) or "(root)"


def _pr(raw: dict[str, Any]) -> dict[str, Any]:
    proof = [x for x in section(raw.get("body") or "", "Proof").splitlines() if x.strip()]
    tier = next((x for x in proof if x.startswith("- **Risk release:**")), "none recorded")
    return {
        "number": raw["number"], "title": raw["title"], "url": raw["url"],
        "merged": (raw.get("mergedAt") or "")[:10], "proof": proof, "tier": tier,
        "paths": [f["path"] for f in raw.get("files") or []],
        "labels": [x["name"] for x in raw.get("labels") or []],
    }  # fmt: skip


def pending(repo: Path, days: int = 30, shell: Shell | None = None) -> list[dict[str, Any]]:
    since = datetime.fromtimestamp(time.time() - days * 86400, UTC).strftime("%Y-%m-%d")
    raw = _gh(shell or RealShell(), repo, "pr", "list", "--state", "merged", "--label",
              SAMPLE_LABEL, "--limit", "100", "--json", PR_FIELDS)  # fmt: skip
    rows = [_pr(r) for r in raw or []]
    rows = [r for r in rows if SAMPLED_LABEL not in r["labels"] and r["merged"] >= since]
    return sorted(rows, key=lambda r: (r["merged"], r["number"]), reverse=True)


def sheet(rows: list[dict[str, Any]], day: str) -> str:
    out = [f"# Sampled PRs to read, {day}", ""]
    for r in rows or [{}]:
        if not r:
            out.append("Nothing to read.")
            continue
        out += [f"## {r['title']}", r["url"], f"- **Merged:** {r['merged']}", f"- **CI tier:** "
                f"{r['tier'].removeprefix('- **Risk release:** ')}", "- **Proof:**",
                *[f"  {x}" for x in r["proof"]], "- **Changed:**",
                *[f"  - {p}" for p in r["paths"]], "",
                f"Found a miss: `factory miss {r['number']} \"...\"`; "
                f"done: `factory sample --done {r['number']}`", ""]  # fmt: skip
    return "\n".join(out)


def cmd_sample(repo: Path, days: int, done: str | None, clean: bool,
               shell: Shell | None = None) -> int:  # fmt: skip
    shell = shell or RealShell()
    if done is not None:
        shell.run(["gh", "label", "create", SAMPLED_LABEL, "--force"], repo)
        _gh(shell, repo, "pr", "edit", done, "--add-label", SAMPLED_LABEL)
        _log(repo, {"t": "sampled", "pr": int(done), "clean": clean})
        print(f"#{done} sampled ({'clean' if clean else 'with misses'})")
        return 0
    rows = pending(repo, days, shell)
    text = sheet(rows, datetime.now(UTC).strftime("%Y-%m-%d"))
    (_dir(repo) / f"{datetime.now(UTC).strftime('%Y-%m-%d')}.md").write_text(text)
    print(text)
    return 0


def _log(repo: Path, rec: dict[str, Any]) -> None:
    rec["at"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    with (_dir(repo) / "log.jsonl").open("a") as f:
        f.write(json.dumps(rec) + "\n")


def suggest(what: str) -> tuple[str, str]:
    """The cheapest level whose keywords the miss mentions, with the one line saying why."""
    for level in LEVELS[:-1]:
        hit = re.search(HINTS[level], what, re.I)
        if hit:
            return level, f"`{hit.group(0)}` in the description points at a {level} check"
    return "test", "nothing pointed at lint or types, so a test pins the behaviour"


def cmd_miss(repo: Path, pr: str, what: str, level: str | None, reason: str | None,
             tracker: Tracker, shell: Shell | None = None) -> int:  # fmt: skip
    if level == "prose" and not (reason or "").strip():
        raise SampleError("level prose needs --reason: why no lint, type, test or runtime check "
                          "can catch it")  # fmt: skip
    raw = _gh(shell or RealShell(), repo, "pr", "view", pr, "--json", "url,files")
    why = f"chosen by the owner{f': {reason}' if reason else ''}" if level else None
    level, auto = (level, why) if level else suggest(what)
    body = "\n".join([
        "## Missed", f"- **PR:** {raw['url']}", f"- **Behaviour:** {what}", "",
        "## Suggested level", f"- **Level:** {level} ({auto}; override it if you know better)",
        f"- **Ladder:** {' < '.join(LEVELS)}; take the cheapest level that can catch it",
        *(["- **Why no check can catch it:** " + str(reason)] if level == "prose" else []),
        "- **Rule:** a prose rule needs a reason why no lint, type, test or runtime check can "
        "catch it",
    ])  # fmt: skip
    issue = tracker.create(naming.check_title(shared_root(repo).name, what), body)
    tracker.set_state(issue, "ready")  # `factory plan --issue` and `factory watch` pick it up
    areas = sorted({area(f["path"]) for f in raw.get("files") or []})
    _log(repo, {"t": "miss", "pr": int(pr), "level": level, "what": what, "issue": issue,
                "areas": areas})  # fmt: skip
    print(f"filed {issue}: {naming.check_title(shared_root(repo).name, what)} (level {level})")
    return 0


CAN_BE_CHECK = re.compile(r"^\s*could-be-a-check\s*\|([^|]+)\|(.+)$", re.M | re.I)


def file_could_be_checks(repo: Path, report: str, tracker: Tracker) -> list[str]:
    """File the standards reviewer's `could-be-a-check | <standard> | <rule>` lines as `Add a
    check:` issues, ready like a miss. One issue per standard (text, case and spacing ignored),
    remembered in the local log so the next review's repeat files nothing. Returns the issues."""
    repo = shared_root(repo)  # the log weekly reads, not this checkout's
    file = _dir(repo) / "log.jsonl"
    seen = {r.get("standard") for x in file.read_text().splitlines() if (r := json.loads(x))
            } if file.is_file() else set()  # fmt: skip
    filed = []
    for standard, rule in CAN_BE_CHECK.findall(report):
        key = " ".join(standard.lower().split())
        if key in seen:
            continue
        what, rule = standard.strip(), rule.strip()
        level, why = suggest(f"{what} {rule}")
        body = "\n".join(
            [
                board.mark_of("check", repo.name, key),
                "## Standard",
                f"- **Documented standard:** {what}",
                f"- **Enforced by:** {rule}",
                "",
                "## Suggested level",
                f"- **Level:** {level} ({why}; override it if you know better)",
                f"- **Ladder:** {' < '.join(LEVELS)}; the cheapest level that can catch it",
            ]
        )
        make = partial(tracker.create, naming.check_title(repo.name, what), body)
        issue, _ = board.once(tracker, body, make)
        tracker.set_state(issue, "ready")
        _log(repo, {"t": "could-be-a-check", "standard": key, "issue": issue, "level": level})
        seen.add(key)
        filed.append(issue)
    return filed


def cmd_check(repo: Path, issue: str, cmd: str, files: list[str]) -> int:
    """Optional override: `factory weekly` derives the closure check itself (the repo's shared check
    command, the closing PR's test files); this pins a specific command and files for one issue."""
    _log(repo, {"t": "check", "issue": issue, "cmd": cmd, "files": files})
    print(f"recorded the check for {issue}: factory weekly proves it")
    return 0


def stats(repo: Path) -> dict[str, Any]:
    """Sampled PRs, misses per level and per changed area, from the local log."""
    file = repo / ".factory" / "sample" / "log.jsonl"
    recs = [json.loads(x) for x in file.read_text().splitlines()] if file.is_file() else []
    sampled = {r["pr"]: r for r in recs if r["t"] == "sampled"}
    misses = [r for r in recs if r["t"] == "miss"]
    return {
        "sampled": len(sampled),
        "clean": sum(1 for r in sampled.values() if r["clean"]),
        "misses": len(misses),
        "byLevel": dict(Counter(m["level"] for m in misses)),
        "byArea": dict(Counter(a for m in misses for a in m["areas"])),
    }


def _fmt(d: dict[str, int]) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(d.items(), key=lambda x: (-x[1], x[0]))) or "-"


def render(s: dict[str, Any]) -> list[str]:
    return [
        f"sampled PRs {s['sampled']} (clean {s['clean']}), misses {s['misses']}",
        f"misses per level: {_fmt(s['byLevel'])}",
        f"misses per area: {_fmt(s['byArea'])}",
    ]
