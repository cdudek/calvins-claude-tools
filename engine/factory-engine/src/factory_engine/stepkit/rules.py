"""The `rules` step: the plan assigns rules, never the reviewer (port-1x.md section 9).

A task carries `rules`: a list of `{"source": "path#anchor", "rule": "<quoted words>"}` or the
string `"none: <reason>"`. A plan that lacks them gets them here, before any milestone: an agent
reads the standards manifest and assigns the applicable quoted rules per task, code checks every
quote against the approved commit, and the result lives in the run record, never in plan.md. The
engine merges it into the task view the builder and the review are handed (`merge`).
"""

from __future__ import annotations

import json
import subprocess
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from factory_engine.context import FACTORY_EMAIL, FACTORY_NAME
from factory_engine.guards import scenarios
from factory_engine.integrity import in_files
from factory_engine.plancheck import (
    BLOCK,
    Repo,
    _flat,
    check_plan,
    has_agent_files,
    is_code_task,
    rule_errs,
)
from factory_engine.profiles import PROTECTED
from factory_engine.stepkit import standards
from factory_engine.stepkit.kit import Kit, inputs

Assigned = dict[str, Any]  # "M1/T1" -> the task's rules


def _repo(doc: dict[str, Any], kit: Kit) -> Repo:
    approved = str((inputs(doc).get("change") or {}).get("approved") or "") or "HEAD"
    return Repo(kit.cwd, approved)


def tasks_of(milestones: Any) -> list[tuple[str, dict[str, Any]]]:
    return [(f"{m['id']}/{t['id']}", t) for m in milestones or [] for t in m.get("tasks") or []]


def lacking(milestones: Any, repo: Repo) -> list[tuple[str, dict[str, Any]]]:
    """The code tasks without rules of their own, in a repo that documents rules at all."""
    if not has_agent_files(repo):
        return []
    return [(at, t) for at, t in tasks_of(milestones) if is_code_task(t) and "rules" not in t]


def prepare(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """Every code task already has rules (or the repo documents none): no agent visit."""
    todo = lacking(inputs(doc).get("milestones"), _repo(doc, kit))
    if not todo:  # the conflicts the plan flow found are carried on: the release PR lists them
        kept = [c for c in inputs(doc).get("conflicts") or [] if isinstance(c, dict)]
        return {"skip": True, "output": {"tasks": [], "skipped": True, "conflicts": kept},
                "outcome": "skipped", "log": "every code task already has rules"}  # fmt: skip
    files = sorted({f for _, t in todo for f in t.get("files") or [] if isinstance(f, str)})
    view = [{**t, "task": at} for at, t in todo]
    log = f"{len(todo)} tasks need rules: {', '.join(at for at, _ in todo)}"
    return {"output": {"inputs": {"tasks": view, "standards": standards.manifest(kit.cwd, files)}},
            "log": log}  # fmt: skip


def evaluate(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """The same source and quote check as plancheck; a bad quote or a missing task asks again."""
    out = doc.get("output") or {}
    if out.get("skipped"):
        found = out.get("conflicts") or []
        return {"outcome": "skipped", "log": "every code task already has rules",
                "items": [{"reason": conflict_line(c), "conflict": c} for c in found]}  # fmt: skip
    repo = _repo(doc, kit)
    milestones = inputs(doc).get("milestones")
    known = {at for at, _ in tasks_of(milestones)}
    given = {
        str(a.get("task")): a.get("rules") for a in out.get("tasks") or [] if isinstance(a, dict)
    }
    errs = [f"{at} has no rules: assign quoted rules or \"none: <reason>\""
            for at, _ in lacking(milestones, repo) if at not in given]  # fmt: skip
    errs += [f"{at} is not a task of the plan" for at in given if at not in known]
    for at, rules in given.items():
        if at in known:
            errs += rule_errs(at, rules, repo)
    errs += conflict_errs(out.get("conflicts"), known, repo, inputs(doc))
    if errs:
        return {"outcome": "refused", "retry": True, "log": "\n".join(errs)}
    found = out.get("conflicts") or []
    note = f"rules for {len(given)} tasks, {len(found)} conflicts"
    if inputs(doc).get("write") and (bad := write_into_plan(kit.cwd, inputs(doc), given, found)):
        return {"outcome": "refused", "retry": True, "log": bad}
    return {"outcome": "ready", "log": note,
            "items": [{"reason": conflict_line(c), "conflict": c} for c in found]}  # fmt: skip


def write_into_plan(
    cwd: Path, ins: dict[str, Any], given: dict[str, Any], conflicts: list[Any]
) -> str:
    """The plan flow: the assigned rules go into the plan's json block and are committed on the
    plan branch, so the owner approves a plan that carries them and GO has no rules step to run.
    The conflicts go with them (`ruleConflicts`): GO hands them on, so the release PR still lists
    them and a conflict's granted files still reach their task. A task keeps its own rules.
    Returns why the written plan fails the plan checks (the commit is undone then), else ""."""
    slug = str((ins.get("change") or {}).get("slug") or "")
    rel = f"changes/{slug}/plan.md"
    text = (cwd / rel).read_text()
    found = BLOCK.search(text)
    if found is None:
        return f"{rel} has no json factory block"
    block = json.loads(found.group(1))
    if conflicts:
        block["ruleConflicts"] = conflicts
    for m in block["milestones"]:
        for t in m.get("tasks") or []:
            if "rules" not in t and f"{m['id']}/{t['id']}" in given:
                t["rules"] = given[f"{m['id']}/{t['id']}"]
    head, tail = text[: found.start(1)], text[found.end(1) :]
    body = json.dumps(block, indent=2) + "\n"  # the block's last line ends before the fence
    (cwd / rel).write_text(head + body + tail)

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        ident = ["-c", f"user.name={FACTORY_NAME}", "-c", f"user.email={FACTORY_EMAIL}"]
        argv = ["git", *ident, "-C", str(cwd), *args]
        return subprocess.run(argv, capture_output=True, text=True)

    parent = git("rev-parse", "HEAD").stdout.strip()
    git("add", "--", rel)
    made = git("commit", "-q", "-m", f"plan({slug}): rules assigned")
    if made.returncode != 0:
        return f"cannot commit the rules: {made.stderr.strip()}"
    errs = check_plan(cwd, rel, git("rev-parse", "HEAD").stdout.strip()).errors
    if errs:
        git("reset", "-q", "--hard", parent)
        return "\n".join(f"PLAN FAIL {e}" for e in errs)
    return ""


CHANGE_DOCS = ("plan.md", "design.md", "delta.md")
WHOLE_CHANGE = "change"  # a conflict that belongs to no one task
FIELDS = ("task", "source", "rule", "plan", "why")


def bad_file(path: Any, protected: Any = ()) -> str:
    """Why a conflict's `files` entry cannot be granted to a task, "" when it can: an exact,
    repo-relative path that is not protected, not a glob and not a holdout path."""
    if not isinstance(path, str) or not path.strip() or path.startswith("/"):
        return "must be a repo-relative path"
    if ".." in path.split("/") or any(ch in path for ch in "*?[") or path.endswith("/"):
        return "must be one exact path without `..` or a glob"
    if any(fnmatchcase(path, g) for g in (*PROTECTED, *protected) if isinstance(g, str)):
        return "is protected: only the owner edits it"
    return "is a holdout path" if scenarios.mentions(path) else ""


def conflict_errs(conflicts: Any, known: set[str], repo: Repo, ins: dict[str, Any]) -> list[str]:
    """A rule the approved plan contradicts is reported, never dropped: both quotes must be real.
    The `rule` is in its source at the approved commit, the `plan` text in the change's plan.md,
    design.md or delta.md, so an invented conflict is refused like an invented rule."""
    if not conflicts:
        return []
    slug = str((ins.get("change") or {}).get("slug") or "")
    docs = _flat(" ".join(repo.show(f"changes/{slug}/{n}") or "" for n in CHANGE_DOCS))
    errs: list[str] = []
    for c in conflicts if isinstance(conflicts, list) else [None]:
        if not (isinstance(c, dict) and all(str(c.get(k) or "").strip() for k in FIELDS)):
            errs.append(f"conflict {str(c)[:60]} needs a non-empty {', '.join(FIELDS)}")
            continue
        if c.get("files") is not None and not isinstance(c["files"], list):
            errs.append("conflict `files` must be a list of repo paths")
        for f in c["files"] if isinstance(c.get("files"), list) else []:
            if why := bad_file(f):
                errs.append(f"conflict file {str(f)[:60]} {why}")
        if c["task"] not in known | {WHOLE_CHANGE}:
            errs.append(f'conflict task {c["task"]} is not a task of the plan or "{WHOLE_CHANGE}"')
        path = str(c["source"]).split("#", 1)[0]
        text = repo.show(path) if path and not path.startswith("/") and ".." not in path else None
        if text is None or _flat(str(c["rule"])) not in _flat(text):
            errs.append(f'conflict rule "{str(c["rule"])[:60]}" is not quoted from {path}')
        if _flat(str(c["plan"])) not in docs:
            errs.append(f'conflict plan text "{str(c["plan"])[:60]}" is not in the change\'s '
                        f"{', '.join(CHANGE_DOCS)}")  # fmt: skip
    return errs


def conflict_line(c: dict[str, Any]) -> str:
    """The open item, and the release PR line."""
    line = (f'plan contradicts repo rule: "{c["rule"]}" ({c["source"]}) vs plan "{c["plan"]}" '
            f"[{c['task']}]: {c['why']}")  # fmt: skip
    if c.get("grantedTo") and c.get("files"):
        line += f"; granted {', '.join(c['files'])} to {c['grantedTo']}"
    if c.get("notGranted"):
        line += f"; not granted: {'; '.join(c['notGranted'])}"
    return line


def _grants(
    milestones: list[dict[str, Any]], conflicts: Any, protected: Any
) -> list[tuple[dict[str, Any], str, list[str], list[str]]]:
    """Per conflict: (conflict, the task its files go to ("M1/T1", or for a `change` conflict the
    first code task of the first milestone), the files granted, "<file> <why>" for each refused).
    A file is refused when it is invalid or protected, when any task of any milestone owns it (an
    exact path, a folder or a glob), when an earlier conflict took it, or when the conflict's rule
    text does not name it (its path or basename)."""
    tasks = tasks_of(milestones)
    taken: set[str] = set()
    out = []
    for c in conflicts or []:
        if not isinstance(c, dict) or not isinstance(c.get("files"), list):
            continue
        at = str(c.get("task"))
        if at == WHOLE_CHANGE:
            at = next((a for a, t in tasks_of(milestones[:1]) if is_code_task(t)), "")
        ok, no = [], []
        for f in c["files"]:
            why = bad_file(f, protected)
            if not why and any(in_files(f, list(t.get("files") or [])) for _, t in tasks):
                why = "is owned by a task of the plan"
            elif not why and f in taken:
                why = "was granted by an earlier conflict"
            elif not why and Path(f).name not in str(c.get("rule") or ""):
                why = "is not named by the rule"
            if why or at not in {a for a, _ in tasks}:
                no.append(f"{f} {why or 'has no task to go to'}")
            else:
                ok.append(f)
                taken.add(f)
        out.append((c, at, ok, no))
    return out


def annotate(milestones: list[dict[str, Any]], conflicts: Any, protected: Any = ()) -> list[Any]:
    """The conflicts with `files` cut to the granted ones, `grantedTo` and `notGranted` set: what
    the release PR body shows."""
    by = {id(c): (at, ok, no) for c, at, ok, no in _grants(milestones, conflicts, protected)}
    out = []
    for c in conflicts or []:
        at, ok, no = by.get(id(c), ("", [], []))
        extra = {"notGranted": no} if no else {}
        out.append({**c, "files": ok, **({"grantedTo": at} if ok else {}), **extra} if by else c)
    return out


def merge(
    milestones: list[dict[str, Any]], assigned: Any, protected: Any = ()
) -> list[dict[str, Any]]:
    """The milestones with the assigned rules on the tasks that carry none (a plan's own win), and
    each conflict's `files` added to the files of the task it names: the grant integrity honours."""
    grants: dict[str, list[str]] = {}
    for _, at, ok, _ in _grants(milestones, (assigned or {}).get("conflicts"), protected):
        grants.setdefault(at, []).extend(ok)
    by = {
        str(a["task"]): a["rules"]
        for a in (assigned or {}).get("tasks") or []
        if isinstance(a, dict) and "rules" in a and "task" in a
    }
    return [
        {**m, "tasks": [_with_grants(m, t, by, grants) for t in m.get("tasks") or []]}
        if "tasks" in m else m
        for m in milestones
    ]  # fmt: skip


def _with_grants(
    m: dict[str, Any], t: dict[str, Any], by: dict[str, Any], grants: dict[str, list[str]]
) -> dict[str, Any]:
    at = f"{m['id']}/{t['id']}"
    if "rules" not in t and at in by:
        t = {**t, "rules": by[at]}
    more = [f for f in grants.get(at, []) if f not in (t.get("files") or [])]
    return {**t, "files": [*(t.get("files") or []), *more]} if more else t


def flat_rules(milestones: Any, dropped: set[str] | None = None) -> list[dict[str, str]]:
    """Every distinct `{source, rule}` of the tasks in the diff, `none:` tasks give nothing."""
    seen: dict[tuple[str, str], dict[str, str]] = {}
    for at, t in tasks_of(milestones):
        if at in (dropped or set()) or not isinstance(t.get("rules"), list):
            continue
        for r in t["rules"]:
            if isinstance(r, dict) and r.get("source") and r.get("rule"):
                seen.setdefault(key(r), {"source": str(r["source"]), "rule": str(r["rule"])})
    return list(seen.values())


def key(r: dict[str, Any]) -> tuple[str, str]:
    return str(r.get("source", "")).strip(), " ".join(str(r.get("rule", "")).split())
