"""Issue titles, the change label and the body header: one builder for every tracker and writer.

A change is named by its slug without the date prefix and without the `-rN` suffix
(`2026-12-19-nymphes-editor-v1-r3` is "Nymphes editor v1", run 3; no suffix is run 1). Every issue
of a change says so in its title, carries the `change:<name>` label and opens with a header line
that links the run issue. Check issues are repo-level: `[repo] [Check] subject`, no number (a
sequence needs a tracker read and races between concurrent filers; the issue id is the handle).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from typing import Any, Final

from factory_engine.trackers import Tracker, TrackerError

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}-")
_RUN = re.compile(r"-r(\d+)$")
_HEADING = re.compile(r"^#{2,4}\s+(M\d+[a-z]*)\s+(.+?)\s*$", re.M)
_TAGS = re.compile(r"^(\[[^\]]*\](?: - |:? ?))+")


def change_key(slug: str) -> str:
    """`nymphes-editor-v1`: the slug without its date prefix and its `-rN` suffix."""
    return _RUN.sub("", _DATE.sub("", slug))


def change_name(slug: str) -> str:
    """`Nymphes editor v1`."""
    words = change_key(slug).replace("-", " ").strip()
    return words[:1].upper() + words[1:]


def run_no(slug: str) -> int:
    m = _RUN.search(slug)
    return int(m.group(1)) if m else 1


def label(slug: str) -> str:
    return f"change:{change_key(slug)}"


def label_description(slug: str) -> str:
    return f"Every issue of the change {change_name(slug)}, across its runs"


GENERIC: Final = frozenset({"editor", "app", "tool", "tools", "project", "service", "feature",
                            "change", "new", "the", "a", "of"})  # fmt: skip
SUBJECT_MAX: Final = 50
_VERSION = re.compile(r"v\d+(\.\d+)*")


def project_tag(slug: str, plan: Mapping[str, Any] | None = None) -> str:
    """The short tag in brackets, the same on every issue of a change across its runs:
    `nymphes-editor-v1` -> `Nymphes v1`. Up to two meaningful words (generic ones such as
    "editor" go) plus a version token. `issueTag:` in the plan's change (or the plan itself)
    overrides it; a slug with nothing meaningful left keeps its whole humanised name."""
    given = ((plan or {}).get("change") or {}).get("issueTag") or (plan or {}).get("issueTag")
    if given:
        return str(given).strip()
    words = change_key(slug).split("-")
    version = [w for w in words if _VERSION.fullmatch(w)][-1:]
    named = [w for w in words if not _VERSION.fullmatch(w) and w.lower() not in GENERIC]
    if not named:
        return change_name(slug)
    if len(named) > 2 and not version:  # nothing marks which words matter: keep them all
        return change_name(slug)
    first = " ".join(named[:2])
    return " ".join([first[:1].upper() + first[1:], *version])


TYPES: Final = {
    "run": ("Run", "factory:run", "The run issue of a factory change"),
    "milestone": ("Milestone", "factory:milestone", "A milestone issue of a factory run"),
    "question": ("Question", "factory:question", "A question the factory asks the owner"),
    "followup": ("Follow-up", "factory:followup", "Work a release left open, for a next change"),
}  # fmt: skip


def _clip(text: str, limit: int = SUBJECT_MAX) -> str:
    """Cut at a word boundary, no trailing punctuation (only when something was cut)."""
    if len(text) <= limit:
        return text
    head = text[:limit]
    if text[limit:].strip(" ?!.") and text[limit] != " " and " " in head:
        head = head.rsplit(" ", 1)[0]
    return head.rstrip(" ,;:.-–—?!")


def _title(word: str, slug: str, plan: Mapping[str, Any] | None, number: str, subject: str) -> str:
    tags = f"[{project_tag(slug, plan)}] - [{word}] - [R{run_no(slug)}{number}]"
    return f"{tags} - {_clip(subject)}" if subject else tags


def run_title(slug: str, plan: Mapping[str, Any] | None = None) -> str:
    return _title("Run", slug, plan, "", change_name(slug))


PR_TITLE_MAX: Final = 72


def pr_title(
    slug: str, kind: str, breaking: bool = False, plan: Mapping[str, Any] | None = None,
    tail: str = "",
) -> str:  # fmt: skip
    """A Conventional Commit title for a PR the factory opens (the squash commit is the PR title,
    and semantic-release reads it): `feat: Nymphes editor v1, run 3`, `feat!: ...` when breaking.
    At most 72 characters: a name that does not fit gives way to the project tag, then is cut."""
    head = f"{kind}{'!' * breaking}: "
    run = f", run {run_no(slug)}{tail}"
    room = PR_TITLE_MAX - len(head) - len(run)
    name = change_name(slug)
    if len(name) > room:
        name = project_tag(slug, plan)
    return f"{head}{_clip(name, room)}{run}"


def milestone_text(heading: str) -> str:
    """`### M8 backend: settings, Check connection` -> `Settings, Check connection`: the area word
    and its colon go; a heading without a colon is kept whole. At most 50 characters."""
    head, colon, rest = heading.partition(":")
    text = rest.strip() if colon and rest.strip() else heading.strip()
    return _clip(text[:1].upper() + text[1:])


def headings(plan_text: str) -> dict[str, str]:
    """{milestone id: the subject made of its `### M<n> ...` heading in plan.md}."""
    return {m.group(1): milestone_text(m.group(2)) for m in _HEADING.finditer(plan_text)}


_TASK = re.compile(r"^- \*\*(T\d+[a-z]*):\*\*\s*(.+)$", re.M)
_BODY_LINE = re.compile(r"^M\d+[a-z]* \(([^)]*)\): (.*?)(?:; tasks .*)?$")


def task_titles(plan_text: str) -> dict[str, str]:
    """{task id: its first sentence} from the plan's `- **T22:** ...` lines, a leading path
    (`src/ui/`:) dropped."""
    out = {}
    for tid, text in _TASK.findall(plan_text):
        text = re.sub(r"^`[^`]*`:?\s*", "", text).replace("`", "")
        out[tid] = text.split(". ")[0].strip()
    return out


def body_sentence(body: str) -> str:
    """The first sentence of an issue body: for a milestone issue `M1a (backend): covers req-1;
    tasks T1` it is `Backend: covers req-1`."""
    for line in body.split("\n"):
        line = line.strip()
        if not line or line.startswith(("<!--", "**Change:**", "#")):
            continue
        if m := _BODY_LINE.match(line):
            text = f"{m.group(1)}: {m.group(2)}"
        else:
            text = line.split(". ")[0]
        return text[:1].upper() + text[1:]
    return ""


def milestone_subject(heading: str, task_ids: list[str], titles: dict[str, str], body: str) -> str:
    """The plan heading, else the milestone's task titles, else the first sentence of its issue
    body, else nothing."""
    if heading:
        return heading
    named = [titles[t] for t in task_ids if titles.get(t)]
    if named:
        text = "; ".join(named)
        return _clip(text[:1].upper() + text[1:])
    return _clip(body_sentence(body))


def milestone_title(
    slug: str, mid: str, text: str = "", plan: Mapping[str, Any] | None = None
) -> str:
    return _title("Milestone", slug, plan, f"-{mid}", text)


def question_title(slug: str, n: int, text: str, plan: Mapping[str, Any] | None = None) -> str:
    """`n` is the question's place in its run (see `question_numbers`); the readable id
    (`stop-28`) is in the body's header line."""
    return _title("Question", slug, plan, f"-Q{n}", text)


def question_numbers(
    questions: list[dict[str, Any]], batch: Collection[str] = (), run_issue: str = ""
) -> dict[str, int]:
    """{question id: 1..n} in the order the questions were raised (their `at`, then their id), over
    the ones already posted as an issue of their own (not a comment on the run issue) and the
    `batch` about to be. The live posting and the repair both
    call this with the run's question records, so they agree."""
    asked = [
        q
        for q in questions
        if q["id"] in batch or (q.get("posted") and q.get("issue") and str(q["issue"]) != run_issue)
    ]
    asked.sort(key=lambda q: (float(q.get("at") or 0), str(q["id"])))
    return {q["id"]: n for n, q in enumerate(asked, start=1)}


def followup_title(slug: str, what: str, n: int = 1, plan: Mapping[str, Any] | None = None) -> str:
    return _title("Follow-up", slug, plan, f"-F{n}", what)


def followup_no(rec: Any) -> int:
    """The next follow-up number of this run: the ones it has filed, plus one."""
    filed = bool(rec.issue.get("followup")) + sum(1 for q in rec.questions if q.get("followup"))
    return filed + 1


def subject_of(title: str) -> str:
    """The subject of a title: its leading `[tag]` groups, in any separator style, removed."""
    return _TAGS.sub("", title, count=1).strip()


def check_title(repo_name: str, what: str) -> str:
    """`[repo] - [Check] - <what>`, no number: a sequence needs a read of the tracker and races."""
    return f"[{repo_name}] - [Check] - {_clip(what)}"


def is_check(title: str) -> bool:
    return title.startswith("Add a check:") or " - [Check]" in title or " [Check] " in title


def header(slug: str, run_issue: str, note: str = "") -> str:
    """The first line of a body: which change and run, and the run issue (`#8` links on GitHub)."""
    ref = f"#{run_issue}" if run_issue.isdigit() else run_issue
    line = f"**Change:** {change_name(slug)} · run {run_no(slug)}"
    line = f"{line} · run issue {ref}" if run_issue else line  # the run issue itself has none
    return f"{line} · {note}" if note else line


def with_header(body: str, slug: str, run_issue: str, note: str = "") -> str:
    """`body` with the header as its first visible line (a hidden marker line stays first: a
    reader of replies finds its question by it)."""
    if not slug:
        return body
    lines = body.split("\n")
    at = 1 if lines and lines[0].startswith("<!--") else 0
    return "\n".join([*lines[:at], header(slug, run_issue, note), "", *lines[at:]])


def tag(tracker: Tracker, issue_id: str, slug: str, kind: str = "") -> None:
    """Put the change label and the type label (`kind`: run, milestone, question, followup) on an
    issue. A failure never stops a run: the repair adds them later."""
    if not slug:
        return
    labels = [(label(slug), label_description(slug))]
    if kind:
        labels.append(TYPES[kind][1:])
    for name, why in labels:
        try:
            tracker.add_label(issue_id, name, why)
        except TrackerError:
            pass
