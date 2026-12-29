"""`factory go <change-folder>` (the GO gate), `factory check` (its checks alone) and `factory init`
(D1, D6, D11, A1-8).

GO takes an approved, committed plan from the interactive phase to the headless one: the plan
checks must pass, the merged flows must validate, their digests are frozen into the run
record, and the tracker gets one issue for the change plus one child per milestone. It never
starts the run; it prints the command the owner runs. A rerun reads the run record and
creates nothing.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from factory_engine import board, ci_bootstrap, light, models, naming, ready, repos, worktype
from factory_engine.config import load_auto_merge, load_cadence, run_limits, stations_off
from factory_engine.events import EventLog
from factory_engine.loader import SHIPPED, apply_off, load_merged, load_stepdefs, resolve_flow_path
from factory_engine.plancheck import check_plan, deps_of, setup_command, suite_errs
from factory_engine.profiles import architecture_file
from factory_engine.record import READY, RunRecord
from factory_engine.schema import SchemaError, StepDef, flow_digest, stepdef_digest
from factory_engine.start import start_run
from factory_engine.stepkit import checks
from factory_engine.stepkit.kit import Shell
from factory_engine.store import GitRefStore, Store, read_intake
from factory_engine.trackers import (
    ConfigError,
    Tracker,
    TrackerError,
    create_tracker,
    load_tracker_config,
)
from factory_engine.validator import validate_file

COMMANDS = ("go", "check", "init", "adopt")
FLOWS = ("change", "milestone", "release")
UI_LAYERS = ("components", "layouts", "screens")  # a milestone in these layers has `ui` unless set
SHIPPING_KEYS = (
    "base",
    "integration",
    "hold",
    "spend",
    "merge",
    "releaseBranch",
    "shipUnverified",
)
_BLOCK = re.compile(r"^```json factory\s*\n(.*?)\n```", re.S | re.M)
_PLACEHOLDER_TEAM = "TEAM"
_TEAM_FIX = "set tracker.team in .factory/factory.yaml to your Linear team key"


class GoError(Exception):
    """A GO precondition failed; the message is the whole explanation."""


def read_block(plan_text: str) -> dict[str, Any]:
    m = _BLOCK.search(plan_text)
    if m is None:
        raise GoError("plan.md has no ```json factory block")
    try:
        block = json.loads(m.group(1))
    except json.JSONDecodeError as e:
        raise GoError(f"the json factory block is not valid JSON: {e}") from e
    if not isinstance(block, dict) or not isinstance(block.get("milestones"), list):
        raise GoError("the json factory block needs a `milestones` list")
    return block


def engine_plan(
    block: Mapping[str, Any], change: dict[str, str], cadence: str = "lean", auto_merge: bool = True
) -> dict[str, Any]:
    """The plan dict the 2.0 steps read (what `plan.<key>` in the flows refers to)."""
    milestones = [
        {**m, "ui": m["ui"] if "ui" in m else m.get("layer") in UI_LAYERS}
        for m in block["milestones"]
    ]
    shipping = {k: block[k] for k in SHIPPING_KEYS if k in block}
    shipping.setdefault("base", "main")
    plan: dict[str, Any] = {
        "change": change,
        "cadence": cadence,  # recorded: the release PR names it
        "autoMerge": auto_merge,  # a milestone PR is armed once CI is green; the release PR never
        "full": cadence == "full",
        "milestones": milestones,
        "requirements": list(block.get("requirements", [])),
        "protected": [g for g in block.get("protected", []) if isinstance(g, str)],
        "shipping": shipping,
        "securityRounds": max([m.get("securityRounds", 2) for m in milestones] or [2]),
        # review visits: the fix rounds plus one review that confirms the last fix
        "securityVisits": max([m.get("securityRounds", 2) for m in milestones] or [2]) + 1,
        "gapRounds": max([m.get("gapRounds", 3) for m in milestones] or [3]),
        "uxCommands": list(block.get("uxCommands", [])),
        "hardenerCommands": list(block.get("hardenerCommands", [])),
        "continueOnOpen": bool(block.get("continueOnOpen")),
        "stallVisits": block.get("stallVisits"),
        "start": str(block.get("start") or ""),  # dev/start command and health URL (L7)
        "health": str(block.get("health") or ""),
        "setup": setup_command(block),  # the plan's dependency setup (the check worktree)
    }
    if block.get("knownRed"):  # checks red on the base on purpose; verify reads them from here
        plan["knownRed"] = list(block["knownRed"])
    # intake's tier and the light path's issue, when the plan carries them (a missing tier stays
    # missing: the release then computes it from the final diff)
    for key, name in (("tier", "plannedTier"), ("light", "light"), ("issue", "issueText")):
        if key in block:
            plan[name] = block[key]
    for key in ("releaseType", "breaking"):  # the release PR's Conventional Commit title
        if key in block:
            plan[key] = block[key]
    if block.get("kind") in ("bug", "feature"):  # the bug template's test-first gate reads it
        plan["kind"] = block["kind"]
    if block.get("workType") in worktype.TYPES:  # the template's veto: a migration is never armed
        plan["workType"] = block["workType"]
        plan["noAutoMerge"] = worktype.TEMPLATES[block["workType"]][1]
    return plan


def freeze(
    flow_paths: list[Path], defs: dict[str, StepDef], off: frozenset[str] = frozenset()
) -> dict[str, Any]:
    """Digests of the merged flows, with the stations switched off as the run will load them
    (`apply_off`), and of the step definitions they use (A1-8)."""
    flows: dict[str, str] = {}
    steps: dict[str, str] = {}
    for path in flow_paths:
        flow = apply_off(load_merged(path)[0], defs, off)
        flows[path.stem] = flow_digest(flow)
        for s in flow.steps:
            if s.uses in defs:
                steps[s.uses] = stepdef_digest(defs[s.uses])
    return {
        "flow": flows.get("change", ""),  # the shape Executor.start records for one flow
        "flows": flows,
        "steps": dict(sorted(steps.items())),
    }


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)


def _first_paragraph(text: str) -> str:
    for para in re.split(r"\n\s*\n", text):
        lines = [ln for ln in para.strip().splitlines() if ln.strip()]
        if lines and not lines[0].lstrip().startswith(("#", "-", "---", "<!--")):
            return " ".join(ln.strip() for ln in lines)
    return ""


def _intent(folder: Path) -> str:
    intent = folder / "intent.md"
    if intent.is_file():
        text = intent.read_text()
        outcomes = re.findall(r"^[-*]\s*outcome-\d+:\s*(.+)$", text, re.M)
        if outcomes:
            return "\n".join(f"- {o}" for o in outcomes)
        if para := _first_paragraph(text):
            return para
    plan = (folder / "plan.md").read_text()
    section = re.search(r"^## Outcome\s*\n(.*?)(?=^## |\Z)", plan, re.S | re.M)
    return _first_paragraph(section.group(1)) if section else ""


def _milestone_line(m: Mapping[str, Any]) -> str:
    tasks = ", ".join(str(t.get("id")) for t in m.get("tasks", []))
    covers = ", ".join(m.get("covers", [])) or "none"
    return f"{m['id']} ({m.get('layer', '?')}): covers {covers}; tasks {tasks or 'none yet'}"


def _parent_body(plan_rel: str, sha: str, intent: str, ms: list[dict[str, Any]]) -> str:
    lines = "\n".join(f"- {_milestone_line(m)}" for m in ms)
    return (
        f"## Intent\n{intent or '(see intent.md)'}\n\n## Milestones\n{lines}\n\n"
        f"## Approval\nPlan `{plan_rel}` approved at `{sha}`.\n"
    )


def _child_body(m: Mapping[str, Any], plan_rel: str, sha: str) -> str:
    return f"{_milestone_line(m)}\n\nPlan `{plan_rel}`, approved at `{sha}`.\n"


def _check_plan(
    repo: Path,
    plan_rel: str,
    sha: str,
    out: Callable[[str], None],
    order: bool = True,
    collect: list[str] | None = None,
) -> None:
    """Raises on a failed plan check; with `collect` the failures go there instead, so `check
    --ready` can name them beside the readiness problems."""
    res = check_plan(repo, plan_rel, sha, order)
    if res.order:  # before a refusal too: the waves show what is wrong
        out(f"PLAN ORDER {res.order}")
    if res.errors and collect is None:
        raise GoError("plan check failed:\n" + "\n".join(f"PLAN FAIL {e}" for e in res.errors))
    if collect is not None:
        collect += [f"PLAN FAIL {e}" for e in res.errors]
    for note in res.notes:
        out(f"PLAN NOTE {note}")
    if res.next_line:
        out(f"PLAN NOTE {res.next_line}")


def flow_paths(repo: Path) -> list[Path]:
    """The shipped flows and the repo's overrides: what GO freezes and `run` re-checks."""
    paths = [resolve_flow_path(f) for f in FLOWS]
    return paths + sorted((repo / ".factory" / "flows").glob("*.yaml"))


def _drift(repo: Path, rec: RunRecord, defs: dict[str, StepDef]) -> list[tuple[str, str, str, str]]:
    """(kind, key, name, new digest) for each flow or step whose digest moved since GO."""
    now = freeze(flow_paths(repo), defs, frozenset(rec.off))
    return [
        (kind, key, name, now[key].get(name, ""))
        for kind, key in (("flow", "flows"), ("step", "steps"))
        for name, dg in rec.frozen.get(key, {}).items()
        if now[key].get(name) != dg
    ]


def _engine_shipped(repo: Path, kind: str, name: str, defs: dict[str, StepDef]) -> bool:
    """True when the engine's own copy is what runs: no repo or --steps override of it."""
    if kind == "flow":
        return not (repo / ".factory" / "flows" / f"{name}.yaml").exists()
    shipped = load_stepdefs(SHIPPED / "steps")
    return name in shipped and stepdef_digest(shipped[name]) == stepdef_digest(defs[name])


def frozen_changes(repo: Path, rec: RunRecord, defs: dict[str, StepDef]) -> list[str]:
    """What a run could tamper with and changed since GO, by name (A1-8): repo flow overrides and
    repo or `--steps` step overrides. A changed engine-shipped flow or step is not listed: an
    engine upgrade must reach a live run (`refreeze_shipped`)."""
    return [
        f"{kind} `{name}` changed since GO"
        for kind, _, name, _ in _drift(repo, rec, defs)
        if not _engine_shipped(repo, kind, name, defs)
    ]


def refreeze_shipped(
    repo: Path, store: Store, rec: RunRecord, defs: dict[str, StepDef], events: EventLog
) -> RunRecord:
    """Re-freeze the digests of engine-shipped flows and steps that moved (an engine upgrade)
    and record one `engine.refreeze` event; a run with no such drift is returned unchanged."""
    moved = [
        (kind, key, name, new)
        for kind, key, name, new in _drift(repo, rec, defs)
        if _engine_shipped(repo, kind, name, defs)
    ]
    if not moved:
        return rec
    changes = {f"{kind}:{name}": [rec.frozen[key][name], new] for kind, key, name, new in moved}

    def mutate(r: RunRecord) -> None:
        for kind, key, name, new in moved:
            r.frozen[key][name] = new
            if kind == "flow" and name == "change":
                r.frozen["flow"] = new

    events.mark("engine.refreeze", run=rec.run_id, changes=changes)
    return store.update(mutate)


def _validate_flows(repo: Path, defs: dict[str, StepDef]) -> list[Path]:
    paths = flow_paths(repo)
    problems = [p for path in paths for p in validate_file(path, defs)]
    if problems:
        raise GoError("flow validation failed:\n" + "\n".join(str(p) for p in problems))
    return paths


def _check_off(paths: list[Path], defs: dict[str, StepDef], off: frozenset[str]) -> None:
    """A switched-off station must exist and have a skip route in every flow that has it."""
    known: set[str] = set()
    for path in paths:
        flow = load_merged(path)[0]
        known |= {s.id for s in flow.steps}
        apply_off(flow, defs, off)
    if unknown := sorted(off - known):
        raise GoError(f"no station named {', '.join(unknown)}: nothing to switch off")


def _remember_child(mid: str, cid: str) -> Callable[[RunRecord], None]:
    def mutate(r: RunRecord) -> None:
        r.issue.setdefault("children", {})[mid] = cid

    return mutate


def _child_issue(
    tracker: Tracker, parent: str, title: str, body: str, blockers: list[str]
) -> str:
    make = partial(tracker.create_child, parent, title, body, blockers)
    cid, there = board.once(tracker, body, make)
    if there:
        tracker.link_child(cid, parent, blockers)
    return cid


def write_issues(
    store: GitRefStore,
    rec: RunRecord,
    tracker: Tracker,
    plan_rel: str,
    sha: str,
    slug: str,
    intent: str,
    folder: Path | None = None,
) -> tuple[str, dict[str, str]]:
    """The parent issue and one child per milestone, each id in the run record the moment it
    exists. A rerun creates only what is missing. Returns the parent id and the children.
    `folder` holds plan.md, whose milestone headings name the milestone issues."""
    plan = rec.plan
    ms: list[dict[str, Any]] = plan["milestones"]
    try:
        plan_text = (folder / "plan.md").read_text() if folder else ""
    except OSError:
        plan_text = ""
    text, titles = naming.headings(plan_text), naming.task_titles(plan_text)
    if (pid := rec.issue.get("id")) is None:
        mark = board.issue_mark(slug, "run", sha)
        body = naming.with_header(f"{mark}\n{_parent_body(plan_rel, sha, intent, ms)}", slug, "")
        make = partial(tracker.create, naming.run_title(slug, plan), body)
        pid, _ = board.once(tracker, body, make)
        rec = store.update(lambda r: r.issue.update(id=pid))
        naming.tag(tracker, str(pid), slug, "run")
    deps = deps_of(ms, ordered=not plan.get("continueOnOpen"))
    children: dict[str, str] = dict(rec.issue.get("children", {}))
    for m in ms:
        mid = str(m["id"])
        if mid in children:
            continue
        if missing := [d for d in deps[mid] if d not in children]:
            raise GoError(f"{mid} needs {', '.join(sorted(missing))}: not an earlier milestone")
        blockers = [children[d] for d in sorted(deps[mid])]
        body = _child_body(m, plan_rel, sha)
        subject = naming.milestone_subject(
            text.get(mid, ""), [str(t.get("id")) for t in m.get("tasks", [])], titles, body
        )
        cid = _child_issue(
            tracker,
            str(pid),
            naming.milestone_title(slug, mid, subject, plan),
            naming.with_header(f"{board.issue_mark(slug, mid, sha)}\n{body}", slug, str(pid)),
            blockers,
        )
        children[mid] = cid
        store.update(_remember_child(mid, cid))
        naming.tag(tracker, cid, slug, "milestone")
    return str(pid), children


def go(
    repo: Path,
    folder: str,
    *,
    tracker: Tracker,
    defs: dict[str, StepDef],
    approved: str | None = None,
    out: Callable[[str], None] = print,
    start: Callable[[Path, str], tuple[str, str, Any]] | None = None,
    queued: bool = False,
    readiness: bool = False,
) -> int:
    """`readiness`: run `ready.run` first and refuse before the run record or any issue exists."""
    repos.add(repo)
    try:
        return _go(repo, folder, tracker, defs, approved, out, start, queued, readiness)
    except (GoError, SchemaError, TrackerError) as e:
        print(f"factory go: {e}", file=sys.stderr)
        return 1


@dataclass
class Checked:
    """An approved plan that passed every GO check, and what GO needs to record it."""

    rel: Path  # the change folder, from the repo root
    sha: str
    block: dict[str, Any]
    flow_paths: list[Path]
    off: frozenset[str]
    store: GitRefStore


def checked(
    repo: Path,
    folder: str,
    defs: dict[str, StepDef],
    approved: str | None,
    out: Callable[[str], None],
    plan_fails: list[str] | None = None,
) -> Checked:
    """Every check GO runs on the approved commit; reads only. Raises on the first refusal; with
    `plan_fails` a failed plan check is collected there and the rest still runs."""
    path = Path(folder)
    rel = path.resolve().relative_to(repo) if path.is_absolute() else path
    plan_rel = (rel / "plan.md").as_posix()
    if not (repo / plan_rel).is_file():
        raise GoError(f"no {plan_rel}")
    slug = rel.name
    store = GitRefStore(repo, slug)
    existing = store.load()
    sha = approved
    if existing is not None:
        was = str(existing.plan.get("change", {}).get("approved", ""))
        if sha and sha != was:
            raise GoError(f"{slug} went GO at {was}; a new approval needs a new change folder")
        sha = was
    if not sha:
        head = _git(repo, "rev-parse", "HEAD")
        if head.returncode != 0:
            raise GoError("not a git repository with a commit: commit the approved plan first")
        sha = head.stdout.strip()
    if _git(repo, "cat-file", "-e", f"{sha}:{plan_rel}").returncode != 0:
        raise GoError(f"{plan_rel} is not in commit {sha}: commit the approved plan first")
    # no optional locks: a plain `git status` may rewrite the index, and a check writes nothing
    dirty = _git(repo, "--no-optional-locks", "status", "--porcelain", "--", rel.as_posix())
    if dirty.stdout.strip():
        raise GoError(
            f"{rel.as_posix()} has uncommitted changes: the plan GO runs on is the commit"
        )

    if existing is None and not architecture_file(lambda *a: _git(repo, *a).stdout, sha):
        raise GoError(
            f"no ARCHITECTURE.md at the root or in docs/ in commit {sha[:12]}: run /factory:run "
            "to draft it from design.md, commit it with the plan, approve, then run GO again"
        )
    block = read_block(_git(repo, "show", f"{sha}:{plan_rel}").stdout)  # never a later revision
    if not block.get("light"):  # a light stub has no requirements yet: change.md brings them
        _check_plan(repo, plan_rel, sha, out, order=existing is None, collect=plan_fails)
    elif errs := [f"PLAN FAIL {e}" for e in suite_errs(block)]:
        if plan_fails is None:
            raise GoError("plan check failed:\n" + "\n".join(errs))
        plan_fails += errs
    flow_paths = _validate_flows(repo, defs)
    off = stations_off(repo) if existing is None else frozenset(existing.off)
    _check_off(flow_paths, defs, off)
    return Checked(rel, sha, block, flow_paths, off, store)


def _readiness(
    repo: Path,
    c: Checked,
    tracker: Tracker | None,
    out: Callable[[str], None],
    plan_fails: list[str] | None = None,
) -> None:
    """Raises GoError naming every problem `ready.run` found on the approved commit, and the plan
    check's failures collected beside them."""
    plan = engine_plan(
        c.block, {"planPath": (c.rel / "plan.md").as_posix(), "approved": c.sha, "slug": c.rel.name}
    )
    got = ready.run(repo, plan, c.block, tracker)
    for note in got.notes:
        out(f"ready: {note}")
    failures = [*(plan_fails or []), *got.failures]
    if failures:
        raise GoError(
            f"not ready, {len(failures)} problem(s); nothing was written:\n"
            + "\n".join(f"- {f}" for f in failures)
        )


def check(
    repo: Path,
    folder: str,
    *,
    defs: dict[str, StepDef],
    approved: str | None = None,
    out: Callable[[str], None] = print,
    readiness: bool = False,
    tracker: Tracker | None = None,
) -> int:
    """`factory check`: GO's checks alone. No tracker, no run record, no CI set-up. With
    `readiness`, also GO's readiness: every check on the approved commit, base, node, disk."""
    try:
        if why := checks.missing(repo):
            raise GoError(why)
        fails: list[str] = []
        c = checked(repo, folder, defs, approved, out, fails if readiness else None)
        if readiness:
            _readiness(repo, c, tracker, out, fails)
    except (GoError, SchemaError) as e:
        print(f"factory check: {e}", file=sys.stderr)
        return 1
    ms = c.block["milestones"]
    tasks = sum(len(m.get("tasks") or []) for m in ms)
    out(f"PLAN OK {c.rel.name}: {c.sha[:12]}, {len(ms)} milestone(s), {tasks} task(s)")
    if readiness:
        out("READY OK: every check ran on the approved commit")
    return 0


def _go(
    repo: Path,
    folder: str,
    tracker: Tracker,
    defs: dict[str, StepDef],
    approved: str | None,
    out: Callable[[str], None],
    start: Callable[[Path, str], tuple[str, str, Any]] | None = None,
    queued: bool = False,
    readiness: bool = False,
) -> int:
    c = checked(repo, folder, defs, approved, out)
    if readiness and c.store.load() is None:  # a rerun of a recorded GO creates nothing anyway
        _readiness(repo, c, tracker, out)
    rel, sha, block, off, store = c.rel, c.sha, c.block, c.off, c.store
    plan_rel, slug = (rel / "plan.md").as_posix(), rel.name
    plan = engine_plan(
        block,
        {"planPath": plan_rel, "approved": sha, "slug": slug},
        load_cadence(repo),
        load_auto_merge(repo),
    )
    plan.update(run_limits(repo))
    if resolved := models.resolve(models.aliases(plan)):  # an alias can change meaning later
        plan["resolvedModels"] = resolved
        for line in models.lines(resolved):
            out(line)
    rec = store.init(
        RunRecord(
            run_id=slug,
            flow="change",
            status=READY,
            plan=plan,
            started=time.time(),
            intake=read_intake(repo, slug) or 0.0,
            frozen=freeze(c.flow_paths, defs, off),
            off=sorted(off),
        )  # fmt: skip
    )

    ms: list[dict[str, Any]] = plan["milestones"]
    pid, _ = write_issues(store, rec, tracker, plan_rel, sha, slug, _intent(repo / rel), repo / rel)
    if tracker.get(pid).state is None:  # last, so a half-written set never looks ready
        # --no-start waits for the owner: `ready` is what `factory watch` starts
        tracker.set_state(pid, "queued" if queued else "ready")
    out(f"GO {slug}: approved {sha[:12]}, issue {pid} with {len(ms)} milestone issue(s), "
        f"cadence {plan['cadence']}")  # fmt: skip
    if off:
        out(f"stations off: {', '.join(sorted(off))}")
    if start is None:
        out(f"factory run {pid}")
        return 0
    state, line, _ = start(repo, pid)
    out(line)
    return 1 if state == "refused" else 0


# ---- init ----

_TRACKER_BLOCKS = {
    "linear": "  type: linear\n  team: TEAM  # replace with your Linear team key\n"
    "  api_key_env: LINEAR_API_KEY\n",
    "github": "  type: github\n",
    "beads": "  type: beads\n  path: .\n",
    "beans": "  type: beans\n  path: .\n",
}
_TOOLS = {  # tracker type -> (cli, fix)
    "github": ("gh", "install the GitHub CLI (https://cli.github.com), then run: gh auth login"),
    "beads": ("bd", "install the beads CLI (`bd`) and run: bd init"),
    "beans": ("beans", "install the beans CLI (`beans`) and run: beans init"),
}


def init_text(tracker_type: str, setup: str | None = None) -> str:
    return (
        "# Factory 2.0 settings, written by `factory init`.\n"
        "engine: 2.x\n"
        f"tracker:\n{_TRACKER_BLOCKS[tracker_type]}"
        "roles:\n"
        "  builder:\n    kind: claude\n"
        "  security-codex:\n    kind: codex\n" + (f"setup: {json.dumps(setup)}\n" if setup else "")
    )


def init(
    repo: Path,
    tracker_type: str = "linear",
    env: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] = shutil.which,
    out: Callable[[str], None] = print,
    shell: Shell | None = None,
) -> int:
    """Writes `.factory/factory.yaml` unless it exists, then lists what is still missing."""
    env = os.environ if env is None else env
    file = repo / ".factory" / "factory.yaml"
    if file.exists():
        out(f"{file.relative_to(repo)} exists: kept")
    else:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(init_text(tracker_type, light.detect_setup(repo)))
        out(f"wrote {file.relative_to(repo)}")
    ci_bootstrap.ensure(repo, shell=shell, out=out)
    cfg = load_tracker_config(repo)
    fixes: list[str] = []
    if cfg.type == "linear":
        if not (cfg.team and cfg.team != _PLACEHOLDER_TEAM):
            fixes.append(_TEAM_FIX)
        if not env.get(cfg.api_key_env, "").strip():
            fixes.append(
                f"export {cfg.api_key_env}=<your Linear personal API key> "
                "(Linear > Settings > Security & access > Personal API keys)"
            )
    elif (tool := _TOOLS.get(cfg.type)) and which(tool[0]) is None:
        fixes.append(tool[1])
    if which("claude") is None:
        fixes.append(
            "install Claude Code (https://claude.com/claude-code): the builder role runs on it"
        )
    if which("codex") is None:
        out("note: `codex` is not installed; the security second opinion falls back to claude")
    for fix in fixes:
        out(f"missing: {fix}")
    if not (repo / ".claude" / "skills" / "verify" / "SKILL.md").is_file():
        out("optional: `factory verify-setup` (or `init --verify-setup`) writes the repo's verify "
            "skill and feature map; builders and `factory sweep` use it")  # fmt: skip
    return 1 if fixes else 0


# ---- argparse glue (registered from cli.py) ----


def add_parsers(sub: Any) -> None:
    g = sub.add_parser("go", help="the GO gate: check, freeze, write the tracker, start the run")
    g.add_argument("folder", help="the change folder holding the committed, approved plan.md")
    g.add_argument("--repo", default=".")
    g.add_argument("--approved", help="the approval commit (default: HEAD)")
    g.add_argument("--no-start", action="store_true", help="do not start the run")
    c = sub.add_parser("check", help="GO's checks on a committed plan; writes nothing")
    c.add_argument("folder", help="the change folder holding the committed plan.md")
    c.add_argument("--repo", default=".")
    c.add_argument("--approved", help="the commit to check (default: HEAD)")
    c.add_argument(
        "--ready",
        action="store_true",
        help="also run GO's readiness on the approved commit: every check, base, node, disk",
    )
    a = sub.add_parser("adopt", help="take an in-flight 1.x run onto the engine")
    a.add_argument("slug", help="the change's folder name under changes/")
    a.add_argument("--approved", required=True, help="the approval commit of the 1.x run")
    a.add_argument("--repo", default=".")
    a.add_argument("--dry-run", action="store_true", help="read the repo, write nothing")
    a.add_argument(
        "--gate-only",
        action="store_true",
        help="the owner approved a revision that changes only the plan's `tests`",
    )
    i = sub.add_parser("init", help="write .factory/factory.yaml and check what it needs")
    i.add_argument("--repo", default=".")
    i.add_argument("--tracker", choices=sorted(_TRACKER_BLOCKS), default="linear")
    i.add_argument("--verify-setup", action="store_true", help="then run `factory verify-setup`")


def open_tracker(repo: Path) -> Tracker | None:
    """The tracker `.factory/factory.yaml` names, or None after printing the one-line fix."""
    cfg = load_tracker_config(repo)
    if cfg.type == "linear" and cfg.team in (None, _PLACEHOLDER_TEAM):
        print(f"factory go: {_TEAM_FIX} (`factory init` writes the file)", file=sys.stderr)
        return None
    try:
        return create_tracker(cfg, repo)
    except ConfigError as e:
        print(
            f"factory go: {e} (run `factory init` to write .factory/factory.yaml)", file=sys.stderr
        )
    except TrackerError as e:  # MissingKeyError carries the one-line fix
        print(f"factory go: {e}", file=sys.stderr)
    return None


def dispatch(args: argparse.Namespace, defs: dict[str, StepDef]) -> int:
    repo = Path(args.repo).resolve()
    if args.cmd == "init":
        rc = init(repo, args.tracker)
        if args.verify_setup:
            from factory_engine.cli_verify import cmd_verify_setup

            rc = cmd_verify_setup(repo) or rc
        return rc
    if args.cmd == "check":
        tracker = open_tracker(repo) if args.ready else None
        if args.ready and tracker is None:
            return 2
        return check(
            repo, args.folder, defs=defs, approved=args.approved, readiness=args.ready,
            tracker=tracker,
        )  # fmt: skip
    if args.cmd == "adopt" and args.dry_run:
        from factory_engine.adopt import adopt

        return adopt(
            repo,
            args.slug,
            args.approved,
            tracker=None,
            defs=defs,
            dry_run=True,
            gate_only=args.gate_only,
        )
    tracker = open_tracker(repo)
    if tracker is None:
        return 2
    if args.cmd == "adopt":
        from factory_engine.adopt import adopt

        return adopt(
            repo, args.slug, args.approved, tracker=tracker, defs=defs, gate_only=args.gate_only
        )
    ci_bootstrap.ensure(repo)  # CI and a protected default branch: reported, never a refusal
    if why := checks.missing(repo):  # the release would park `unchecked`: say it before any build
        print(f"factory go: {why}", file=sys.stderr)
        return 1
    return go(
        repo,
        args.folder,
        tracker=tracker,
        defs=defs,
        approved=args.approved,
        start=None if args.no_start else start_run,
        queued=args.no_start,
        readiness=True,
    )
