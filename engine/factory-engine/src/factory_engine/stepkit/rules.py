"""The `rules` step: the plan assigns rules, never the reviewer (port-1x.md section 9).

A task carries `rules`: a list of `{"source": "path#anchor", "rule": "<quoted words>"}` or the
string `"none: <reason>"`. A plan that lacks them gets them here, before any milestone: an agent
reads the standards manifest and assigns the applicable quoted rules per task, code checks every
quote against the approved commit, and the result lives in the run record, never in plan.md. The
engine merges it into the task view the builder and the review are handed (`merge`).
"""

from __future__ import annotations

from typing import Any

from factory_engine.plancheck import Repo, _flat, has_agent_files, is_code_task, rule_errs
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
    if not todo:
        return {"skip": True, "output": {"tasks": [], "skipped": True}, "outcome": "skipped",
                "log": "every code task already has rules"}  # fmt: skip
    files = sorted({f for _, t in todo for f in t.get("files") or [] if isinstance(f, str)})
    view = [{**t, "task": at} for at, t in todo]
    log = f"{len(todo)} tasks need rules: {', '.join(at for at, _ in todo)}"
    return {"output": {"inputs": {"tasks": view, "standards": standards.manifest(kit.cwd, files)}},
            "log": log}  # fmt: skip


def evaluate(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """The same source and quote check as plancheck; a bad quote or a missing task asks again."""
    out = doc.get("output") or {}
    if out.get("skipped"):
        return {"outcome": "skipped", "log": "every code task already has rules"}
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
    return {"outcome": "ready", "log": f"rules for {len(given)} tasks, {len(found)} conflicts",
            "items": [{"reason": conflict_line(c), "conflict": c} for c in found]}  # fmt: skip


CHANGE_DOCS = ("plan.md", "design.md", "delta.md")
WHOLE_CHANGE = "change"  # a conflict that belongs to no one task
FIELDS = ("task", "source", "rule", "plan", "why")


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
    return (f'plan contradicts repo rule: "{c["rule"]}" ({c["source"]}) vs plan "{c["plan"]}" '
            f"[{c['task']}]: {c['why']}")  # fmt: skip


def merge(milestones: list[dict[str, Any]], assigned: Any) -> list[dict[str, Any]]:
    """The milestones with the assigned rules on the tasks that carry none (a plan's own win)."""
    by = {
        str(a["task"]): a["rules"]
        for a in (assigned or {}).get("tasks") or []
        if isinstance(a, dict) and "rules" in a and "task" in a
    }
    return [
        {**m, "tasks": [
            {**t, "rules": by[f"{m['id']}/{t['id']}"]}
            if "rules" not in t and f"{m['id']}/{t['id']}" in by else t
            for t in m.get("tasks") or []
        ]} if "tasks" in m else m
        for m in milestones
    ]  # fmt: skip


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
