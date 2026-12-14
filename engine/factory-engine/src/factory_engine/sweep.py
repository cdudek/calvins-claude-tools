"""`factory sweep [--repo] [--issue]` (L6): a drift sweep of the whole repository at HEAD.

It runs the release flow's standards review and architecture check with `scope: repo`, so they
read the repository as it stands instead of a diff, and writes what they found as a change
proposal: `.factory/sweeps/<date>.md`, plus with `--issue` the same findings as input text for
`factory plan --issue`. It fixes nothing, opens no PR and merges nothing: a person reads the report
and decides what becomes a change.
"""

from __future__ import annotations

import shutil
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory_engine import cli_evidence
from factory_engine.config import load_roles
from factory_engine.context import RunContext
from factory_engine.events import EventLog
from factory_engine.executor import Executor
from factory_engine.loader import SHIPPED, load_merged, load_stepdefs, resolve_flow_path
from factory_engine.ports import AgentPort
from factory_engine.portset import PortSet
from factory_engine.record import RunRecord
from factory_engine.stepkit.findings import findings_of, format_finding, is_blocking
from factory_engine.store import MemoryStore
from factory_engine.validator import validate_file

SLUG = "drift-sweep"  # the change name the review steps key their evidence by


def _head(repo: Path) -> str:
    p = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True
    )
    return p.stdout.strip()


def run_sweep(repo: Path, agent: AgentPort | None = None) -> RunRecord:
    defs = load_stepdefs(SHIPPED / "steps", repo / ".factory" / "steps")
    path = resolve_flow_path("sweep")
    if problems := validate_file(path, defs):
        raise RuntimeError("the sweep flow is invalid:\n" + "\n".join(str(p) for p in problems))
    ctx = RunContext(
        repo=repo, run_id=f"sweep-{int(time.time())}", roles=load_roles(repo), worktree=repo,
        step_dirs=(repo / ".factory" / "steps", SHIPPED / "steps"),
    )  # fmt: skip
    plan: dict[str, Any] = {
        "change": {"planPath": "", "approved": "", "slug": SLUG},
        "milestone": {"id": "sweep"},
        "shipping": {},
    }
    ports = PortSet.real(ctx, plan, defs, agent)
    ex = Executor(load_merged(path)[0], defs, MemoryStore(), ports, EventLog(), run_id=ctx.run_id)
    ex.start(plan)
    try:
        return ex.run()
    finally:
        shutil.rmtree(ctx.runs, ignore_errors=True)
        evidence = repo / "changes" / SLUG  # the review evals keep their report there
        shutil.rmtree(evidence, ignore_errors=True)
        try:
            evidence.parent.rmdir()  # only if the sweep made `changes/` and nothing else is in it
        except OSError:
            pass


def findings(rec: RunRecord) -> dict[str, Any]:
    """What the two steps found, as the report and the issue text read it."""
    std = dict((rec.data.get("standards") or {}).get("output") or {})
    arch = dict((rec.data.get("architecture-check") or {}).get("output") or {})
    ver = dict((rec.data.get("maintain-verify") or {}).get("output") or {})
    return {
        "verify": {"status": ver.get("status", "skipped"), "why": str(ver.get("why") or "")},
        "standards": findings_of(std) or [],
        "stale": [str(x) for x in arch.get("stale") or []],
        "missing": [str(x) for x in arch.get("missing") or []],
        "reports": {"standards": std.get("report"), "architecture": arch.get("report")},
    }


def report(date: str, sha: str, found: dict[str, Any]) -> str:
    std, stale, missing = found["standards"], found["stale"], found["missing"]
    lines = [f"# Drift sweep {date}", "", f"The whole repository at `{sha[:12]}`, not a diff."]
    lines += ["", f"## Standards findings ({len(std)})"]
    lines += [f"- {format_finding(f)}" for f in std] or ["- none"]
    lines += ["", f"## Architecture: stale sections ({len(stale)})"]
    lines += [f"- {s}" for s in stale] or ["- none"]
    lines += ["", f"## Architecture: decisions without an ADR ({len(missing)})"]
    lines += [f"- {m}" for m in missing] or ["- none"]
    ver = found.get("verify") or {}
    if ver.get("status", "skipped") != "skipped":  # a repo with no verify skill reports nothing
        lines += ["", f"## Verify skill: {ver['status']}", "", ver.get("why") or "-"]
    for name, text in found["reports"].items():
        if text:
            lines += ["", f"## The {name} review", "", str(text).rstrip()]
    lines += ["", "## Proposed change", ""]
    if std or stale or missing:
        lines += ["Nothing was changed. Turn what you want fixed into a change with "
                  "`factory plan --issue <file> --slug <slug>`; re-run the sweep with `--issue` "
                  "for a ready-made issue text."]  # fmt: skip
    else:
        lines += ["No drift found: nothing to change."]
    return "\n".join(lines) + "\n"


def issue_text(date: str, found: dict[str, Any]) -> str:
    """The findings as the text of an issue a person can hand to `factory plan --issue`. Blocking
    findings first; minors and nits are left out of a change request."""
    std = sorted(found["standards"], key=lambda f: not is_blocking(f))
    lines = [f"# Fix the drift the {date} sweep found", "",
             "The repository has drifted from its documented standards and architecture. "
             "Bring it back, changing behaviour nowhere.", ""]  # fmt: skip
    lines += [f"- Standards: {format_finding(f)}" for f in std if f["severity"] != "nit"]
    lines += [f"- Architecture document is stale: {s}" for s in found["stale"]]
    lines += [f"- Decision without an ADR: {m}" for m in found["missing"]]
    return "\n".join(lines) + "\n"


def write(
    repo: Path, date: str, sha: str, found: dict[str, Any], issue: bool = False
) -> list[Path]:
    folder = repo / ".factory" / "sweeps"
    folder.mkdir(parents=True, exist_ok=True)
    out = [folder / f"{date}.md"]
    out[0].write_text(report(date, sha, found))
    if issue and (found["standards"] or found["stale"] or found["missing"]):
        out.append(folder / f"{date}-issue.md")
        out[1].write_text(issue_text(date, found))
    return out


def cmd_sweep(
    repo: Path, issue: bool = False, agent: AgentPort | None = None, now: float | None = None
) -> int:
    date = datetime.fromtimestamp(time.time() if now is None else now, UTC).strftime("%Y-%m-%d")
    print(*cli_evidence.prune(repo), sep="\n")  # the daily upkeep drops reviewed evidence too
    rec = run_sweep(repo, agent)
    if rec.status != "done":
        print(f"sweep {rec.status}: {rec.reason}")
        return 1
    found = findings(rec)
    paths = write(repo, date, _head(repo), found, issue)
    n = len(found["standards"]) + len(found["stale"]) + len(found["missing"])
    print(f"sweep: {n} finding(s)")
    if (v := found["verify"])["status"] != "skipped":
        print(f"verify skill: {v['status']}: {v['why']}")
    print(*(f"wrote {p}" for p in paths), sep="\n")
    return 0
