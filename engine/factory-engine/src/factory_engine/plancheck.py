"""The plan checks GO runs on the approved commit (port-1x section 3b and 4).

Native replacement of the kept part of the 1.x plan check: a check stays only when the engine or
a prompt reads the key it validates, or it prevents a logged defect. Everything is read from the
approved commit (`git show <sha>:<path>`), so the working tree cannot differ from what was
approved. `check_plan` returns the failures and the notes; GO refuses on any failure.

Dropped on purpose: decision4 and the boundary map, DECIDED/owner revisions, fixes.md, prose
style checks, guards ownership scans, related-test notes, surface/deferred, uxChecks, goalTurns.
"""

from __future__ import annotations

import fnmatch
import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from factory_engine import holdouts, release_type, risk, spec_patch
from factory_engine.config import (
    MAX_SUITE_TIMEOUT,
    PARALLEL,
    Role,
    known_red_errors,
    load_risk,
    load_roles,
    milestones_max_parallel,
)
from factory_engine.guards.scenarios import PROD_PATTERNS, SERIAL
from factory_engine.profiles import PROTECTED
from factory_engine.schema import SchemaError

LAYERS = ("components", "layouts", "backend", "screens", "rest")
REQ_ID = r"req-\d+"
MS_ID, TASK_ID = r"M\d+[a-z]?", r"T\d+"
NEEDED_BY = ("verify", "release", "build")
TASK_MODELS = ("haiku", "sonnet", "opus")  # a task's `model`, weakest first
DESIGN_SECTIONS = (
    "Modules and boundaries", "Interfaces and contracts", "Data model and migrations",
    "Data flow", "Error handling", "Existing code reused", "Rejected alternatives", "ADRs raised",
)  # fmt: skip
MODULE_HEAD = re.compile(r"^#{2,6}\s+(mod-[a-z0-9]+(?:-[a-z0-9]+)*)\b", re.M)
TICKED = re.compile(r"`([^`\s]+)`")
PATH_IN_TICKS = re.compile(r"`([\w@.\-\[\]()]+(?:/[\w@.\-\[\]()*]+)+\.\w{1,6})`")
BLOCK = re.compile(r"^```json factory[ \t]*\n(.*?)^```", re.S | re.M)
NO_SETUP = (
    'the plan has no "setup": give the install or bootstrap command the repo documents, '
    'or "none: <reason>"; without it the checks run before dependencies are installed'
)
CHECK_DEFAULT = {"cyclomatic": 10, "crap": 6}  # a plan may be stricter, never looser


@dataclass
class PlanResult:
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    milestones: int = 0
    tasks: int = 0
    order: str = ""  # the milestones by start wave, as the run will start them
    next_line: str = ""  # `PLAN-NEXT <id>: ...` when the last milestones have no tasks (the run parks after the rest)


def setup_command(plan: Any) -> str:
    """The plan's setup command, "" when it has none or says `none: <reason>`."""
    v = plan.get("setup") if hasattr(plan, "get") else None
    return "" if not isinstance(v, str) or v.strip().lower().startswith("none:") else v


def _strs(v: Any) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def _filled(v: Any) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _whole(v: Any, lo: int, hi: int | None = None) -> bool:
    return type(v) is int and lo <= v and (hi is None or v <= hi)


class Repo:
    """Read access to one commit."""

    def __init__(self, repo: Path, sha: str) -> None:
        self.repo, self.sha = repo, sha
        self._tree: list[str] | None = None

    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, text=True)

    def show(self, path: str) -> str | None:
        p = self._git("show", f"{self.sha}:{path}")
        return p.stdout if p.returncode == 0 else None

    def exists(self, path: str) -> bool:
        return self._git("cat-file", "-e", f"{self.sha}:{path}").returncode == 0

    def grep(self, term: str) -> list[tuple[str, int]]:
        """(path, line) of every text line of the commit holding `term` as a whole word."""
        p = self._git("grep", "-n", "-I", "-w", "-F", "-e", term, self.sha)
        hits = []
        for ln in p.stdout.splitlines():
            path, _, rest = ln.removeprefix(f"{self.sha}:").partition(":")
            if rest.partition(":")[0].isdigit():
                hits.append((path, int(rest.partition(":")[0])))
        return hits

    def files(self) -> list[str]:
        if self._tree is None:
            self._tree = self._git("ls-tree", "-r", "--name-only", self.sha).stdout.splitlines()
        return self._tree


# ---- traceability: delta.md and intent.md ----


def _delta_entries(delta: str) -> dict[str, str]:
    """{requirement id: line} listed under an ADDED, MODIFIED or REMOVED heading (any level)."""
    out: dict[str, str] = {}
    listed, level = False, 0
    for line in delta.splitlines():
        h = re.match(r"(#+)\s*(\w*)", line)
        if h and not (listed and len(h.group(1)) > level):
            listed, level = h.group(2) in ("ADDED", "MODIFIED", "REMOVED"), len(h.group(1))
        m = re.match(r"\s*-\s*(req-\d+|[a-z0-9]+(?:-[a-z0-9]+)*/R\d+)\s*:", line)
        if m and listed:
            out.setdefault(m.group(1), line)
    return out


def _open_questions(intent: str) -> list[str]:
    m = re.search(r"^## Open questions[ \t]*\n(.*?)(?=^## |\Z)", intent, re.S | re.M)
    body = m.group(1).strip() if m else ""
    if re.match(r"none(\.|\s*\(|$)", body, re.I):  # "None.", "None (why)", "None. <why>"
        return []
    return [ln.strip() for ln in body.splitlines() if ln.strip()]


def _trace_errs(plan: dict[str, Any], intent: str | None, delta: str | None) -> list[str]:
    errs: list[str] = []
    lines = _delta_entries(delta or "")
    if delta is None:
        errs.append("missing delta.md next to the plan")
    else:
        reqs = {str(r) for r in plan.get("requirements", [])}
        errs += [f"requirement {r} is not ADDED, MODIFIED or REMOVED in delta.md"
                 for r in sorted(reqs - set(lines))]  # fmt: skip
        errs += [
            f"delta requirement {r} is in no plan requirement" for r in sorted(set(lines) - reqs)
        ]
    if intent is None:
        return [*errs, "missing intent.md next to the plan"]
    known = set(re.findall(r"^\s*-\s*((?:outcome|constraint)-\d+)\s*:", intent, re.M))
    if not known:
        errs.append(
            "intent.md defines no ids: list them as `- outcome-1: ...` and `- constraint-1: ...`"
        )
    for rid, line in sorted(lines.items()):
        cited = re.findall(r"\[((?:outcome|constraint)-\d+)\]", line)
        if not cited:
            errs.append(
                f"requirement {rid} in delta.md cites no [outcome-<n>] or [constraint-<n>] from intent.md"
            )
        elif known:
            errs += [f"requirement {rid} in delta.md cites {c}, which intent.md does not define"
                     for c in cited if c not in known]  # fmt: skip
    errs += [f"intent.md has an open question: {q[:160]} (answer it with the owner, or record it "
             "under ## Assumptions when the readings do not differ in observable behaviour)"
             for q in _open_questions(intent)]  # fmt: skip
    for name, text in (("intent.md", intent), ("delta.md", delta)):
        if text and "[NEEDS CLARIFICATION" in text:
            errs.append(f"{name} still has [NEEDS CLARIFICATION: ...]: resolve it before approval")
    return errs


def _protected(path: str, plan: dict[str, Any]) -> bool:
    extra = plan.get("protected", []) if _strs(plan.get("protected", [])) else []
    pats = [p.replace("/**", "/*") for p in PROTECTED]  # fnmatch: `*` crosses `/`
    return any(fnmatch.fnmatchcase(path, g) for g in [*pats, *extra])


def _req_files_errs(plan: dict[str, Any], lines: dict[str, str]) -> list[str]:
    """A requirement naming a file no task owns and no `mayTouch` covers: its gap fix could not
    own it."""
    ms = [m for m in plan["milestones"] if isinstance(m, dict)]
    owned = [
        f
        for m in ms
        for t in (m.get("tasks") or [])
        if isinstance(t, dict)
        for f in [*(t.get("files") or []), *(t.get("allowTestEdits") or [])]
        if isinstance(f, str)
    ]
    owned += [g for m in ms for g in (m.get("mayTouch") or []) if isinstance(g, str)]

    def covered(p: str) -> bool:
        return any(
            p == f or fnmatch.fnmatch(p, f) or (f.endswith("/") and p.startswith(f)) for f in owned
        )

    return [
        f"requirement {r} names {p}, which no task owns and no milestone's mayTouch covers: add it "
        "to a task's `files` or a milestone's `mayTouch` before approval"
        for r in plan.get("requirements", [])
        for p in dict.fromkeys(PATH_IN_TICKS.findall(lines.get(str(r), "")))
        if not covered(p) and not _protected(p, plan)
    ]


# A requirement that speaks of the whole app: "every link in the app", "each row across the app",
# "all screens", "app-wide", "everywhere". Keep the list small; a miss only skips the check.
APP_WIDE = re.compile(
    r"\b(?:every|each)\b[^.;:]*\b(?:in|across|throughout|on)\s+(?:the\s+)?(?:whole\s+|entire\s+)?"
    r"(?:app|application|site|product|codebase)\b|\ball\s+(?:screens|pages|views|routes)\b"
    r"|\bapp-?wide\b|\beverywhere\b",
    re.I,
)


def _wide(glob: str) -> bool:
    """A grant of at most one static directory: `src/`, `src/*`, `app/*`."""
    return len([s for s in glob.split("/") if s and not re.search(r"[*?\[]", s)]) <= 1


def _app_wide_errs(plan: dict[str, Any], lines: dict[str, str]) -> list[str]:
    """A whole-app requirement needs a milestone that covers it and owns the app: a `mayTouch` or
    a task `files` entry of one top directory. Without it no fix round may touch the pages no task
    named, and the round is refused for its own fix."""
    ms = [m for m in plan["milestones"] if isinstance(m, dict)]

    def owns(m: dict[str, Any]) -> bool:
        grants = [*(m.get("mayTouch") or []), *(f for t in m.get("tasks") or []
                  if isinstance(t, dict) for f in t.get("files") or [])]  # fmt: skip
        return any(
            isinstance(g, str) and _wide(g) and ("*" in g or g.endswith("/")) for g in grants
        )

    return [
        f"requirement {r} speaks of the whole app ({APP_WIDE.search(lines[str(r)]).group(0)!r}) but "  # type: ignore[union-attr]
        "no milestone covering it owns the app: give that milestone a `mayTouch` of one top "
        "directory (`src/*`), or a task that owns it, or narrow the requirement before approval"
        for r in plan.get("requirements", [])
        if str(r) in lines
        and APP_WIDE.search(lines[str(r)])
        and not any(str(r) in m.get("covers", []) and owns(m) for m in ms)
    ]


# ---- milestone and task keys the engine reads ----


def _may_touch_errs(m: dict[str, Any], mid: str) -> list[str]:
    errs = (
        []
        if _whole(m.get("gapRounds", 3), 1, 5)
        else [f"{mid} gapRounds must be a whole number from 1 to 5"]
    )
    if "mayTouch" not in m:
        return errs
    g = m["mayTouch"]
    if not (_strs(g) and g):
        return [*errs, f"{mid} mayTouch must be a non-empty list of path globs"]

    def bad(x: str) -> bool:  # `*` stays in one segment, static first segment, no `**`
        segs = x.split("/")
        return bool(
            not x or x.startswith("/") or ".." in segs or "**" in x or re.search(r"[\s,]", x)
            or re.search(r"[*?\[]", segs[0]) or (x.endswith("/") and re.search(r"[*?\[]", x))
        )  # fmt: skip

    return errs + [
        f"{mid} mayTouch {x!r} must be a relative path under a static directory (`src/api/*`, "
        "`tests/api/`): `*` stays in one path segment, no `**`, no spaces or commas"
        for x in g if bad(x)
    ]  # fmt: skip


def _rule_errs(m: dict[str, Any], mid: str) -> list[str]:
    """securityRounds 1-3; `guards` are valid regexes, with a `rule` and exactly one `ruleTest`."""
    errs = (
        []
        if _whole(m.get("securityRounds", 2), 1, 3)
        else [f"{mid} securityRounds must be a whole number from 1 to 3"]
    )
    if "guards" not in m:
        return errs
    gs = m["guards"]
    if not (_strs(gs) and gs and all(g.strip() for g in gs)):
        return [*errs, f"{mid} guards must be a non-empty list of patterns"]
    for g in gs:
        try:
            re.compile(g)
        except re.error as e:
            errs.append(f"{mid} guard {g} is not a valid pattern: {e}")
    if not _filled(m.get("rule")):
        errs.append(
            f"{mid} has guards but no rule: write who may read or change the guarded data in one sentence"
        )
    tasks = m.get("tasks") or []
    n = sum(1 for t in tasks if t.get("ruleTest") is True)
    if tasks and n != 1:
        errs.append(
            f'{mid} has guards and needs exactly one task with "ruleTest": true (it has {n})'
        )
    return errs


def _test_changes_errs(t: dict[str, Any], where: str) -> list[str]:
    """`testChanges`: renames `{file, block, to, why}` and removals `{file, block, remove, why}` of
    existing test blocks, and a whole-file deletion `{file, deleteFile: true, removed, why}` naming
    the cases that go; `file` is one of the task's `allowTestEdits` (feeds the integrity check)."""
    tc = t.get("testChanges", [])
    if not isinstance(tc, list):
        return [f"{where} testChanges must be a list"]
    allow = t.get("allowTestEdits", []) if _strs(t.get("allowTestEdits", [])) else []
    errs: list[str] = []
    for i, e in enumerate(tc):
        w = f"{where} testChanges[{i}]"
        if not isinstance(e, dict):
            errs.append(f"{w} must be an object")
            continue
        errs += [
            f"{w} has unknown key {k}"
            for k in sorted(set(e) - {"file", "block", "to", "remove", "why", "req", "deleteFile", "removed"})
        ]  # fmt: skip
        if e.get("file") not in allow:
            errs.append(f"{w} file {e.get('file')!r} is not in the task's allowTestEdits")
        if "deleteFile" in e:
            if e["deleteFile"] is not True or {"block", "to", "remove"} & set(e):
                errs.append(
                    f"{w} deleteFile must be true and stands alone: {{file, deleteFile, removed, why}}"
                )
            if not (
                _strs(e.get("removed")) and e["removed"] and all(x.strip() for x in e["removed"])
            ):
                errs.append(f"{w} removed must list the test cases that go")
            if not _filled(e.get("why")):
                errs.append(f"{w} why must be a non-empty string")
            continue
        if "removed" in e:
            errs.append(f"{w} removed belongs to a deleteFile entry")
        errs += [
            f"{w} {k} must be a non-empty string" for k in ("block", "why") if not _filled(e.get(k))
        ]
        if ("to" in e) == ("remove" in e):
            errs.append(f"{w} needs exactly one of to and remove")
        elif "remove" in e and e["remove"] is not True:
            errs.append(f"{w} remove must be true")
        elif "to" in e and not _filled(e["to"]):
            errs.append(f"{w} to must be a non-empty string")
        elif (
            "to" in e
            and _filled(e.get("block"))
            and " ".join(e["to"].split()) == " ".join(e["block"].split())
        ):
            errs.append(f"{w} to is the same name as block")
    return errs


def _grant_errs(plan: dict[str, Any], git: Repo) -> list[str]:
    """Each `testChanges` entry against its file at the approved commit, read with the block
    reader the integrity check uses: a `deleteFile` entry's `removed` names exactly the blocks the
    file has, and a rename or removal names a block it has. A file the commit lacks (an earlier
    task may add it) or one the reader does not cover is left to the integrity check."""
    from factory_engine.integrity import JS_EXT, _blocks  # integrity imports this module

    errs: list[str] = []
    for m in plan.get("milestones") or []:
        for t in m.get("tasks") or []:
            tc = t.get("testChanges")
            for i, e in enumerate(tc if isinstance(tc, list) else []):
                path = e.get("file") if isinstance(e, dict) else None
                ext = path.rsplit(".", 1)[-1] if isinstance(path, str) else ""
                text = git.show(path) if ext == "py" or ext in JS_EXT else None
                if text is None:
                    continue
                have = _blocks(text, ext == "py")
                at = f"{m['id']}/{t.get('id', '?')} testChanges[{i}]"
                seen = ", ".join(sorted(have)[:20]) or "none"
                if e.get("deleteFile") is True and _strs(e.get("removed")):
                    named = {" ".join(x.split()) for x in e["removed"]}
                    if missing := sorted(named - have.keys()):
                        errs.append(
                            f"{at} removed names blocks {path} does not have: "
                            f"{', '.join(missing)}; the blocks it has: {seen}"
                        )
                    if extra := sorted(have.keys() - named):
                        errs.append(
                            f"{at} removed leaves out blocks {path} has: {', '.join(extra)}"
                        )
                elif _filled(e.get("block")) and " ".join(e["block"].split()) not in have:
                    errs.append(f"{at} block {e['block']!r} is not a test block the checker can "
                                f"see in {path}; the blocks it sees: {seen}")  # fmt: skip
    return errs


LOCKFILE = ("*.lock", "*-lock.*", "*.lock.*", "*lock.json", "*lock.yaml")


def _deleted(m: dict[str, Any]) -> list[str]:
    """The files a milestone deletes: a task's `deletes` and its `deleteFile` test grants."""
    out: list[str] = []
    for t in m.get("tasks") or []:
        out += [p for p in t.get("deletes") or [] if isinstance(p, str)]
        out += [
            e["file"] for e in t.get("testChanges") or []
            if isinstance(e, dict) and e.get("deleteFile") is True and isinstance(e.get("file"), str)
        ]  # fmt: skip
    return list(dict.fromkeys(out))


def _owned(m: dict[str, Any]) -> set[str]:
    own: set[str] = set()
    for t in m.get("tasks") or []:
        own |= {
            p
            for k in ("files", "allowTestEdits", "deletes")
            for p in t.get(k) or []
            if isinstance(p, str)
        }
        own |= {
            e["file"] for e in t.get("testChanges") or [] if isinstance(e, dict) and "file" in e
        }
    return own


def _reach(plan: dict[str, Any], git: Repo, folder: str) -> tuple[list[str], list[str]]:
    """What a milestone's deletion leaves behind: for each file it deletes, `git grep` at the
    approved commit for its path and its bare name in files the milestone's tasks do not own. A
    test that names it fails the plan (the milestone's own check goes red on it); any other file,
    a registry or a doc, is a note."""
    from factory_engine.integrity import TEST  # integrity imports this module

    errs: list[str] = []
    notes: list[str] = []
    for m in plan.get("milestones") or []:
        gone, own = _deleted(m), _owned(m)
        for path in gone:
            name = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
            hits: dict[str, int] = {}
            for term in dict.fromkeys([path, *([name] if len(name) >= 4 else [])]):
                for f, line in git.grep(term):
                    skip = f in own or f in gone or (folder and f.startswith(folder + "/"))
                    if not skip and not any(
                        fnmatch.fnmatch(f.rsplit("/", 1)[-1], g) for g in LOCKFILE
                    ):
                        hits.setdefault(f, line)
            for f, line in sorted(hits.items()):
                if TEST.search(f):
                    errs.append(
                        f"{m['id']} deletes {path} but {f}:{line} still names it and no task of "
                        f"{m['id']} owns that test: list it in a task's allowTestEdits (and testChanges) "
                        "or change what it names"
                    )
                else:
                    notes.append(
                        f"{m['id']} deletes {path} but {f}:{line} still names it: a shared registry "
                        "or doc the milestone does not own"
                    )
    return errs, notes


def _baseline_notes(plan: dict[str, Any], git: Repo) -> list[str]:
    """A deleting milestone changes what the fitness and baseline files measure; the integrity
    check refuses an edit of one the plan's `baselines` does not declare."""
    found = [
        f for f in git.files()
        if fnmatch.fnmatchcase(f, ".fitness/*") or fnmatch.fnmatchcase(f, "*baseline*.json")
    ]  # fmt: skip
    declared: dict[str, Any] = plan["baselines"] if isinstance(plan.get("baselines"), dict) else {}
    left = [f for f in found if f not in declared]
    deleting = [m["id"] for m in plan["milestones"] if _deleted(m)]
    if not (left and deleting):
        return []
    return [
        f"{', '.join(deleting)} delete files and the repo keeps baselines the plan does not declare "
        f"({', '.join(left[:8])}): a change to one is refused as an owner violation; list the ones "
        'it may change in "baselines"'
    ]


def _task_errs(m: dict[str, Any], earlier: set[str], seen: set[str]) -> list[str]:
    errs: list[str] = []
    mid = m["id"]
    owner: dict[str, str] = {}
    ids: set[str] = set()
    for t in m.get("tasks") or []:
        tid = t.get("id", "?")
        at = f"{mid}/{tid}"
        if tid in seen | ids:
            errs.append(f"task id {tid} is not unique")
        ids.add(tid)
        edits_tests = _strs(t.get("allowTestEdits")) and bool(t["allowTestEdits"])
        if not (
            _strs(t.get("files")) and (t["files"] or edits_tests)
        ):  # a test-edit-only task owns no new file
            errs.append(f"{at} files must list the paths it owns")
        if not _filled(t.get("check")):
            errs.append(f"{at} has an empty check")
        if t.get("effort", "medium") not in ("low", "medium", "high"):
            errs.append(f"{at} effort must be low, medium or high")
        if t.get("model", "sonnet") not in TASK_MODELS:
            errs.append(f"{at} model must be haiku, sonnet or opus")
        if not isinstance(t.get("needs", []), list):
            errs.append(f"{at} needs must be a list")
        else:
            errs += [
                f"{at} needs {n}, not a task of an earlier milestone"
                for n in t.get("needs", [])
                if n not in earlier
            ]
        if not _strs(t.get("allowTestEdits", [])):
            errs.append(f"{at} allowTestEdits must be a list of strings")
        errs += _test_changes_errs(t, at)
        for f in t.get("files") or []:
            if f in owner and owner[f] != tid:
                errs.append(f"{mid} tasks {owner[f]} and {tid} both own {f}")
            owner[f] = tid
    return errs


def deps_of(milestones: list[dict[str, Any]], ordered: bool = False) -> dict[str, set[str]]:
    """Milestone dependencies: explicit `needs`, plus the milestones that own a task another
    milestone's task needs. `ordered` is the 1.x rule without `continueOnOpen`: every earlier
    milestone must be done first."""
    owner = {t["id"]: m["id"] for m in milestones for t in m.get("tasks", [])}
    deps: dict[str, set[str]] = {}
    for i, m in enumerate(milestones):
        d = {x for x in m.get("needs", [])}
        if ordered:
            d |= {str(e["id"]) for e in milestones[:i]}
        d |= {owner[n] for t in m.get("tasks", []) for n in t.get("needs", []) if n in owner}
        deps[m["id"]] = d - {m["id"]}
    return deps


def _parallel_notes(plan: dict[str, Any], repo: Path) -> list[str]:
    """One note per set of milestones no `needs` orders: a forgotten `needs` shows here. The run
    builds `milestones.maxParallel` of them at once, one when it is unset."""
    ms = [m for m in plan["milestones"] if m.get("tasks")]
    try:
        cap = milestones_max_parallel(repo)
    except SchemaError:
        cap = None  # loading the settings for the run reports it
    how = (
        f"it builds {cap} at once"
        if cap
        else "it builds one at a time: `milestones.maxParallel` is unset"
    )
    return [
        f"milestones {', '.join(m['id'] for m in group)} start at the same time: with "
        f"`continueOnOpen` array order does not count, only tasks' `needs`, and none orders them ({how})"
        for group in _waves(plan, ms)
        if len(group) > 1
    ]


def _scenario_notes(plan: dict[str, Any], repo: Path, slug: str) -> list[str]:
    """A hidden scenario whose requirements (`req-<n>` named in its file) span more than one
    milestone cannot pass before the last of them is built. Shortcut: the engine sees only what the
    stored files name; a scenario that cites acceptance ids (`ac-<n>`) only is not mapped."""
    owner = {str(r): m["id"] for m in plan["milestones"] for r in m.get("covers", [])}
    note = []
    for f in sorted(holdouts.store_dir(repo, slug).rglob("*")):
        if not f.is_file():
            continue
        spans = sorted(
            {owner[r] for r in re.findall(REQ_ID, f.read_text(errors="replace")) if r in owner}
        )
        if len(spans) > 1:
            note.append(
                f"hidden scenario {f.stem} needs requirements from {', '.join(spans)}: it cannot "
                f"pass at the first of them; cut it per milestone or expect it red until {spans[-1]}"
            )
    return note


def _model_notes(plan: dict[str, Any], repo: Path) -> list[str]:
    """`roles.builder.model` wins over a task's `model`: say so where they differ."""
    try:
        role = load_roles(repo).get("builder")
    except SchemaError:
        return []  # loading the roles for the run reports it
    if not (role and role.model_set and role.model):
        return []
    lost = [
        f"{t['id']} ({t['model']})"
        for m in plan["milestones"]
        for t in m.get("tasks") or []
        if t.get("model") and t["model"] not in role.model.lower()
    ]
    if not lost:
        return []
    return [f"roles.builder.model is {role.model}: it wins over the model of {', '.join(lost)}"]


def _destination_notes(delta: str, slug: str, repo: Path) -> list[str]:
    """Where the release writes the entries that name no spec file."""
    if docs := spec_patch.living_docs(delta, repo):
        return [f"the repo keeps no specs/: the release writes none, {', '.join(docs)} is the spec"]
    lost = [e for e in spec_patch.entries(delta) if not e[4]]
    added = ", ".join(e[1] for e in lost if e[0] == "ADDED")
    other = ", ".join(e[1] for e in lost if e[0] != "ADDED")
    notes = []
    if added:
        path = spec_patch.derived(slug)
        then = f"the release writes {path}" if path else "the release stops in a conflict"
        notes.append(f"delta.md names no specs/ file for {added}: {then}")
    if other:
        notes.append(
            f"delta.md names no specs/ file for {other}: the release needs exactly one spec file "
            "that holds each id, else it stops in a conflict"
        )
    return notes


def _collapsed(plan: dict[str, Any], repo: Path) -> bool:
    """The light path: one builder session in plan order, so nothing can start too early."""
    protected = plan.get("protected") or []
    try:
        rules = load_risk(repo)
    except SchemaError:
        return False  # loading the settings for the run reports it
    return risk.collapses(plan["milestones"], protected, plan.get("workType"), rules, repo)


def _waves(plan: dict[str, Any], ms: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """The milestones by start wave, on the run's own dependencies."""
    deps = deps_of(ms, ordered=not plan.get("continueOnOpen"))
    wave: dict[str, int] = {}
    waves: dict[int, list[dict[str, Any]]] = {}
    for m in ms:  # dependencies only point backwards
        wave[m["id"]] = 1 + max((wave[d] for d in deps[m["id"]]), default=-1)
        waves.setdefault(wave[m["id"]], []).append(m)
    return [group for _, group in sorted(waves.items())]


def _ancestors(plan: dict[str, Any], ms: list[dict[str, Any]]) -> dict[str, set[str]]:
    """Per milestone, every milestone that is merged before it starts."""
    deps = deps_of(ms, ordered=not plan.get("continueOnOpen"))
    before: dict[str, set[str]] = {}
    for m in ms:  # dependencies only point backwards
        before[m["id"]] = deps[m["id"]].union(*(before[d] for d in deps[m["id"]]))
    return before


def _layer_errs(ms: list[dict[str, Any]], before: dict[str, set[str]]) -> list[str]:
    errs: list[str] = []
    for i, m in enumerate(ms):
        layer, mid = m["layer"], m["id"]
        early = _early(ms, i, before)
        parts = [e for e in early if layer == "screens" and e["layer"] in ("components", "layouts")]
        rest = [] if _filled(m.get("startsEarly")) else [e for e in early if e not in parts]
        for found, way in (
            (parts, "screens always wait for the parts"),
            (rest, 'or say why in the milestone\'s "startsEarly"'),
        ):
            if found:
                named = ", ".join(f"{e['id']} ({e['layer']})" for e in found)
                errs.append(
                    f"{mid} ({layer}) can start before {named} is merged: give one of its tasks "
                    f"a `needs` on a task there, {way}"
                )
    return errs


def _task_text(text: str, task: dict[str, Any]) -> str:
    """What says what a task uses: its bullet in the plan and every field but its file lists."""
    bullet = re.compile(
        rf"^([ \t]*)[-*] +\*\*{task['id']}\b.*(?:\n\1[ \t]+\S.*)*", re.M
    )  # the bullet and the lines indented under it
    said = {k: v for k, v in task.items() if k not in ("files", "allowTestEdits", "needs")}
    found = [m.group(0) for m in bullet.finditer(text)]
    return "\n".join([*found, *(v for v in said.values() if isinstance(v, str))])


def _uses_errs(
    ms: list[dict[str, Any]], before: dict[str, set[str]], text: str, git: Repo
) -> list[str]:
    """A task that names a file another task creates, with nothing that makes it wait. Exact
    paths only. Tasks of one milestone are built side by side: nothing orders them."""
    creators: dict[str, list[tuple[str, str]]] = {}
    for m in ms:
        for t in m["tasks"]:
            for path in t.get("files") or []:
                if "*" not in path and not path.endswith("/"):
                    creators.setdefault(path, []).append((m["id"], t["id"]))
    new = {p: c for p, c in creators.items() if not git.exists(p)}
    errs: list[str] = []
    for m in ms:
        mid = m["id"]
        for t in m["tasks"]:
            said = _task_text(text, t).replace("./", "")
            for path, owners in new.items():
                if path in (t.get("files") or []) or any(o in before[mid] for o, _ in owners):
                    continue
                if not re.search(rf"(?<![\w./-]){re.escape(path)}(?![\w/-]|\.\w)", said):
                    continue
                theirs, other = owners[0]
                how = (
                    "tasks of one milestone are built side by side, so move one of them"
                    if theirs == mid
                    else f"give {t['id']} a `needs` on {other}, with {theirs} listed earlier"
                )
                errs.append(
                    f"{mid}/{t['id']} names {path}, which {theirs}/{other} creates, and nothing "
                    f"makes it wait: {how}"
                )
    return errs


def _early(ms: list[dict[str, Any]], i: int, before: dict[str, set[str]]) -> list[dict[str, Any]]:
    """The earlier-layer milestones listed before `ms[i]` that it does not wait for."""
    rank = LAYERS.index(ms[i]["layer"])
    return [
        e for e in ms[:i]
        if LAYERS.index(e["layer"]) < rank and e["id"] not in before[ms[i]["id"]]
    ]  # fmt: skip


def _order_line(plan: dict[str, Any], ms: list[dict[str, Any]], repo: Path, collapsed: bool) -> str:
    """`1: M1 (components), 2 builders \u00b7 2: M2 (screens), 1 builder`."""
    if collapsed:
        named = ", ".join(f"{m['id']} ({m['layer']})" for m in ms)
        return f"1: {named}, one builder, all tasks in plan order"
    try:
        role = load_roles(repo).get("builder")
    except SchemaError:
        role = None
    cap = (role or Role()).max_parallel
    before = _ancestors(plan, ms)
    names = {}
    for i, m in enumerate(ms):
        why = m.get("startsEarly")
        early = f", starts early: {why}" if why and _early(ms, i, before) else ""
        names[m["id"]] = f"{m['id']} ({m['layer']}{early})"
    parts = []
    for n, group in enumerate(_waves(plan, ms), 1):
        builders = min(cap, sum(min(PARALLEL, len(m["tasks"])) for m in group))
        said = ", ".join(names[m["id"]] for m in group)
        parts.append(f"{n}: {said}, {builders} builder{'s' * (builders > 1)}")
    return " \u00b7 ".join(parts)


def _structure_errs(plan: dict[str, Any]) -> tuple[list[str], int]:
    errs: list[str] = []
    reqs = {str(r) for r in plan.get("requirements", [])}
    if not reqs:
        errs.append(
            "plan has no requirements: list at least one, each ADDED, MODIFIED or REMOVED in delta.md"
        )
    errs += [
        f"requirement id {r} must look like req-<n>"
        for r in sorted(reqs)
        if not re.fullmatch(REQ_ID, r)
    ]
    covered: set[str] = set()
    earlier: set[str] = set()
    seen_ms: set[str] = set()
    seen_tasks: set[str] = set()
    last = -1
    for m in plan["milestones"]:
        mid = m["id"]
        if mid in seen_ms:
            errs.append(f"milestone id {mid} is not unique")
        seen_ms.add(mid)
        if "needs" in m:
            errs.append(
                f"{mid} needs is not allowed on a milestone: milestones follow array order, or with `continueOnOpen: true` only their tasks' `needs`"
            )
        layer = m.get("layer")
        if layer not in LAYERS:
            errs.append(f"{mid} unknown layer {layer!r}")
        elif LAYERS.index(layer) < last:
            errs.append(f"{mid} layer {layer} goes backwards")
        else:
            last = LAYERS.index(layer)
        if "ui" in m and not isinstance(m["ui"], bool):
            errs.append(f"{mid} ui must be true or false")
        if "risky" in m and not isinstance(m["risky"], bool):
            errs.append(f"{mid} risky must be true or false")
        if "seams" in m and not (
            _strs(m["seams"]) and m["seams"] and all(x.strip() for x in m["seams"])
        ):
            errs.append(
                f"{mid} seams must be a non-empty list of strings, one per seam the tests drive"
            )
        errs += _may_touch_errs(m, mid) + _rule_errs(m, mid)
        if "startsEarly" in m and not (
            _filled(m["startsEarly"]) and len(m["startsEarly"].split()) > 1
        ):
            errs.append(f"{mid} startsEarly must be a reason in words")
        mc = {str(r) for r in m.get("covers", [])}
        covered |= mc
        errs += [f"{mid} covers unknown requirement {r}" for r in sorted(mc - reqs)]
        errs += _task_errs(m, earlier, seen_tasks)
        union = {str(r) for t in m.get("tasks") or [] for r in t.get("covers", [])}
        if m.get("tasks") and union != mc:
            errs.append(
                f"{mid} task coverage {sorted(union)} differs from milestone covers {sorted(mc)}"
            )
        ids = {t.get("id") for t in m.get("tasks") or []}
        seen_tasks |= ids
        earlier |= ids  # only tasks of finished milestones are visible to the next one
    errs += [f"requirement {r} is covered by no milestone" for r in sorted(reqs - covered)]
    return errs, len(seen_tasks)


def _id_errs(plan: dict[str, Any]) -> list[str]:
    """Ids go into every message: check their shape before anything else runs."""
    errs: list[str] = []
    for m in plan["milestones"]:
        if not isinstance(m, dict):
            return ["every milestone must be an object"]
        if not re.fullmatch(MS_ID, str(m.get("id", ""))):
            errs.append(
                f"milestone id {ascii(m.get('id'))[:40]} must look like M<n> (or M<n><letter>, like M2a)"
            )
        tasks = m.get("tasks", [])
        if not isinstance(tasks, list):
            errs.append(f"{ascii(m.get('id'))[:40]} tasks must be a list")
            continue
        for t in tasks:
            if not isinstance(t, dict):
                errs.append(f"a task of {ascii(m.get('id'))[:40]} must be an object")
            elif not re.fullmatch(TASK_ID, str(t.get("id", ""))):
                errs.append(f"task id {ascii(t.get('id'))[:40]} must look like T<n>")
    return errs


# ---- plan-level keys ----


def suite_errs(plan: dict[str, Any]) -> list[str]:
    """The time limit of a suite and the milestones it runs at. A light plan is asked this too."""
    tests, errs = plan.get("tests"), []
    suites = tests.get("suites") if isinstance(tests, dict) else None
    ids = [m.get("id") for m in plan.get("milestones") or [] if isinstance(m, dict)]
    for i, e in enumerate(suites if isinstance(suites, list) else []):
        w = f"tests.suites[{i}]"
        if not isinstance(e, dict):
            continue
        if "timeout" in e and not _whole(e["timeout"], 60, MAX_SUITE_TIMEOUT):
            errs.append(f"{w} timeout must be whole seconds from 60 to {MAX_SUITE_TIMEOUT}")
        if "milestones" in e and not _strs(e["milestones"]):
            errs.append(f"{w} milestones must be a list of milestone ids")
        elif unknown := [x for x in e.get("milestones", []) if x not in ids]:
            errs.append(f"{w} milestones: not in this plan: {', '.join(unknown)}")
    return errs


def _tests_errs(tests: Any) -> list[str]:
    """`tests`: no command may switch parallelism off (the project isolates its own suites)."""
    if not isinstance(tests, dict):
        return ["tests must be an object with related, unit, triggers and suites"]
    errs = [
        f"tests has unknown key {k}"
        for k in sorted(set(tests) - {"related", "unit", "triggers", "suites"})
    ]
    cmds: list[tuple[str, str]] = []
    for key, token in (("related", "{files}"), ("unit", "{tests}")):
        if key in tests:
            if not _filled(tests[key]) or token not in tests[key]:
                errs.append(f"tests.{key} must be a command containing {token}")
            else:
                cmds.append((key, tests[key]))
    for key, need in (("triggers", ("run", "why")), ("suites", ("name", "cmd"))):
        v = tests.get(key, [])
        if not isinstance(v, list):
            errs.append(f"tests.{key} must be a list")
            continue
        for i, e in enumerate(v):
            w = f"tests.{key}[{i}]"
            if not isinstance(e, dict):
                errs.append(f"{w} must be an object")
                continue
            errs += [f"{w} needs a non-empty {k}" for k in need if not _filled(e.get(k))]
            if key == "triggers" and not (_strs(e.get("paths")) and e["paths"]):
                errs.append(f"{w} needs paths: a non-empty list of globs")
            if key == "suites" and "lock" in e and not isinstance(e["lock"], bool):
                errs.append(f"{w} lock must be true or false")
            cmds += [(f"{w}.{k}", e[k]) for k in ("run", "cmd") if _filled(e.get(k))]
    return errs + [
        f"{w} switches parallelism off ({SERIAL.search(c).group(0)}): remove the flag, the project isolates its own suites"  # type: ignore[union-attr]
        for w, c in cmds if SERIAL.search(c)
    ]  # fmt: skip


def _checks_errs(c: Any, plan: dict[str, Any]) -> list[str]:
    """`checks` (complexity ceiling only goes down; dependency rules), each with the suite that runs it."""
    if not isinstance(c, dict) or not c or set(c) - {"complexity", "dependency_rules"}:
        return ["checks must be {complexity?, dependency_rules?} with at least one"]
    errs: list[str] = []
    if "complexity" in c:
        x = c["complexity"]
        if not (
            isinstance(x, dict)
            and set(x) <= {"tool", "max", "metric", "was"}
            and _filled(x.get("tool"))
        ):
            errs.append(
                "checks.complexity must be {tool, max, metric?, was?} with a non-empty tool"
            )
        else:
            metric = x.get("metric", "cyclomatic")
            if metric not in CHECK_DEFAULT:
                errs.append("checks.complexity metric must be cyclomatic or crap")
            elif not _whole(x.get("max"), 1) or ("was" in x and not _whole(x["was"], 1)):
                errs.append("checks.complexity max (and was) must be a whole number of 1 or more")
            elif x["max"] > (ceiling := x.get("was", CHECK_DEFAULT[metric])):
                errs.append(
                    f"checks.complexity max {x['max']} is above {ceiling}: a threshold only goes down, never up"
                )
    if "dependency_rules" in c:
        rules = c["dependency_rules"]

        def ok(g: Any) -> bool:
            return _filled(g) and not g.startswith("/") and ".." not in g.split("/")

        if not (isinstance(rules, list) and rules):
            errs.append(
                "checks.dependency_rules must be a non-empty list of {from, may_not_import, why?}"
            )
        else:
            for i, r in enumerate(rules):
                if not (
                    isinstance(r, dict)
                    and set(r) <= {"from", "may_not_import", "why"}
                    and ok(r.get("from"))
                    and ok(r.get("may_not_import"))
                ):
                    errs.append(
                        f"checks.dependency_rules[{i}] must be {{from, may_not_import, why?}} with relative path globs"
                    )
                elif r["from"] == r["may_not_import"]:
                    errs.append(
                        f"checks.dependency_rules[{i}] forbids a module from importing itself"
                    )
    tests: dict[str, Any] = plan["tests"] if isinstance(plan.get("tests"), dict) else {}
    suites = [x.get("name") for x in tests.get("suites", []) if isinstance(x, dict)]
    errs += [
        f"checks.{k} needs a suite named {name} in tests.suites: the gate runs it"
        for k, name in (("complexity", "check-complexity"), ("dependency_rules", "check-deps"))
        if k in c and name not in suites
    ]
    return errs


def _preflight_errs(plan: dict[str, Any]) -> list[str]:
    if "preflight" not in plan:
        return []
    pf = plan["preflight"]
    if not isinstance(pf, list):
        return ["preflight must be a list of non-empty strings"]
    errs: list[str] = []
    for i, e in enumerate(pf):
        if isinstance(e, str):
            if not e.strip():
                errs.append(f"preflight entry {i} is empty")
        elif isinstance(e, dict) and set(e) <= {"cmd", "neededBy"} and _filled(e.get("cmd")):
            nb = e.get("neededBy", ["build"])
            if not (
                _strs(nb) and nb and all(re.fullmatch(TASK_ID, x) or x in NEEDED_BY for x in nb)
            ):
                errs.append(
                    f"preflight[{i}] neededBy must be a list of task ids (T<n>), verify, release or build"
                )
        else:
            errs.append(
                f"preflight entry {i} must be a non-empty string or {{cmd, neededBy}} with a cmd"
            )
    return errs


def _production_errs(plan: dict[str, Any]) -> list[str]:
    """`production` is {patterns, env}; no setup, check, test, preflight or UX/hardener command may
    match a production pattern (a run never deploys, migrates or deletes in production)."""
    errs: list[str] = []
    pats = list(PROD_PATTERNS)
    if "production" in plan:
        pr = plan["production"]
        if not (
            isinstance(pr, dict)
            and set(pr) <= {"patterns", "env"}
            and all(_strs(pr.get(k, [])) for k in ("patterns", "env"))
        ):
            errs.append("production must be {patterns: [regexes], env: [variable names]}")
        else:
            for x in pr.get("patterns", []):
                try:
                    re.compile(x)
                    pats.append(x)
                except re.error as e:
                    errs.append(f"production pattern {x} is not a valid regex: {e}")
    tests: dict[str, Any] = plan["tests"] if isinstance(plan.get("tests"), dict) else {}
    cmds: list[tuple[str, Any]] = [("setup", setup_command(plan))]
    cmds += [
        (f"{m['id']}/{t.get('id')} {k}", t.get(k))
        for m in plan["milestones"]
        for t in m.get("tasks") or []
        for k in ("setup", "check")
    ]
    cmds += [("tests.related", tests.get("related")), ("tests.unit", tests.get("unit"))]
    cmds += [
        (f"tests.{k}[{i}]", e.get(f))
        for k, f in (("triggers", "run"), ("suites", "cmd"))
        for i, e in enumerate(tests.get(k) or [])
        if isinstance(e, dict)
    ]
    cmds += [
        (f"preflight[{i}]", e if isinstance(e, str) else e.get("cmd"))
        for i, e in enumerate(plan.get("preflight") or [])
        if isinstance(e, (str, dict))
    ]
    cmds += [
        (f"{k}[{i}]", c)
        for k in ("uxCommands", "hardenerCommands")
        if _strs(plan.get(k, []))
        for i, c in enumerate(plan.get(k, []))
    ]
    for w, c in cmds:
        hit = next((m for p in pats if isinstance(c, str) and (m := re.search(p, c, re.I))), None)
        if hit:
            errs.append(
                f"{w} runs a production act ({hit.group(0)}): a run never deploys, migrates or deletes in production"
            )
    return errs


def _keys_errs(plan: dict[str, Any]) -> list[str]:
    errs: list[str] = []
    if plan.get("merge", "auto") not in ("auto", "owner"):
        errs.append('merge must be "auto" or "owner"')
    if "integration" in plan:
        integ = plan["integration"]
        if (
            not isinstance(integ, str)
            or not re.fullmatch(r"[A-Za-z0-9._/-]+", integ)
            or integ == plan.get("base")
        ):
            errs.append("integration must be a branch name different from base")
    errs += release_type.errors(plan)
    if "tests" in plan:
        errs += _tests_errs(plan["tests"]) + suite_errs(plan)
    if "allowTestEdits" in plan:
        errs.append("move allowTestEdits into the task that edits them")
    errs += [
        f"{k} must be a non-empty string"
        for k in ("base", "hold", "setup", "releaseBranch", "shipUnverified")
        if k in plan and not _filled(plan[k])
    ]
    errs += [
        f"{k} must be a list of non-empty strings"
        for k in ("uxCommands", "hardenerCommands", "protected")
        if k in plan and not (_strs(plan[k]) and all(x.strip() for x in plan[k]))
    ]
    if "adrs" in plan:
        a = plan["adrs"]
        if not (
            _strs(a)
            and all(re.fullmatch(r"docs/adr/\d{4}-[a-z0-9]+(-[a-z0-9]+)*\.md", x) for x in a)
        ):
            errs.append(
                "adrs must be a list of paths like docs/adr/0007-use-a-queue.md (4-digit number, lowercase slug)"
            )
        elif len(set(a)) != len(a):
            errs.append("adrs lists a path twice")
    errs += _preflight_errs(plan)
    if "continueOnOpen" in plan and not isinstance(plan["continueOnOpen"], bool):
        errs.append("continueOnOpen must be true or false")
    if "spend" in plan and plan["spend"] not in ("none", "release-pr"):
        errs.append('spend must be "none" or "release-pr"')
    if "baselines" in plan:
        b = plan["baselines"]
        if not (
            isinstance(b, dict)
            and all(
                _filled(p) and v in ("lower-is-better", "higher-is-better") for p, v in b.items()
            )
        ):
            errs.append('baselines must map a path to "lower-is-better" or "higher-is-better"')
    if "checks" in plan:
        errs += _checks_errs(plan["checks"], plan)
    if "knownRed" in plan:
        errs += known_red_errors(plan["knownRed"])
    return errs + _production_errs(plan)


def _ready_errs(plan: dict[str, Any]) -> tuple[list[str], str]:
    """The first milestone is detailed; a hold or `merge: owner` needs `integration`. Also the
    PLAN-NEXT line: later milestones without tasks. They may only trail the plan (the run does the
    detailed ones, then parks and asks for them to be detailed); a gap in the middle is refused."""
    ms = plan["milestones"]
    errs: list[str] = []
    if ms and not ms[0].get("tasks") and not plan.get("continueOnOpen"):
        errs.append(
            f"{ms[0]['id']} has no tasks: nothing is ready, detail it in plan.md and get the plan revision approved first"
        )
    if ms and plan.get("hold") and not plan.get("integration"):
        errs.append(
            f"a hold with no `integration` leaves {ms[0]['id']} unmerged and the next milestone nothing to build on. Set `integration` or drop the hold"
        )
    if ms and plan.get("merge") == "owner" and not plan.get("integration"):
        errs.append(
            "`merge: owner` with no `integration`: the owner merges each milestone before the next can start. Set `integration`"
        )
    n = next((i for i, m in enumerate(ms) if not m.get("tasks")), len(ms))
    if after := next((m["id"] for m in ms[n:] if m.get("tasks")), None):
        errs.append(
            f"{ms[n]['id']} has no tasks but {after} after it has: milestones without tasks may "
            f"only be the last ones. Detail {ms[n]['id']} or move it behind {after}"
        )
    ready, todo = ms[:n], [str(m["id"]) for m in ms[n:] if not m.get("tasks")]
    nxt = (
        f"PLAN-NEXT {todo[0]}: {', '.join(todo)} without tasks; the run does {ready[0]['id']}..{ready[-1]['id']}, then parks"
        if ready and todo
        else ""
    )
    return errs, nxt


# ---- design.md ----


def _design_modules(text: str) -> tuple[dict[str, list[str]], list[str]]:
    """({module id: [path globs]}, [duplicate ids]): a module is `### mod-<id>: title` with a
    `- paths:` line (globs in backticks or comma separated)."""
    mods: dict[str, list[str]] = {}
    dups: list[str] = []
    cur: str | None = None
    for ln in text.splitlines():
        if re.match(r"#{1,6}\s", ln):
            m = MODULE_HEAD.match(ln)
            cur = m.group(1) if m else None
            if cur in mods:
                dups.append(cur)
            if cur:
                mods.setdefault(cur, [])
        elif cur and (m := re.match(r"\s*[-*]\s*paths\s*:\s*(.*)$", ln, re.I)):
            mods[cur] += TICKED.findall(m.group(1)) or [
                g.strip() for g in m.group(1).split(",") if g.strip()
            ]
    return mods, dups


def _glob_re(g: str) -> re.Pattern[str]:  # `*` in a segment, `**/` any directories, `**` anything
    out, i = "", 0
    while i < len(g):
        if g.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif g.startswith("**", i):
            out, i = out + ".*", i + 2
        else:
            out += "[^/]*" if g[i] == "*" else "[^/]" if g[i] == "?" else re.escape(g[i])
            i += 1
    return re.compile(out)


def _design_errs(plan: dict[str, Any], text: str | None, repo: Repo, notes: list[str]) -> list[str]:
    """design.md: the eight sections filled, every module with `paths`, every `Existing code
    reused` path real, every task `module` defined. A change approved without one has none (note)."""
    if text is None:
        notes.append(
            "missing design.md next to the plan: a medium or large change writes the design note first"
        )
        return []
    errs: list[str] = []
    secs: dict[str, str] = {}
    cur = None
    for ln in text.splitlines():
        if re.match(r"##\s+\S", ln):
            cur = ln[2:].strip().lower()
            secs[cur] = ""
        elif cur is not None:
            secs[cur] += ln + "\n"
    for want in DESIGN_SECTIONS:
        body = next((b for h, b in secs.items() if h.startswith(want.lower())), None)
        if body is None:
            errs.append(f"design.md has no `## {want}` section")
        elif not body.strip():
            errs.append(f"design.md `## {want}` is empty: write what applies, or say none and why")
    mods, dups = _design_modules(text)
    errs += [f"design.md defines module {m} twice" for m in dups]
    if not mods:
        errs.append(
            "design.md defines no module: add `### mod-<id>: <title>` with a `- paths:` line under Modules and boundaries"
        )
    errs += [f"design.md module {m} has no `- paths:` globs" for m, g in mods.items() if not g]
    reused = next((b for h, b in secs.items() if h.startswith("existing code reused")), "")
    tree = repo.files()
    errs += [
        f"design.md Existing code reused names {p}, which does not exist in the repo"
        for p in dict.fromkeys(TICKED.findall(reused))
        if "/" in p
        and not any(
            f == p.rstrip("/") or f.startswith(p.rstrip("/") + "/") or fnmatch.fnmatch(f, p)
            for f in tree
        )
    ]
    globs = [_glob_re(g + "**" if g.endswith("/") else g) for gs in mods.values() for g in gs]
    for m in plan["milestones"]:
        for t in m.get("tasks") or []:
            at, named = f"{m['id']}/{t.get('id')}", t.get("module")
            if named is None:
                notes.append(f'{at} names no module: add "module": "mod-<id>" from design.md')
            elif not (isinstance(named, str) or _strs(named)):
                errs.append(f"{at} module must be a module id or a list of them")
            else:
                errs += [
                    f"{at} names module {x}, which design.md does not define"
                    for x in ([named] if isinstance(named, str) else named)
                    if x not in mods
                ]
            notes += [
                f"{at} file {f} falls in no module of design.md: widen a module's paths or move the file"
                for f in t.get("files") or []
                if isinstance(f, str)
                and not any(g.fullmatch(f + "x" if f.endswith("/") else f) for g in globs)
            ]
    return errs


# ---- entry point ----


def read_plan_block(text: str) -> dict[str, Any]:
    m = BLOCK.search(text)
    if m is None:
        raise ValueError("no json factory block")
    block = json.loads(m.group(1))
    if not isinstance(block, dict) or not isinstance(block.get("milestones"), list):
        raise ValueError("the json factory block needs a `milestones` list")
    return block


def check_plan(repo: Path, plan_rel: str, sha: str, order: bool = True) -> PlanResult:
    """Run the kept checks on the plan, delta.md, intent.md and design.md of commit `sha`.
    `order=False`: a run already exists, so its start order is shown and not judged."""
    res = PlanResult()
    git = Repo(repo, sha)
    text = git.show(plan_rel)
    if text is None:
        res.errors.append(f"{plan_rel} is not in commit {sha}")
        return res
    try:
        plan = read_plan_block(text)
    except ValueError as e:
        res.errors.append(str(e))
        return res
    res.errors = _id_errs(plan)
    if res.errors:
        return res
    folder = plan_rel.rsplit("/", 1)[0] if "/" in plan_rel else ""

    def sibling(name: str) -> str | None:
        return git.show(f"{folder}/{name}" if folder else name)

    delta = sibling("delta.md")
    struct, res.tasks = _structure_errs(plan)
    ready, res.next_line = _ready_errs(plan)
    res.milestones = len(plan["milestones"])
    errs = [*struct, *_keys_errs(plan), *ready, *_trace_errs(plan, sibling("intent.md"), delta)]
    sane = not errs  # the plan reads, so its start order can be judged next to its other faults
    if delta is not None:
        errs += _req_files_errs(plan, _delta_entries(delta))
        errs += _app_wide_errs(plan, _delta_entries(delta))
    errs += _design_errs(plan, sibling("design.md"), git, res.notes)
    errs += _grant_errs(plan, git)
    reach_errs, reach_notes = _reach(plan, git, folder)
    errs += reach_errs
    res.notes += reach_notes + _baseline_notes(plan, git)
    res.notes += _scenario_notes(plan, repo, folder.rsplit("/", 1)[-1])
    if "setup" not in plan:  # `factory plan` refuses this; an approved hand-written plan only warns
        res.notes.append(NO_SETUP)
    ms = [m for m in plan["milestones"] if m.get("tasks")]
    collapsed = _collapsed(plan, repo) if sane and ms else True
    if sane and ms and not collapsed:  # one session starts nothing side by side
        res.notes += _parallel_notes(plan, repo)
    if not errs:
        res.notes += _model_notes(plan, repo)
        res.notes += _destination_notes(delta or "", folder.rsplit("/", 1)[-1], repo)
        if ms:
            res.order = _order_line(plan, ms, repo, collapsed)
            if order and not collapsed:
                before = _ancestors(plan, ms)
                errs += _layer_errs(ms, before) + _uses_errs(ms, before, text, git)
    res.errors = errs
    return res
