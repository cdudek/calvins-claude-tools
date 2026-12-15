"""The `plan` step: an issue becomes a change folder, ready for the owner's one approval (L9).

An agent reads the issue and the repo and returns the four documents as text, plus the holdout
scenarios and the questions it may not decide. It never writes a file: a read-only role cannot
(the plan, intent, delta and design paths are protected for every writing role too), and the
scenarios must not reach the repo. Code does the rest here, in the eval:

* questions left open end the step `questions`; nothing is written or committed
* the documents are written to `changes/<slug>/` and committed on the plan branch, then the
  native plan checks run on that commit; a failure undoes the commit and the agent is asked again
* every requirement has a scenario, every scenario names a milestone
* only then are the scenarios written, to the holdout store outside the repo
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from factory_engine import holdouts
from factory_engine.context import FACTORY_EMAIL, FACTORY_NAME
from factory_engine.plancheck import NO_SETUP, Repo, check_plan, read_plan_block
from factory_engine.profiles import architecture_file
from factory_engine.stepkit import design as design_step
from factory_engine.stepkit import standards
from factory_engine.stepkit.adr import adr_file_problems, write_index
from factory_engine.stepkit.kit import Kit, inputs

FILES = {"intent": "intent.md", "delta": "delta.md", "design": "design.md", "plan": "plan.md"}
DECISIONS = "decisions.md"  # the decision log: every question code decided, shown in the release PR
# The closed list (owner rule): only these categories of question go to a person.
OWNER_CATEGORIES = frozenset(
    {"money", "production-release", "secret", "security-risk", "data-deletion", "scope"}
)
REQUIRED = ("intent", "delta", "plan")  # design.md is optional: a bug or small plan has none
BLOCK = re.compile(r"^```json factory\s*\n(.*?)\n```", re.S | re.M)
_REQ = re.compile(r"\breq-(\d+)\b")


def next_requirement(root: Path) -> int:
    """The next free requirement number: requirement ids are unique across specs and changes."""
    top = 0
    for base in ("specs", "changes"):
        for f in (root / base).rglob("*.md"):
            nums = _REQ.findall(f.read_text(errors="replace"))
            top = max([top, *map(int, nums)])
    return top + 1


def prepare(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """What the agent is handed besides the issue: the standards manifest, found by code."""
    paths = standards.manifest(kit.cwd, [])
    return {
        "output": {"inputs": {"standards": paths, "nextRequirement": next_requirement(kit.cwd)}},
        "log": f"{len(paths)} standards files",
    }


# ---- eval ----


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    ident = ["-c", f"user.name={FACTORY_NAME}", "-c", f"user.email={FACTORY_EMAIL}"]
    return subprocess.run(["git", *ident, "-C", str(cwd), *args], capture_output=True, text=True)


def _refused(errs: list[str]) -> dict[str, Any]:
    return {"outcome": "refused", "retry": True, "log": "\n".join(errs)}


def with_base(plan_text: str, base: str, tier: str = "", work_type: str = "") -> str:
    """The plan with its json block's `base` set to the branch the command ran on (the agent
    cannot know which branch holds the app, code does) and the tier intake recorded."""
    found = BLOCK.search(plan_text)
    if not (base or tier or work_type) or found is None:
        return plan_text
    try:
        block = json.loads(found.group(1))
    except ValueError:
        return plan_text  # plancheck refuses it with the real reason
    if base:
        block["base"] = base
    if tier:
        block["tier"] = tier
    if work_type:  # set by code: a migration is never auto-merged (`noAutoMerge` at GO)
        block["workType"] = work_type
    return plan_text[: found.start(1)] + json.dumps(block, indent=2) + plan_text[found.end(1) :]


def adr_errs(path: str, text: str) -> list[str]:
    """An ADR the planner returns: a `docs/adr/NNNN-<slug>.md` file that is a valid record."""
    if not re.fullmatch(r"docs/adr/\d{4}-[a-z0-9-]+\.md", path):
        return [f"adrs: {path!r} is not docs/adr/NNNN-<slug>.md"]
    return adr_file_problems(path, text)


def question_line(q: Any) -> str:
    if not isinstance(q, dict):
        return str(q)
    readings = "; ".join(str(r) for r in q.get("readings") or [])
    pick = f" Would pick: {q['pick']}" if q.get("pick") else ""
    return f"{q.get('question', '')} Readings: {readings}.{pick}"


def decide(questions: list[Any]) -> tuple[list[Any], list[str]]:
    """(the questions only a person may answer, the decisions code takes). A question outside the
    closed list is decided: its pick, or the first reading when it has none."""
    owner: list[Any] = []
    decided: list[str] = []
    for q in questions:
        if isinstance(q, dict) and q.get("category") in OWNER_CATEGORIES:
            owner.append(q)
            continue
        q = q if isinstance(q, dict) else {"question": str(q)}
        readings = [str(r) for r in q.get("readings") or [] if str(r).strip()]
        pick = str(q.get("pick") or "").strip() or (readings[0] if readings else "")
        decided.append(f"{q.get('question', '')} -> {pick or 'the simplest reading'}")
    return owner, decided


def scenario_errs(scenarios: Any, block: dict[str, Any]) -> list[str]:
    """Each scenario names a milestone and the requirements it proves; each requirement has one."""
    if not isinstance(scenarios, list):
        return ["scenarios must be a list"]
    reqs = {str(r) for r in block.get("requirements") or []}
    milestones = {str(m.get("id")) for m in block["milestones"]}
    covered: set[str] = set()
    errs: list[str] = []
    for n, s in enumerate(scenarios, 1):
        at = f"scenario {n}"
        if not (isinstance(s, dict) and str(s.get("text") or "").strip()):
            errs.append(f"{at} needs a text")
            continue
        if s.get("milestone") not in milestones:
            errs.append(f"{at} names milestone {s.get('milestone')!r}, which the plan lacks")
        covers = s.get("covers")
        if not (isinstance(covers, list) and covers and all(isinstance(c, str) for c in covers)):
            errs.append(f"{at} must cover at least one requirement")
            continue
        errs += [f"{at} covers {c}, which is no requirement of the plan" for c in covers
                 if c not in reqs]  # fmt: skip
        covered |= set(covers)
    return errs + [f"requirement {r} has no scenario: write one that covers it"
                   for r in sorted(reqs - covered)]  # fmt: skip


def state_errs(ux: str | None, scenarios: Any) -> list[str]:
    """Every state of the design's UX table is in some scenario's text: the hidden checks cover
    the states the owner approved."""
    texts = " ".join(str(s.get("text") or "") for s in scenarios if isinstance(s, dict)).lower()
    names = dict.fromkeys(str(r["state"]) for r in design_step.ux_states(ux or ""))
    return [f"no scenario shows the design state `{n}`: write one that does" for n in names
            if n.lower() not in texts]  # fmt: skip


def check(cwd: Path, slug: str, sha: str, out: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(errors, notes) of the committed folder: plancheck first, then what only a plan from an
    issue needs."""
    rel = f"changes/{slug}/plan.md"
    res = check_plan(cwd, rel, sha)
    errs = [f"PLAN FAIL {e}" for e in res.errors]
    if res.next_line:  # GO runs every milestone, so each needs its tasks
        errs.append(f"{res.next_line}\nevery milestone needs its tasks: detail them all")
    if errs:
        return errs, res.notes
    repo = Repo(cwd, sha)
    block = read_plan_block(repo.show(rel) or "")
    errs = scenario_errs(out.get("scenarios"), block)
    errs += state_errs(repo.show(f"changes/{slug}/ux.md"), out.get("scenarios") or [])
    if "setup" not in block:
        errs.append(f"PLAN FAIL {NO_SETUP}")
    return errs, [n for n in res.notes if n != NO_SETUP]


def write_scenarios(cwd: Path, slug: str, scenarios: list[dict[str, Any]]) -> Path:
    """The holdout store only, never the repo. The folder is replaced whole: its digest covers
    every file in it."""
    dest = holdouts.store_dir(cwd, slug)
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    for n, s in enumerate(scenarios, 1):
        head = f"milestone: {s['milestone']}\ncovers: {', '.join(s['covers'])}\n"
        (dest / f"scenario-{n}.md").write_text(f"{head}\n{str(s['text']).strip()}\n")
    return dest


def evaluate(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    out = doc.get("output") or {}
    slug = str(inputs(doc).get("slug") or "")
    owner, decisions = decide(out.get("questions") or [])
    if owner:
        lines = [question_line(q) for q in owner]
        log = f"{len(lines)} open question(s):\n" + "\n".join(f"- {ln}" for ln in lines)
        return {"outcome": "questions", "items": [{"reason": ln} for ln in lines], "log": log}
    docs = dict(out.get("documents") or {})
    if docs.get("plan"):
        docs["plan"] = with_base(
            str(docs["plan"]),
            str(inputs(doc).get("base") or ""),
            str(inputs(doc).get("tier") or ""),
            str(inputs(doc).get("workType") or ""),
        )
    if empty := [k for k in REQUIRED if not str(docs.get(k) or "").strip()]:
        return _refused([f"documents.{k} is empty: write the whole file" for k in empty])
    designed = dict(inputs(doc).get("design") or {})  # the design step's documents, checked already
    adrs = {str(a.get("path")): str(a.get("text") or "")
            for a in [*(out.get("adrs") or []), *(designed.get("adrs") or [])]
            if isinstance(a, dict)}  # fmt: skip
    if bad := [e for p, t in adrs.items() for e in adr_errs(p, t)]:
        return _refused(bad)

    cwd = kit.cwd
    folder = cwd / "changes" / slug
    parent = _git(cwd, "rev-parse", "HEAD").stdout.strip()
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    for key, name in FILES.items():
        if str(docs.get(key) or "").strip():
            (folder / name).write_text(str(docs[key]).rstrip() + "\n")
    for key, name in design_step.FILES.items():  # the design: the change folder, nowhere else
        if text := str((designed.get("documents") or {}).get(key) or "").strip():
            (folder / name).write_text(text + "\n")
    if arch := str((designed.get("documents") or {}).get("architecture") or "").strip():
        where = architecture_file(lambda *a: _git(cwd, *a).stdout, "HEAD") or "ARCHITECTURE.md"
        (cwd / where).write_text(arch + "\n")
    if decisions:
        (folder / DECISIONS).write_text(
            "# Decisions\n\n" + "\n".join(f"- {d}" for d in decisions) + "\n"
        )
    for rel, text in adrs.items():  # the decisions the plan lists, written with the plan
        (cwd / rel).parent.mkdir(parents=True, exist_ok=True)
        (cwd / rel).write_text(text.rstrip() + "\n")
    if adrs:
        write_index(cwd)  # docs/adr/README.md, regenerated in the same commit
    touched = [*(["docs/adr"] if adrs else []), *([where] if arch else [])]
    _git(cwd, "add", "-A", "--", f"changes/{slug}", *touched)
    made = _git(cwd, "commit", "-q", "-m", f"plan({slug}): derived from the issue")
    if made.returncode != 0:
        return _refused([f"cannot commit the change folder: {made.stderr.strip()}"])
    sha = _git(cwd, "rev-parse", "HEAD").stdout.strip()
    errs, notes = check(cwd, slug, sha, out)
    if errs:  # undo the commit; the agent starts again from the same base
        _git(cwd, "reset", "-q", "--hard", parent)
        _git(cwd, "clean", "-fdq", "--", f"changes/{slug}")
        return _refused(errs)
    write_scenarios(cwd, slug, out["scenarios"])
    n = len(out["scenarios"])
    rel = f"changes/{slug}/plan.md"
    block = read_plan_block(Repo(cwd, sha).show(rel) or "")
    carried = {**out, "decisions": decisions,
               "change": {"slug": slug, "approved": sha, "planPath": rel},
               "milestones": block["milestones"]}  # fmt: skip
    return {"outcome": "ready", "output": carried, "log": "\n".join(
        [f"plan {slug} committed at {sha[:12]}, {n} scenario(s) in the holdout store", *notes]
    )}  # fmt: skip
