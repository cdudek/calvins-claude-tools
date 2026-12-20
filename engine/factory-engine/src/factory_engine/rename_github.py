"""`factory rename-issues --github OWNER/REPO`: the naming repair with no local checkout.

The runs are read from the issues themselves. A run issue is titled `<date>-<slug>[-rN]`, a
milestone issue `<date>-<slug>[-rN] M<n>[a-z]` (sub-milestones such as `M2c` included); question
and follow-up issues carry the run in their hidden marker; the milestone's plan heading comes
from the plan file at the commit its body names. Everything is read with `gh`; with `dry_run`
nothing is written.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from factory_engine import naming
from factory_engine.stepkit.kit import Shell
from factory_engine.trackers import Tracker, TrackerError

SLUG = r"\d{4}-\d{2}-\d{2}-[A-Za-z0-9][A-Za-z0-9-]*"
_RUN_TITLE = re.compile(rf"^({SLUG})$")
_MS_TITLE = re.compile(rf"^({SLUG}) (M\d+[a-z]*)$")
_QUESTION = re.compile(r"<!-- factory:question run=(\S+) id=(\S+)")
_FOLLOWUP = re.compile(r"<!-- factory:followup run=(\S+)")
_PLAN = re.compile(r"Plan `([^`]+)`, approved at `([0-9a-f]{7,40})`")
_MS_BODY = re.compile(r"^(M\d+[a-z]*) \(", re.M)
_PLAN_SLUG = re.compile(rf"changes/({SLUG})/plan\.md")


def _classify(i: dict[str, Any]) -> tuple[str, str, str] | None:
    """(kind, slug, extra) of an issue the factory made, else None. The body decides when it can
    (a title already renamed still has its body); the old title decides otherwise."""
    title, body = str(i["title"]), str(i.get("body") or "")
    if m := _QUESTION.search(body):
        return "question", m.group(1), m.group(2)
    if m := _FOLLOWUP.search(body):
        return "followup", m.group(1), ""
    plan = _PLAN_SLUG.search(body)
    if plan and (ms := _MS_BODY.search(body)):
        return "milestone", plan.group(1), ms.group(1)
    if plan and "## Milestones" in body:
        return "run", plan.group(1), ""
    if m := _MS_TITLE.match(title):
        return "milestone", m.group(1), m.group(2)
    if m := _RUN_TITLE.match(title):
        return "run", m.group(1), ""
    labels = {str(x["name"]) for x in i.get("labels") or []}
    if title.startswith("Add a check:") and "factory" in labels:
        return "check", "", ""
    return None


def _plan_text(shell: Shell, repo: str, issues: list[dict[str, Any]], slug: str) -> str:
    """A run's plan.md at the commit its milestone issues name ('' when it was never pushed)."""
    for i in issues:
        m = _PLAN.search(str(i.get("body") or ""))
        if m and slug in m.group(1):
            api = f"repos/{repo}/contents/{m.group(1)}?ref={m.group(2)}"
            rc, out = shell.run(["gh", "api", "-H", "Accept: application/vnd.github.raw", api])
            return out if rc == 0 else ""
    return ""


def rename(
    repo: str, tracker: Tracker, shell: Shell, dry_run: bool = False,
    out: Callable[[str], Any] = print,
) -> list[tuple[str, str, str]]:  # fmt: skip
    """(issue number, old title, new title) for every factory issue of `repo` that is not in the
    convention yet; with `dry_run=False` also renames it and adds the change and type labels."""
    rc, text = shell.run(["gh", "issue", "list", "-R", repo, "--state", "all", "--limit", "5000",
                          "--json", "number,title,body,labels"])  # fmt: skip
    if rc != 0:
        raise TrackerError(f"gh issue list failed: {text.strip()[-200:]}")
    issues = sorted(json.loads(text), key=lambda i: int(i["number"]))
    found = [(i, c) for i in issues if (c := _classify(i)) is not None]
    plans: dict[str, str] = {}
    asked: dict[str, int] = {}  # run -> questions numbered so far, in issue order
    seen_followups: dict[str, int] = {}
    short = repo.split("/")[-1]
    done: list[tuple[str, str, str]] = []
    for i, (kind, slug, extra) in found:
        num, old = str(i["number"]), str(i["title"])
        if kind == "check":
            new = naming.check_title(short, old.removeprefix("Add a check:").strip())
            have = True
        else:
            if kind == "milestone" and slug not in plans:
                plans[slug] = _plan_text(shell, repo, issues, slug)
            subject = naming.subject_of(old)
            if kind == "run":
                new = naming.run_title(slug)
            elif kind == "milestone":
                head = naming.headings(plans[slug]).get(extra, "")
                ids = re.findall(
                    r"T\d+[a-z]*", str(i.get("body") or "").split("\n")[0].split("tasks", 1)[-1]
                )
                subject = naming.milestone_subject(
                    head, ids, naming.task_titles(plans[slug]), str(i.get("body") or "")
                )
                new = naming.milestone_title(slug, extra, subject)
            elif kind == "question":
                asked[slug] = asked.get(slug, 0) + 1
                new = naming.question_title(slug, asked[slug], subject)
            else:
                seen_followups[slug] = seen_followups.get(slug, 0) + 1
                what = subject.split(": ", 1)[1] if subject.startswith("Follow-up") else subject
                new = naming.followup_title(slug, what, seen_followups[slug])
            labels = {str(x["name"]) for x in i.get("labels") or []}
            have = {naming.label(slug), naming.TYPES[kind][1]} <= labels
        if new != old:
            done.append((num, old, new))
        if dry_run or (new == old and have):
            continue
        try:
            if new != old:
                tracker.set_title(num, new)
            if kind != "check":
                naming.tag(tracker, num, slug, kind)
        except TrackerError as e:
            out(f"{num}: {e}")
    return done
