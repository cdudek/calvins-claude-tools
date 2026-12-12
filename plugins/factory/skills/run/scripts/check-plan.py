#!/usr/bin/env python3
"""Usage: check-plan.py <plan.md> [--all] [--approved <sha> [--owner <sha>]]
With --all the first milestone must have tasks (--all runs the ready prefix: the milestones in plan order up to the first one without tasks),
and a plan with a `hold` must have `integration` (what goal-brief.py --all needs). With --all, when later milestones have no tasks yet, it prints one more line
after PLAN OK: `PLAN-NEXT <first untasked id>: <untasked ids> without tasks; --all runs <first ready>..<last ready>`.
With --approved plan.md through its json block, delta.md, intent.md and standing.md (the owner's standing approval, optional) must equal revision <sha> (only the text after the block may differ).
With --owner <owner sha> too, <sha> is a self-approved revision of the coordinator (a decided question): it must descend from the owner's commit, delta.md, intent.md, standing.md and the text before the json block must be unchanged, and the json block may differ only in the whitelist keys: a task's `files`, `allowTestEdits`, `testChanges` and a milestone's `mayTouch`. Each addition is a DECIDED entry (`why` starts with `DECIDED`) whose `req` is in the task's (milestone's) `covers`: `testChanges` entries, and `decided` entries `{file | mayTouch, req, why}` for added `files` and `mayTouch` globs. An added `allowTestEdits` path needs a `testChanges` entry for its file. No decided path may be protected (PROTECTED_GLOBS plus the plan's `protected`). Every other key, `spend`, `continueOnOpen`, `production`, `protected`, `baselines` and `ownerActions` among them, is protected by construction.
New plan keys: `checks` ({complexity: {tool, max, metric?, was?}, dependency_rules: [{from, may_not_import, why?}]}, protected, optional; max only at or below `was`, else 10 cyclomatic / 6 CRAP), `continueOnOpen` (bool), `spend` (none | release-pr), `production` ({patterns, env}), `protected` (globs), `baselines` ({path: lower-is-better | higher-is-better}), `ownerActions` (strings), 2.0 engine keys `uxCommands` and `hardenerCommands` (lists of command strings), `releaseBranch` (string), `adrs` (list of `docs/adr/NNNN-<slug>.md` paths) and a milestone's `ui` (bool); `preflight` entries are strings or {cmd, neededBy} (neededBy: task ids, verify, release, build). A task `setup`, the plan `setup`, `tests` and `preflight` commands that match a production pattern (PROD_PATTERNS, plus `production.patterns`) are refused. Old `<spec>/R<n>` / `[I<n>]` ids are a `PLAN NOTE`, not a failure. Every `PLAN FAIL` is followed by a `NEXT: DECIDE|OPEN|RETRY|FIX ...` line.
Notes (`PLAN NOTE`, never a failure): an existing test file (under test/, tests/, __tests__/, e2e/, or named *.test.* / *.spec.*) that references a task's file (its path or basename, `git grep` over tracked files) and is in no task's `files` or `allowTestEdits`. E2e flow specs often have no such link, so the note cannot catch every test that asserts old behaviour.
check-plan.py <plan.md> --revises [<ref>...] fails a plan that drops what a run recorded on those refs (default: the local integration ref and every milestone branch of the change): GAP-FIX and DECIDED progress-log lines,
DECIDED json entries, fixes.md tasks. `--carry [<ref>...]` writes them back (idempotent); goal-brief.py runs the check whenever an owner approval revises a plan a run already worked on.
A requirement whose delta line names a backticked file path that no task's `files` or `allowTestEdits` and no milestone's `mayTouch` covers is a `PLAN FAIL` (a `PLAN NOTE` with --approved): its gap fix could not own the file.
Validates the first fenced block with info string `json factory`, delta.md and intent.md next to it
(intent ids are list items `- outcome-1: ...` / `- constraint-1: ...`; every delta requirement line `- req-<n>: ...` cites one as `[outcome-1]`).
Old ids (`I1`, `C1`, `<spec>/R<n>`) fail with a one-line rewrite hint. In the plan (through its json block) and in intent.md,
an id written in prose must sit in parentheses after at least two words: `guests see their items (req-12)` (the 8-word cap in SKILL.md is guidance, not checked).
A task's prose bullet that names an effort or model must match the task's json, and every backticked path its `Owns`, `Edits`, `Creates`
or `Adds` sentences name must be in the task's `files` or `allowTestEdits`. A prose sentence that renames or removes an existing test needs a non-empty `testChanges` on the task. A milestone's optional `mayTouch` is a non-empty list of narrow
relative path globs; its optional `gapRounds` is a whole number 1 to 5 (default 3); its optional `securityRounds` is a whole number 1 to 3
(default 1). A milestone with `guards` needs a one-sentence `rule` (who may read or change the guarded data) and exactly one task with
`"ruleTest": true` (the test of that rule across every read path, built before the other tasks).
A task's optional `testChanges` lists the existing test blocks it may rename (`{"file", "block", "to", "why"}`) or remove (`{"file", "block", "remove": true, "why"}`); `file` must be in its `allowTestEdits` and `why` non-empty.
The plan's optional `tests` is `{related, triggers, suites}` (see plan-standard.md): `related` a command with `{files}`, `triggers` a list of `{paths, run, why}`,
`suites` a list of `{name, cmd, lock?}`; no command may switch parallelism off (`--runInBand`, `-j1`, `--maxWorkers=1` ...).
A milestone's `decision4` is undo, repair, migrate or answer, and `decision` carries the record that level needs (repair: chose, over, why, tiesUs; migrate: two options {option, tiesUs} or one plus
`constraint`, affected, who; answer: facts {fact, basis}, open, decider, no recommendation). A milestone with tasks and no `decision4` is a `PLAN FAIL`, a `PLAN NOTE` with --approved.
If the repo root has `boundary-map.yaml`, a milestone's `decision4` may not be below the highest floor (undo < repair < migrate < answer) its tasks' `files` and `allowTestEdits` match.
A plan without `kind` (a medium or large change) needs `design.md` next to it (references/design-template.md): the eight `## ` sections filled, modules as `### mod-<id>` headings each with a `- paths:` glob list, every `Existing code reused` path real,
every task `module` (a module id or a list) defined by it, and every task `files` entry inside some module's paths. A task with no `module` is a `PLAN NOTE`. With --approved a missing design.md and a file outside every module are `PLAN NOTE`s, and a design.md approved earlier must not change.
Prints `PLAN OK <n> milestones <m> tasks` (exit 0) or one `PLAN FAIL <reason>` per problem (exit 1).
"""
import copy
import fnmatch
import glob
import json
import os
import re
import subprocess
import sys

LAYERS = ["components", "layouts", "backend", "screens", "rest"]
SLUG = r"\d{4}-\d{2}-\d{2}-[a-z0-9]+(-[a-z0-9]+)*"
REQ_ID = r"req-\d+"
OLD_REQ = r"[a-z0-9]+(-[a-z0-9]+)*/R\d+"
OLD_CITE = r"\[[IC]\d+\]"
MIGRATE = "rewrite it as req-<n>, outcome-<n> or constraint-<n> by hand"
# Built-in protected paths (bash `case` / fnmatch globs, `*` crosses `/`): a change opens an item, it is never self-approved. test-integrity.sh reads this list too.
PROTECTED_GLOBS = ["specs/*", "changes/*/delta.md", "changes/*/intent.md", "changes/*/design.md", "changes/*/plan.md", ".github/*", ".factory/*"] + [
    p for b in ("vitest.config.*", "vite.config.*", "jest.config.*", "playwright.config.*", "eslint.config.*", ".eslintrc*", "biome.json*", "knip.*", ".oxlintrc*",
                "tsconfig*.json", "pytest.ini", "pyproject.toml", "conftest.py", "setup.cfg", "tox.ini") for p in (b, "*/" + b)]
# Built-in production commands (case-insensitive regexes): never part of an autonomous run.
PROD_PATTERNS = [r"--prod(?:uction)?\b", r"\bgcloud\s+run\s+deploy\b", r"\bterraform\s+apply\b", r"\bkubectl\s+apply\b", r"\bprisma\s+migrate\s+deploy\b",
                 r"\bsupabase\s+db\s+push\b", r"\bfly\s+deploy\b", r"\bDROP\s+DATABASE\b", r"\bDATABASE_URL=\S*prod"]
NEEDED_BY = ("verify", "release", "build")
ID_WORD = r"\b(?:req|adr|outcome|constraint|scenario|journey|board|deferred|finding)-\d+\b"


def read_next(plan_path, name):
    """Text of <name> next to the plan, or None when it does not exist."""
    path = os.path.join(os.path.dirname(os.path.abspath(plan_path)), name)
    return open(path, encoding="utf-8").read() if os.path.exists(path) else None


def delta_entries(delta):
    """[(requirement id, line)] listed under an ADDED, MODIFIED or REMOVED heading (any level) or its deeper sub-headings;
    a heading at the same or a higher level closes the section."""
    out, listed, level = [], False, 0
    for line in delta.splitlines():
        h = re.match(r"(#+)\s*(\w*)", line)
        if h and not (listed and len(h.group(1)) > level):
            listed, level = h.group(2) in ("ADDED", "MODIFIED", "REMOVED"), len(h.group(1))
        m = re.match(r"\s*-\s*(" + REQ_ID + "|" + OLD_REQ + r")\s*:", line)
        if m and listed:
            out.append((m.group(1), line))
    return out


def intent_ids(intent):
    """Ids intent.md defines, as list items `- outcome-1: ...` or `- constraint-1: ...`."""
    return set(re.findall(r"^\s*-\s*((?:outcome|constraint)-\d+)\s*:", intent, re.M))


def prose_errs(text, name):
    """Every id in prose sits in parentheses after at least two words. Exempt: fenced code, headings, citation brackets, list items that define the id."""
    errs, fenced = [], False
    for n, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        if fenced or line.startswith("#") or re.match(r"\s*-\s*" + ID_WORD + r"\s*:", line):
            continue
        line = re.sub(r"\[(?:outcome|constraint)-\d+\]", "", line)
        for m in re.finditer(ID_WORD, line):
            depth, start = 0, None
            for i in range(m.start() - 1, -1, -1):  # the nearest unclosed "(" before the id
                if line[i] == ")":
                    depth += 1
                elif line[i] == "(":
                    if depth == 0:
                        start = i
                        break
                    depth -= 1
            if start is None or len(re.findall(r"[^\s()]+", line[:start])) < 2:
                errs.append(f"{name}:{n} bare id {m.group(0)}: say what it does first, then the id in parentheses, like `guests see their items ({m.group(0)})`")
    return errs


TEST_NOUN = r"(?:tests?\b(?!\s+(?:helpers?|utils?|fixtures?|data|files?|db|database|setup|harness|runners?|config|commands?))|(?:it|describe)\()"
# a sentence that plans to rename or remove an existing test: verb then test noun ("renames six test titles"), or noun then passive ("the test is removed")
TEST_CHANGE = re.compile(r"\b(?:renam|remov|delet|drop)\w*\b(?:\s+\S+){0,6}?\s+`?" + TEST_NOUN + r"|" + TEST_NOUN + r"[^.;]*?\b(?:is|are|be|was|were)\s+(?:renamed|removed|deleted|dropped)\b", re.I)
TEST_CHANGE_OFF = re.compile(r"\b(?:no|not|never|without|none|nothing|skip\w*|xit|flak\w*)\b|n't", re.I)  # negated, or only a skip/flaky marker


def test_change_sentences(line):
    """Sentences of a task's prose line that plan to rename or remove an existing test."""
    line = re.sub(r"\S*(?:/|\.\w)\S*", " ", line)  # paths and file names (`test/tooling/x.ts`, `a.test.ts`) are not test blocks
    return [x for x in re.split(r"(?<=[.!?;])\s+", line) if TEST_CHANGE.search(x) and not TEST_CHANGE_OFF.search(x)]


OWN_SENTENCE = re.compile(r"\b(?:Owns|Edits|Creates|Adds)\b[^.]*(?:\.(?=\S)[^.]*)*", re.S)  # a sentence: dots inside paths do not end it
PATH = re.compile(r"`([^`\s]+/[^`\s]*)`")


def task_prose_errs(text, plan):
    """A task's prose bullet (starts with its id, like `**T3 ... (high effort).**`) must not name another effort or model than the task's json
    (no json effort counts as high, no json model as sonnet), and every backticked path in its Owns/Edits/Creates/Adds sentences must be one of
    the task's `files` or `allowTestEdits`: the scripts check the json, so a path named only in prose fails `finish`, after the build.
    A prose sentence that renames or removes an existing test needs a non-empty `testChanges` in the json: the test-integrity gate refuses the change mid-run otherwise."""
    errs = []
    for m in plan.get("milestones", []):
        for t in m.get("tasks", []):
            tid = str(t.get("id"))
            for line in text.splitlines():
                if not re.match(r"\s*[-*]\s*\**" + re.escape(tid) + r"\b", line):
                    continue
                for word, found, want in (("effort", re.findall(r"\b(low|medium|high) effort\b", line), t.get("effort", "high")),
                                          ("model", re.findall(r"\b(haiku|sonnet|opus)\b", line), t.get("model", "sonnet"))):
                    if found and found[0] != want:
                        errs.append(f"{m.get('id')}/{tid} prose says {word} {found[0]} but the json block says {want}: make them agree")
                if not t.get("testChanges"):
                    errs += [f"{m.get('id')}/{tid} prose plans to rename or remove an existing test (\"{x.strip()[:160]}\") but the task has no testChanges: "
                             "add entries {file, block, to, why} or {file, block, remove: true, why} (file in allowTestEdits), or reword if no existing test changes"
                             for x in test_change_sentences(line)]
                owned = set(t.get("files", [])) | set(t.get("allowTestEdits", []))
                for sentence in OWN_SENTENCE.findall(line):
                    errs += [f"{m.get('id')}/{tid} prose names `{p}` but the task's files and allowTestEdits do not: add it to the json block"
                             for p in PATH.findall(sentence) if p not in owned]
    return errs


def open_questions(intent):
    """The lines of intent.md's `## Open questions` section; `None.` (with or without a note) is empty."""
    m = re.search(r"^## Open questions[ \t]*\n(.*?)(?=^## |\Z)", intent, re.S | re.M)
    body = m.group(1).strip() if m else ""
    if re.fullmatch(r"none\.?(\s*\(.*\))?", body, re.I | re.S):
        return []
    return [ln.strip() for ln in body.splitlines() if ln.strip()]


def intent_errs(plan_path, delta_lines_by_id):
    """intent.md must exist; every delta requirement cites an intent id it defines; no open question anywhere."""
    intent, delta = read_next(plan_path, "intent.md"), read_next(plan_path, "delta.md")
    errs = []
    if intent is None:
        errs.append("missing intent.md next to the plan")
    known = intent_ids(intent or "")
    if intent is not None and not known:
        old = re.search(r"^\s*-\s*[IC]\d+\s*:", intent, re.M)
        errs.append("intent.md defines no ids: list them as `- outcome-1: ...` and `- constraint-1: ...`"
                    + (f" (old `- I1:` form found: {MIGRATE})" if old else ""))
    for rid, line in sorted(delta_lines_by_id.items()):
        cited = re.findall(r"\[((?:outcome|constraint)-\d+)\]", line)
        if not re.fullmatch(REQ_ID, rid):
            errs.append(f"delta requirement {rid} uses the old <spec>/R<n> id: {MIGRATE}")
        if re.search(OLD_CITE, line):
            errs.append(f"requirement {rid} in delta.md cites an old [I<n>] or [C<n>] id: {MIGRATE}")
        elif not cited:
            errs.append(f"requirement {rid} in delta.md cites no [outcome-<n>] or [constraint-<n>] from intent.md")
        elif intent is not None:
            errs += [f"requirement {rid} in delta.md cites {c}, which intent.md does not define" for c in cited if c not in known]
    if intent is not None:
        errs += prose_errs(intent, "intent.md")
        errs += [f"intent.md has an open question: {q[:160]} (answer it with the owner, or record it under ## Assumptions when the readings do not differ in observable behaviour and it is cheap to reverse)"
                 for q in open_questions(intent)]
    for name, text in (("intent.md", intent), ("delta.md", delta)):
        if text and "[NEEDS CLARIFICATION" in text:
            errs.append(f"{name} still has [NEEDS CLARIFICATION: ...]: resolve it before approval")
    return errs


BLOCK = re.compile(r"^```json factory[ \t]*\n(.*?)^```", re.S | re.M)


def block_match(text):
    m = BLOCK.search(text)
    if not m:
        raise ValueError("no json factory block")
    return m


def block_text(text):
    return block_match(text).group(1)


def load(path):
    return json.loads(block_text(open(path, encoding="utf-8").read()))


def at_sha(path, sha):
    """File content at <sha> (None when the file does not exist there), read through git next to the file."""
    d, name = os.path.split(os.path.abspath(path))
    pre = subprocess.run(["git", "-C", d, "rev-parse", "--show-prefix"], capture_output=True, text=True)
    if pre.returncode:
        raise ValueError(f"{d} is not in a git repo, cannot read {name} at {sha}")
    ref = f"{sha}:{pre.stdout.strip()}{name}"
    if subprocess.run(["git", "-C", d, "cat-file", "-e", ref], capture_output=True).returncode:
        return None
    return subprocess.run(["git", "-C", d, "show", ref], capture_output=True, text=True, check=True).stdout


def plan_elsewhere(plan_path):
    """When the plan file is missing here: (branch, worktree path or None) of the newest local branch that holds it (milestone branches first), else None."""
    def git(*a):
        return subprocess.run(["git", "-C", os.path.dirname(os.path.abspath(plan_path)) if os.path.isdir(os.path.dirname(os.path.abspath(plan_path))) else ".", *a], capture_output=True, text=True)
    top = git("rev-parse", "--show-toplevel").stdout.strip()
    if not top:
        return None
    rel = os.path.relpath(os.path.abspath(plan_path), os.path.realpath(top))
    trees = {}
    cur = None
    for ln in git("worktree", "list", "--porcelain").stdout.splitlines():
        if ln.startswith("worktree "):
            cur = ln[9:]
        elif ln.startswith("branch refs/heads/") and cur:
            trees[ln[18:]] = cur
    found = []
    for br in git("for-each-ref", "--format=%(refname:short)\t%(committerdate:unix)", "refs/heads").stdout.splitlines():
        name, _, ts = br.partition("\t")
        if git("cat-file", "-e", f"{name}:{rel}").returncode == 0:
            found.append((name.startswith("milestone/"), int(ts or 0), name))
    if not found:
        return None
    name = max(found)[2]
    return name, trees.get(name)


ADDENDA = re.compile(r"^## Addenda \(decided during the run\)[ \t]*$", re.M)


def delta_same(then, now):
    """delta.md may differ from the approved text only by addendum lines appended to the final `## Addenda (decided during the run)` section (clarifications the coordinator decided); every other line, and every earlier addendum, must be unchanged."""
    if then == now:
        return True
    if then is None or now is None:
        return False
    cut = lambda t: (t[:m.start()], t[m.end():].splitlines()) if (m := ADDENDA.search(t)) else (t, None)  # noqa: E731
    (hm, am), (hn, an) = cut(then), cut(now)
    if am is None:  # the first addendum: the section is new, the text before it is the approved text (a blank line may separate them)
        return an is not None and hm.rstrip("\n") == hn.rstrip("\n")
    return an is not None and hm == hn and an[:len(am)] == am


def approved_errs(plan_path, sha):
    """plan.md from its start through the json block, delta.md, intent.md and standing.md (when there is one) must equal the approved revision; only the text after the block may differ."""
    d = os.path.dirname(os.path.abspath(plan_path))
    ok = subprocess.run(["git", "-C", d, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}"], capture_output=True)
    if ok.returncode:
        return [f"approved {sha} is not a commit in this repo"]
    errs = []
    for name in (os.path.basename(plan_path), "delta.md", "intent.md", "standing.md", "design.md"):
        path = os.path.join(d, name)
        then = at_sha(path, sha)
        if name == "design.md" and then is None:  # a run approved before the design note existed has none
            continue
        now = open(path, encoding="utf-8").read() if os.path.exists(path) else None
        if name == os.path.basename(plan_path):
            try:
                then = then[:block_match(then).end()] if then is not None else None
                now = now[:block_match(now).end()] if now is not None else None
            except ValueError:
                pass
        if not (delta_same(then, now) if name == "delta.md" else then == now):
            errs.append(f"{name} changed since approved {sha}: owner approves a new revision")
    return errs


def _tasks(plan):
    return {(m.get("id"), t.get("id")): t for m in plan.get("milestones", []) if isinstance(m, dict)
            for t in (m.get("tasks") or []) if isinstance(t, dict)}


def is_protected(path, plan=None):
    """A path the run never self-approves: the built-in list plus the plan's `protected` globs (fnmatch, `*` crosses `/`)."""
    extra = plan.get("protected", []) if isinstance(plan, dict) and is_strs(plan.get("protected", [])) else []
    return any(fnmatch.fnmatchcase(path, g) for g in PROTECTED_GLOBS + extra)


def hits_protected(pattern, plan=None):
    """True when a path or glob names a protected path, or a glob could match one: each protected glob is tried with its wildcards filled in (`*` as `x` and as the common extensions)."""
    if is_protected(pattern, plan):
        return True
    if not re.search(r"[*?\[]", pattern):
        return False
    extra = plan.get("protected", []) if isinstance(plan, dict) and is_strs(plan.get("protected", [])) else []
    for g in PROTECTED_GLOBS + extra:
        for ext in ("x", "ts", "js", "json", "md", "yml", "py"):
            sample = g.replace("*", ext, 1).replace("*", "x").replace("?", "x")
            if fnmatch.fnmatchcase(sample, pattern):
                return True
    return False


def _decided_ok(e, covers):
    """A DECIDED entry: an object whose `why` starts with DECIDED and whose `req` is in `covers`."""
    return isinstance(e, dict) and str(e.get("why", "")).startswith("DECIDED") and e.get("req") in (covers or [])


def _new_decided(t, o):
    tc = t.get("testChanges", []) if isinstance(t.get("testChanges", []), list) else []
    return [e for e in tc if e not in o.get("testChanges", []) and isinstance(e, dict) and str(e.get("why", "")).startswith("DECIDED")]


def strip_decided(plan, owner_plan):
    """The revision's plan minus its DECIDED additions. The whitelist is `files`, `allowTestEdits`, `testChanges` (task) and `mayTouch` (milestone), nothing else is touched,
    so every other key, new ones included, still has to equal the owner's plan. Each DECIDED entry needs a `req` in the task's (milestone's) `covers`:
    a new `testChanges` entry, a task `decided` entry {file, req, why} for a new `files` path, a milestone `decided` entry {mayTouch, req, why} for a new glob.
    An `allowTestEdits` path is stripped only together with a stripped `testChanges` entry for its file."""
    p = copy.deepcopy(plan)
    old = _tasks(owner_plan)
    oldm = {m.get("id"): m for m in owner_plan.get("milestones", []) if isinstance(m, dict)}
    for m in p.get("milestones", []):
        if not isinstance(m, dict):
            continue
        om = oldm.get(m.get("id"))
        if om is not None:
            dm = [e for e in m.get("decided", []) if e not in om.get("decided", []) and _decided_ok(e, m.get("covers")) and "mayTouch" in e] if isinstance(m.get("decided", []), list) else []
            globs = {e["mayTouch"] for e in dm}
            if isinstance(m.get("mayTouch"), list):
                m["mayTouch"] = [g for g in m["mayTouch"] if g in om.get("mayTouch", []) or g not in globs]
            if "mayTouch" not in om and m.get("mayTouch") == []:
                m.pop("mayTouch")
            if dm:
                m["decided"] = [e for e in m["decided"] if not any(e is d for d in dm)]
                if not m["decided"] and "decided" not in om:
                    m.pop("decided")
        for t in (m.get("tasks") or []):
            o = old.get((m.get("id"), t.get("id"))) if isinstance(t, dict) else None
            if o is None:
                continue
            decided = [e for e in _new_decided(t, o) if _decided_ok(e, t.get("covers"))]
            covered = {e.get("file") for e in decided}
            keep_tc = [e for e in t.get("testChanges", []) if not any(e is d for d in decided)] if isinstance(t.get("testChanges", []), list) else t.get("testChanges")
            allow = t.get("allowTestEdits", []) if isinstance(t.get("allowTestEdits", []), list) else []
            keep_allow = [a for a in allow if a in o.get("allowTestEdits", []) or a not in covered]
            for key, keep in (("testChanges", keep_tc), ("allowTestEdits", keep_allow)):
                if keep or key in o:
                    t[key] = keep
                else:
                    t.pop(key, None)
            dt = [e for e in t.get("decided", []) if e not in o.get("decided", []) and _decided_ok(e, t.get("covers")) and "file" in e] if isinstance(t.get("decided", []), list) else []
            if dt:
                paths = {e["file"] for e in dt}
                t["files"] = [f for f in t.get("files", []) if f in o.get("files", []) or f not in paths]
                t["decided"] = [e for e in t["decided"] if not any(e is d for d in dt)]
                if not t["decided"] and "decided" not in o:
                    t.pop("decided")
    return p


def decided_errs(plan, owner_plan):
    """What strip_decided cannot say on its own: a DECIDED entry without a `req` in `covers`, and a decided path that is protected."""
    errs, old = [], _tasks(owner_plan)
    for m in plan.get("milestones", []):
        if not isinstance(m, dict):
            continue
        for t in (m.get("tasks") or []):
            o = old.get((m.get("id"), t.get("id"))) if isinstance(t, dict) else None
            if o is None:
                continue
            at = f"{m.get('id')}/{t.get('id')}"
            news = _new_decided(t, o) + [e for e in t.get("decided", []) if e not in o.get("decided", [])] if isinstance(t.get("decided", []), list) else _new_decided(t, o)
            for e in news:
                if not _decided_ok(e, t.get("covers")):
                    errs.append(f"{at} DECIDED entry for {e.get('file') if isinstance(e, dict) else e!r} needs a `req` that is in the task's covers and a `why` starting with DECIDED")
                elif isinstance(e, dict) and hits_protected(str(e.get("file", "")), plan):
                    errs.append(f"{at} DECIDED entry names the protected path {e['file']}: it is never self-approved, open an item for the owner")
        for e in (m.get("decided", []) if isinstance(m.get("decided", []), list) else []):
            if isinstance(e, dict) and "mayTouch" in e and not _decided_ok(e, m.get("covers")):
                errs.append(f"{m.get('id')} DECIDED mayTouch entry needs a `req` in the milestone's covers and a `why` starting with DECIDED")
            elif isinstance(e, dict) and "mayTouch" in e and hits_protected(str(e["mayTouch"]), plan):
                errs.append(f"{m.get('id')} DECIDED mayTouch entry {e['mayTouch']} could reach a protected path: it is never self-approved, open an item for the owner")
    return errs


def owner_errs(plan_path, sha, owner):
    """A coordinator's self-approved revision <sha> of the plan the owner approved at <owner>: the only change is DECIDED entries in the whitelist keys."""
    d = os.path.dirname(os.path.abspath(plan_path))
    for c in (owner, sha):
        if subprocess.run(["git", "-C", d, "rev-parse", "--verify", "--quiet", f"{c}^{{commit}}"], capture_output=True).returncode:
            return [f"{c} is not a commit in this repo"]
    if subprocess.run(["git", "-C", d, "merge-base", "--is-ancestor", owner, sha], capture_output=True).returncode:
        return [f"revision {sha} does not descend from the owner's approved {owner}"]
    errs = []
    for name in ("delta.md", "intent.md", "standing.md"):
        a, b = at_sha(os.path.join(d, name), owner), at_sha(os.path.join(d, name), sha)
        if not (delta_same(a, b) if name == "delta.md" else a == b):
            errs.append(f"{name} changed between the owner's approved {owner} and revision {sha}: owner approves a new revision")
    then, now = at_sha(plan_path, owner), at_sha(plan_path, sha)
    if then is None or now is None:
        return errs + [f"plan.md is missing at {owner if then is None else sha}"]
    try:
        bt, bn = block_match(then), block_match(now)
        if then[:bt.start()] != now[:bn.start()]:
            errs.append(f"the text before the json block changed between {owner} and {sha}: owner approves a new revision")
        pt, pn = json.loads(bt.group(1)), json.loads(bn.group(1))
        errs += decided_errs(pn, pt)
        if strip_decided(pn, pt) != pt:
            errs.append(f"revision {sha} changes more than DECIDED test entries (added files, mayTouch, allowTestEdits paths and testChanges, each with a req in covers and a why starting with DECIDED): owner approves a new revision")
    except ValueError as e:
        errs.append(str(e))
    return errs


def ready_prefix(plan):
    """(ready, rest): the milestones in plan order up to, not including, the first one without tasks, and the others. The one rule `--all` runs by."""
    ms = plan.get("milestones", [])
    n = next((i for i, m in enumerate(ms) if not m.get("tasks")), len(ms))
    return ms[:n], ms[n:]


def briefed(plan):
    """The milestones a `--all` run briefs: with `continueOnOpen`, every detailed one (the untasked wait as `plan-next` items); else the ready prefix."""
    return [m for m in plan.get("milestones", []) if m.get("tasks")] if plan.get("continueOnOpen") else ready_prefix(plan)[0]


def untasked(plan):
    """Ids of the milestones --all will not run: the ones after the ready prefix that have no tasks."""
    return [str(m.get("id")) for m in ready_prefix(plan)[1] if not m.get("tasks")]


def next_line(plan):
    """`PLAN-NEXT <first untasked id>: <untasked ids> without tasks; --all runs <first>..<last>`, or "" when nothing is left or nothing is ready."""
    ready, todo = ready_prefix(plan)[0], untasked(plan)
    return f"PLAN-NEXT {todo[0]}: {', '.join(todo)} without tasks; --all runs {ready[0].get('id')}..{ready[-1].get('id')}" if ready and todo else ""


def ready_errs(plan):
    """What `--all` needs on top: the first milestone detailed (the later ones wait, see ready_prefix), and a hold only with `integration` (each held milestone is merged into it)."""
    ms = plan.get("milestones", [])
    errs = [f"{ms[0].get('id')} has no tasks: nothing is ready, detail it in plan.md and get the plan revision approved first"] if ms and not ms[0].get("tasks") and not plan.get("continueOnOpen") else []
    if plan.get("hold") and not plan.get("integration") and ms:
        errs.append(f"--all cannot run with a hold and no `integration`: {ms[0].get('id')} stops at the hold and is not merged, so the next milestone has nothing to build on. Set `integration` or drop the hold")
    if plan.get("merge") == "owner" and not plan.get("integration") and ms:
        errs.append("--all cannot run with `merge: owner` and no `integration`: the owner merges each milestone before the next can start. Set `integration`")
    return errs


def validate(plan_path, approved=None, every=False, owner=None):
    """One entry point: load the block, check it, require delta.md, compare with the approved revision.
    every=True (`--all`) also requires the first milestone to have tasks and a plan with a hold to have `integration`."""
    try:
        text = open(plan_path, encoding="utf-8").read()
        plan = json.loads(block_text(text))
    except (OSError, ValueError) as e:  # json errors are ValueError
        return [str(e)], 0, 0, []
    errs, notes = id_errs(plan), []
    if errs:
        return errs, 0, 0, notes
    errs, nm, nt = check(plan, plan_path)
    errs += production_errs(plan)
    errs += guards_errs(plan, plan_path, notes, owner_plan(plan_path, owner))
    if not approved:  # an approval-time note: a run's script calls (always with --approved) never pay for it
        related_notes(plan, plan_path, notes)
    missing = [f"{m.get('id')} has tasks but no decision4 level: add undo, repair, migrate or answer" for m in plan.get("milestones", [])
               if isinstance(m, dict) and m.get("tasks") and "decision4" not in m]
    if approved:  # a plan approved before the level was required keeps passing
        notes += missing
    else:
        errs += missing
    errs += boundary_errs(plan, plan_path, notes)
    errs += design_errs(plan, plan_path, approved, notes)
    errs += standards_errs(plan, plan_path, notes)
    head = text[:block_match(text).end()]  # the log after the block stays free text
    errs += prose_errs(head, os.path.basename(plan_path)) + task_prose_errs(head, plan)
    if every:
        errs += ready_errs(plan)
    delta = read_next(plan_path, "delta.md")
    entries = delta_entries(delta or "")
    lines = dict(entries)
    if delta is None:
        errs.append("missing delta.md next to the plan")
    else:  # the plan may only build what the approved delta lists
        known, reqs = set(lines), set(map(str, plan.get("requirements", [])))
        ids = [r for r, _ in entries]
        errs += [f"delta requirement {r} is listed more than once in delta.md: requirement numbers are unique in the repo" for r in sorted({r for r in ids if ids.count(r) > 1})]
        errs += [f"requirement {r} is not ADDED, MODIFIED or REMOVED in delta.md" for r in sorted(reqs - known)]
        errs += [f"delta requirement {r} is in no plan requirement" for r in sorted(known - reqs)]
    errs += intent_errs(plan_path, lines)
    if delta is not None:
        rf = req_files_errs(plan, lines)
        if approved:  # a plan approved before this check keeps passing; the run reads it as a note
            notes += rf
        else:
            errs += rf
    if approved:
        try:
            errs += approved_errs(plan_path, approved)
            if owner:
                errs += owner_errs(plan_path, approved, owner)
        except ValueError as e:
            errs.append(str(e))
    fyi = [e for e in errs if MIGRATE in e]  # migration rules are FYI: the old id form is listed, never a stop
    return [e for e in errs if e not in fyi], nm, nt, notes + fyi


DOC_SUFFIXES = (".md", ".mdx", ".txt", ".rst")


def standards_errs(plan, plan_path, notes):
    """A task's optional `standards`: repo paths (each with an optional `#anchor`) of the documented rules it must follow; the builder reads them before coding. Every path must exist in the repo.
    A task that owns code files and names none is a note only, so plans written before the field still pass."""
    d = os.path.dirname(os.path.abspath(plan_path))
    top = subprocess.run(["git", "-C", d, "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    root = top.stdout.strip() if top.returncode == 0 else os.path.dirname(os.path.dirname(d))
    documented = any(os.path.isfile(os.path.join(root, a)) for a in ("AGENTS.md", "CLAUDE.md"))  # a repo with no standards documents has none to name
    errs = []
    for m in plan.get("milestones", []):
        for t in (m.get("tasks") or []) if isinstance(m, dict) else []:
            at, std = f"{m.get('id')}/{t.get('id')}", t.get("standards")
            if std is None:
                owns = [f for f in (t.get("files") or []) if isinstance(f, str) and not f.lower().endswith(DOC_SUFFIXES)]
                if owns and documented:
                    notes.append(f"{at} owns code files but names no `standards`: add the repo paths (AGENTS.md, CLAUDE.md, a docs file, optionally with #anchor) its builder must read")
            elif not is_strs(std):
                errs.append(f"{at} standards must be a list of repo paths")
            else:
                for s in std:
                    path = s.split("#", 1)[0]
                    if not path or os.path.isabs(path) or ".." in path.split("/"):
                        errs.append(f"{at} standards {s} must be a repo-relative path")
                    elif not os.path.exists(os.path.join(root, path)):
                        errs.append(f"{at} standards names {path}, which does not exist in the repo")
    return errs


DESIGN_SECTIONS = ("Modules and boundaries", "Interfaces and contracts", "Data model and migrations", "Data flow", "Error handling",
                   "Existing code reused", "Rejected alternatives", "ADRs raised")
MODULE_HEAD = re.compile(r"^#{2,6}\s+(mod-[a-z0-9]+(?:-[a-z0-9]+)*)\b", re.M)
TICKED = re.compile(r"`([^`\s]+)`")


def design_sections(text):
    """{lower-case `## ` heading: body} of design.md (code fences are not looked into)."""
    out, cur = {}, None
    for ln in text.splitlines():
        if re.match(r"##\s+\S", ln):
            cur = ln[2:].strip().lower()
            out[cur] = ""
        elif cur is not None:
            out[cur] += ln + "\n"
    return out


def design_modules(text):
    """({module id: [path globs]}, [duplicate ids]) from design.md. A module is a heading `### mod-<id>: title`; its section holds a line `- paths: `a/**`, `b/x.py``
    (globs in backticks, or comma separated; `*` stays in one folder, `**` spans folders, a trailing `/` is the whole folder). Any other heading ends the module."""
    mods, dups, cur = {}, [], None
    for ln in text.splitlines():
        if re.match(r"#{1,6}\s", ln):
            m = MODULE_HEAD.match(ln)
            cur = m.group(1) if m else None
            if cur in mods:
                dups.append(cur)
            if cur:
                mods.setdefault(cur, [])
        elif cur and (m := re.match(r"\s*[-*]\s*paths\s*:\s*(.*)$", ln, re.I)):
            mods[cur] += TICKED.findall(m.group(1)) or [g.strip() for g in m.group(1).split(",") if g.strip()]
    return mods, dups


def design_errs(plan, plan_path, approved, notes):
    """A medium or large change (no `kind`) has `design.md` next to the plan: the eight sections filled, every module with `paths`, every `Existing code reused` path real,
    every task's `module` defined, every task file inside some module. A small change (`kind`) skips it. With --approved a missing note, and a task file outside every module, are notes only."""
    if "kind" in plan:
        return []
    text = read_next(plan_path, "design.md")
    if text is None:
        msg = "missing design.md next to the plan: a medium or large change writes the design note first (references/design-template.md)"
        if approved:
            notes.append(msg)
            return []
        return [msg]
    errs, secs = [], design_sections(text)
    for want in DESIGN_SECTIONS:
        body = next((b for h, b in secs.items() if h.startswith(want.lower())), None)
        if body is None:
            errs.append(f"design.md has no `## {want}` section")
        elif not body.strip():
            errs.append(f"design.md `## {want}` is empty: write what applies, or say none and why")
    mods, dups = design_modules(text)
    errs += [f"design.md defines module {m} twice" for m in dups]
    if not mods:
        errs.append("design.md defines no module: add `### mod-<id>: <title>` with a `- paths:` line under Modules and boundaries")
    errs += [f"design.md module {m} has no `- paths:` globs" for m, g in mods.items() if not g]
    top = subprocess.run(["git", "-C", os.path.dirname(os.path.abspath(plan_path)), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    reused = next((b for h, b in secs.items() if h.startswith("existing code reused")), "")
    if not top.returncode:  # outside a git repo the paths cannot be resolved: not checked
        errs += [f"design.md Existing code reused names {p}, which does not exist in the repo" for p in dict.fromkeys(TICKED.findall(reused))
                 if "/" in p and not glob.glob(os.path.join(top.stdout.strip(), p))]
    globs = [glob_re(g + "**" if g.endswith("/") else g) for gs in mods.values() for g in gs]
    for m in plan.get("milestones", []):
        for t in (m.get("tasks") or []) if isinstance(m, dict) else []:
            at, named = f"{m.get('id')}/{t.get('id')}", t.get("module")
            if named is None:
                notes.append(f"{at} names no module: add \"module\": \"mod-<id>\" from design.md")
            elif not (isinstance(named, str) or is_strs(named)):
                errs.append(f"{at} module must be a module id or a list of them")
            else:
                errs += [f"{at} names module {x}, which design.md does not define" for x in ([named] if isinstance(named, str) else named) if x not in mods]
            outside = [f for f in (t.get("files") or []) if isinstance(f, str) and not any(g.fullmatch(f + "x" if f.endswith("/") else f) for g in globs)]
            (notes if approved else errs).extend(f"{at} file {f} falls in no module of design.md: widen a module's paths or move the file" for f in outside)
    return errs


def is_strs(v):
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def test_changes_errs(t, where):
    """A task's optional `testChanges`: the renames and removals of existing test blocks the plan approves, each `{file, block, to, why}` (rename) or `{file, block, remove: true, why}` (removal).
    `file` is one of the task's `allowTestEdits`, `why` is a non-empty reason, and exactly one of `to` and `remove` is given."""
    tc = t.get("testChanges", [])
    if not isinstance(tc, list):
        return [f"{where} testChanges must be a list"]
    allow = t.get("allowTestEdits", []) if is_strs(t.get("allowTestEdits", [])) else []
    errs, norm = [], lambda x: " ".join(x.split())
    for i, e in enumerate(tc):
        w = f"{where} testChanges[{i}]"
        if not isinstance(e, dict):
            errs.append(f"{w} must be an object")
            continue
        errs += [f"{w} has unknown key {k}" for k in sorted(set(e) - {"file", "block", "to", "remove", "why", "req", "removed", "deleteFile", "jsonKey"})]
        if e.get("file") not in allow:
            errs.append(f"{w} file {e.get('file')!r} is not in the task's allowTestEdits")
        if "req" in e and not filled(e["req"]):
            errs.append(f"{w} req must be a non-empty string")
        if "deleteFile" in e or "jsonKey" in e:  # a whole file or one JSON key goes: the cases it held are named, each needs a replacement in the same task
            form = "deleteFile" if "deleteFile" in e else "jsonKey"
            if ("deleteFile" in e) == ("jsonKey" in e) or {"block", "to"} & set(e):
                errs.append(f"{w} is exactly one of {{file, deleteFile: true, removed, why}} and {{file, jsonKey, remove: true, removed, why}}")
            elif form == "deleteFile" and (e["deleteFile"] is not True or "remove" in e):
                errs.append(f"{w} deleteFile must be true")
            elif form == "jsonKey" and (not filled(e["jsonKey"]) or e.get("remove") is not True):
                errs.append(f"{w} jsonKey needs a key path and remove: true")
            if not (is_strs(e.get("removed")) and e["removed"] and all(x.strip() for x in e["removed"])):
                errs.append(f"{w} removed must list the test cases that go, each with a replacement in the same task")
            if not filled(e.get("why")):
                errs.append(f"{w} why must be a non-empty string")
            continue
        if "removed" in e:
            errs.append(f"{w} removed belongs to deleteFile and jsonKey entries")
        for k in ("block", "why"):
            if not (isinstance(e.get(k), str) and e[k].strip()):
                errs.append(f"{w} {k} must be a non-empty string")
        if ("to" in e) == ("remove" in e):
            errs.append(f"{w} needs exactly one of to and remove")
        elif "remove" in e and e["remove"] is not True:
            errs.append(f"{w} remove must be true")
        elif "to" in e and not (isinstance(e["to"], str) and e["to"].strip()):
            errs.append(f"{w} to must be a non-empty string")
        elif "to" in e and isinstance(e.get("block"), str) and norm(e["to"]) == norm(e["block"]):
            errs.append(f"{w} to is the same name as block")
    return errs


def filled(v):
    return isinstance(v, str) and bool(v.strip())


# ---- fixes.md: the fix tasks the run adds itself, never a change to plan.md ----
FIX_MS_ID = r"M\d+[a-z]?(?:-fix)?"
FIX_BLOCK = re.compile(r"^```json fixes[ \t]*\n(.*?)^```", re.S | re.M)


def read_fixes(text):
    """The json block of a fixes.md: {"milestones": [follow-up milestones], "tasks": [F tasks]}."""
    m = FIX_BLOCK.search(text or "")
    if not m:
        raise ValueError("fixes.md has no json fixes block")
    d = json.loads(m.group(1))
    if not isinstance(d, dict):
        raise ValueError("the json fixes block must be an object")
    return d


def _plan_covers(plan):
    return {r for m in plan.get("milestones", []) if isinstance(m, dict) for r in (m.get("covers") or [])} | \
        {r for m in plan.get("milestones", []) if isinstance(m, dict) for t in (m.get("tasks") or []) if isinstance(t, dict) for r in (t.get("covers") or [])}


def fixes_errs(plan, text):
    """What fixes.md may hold: fix tasks `F<n>` (unique) in a plan milestone or in a follow-up milestone `M<x>-fix` it defines, covering only requirements the owner's plan already covers, owning no protected path,
    each with `item` (or `items`), `why`, a `check`, and the usual task keys. It never changes plan.md: it adds, never edits or removes."""
    try:
        d = read_fixes(text)
    except ValueError as e:
        return [f"fixes.md: {e}"]
    errs, known = [], _plan_covers(plan)
    plan_ids = [m.get("id") for m in plan.get("milestones", []) if isinstance(m, dict)]
    ms, tasks = d.get("milestones", []), d.get("tasks", [])
    if not isinstance(ms, list) or not isinstance(tasks, list):
        return ["fixes.md: milestones and tasks must be lists"]
    fix_ms = []
    for m in ms:
        mid = m.get("id") if isinstance(m, dict) else None
        if not (isinstance(mid, str) and re.fullmatch(r"M\d+[a-z]?-fix", mid)) or mid in plan_ids or mid in fix_ms:
            errs.append(f"fixes.md milestone {mid!r} must be a new id like M3-fix")
            continue
        fix_ms.append(mid)
        if m.get("decision4") not in LEVELS:
            errs.append(f"fixes.md {mid} decision4 must be one of {', '.join(LEVELS)}")
        else:
            errs += decision4_errs(m, mid)
    seen = set()
    for t in tasks:
        if not isinstance(t, dict):
            errs.append("fixes.md: a task must be an object")
            continue
        tid = str(t.get("id", ""))
        at = f"fixes.md {tid or '?'}"
        if not re.fullmatch(r"F\d+", tid) or tid in seen:
            errs.append(f"{at}: the id must be F<n> and unique across the run")
        seen.add(tid)
        if t.get("M") not in plan_ids + fix_ms:
            errs.append(f"{at}: M {t.get('M')!r} is not a milestone of the plan or a follow-up milestone this file defines")
        cov = t.get("covers")
        if not (is_strs(cov) and cov):
            errs.append(f"{at}: covers must list the requirements it fixes")
        else:
            errs += [f"{at}: covers {r}, which the owner's approved plan does not cover: a fix adds no requirement" for r in cov if r not in known]
        files, allow = t.get("files"), t.get("allowTestEdits", [])
        if not (is_strs(files) and files):
            errs.append(f"{at}: files must list the paths it owns")
        if not is_strs(allow):
            errs.append(f"{at}: allowTestEdits must be a list of strings")
            allow = []
        errs += [f"{at}: owns the protected path {f}: it is never self-approved, open an item for the owner" for f in (files if is_strs(files) else []) + allow if hits_protected(f, plan)]
        items = t.get("items") if t.get("items") is not None else [t.get("item")]
        if not (is_strs(items) and items and all(x.strip() for x in items)):
            errs.append(f"{at}: item (or items) must name the ledger item or decided id it fixes")
        for k in ("why", "check"):
            if not filled(t.get(k)):
                errs.append(f"{at}: {k} must be a non-empty string")
        if t.get("effort", "medium") not in ("low", "medium", "high"):
            errs.append(f"{at}: effort must be low, medium or high")
        if t.get("model", "sonnet") not in ("haiku", "sonnet", "opus"):
            errs.append(f"{at}: model must be haiku, sonnet or opus")
        if not is_strs(t.get("needs", [])):
            errs.append(f"{at}: needs must be a list of task ids")
        errs += test_changes_errs(t, at)
        tc = t.get("testChanges", []) if isinstance(t.get("testChanges", []), list) else []
        for e in tc:
            if isinstance(e, dict) and not (str(e.get("why", "")).startswith("DECIDED") and e.get("req") in (cov if is_strs(cov) else [])):
                errs.append(f"{at}: a testChanges entry needs a `req` in covers and a `why` starting with DECIDED")
        errs += [f"{at}: allowTestEdits path {a} needs a testChanges entry for its file" for a in allow if not any(isinstance(e, dict) and e.get("file") == a for e in tc)]
    for m in fix_ms:
        if not any(t.get("M") == m for t in tasks if isinstance(t, dict)):
            errs.append(f"fixes.md follow-up milestone {m} has no task")
    return errs


def merge_fixes(plan, text):
    """The plan with its fix tasks appended (a copy; `fix: true` marks what the run added). Follow-up milestones come after the plan's, their `covers` the union of their tasks'. Raises ValueError when fixes_errs fails."""
    errs = fixes_errs(plan, text)
    if errs:
        raise ValueError("; ".join(errs))
    d, p = read_fixes(text), copy.deepcopy(plan)
    for m in d.get("milestones", []):
        p["milestones"].append({"layer": "rest", "verifier": {}, **{k: v for k, v in m.items() if k != "tasks"}, "tasks": [], "fix": True})
    byid = {m["id"]: m for m in p["milestones"]}
    for t in d.get("tasks", []):
        task = {k: v for k, v in t.items() if k != "M"}
        task["fix"] = True
        task.setdefault("needs", [])
        m = byid[t["M"]]
        m.setdefault("tasks", []).append(task)
        if m.get("fix"):
            m["covers"] = sorted(set(m.get("covers", [])) | set(t["covers"]))
    return p


TEST_DIR = re.compile(r"(tests?|__tests__|e2e)/")
TEST_FILE = re.compile(r"[^/]*\.(test|spec)\.[^/]*")
MS_ID, TASK_ID = r"M\d+[a-z]?", r"T\d+"


def is_test_path(f):
    """A test file: its basename is *.test.* or *.spec.*, or it sits under a top-level test/, tests/, __tests__/ or e2e/ folder.
    A source file in src/lib/tests-helpers/ is not a test."""
    return bool(TEST_FILE.fullmatch(f.rsplit("/", 1)[-1]) or TEST_DIR.match(f))


def id_errs(plan):
    """Milestone and task ids go into every message, so they must look like M<n> (or M<n><letter>) and T<n> before anything else runs.
    A bad id is shown escaped and cut, never raw."""
    errs = []
    for m in plan.get("milestones", []):
        if not isinstance(m, dict):
            continue
        if not re.fullmatch(MS_ID, str(m.get("id", ""))):
            errs.append(f"milestone id {ascii(m.get('id'))[:40]} must look like M<n> (or M<n><letter>, like M2a)")
        for t in m.get("tasks", []) if isinstance(m.get("tasks", []), list) else []:
            if isinstance(t, dict) and not re.fullmatch(TASK_ID, str(t.get("id", ""))):
                errs.append(f"task id {ascii(t.get('id'))[:40]} must look like T<n>")
    return errs


def covers(declared, f):
    """Exact path, or a declared path ending in / that is a prefix of it."""
    return any(f == o or (o.endswith("/") and f.startswith(o)) for o in declared)


def owner_plan(plan_path, owner):
    """The plan the owner approved at <owner>, or None: guards count what the owner's tasks own, never a file a revision added to its own `files`."""
    try:
        return json.loads(block_text(at_sha(plan_path, owner))) if owner else None
    except (ValueError, TypeError):
        return None


def guards_errs(plan, plan_path, notes, owned_by=None):
    """A milestone's `guards` are regexes for how the guarded data is read, e.g. `(from|join)\\(comments\\b`.
    One `git grep -l -P` per guard (PCRE, so `\\b` works on macOS and Linux) (tracked and untracked, gitignore respected, minus the change folder and
    `.factory/`). A source file it finds must be a task `files` or `allowTestEdits` path of this or an earlier
    milestone, a surface `exposure` carrying a `safe` reason (listing a file in `surface` alone does not own it), or a deferred `item`. A test file nobody owns is appended to `notes`, which never fail the check."""
    ms = [m for m in plan.get("milestones", []) if m.get("guards") is not None]
    if not ms:
        return []
    errs = []
    for m in ms:
        gs = m["guards"]
        if not (is_strs(gs) and gs and all(g.strip() for g in gs)):
            errs.append(f"{m.get('id', '?')} guards must be a non-empty list of patterns")
            continue
        for g in gs:
            try:
                re.compile(g)
            except re.error as e:
                errs.append(f"{m.get('id', '?')} guard {g} is not a valid pattern: {e}")
    if errs:
        return errs
    d = os.path.dirname(os.path.abspath(plan_path))
    top = subprocess.run(["git", "-C", d, "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if top.returncode:
        return ["guards need the plan inside a git repo: the check runs git grep"]
    root = top.stdout.strip()
    folder = os.path.relpath(os.path.realpath(d), os.path.realpath(root))
    if folder.startswith(".."):
        return [f"guards: the plan folder {folder} is outside the repo"]
    skip = [":(exclude).factory", f":(exclude){folder}"]
    declared = set()
    owner_ms = [x for x in (owned_by or plan).get("milestones", []) if isinstance(x, dict)]  # ownership: the owner plan's tasks
    for m in plan["milestones"]:
        owned = set()  # a reader counts as covered only when a task of this milestone or an earlier one owns it: a later milestone's task is not evidence
        for x in owner_ms[:[y.get("id") for y in owner_ms].index(m.get("id")) + 1 if m.get("id") in [y.get("id") for y in owner_ms] else len(owner_ms)]:
            for t in x.get("tasks") or []:
                owned |= set(t.get("files", [])) | set(t.get("allowTestEdits", []))
        for s in m.get("surface") or []:
            if isinstance(s, dict) and filled(s.get("exposure")) and filled(s.get("safe")):
                declared.add(s["exposure"].strip())
        for x in m.get("deferred") or []:
            if isinstance(x, dict) and filled(x.get("item")) and filled(x.get("probe")):
                declared.add(x["item"].strip())
        for g in m.get("guards") or []:
            p = subprocess.run(["git", "-C", root, "grep", "-l", "-P", "--untracked", "-e", g, "--", ".", *skip], capture_output=True, text=True)
            if p.returncode not in (0, 1):
                errs.append(f"guard {g}: git grep failed: {p.stderr.strip()}")
                continue
            for f in p.stdout.split("\n"):
                if not f or covers(owned, f):
                    continue
                if is_test_path(f):
                    notes.append(f"{m['id']} guard {g}: {f} reads it; if it asserts the old behaviour, add it to allowTestEdits")
                elif not covers(declared, f):
                    errs.append(f"{m['id']} guard {g}: {f} reads it but no task of {m['id']} or earlier owns it, give it to a task, defer it with a probe, or mark its surface entry `safe` with a reason")
    return errs


def related_notes(plan, plan_path, notes):
    """Notes only (an approval-time check): existing tracked test files that name a task's file (its path without extension, or its basename; `index`-like names use the last two segments)
    and are in no task's `files` or `allowTestEdits`. They may assert the old behaviour a requirement changes. Needs the plan inside a git repo; a glob or directory in `files` is skipped.
    One `git grep -l -w -F` with an `-e` per needle finds the candidate test files; each candidate is then read once and matched against the needles in Python."""
    d = os.path.dirname(os.path.abspath(plan_path))
    top = subprocess.run(["git", "-C", d, "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if top.returncode:
        return
    root = top.stdout.strip()
    folder = os.path.relpath(os.path.realpath(d), os.path.realpath(root))
    if folder.startswith(".."):
        return
    skip = [":(exclude).factory", f":(exclude){folder}"]
    owned = set()
    for m in plan.get("milestones", []):
        for t in m.get("tasks") or []:
            owned |= set(t.get("files", [])) | set(t.get("allowTestEdits", []))
    wanted = []  # (milestone, task, file, needle) in plan order
    for m in plan.get("milestones", []):
        for t in m.get("tasks") or []:
            for f in t.get("files", []):
                if not isinstance(f, str) or f.endswith("/") or re.search(r"[*?\[]", f) or is_test_path(f):
                    continue
                segs = f.rsplit(".", 1)[0].split("/")
                needle = "/".join(segs[-2:]) if segs[-1] in ("index", "main", "mod", "__init__") else segs[-1]
                if len(needle) >= 3:
                    wanted.append((m, t, f, needle))
    if not wanted:
        return
    needles = sorted({w[3] for w in wanted})
    args = ["git", "-C", root, "grep", "-l", "-w", "-F"] + [x for n in needles for x in ("-e", n)] + ["--", ".", *skip]
    hit = [g for g in subprocess.run(args, capture_output=True, text=True).stdout.split("\n") if g and is_test_path(g) and not covers(owned, g)]
    found = {}  # needle -> the candidate test files that contain it as a word
    for g in sorted(hit):
        try:
            text = open(os.path.join(root, g), encoding="utf-8", errors="ignore").read()
        except OSError:
            continue
        for n in needles:
            if re.search(r"(?<!\w)" + re.escape(n) + r"(?!\w)", text):
                found.setdefault(n, []).append(g)
    seen = set()
    for m, t, f, needle in wanted:
        for g in found.get(needle, []):
            if (g, f) not in seen:
                seen.add((g, f))
                notes.append(f"{m.get('id')}/{t.get('id')} {f}: existing test {g} references it and no task owns it; if it asserts behaviour a requirement changes, add it to allowTestEdits with a testChanges entry, else say in the plan that it is kept")


def may_touch_errs(m, mid):
    """`mayTouch`: path globs the owner approves with the plan, for the plan-gap fix rounds (at most `gapRounds`, a whole number 1 to 5, default 3). Narrow, relative, no spaces or commas (the log line is comma-separated)."""
    rounds = m.get("gapRounds", 3)
    errs = [] if type(rounds) is int and 1 <= rounds <= 5 else [f"{mid} gapRounds must be a whole number from 1 to 5"]
    if "mayTouch" not in m:
        return errs
    g = m["mayTouch"]
    if not (is_strs(g) and g):
        return errs + [f"{mid} mayTouch must be a non-empty list of path globs"]
    def bad(x):  # `*` stays inside one path segment; the first segment is static; a trailing `/` is a plain directory prefix; no `**`
        segs = x.split("/")
        return (not x or x.startswith("/") or ".." in segs or "**" in x or re.search(r"[\s,]", x) is not None or re.search(r"[*?\[]", segs[0]) is not None
                or (x.endswith("/") and re.search(r"[*?\[]", x) is not None))
    return errs + [f"{mid} mayTouch {x!r} must be a relative path under a static directory (`src/api/*`, `tests/api/`): `*` stays in one path segment, no `**`, no spaces or commas" for x in g if bad(x)]


def seams_errs(m, mid):
    """`seams` (optional): the public interfaces this milestone's tests drive, one string per seam ("req-3: POST /saved-searches"), the highest seam that is fast and deterministic."""
    return [] if "seams" not in m or (is_strs(m["seams"]) and m["seams"] and all(x.strip() for x in m["seams"])) else [f"{mid} seams must be a non-empty list of strings, one per seam the tests drive"]


def surface_errs(m, mid):
    """A risky milestone with tasks lists every exposure with a scenario, or a deferral with its reason and probe."""
    surface = m.get("surface")
    if not surface:
        return [f"{mid} surface is required on a risky milestone: list each exposure with a scenario or a deferral"] if m.get("risky") and m.get("tasks") else []
    if not isinstance(surface, list):
        return [f"{mid} surface must be a list"]
    errs = []
    for i, s in enumerate(surface):
        s = s if isinstance(s, dict) else {}
        at = f"{mid} surface[{i}]"
        if not filled(s.get("exposure")):
            errs.append(f"{at} needs a non-empty exposure")
        if not filled(s.get("requirement")):
            errs.append(f"{at} needs a non-empty requirement")
        elif s["requirement"] not in m.get("covers", []):
            errs.append(f"{at} requirement {s['requirement']} is not in {mid} covers")
        if "safe" in s and not filled(s["safe"]):
            errs.append(f"{at} safe needs a non-empty one-line reason")
        d = s.get("deferred")
        if d is None:
            if not filled(s.get("scenario")):
                errs.append(f"{at} needs a non-empty scenario, or deferred {{reason, probe}}")
        elif not (isinstance(d, dict) and filled(d.get("reason")) and filled(d.get("probe"))):
            errs.append(f"{at} deferred needs a non-empty reason and probe")
    return errs


def deferred_errs(m, mid):
    """What a milestone leaves for later: each with the reason and the probe that showed it."""
    d = m.get("deferred")
    if d is None:
        return []
    if not isinstance(d, list):
        return [f"{mid} deferred must be a list"]
    return [f"{mid} deferred[{i}] needs a non-empty item, reason and probe"
            for i, x in enumerate(d) if not (isinstance(x, dict) and all(filled(x.get(k)) for k in ("item", "reason", "probe")))]


LEVELS = ("undo", "repair", "migrate", "answer")
BASES = ("observed", "inferred", "asked", "unknown")


def decision4_errs(m, mid):
    """`decision4`: how hard the milestone is to put right (undo, repair, migrate, answer). `decision` carries the record that level needs;
    a missing level on a milestone with tasks is a failure before approval and a note after it (see validate), so older approved plans still pass."""
    lvl = m.get("decision4")
    if lvl is None:
        return [f"{mid} decision has no decision4 level"] if "decision" in m else []
    if lvl not in LEVELS:
        return [f"{mid} decision4 must be one of {', '.join(LEVELS)}"]
    d = m.get("decision", {})
    at = f"{mid} decision4 {lvl}"
    if not isinstance(d, dict):
        return [f"{mid} decision must be an object"]
    if lvl == "undo":
        return []
    if lvl == "repair":
        return [f"{at} needs a non-empty {k}" for k in ("chose", "why", "tiesUs") if not filled(d.get(k))] + \
               ([] if filled(d.get("over")) or (is_strs(d.get("over")) and d.get("over")) else [f"{at} needs over: what was chosen against"])
    errs = []
    if lvl == "migrate":
        opts = d.get("options")
        if not (isinstance(opts, list) and opts and all(isinstance(o, dict) and filled(o.get("option")) and filled(o.get("tiesUs")) for o in opts)):
            errs.append(f"{at} options must be a list of {{option, tiesUs}}, both non-empty")
        elif len(opts) < 2 and not filled(d.get("constraint")):
            errs.append(f"{at} needs at least two options, or one plus a constraint")
        if not (is_strs(d.get("affected")) and d.get("affected") and all(x.strip() for x in d["affected"])):
            errs.append(f"{at} needs affected: the teams or people who must change something")
        if not filled(d.get("who")):
            errs.append(f"{at} needs who: who chose")
        return errs
    facts = d.get("facts")  # answer
    if not (isinstance(facts, list) and facts and all(isinstance(f, dict) and filled(f.get("fact")) and f.get("basis") in BASES for f in facts)):
        errs.append(f"{at} facts must be a non-empty list of {{fact, basis}} with basis {', '.join(BASES)}")
    if not isinstance(d.get("open"), list):
        errs.append(f"{at} needs open: a list of open questions, empty if none")
    if not filled(d.get("decider")):
        errs.append(f"{at} needs decider: the named person who decides")
    if "recommendation" in d:
        errs.append(f"{at} must not carry a recommendation: a named person decides")
    return errs


def glob_re(g):  # `*` inside a segment, `**/` any directories, a trailing `**` anything (same as goal-brief.py)
    out, i = "", 0
    while i < len(g):
        if g.startswith("**/", i): out, i = out + "(?:.*/)?", i + 3
        elif g.startswith("**", i): out, i = out + ".*", i + 2
        else:
            out += "[^/]*" if g[i] == "*" else "[^/]" if g[i] == "?" else re.escape(g[i])
            i += 1
    return re.compile(out)


def boundary_entries(text):
    """[(floor level, [path globs])] from boundary-map.yaml. Parses only the subset the maps use (no PyYAML: this script is stdlib only):
    an `entries:` list whose items have `floor:` and `select.paths` as a flow list `[...]` or a block `- ` list. Other keys and comments are ignored. Raises ValueError on anything else."""
    lines = [re.sub(r"""(?<!\S)#.*$|^\s*#.*$""", "", l).rstrip() for l in text.splitlines()
             if not re.match(r"\s*(put_right|answerer):", re.sub(r"^(\s*)-\s+", r"\1", l))]
    start = next((i for i, l in enumerate(lines) if l.strip() == "entries:"), None)
    if start is None:
        raise ValueError("no entries: list")
    chunks, cur, ind = [], None, None
    for l in lines[start + 1:]:
        m = re.match(r"(\s*)-\s", l)
        if l.strip() and not l[:1].isspace() and not m:
            break
        if m and (ind is None or len(m.group(1)) == ind):
            ind = len(m.group(1))
            cur = []
            chunks.append(cur)
        if cur is not None:
            cur.append(l)
    out = []
    for c in chunks:
        body = "\n".join(c)
        f = re.search(r"(?m)^[\s-]*floor:\s*[\"']?(\w+)", body)
        fl = f and f.group(1).lower()
        flow = re.search(r"\bpaths:\s*\[(.*?)\]", body, re.S)
        block = re.search(r"\bpaths:[ \t]*\n((?:[ \t]*-[ \t]+.+\n?)+)", body + "\n")
        raw = flow.group(1).split(",") if flow else re.findall(r"-[ \t]+(.+)", block.group(1)) if block else []
        paths = [p.strip().strip("\"'") for p in raw if p.strip()]
        if fl not in LEVELS or not paths:
            raise ValueError("an entry has no known floor or no select.paths")
        out.append((fl, paths))
    if not out:
        raise ValueError("entries: is empty")
    return out


def boundary_errs(plan, plan_path, notes):
    """`boundary-map.yaml` at the repo root (the git root of the plan folder) gives files a floor; the highest matching floor wins.
    A milestone's `decision4` may not be below the highest floor of the files its tasks own (`files`, `allowTestEdits`). No map: nothing. An unparseable map: a note, no check."""
    d = os.path.dirname(os.path.abspath(plan_path))
    top = subprocess.run(["git", "-C", d, "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    path = os.path.join(top.stdout.strip(), "boundary-map.yaml")
    if top.returncode or not os.path.isfile(path):
        return []
    try:
        entries = [(LEVELS.index(fl), [glob_re(g) for g in gs]) for fl, gs in boundary_entries(open(path, encoding="utf-8").read())]
    except (OSError, ValueError, re.error) as e:
        notes.append(f"boundary-map.yaml could not be read ({e}): the floor check is skipped")
        return []
    errs = []
    for m in plan.get("milestones", []):
        lvl = m.get("decision4") if isinstance(m, dict) else None
        if lvl not in LEVELS:
            continue
        floor, hit = -1, None
        for t in m.get("tasks", []):
            for f in (t.get("files", []) if is_strs(t.get("files", [])) else []) + (t.get("allowTestEdits", []) if is_strs(t.get("allowTestEdits", [])) else []):
                probe = f + "x" if f.endswith("/") else f  # shortcut: an owned folder is probed as one file inside it, not every file
                fl = max((i for i, gs in entries if any(g.fullmatch(probe) for g in gs)), default=-1)
                if fl > floor:
                    floor, hit = fl, f
        if floor > LEVELS.index(lvl):
            errs.append(f"{m.get('id')} decision4 {lvl} is below the boundary-map floor {LEVELS[floor]} ({hit})")
    return errs


SERIAL = re.compile(r"(?<![\w-])(?:--no-file-parallelism|--fileParallelism(?:=|\s+)false|--runInBand|--(?:maxWorkers|workers)(?:=|\s+)1|-p\s*1|-j\s*1)(?![\w-])")


def tests_errs(tests):
    """The optional `tests` key: `related` (a command with `{files}`), `unit` (a command with `{tests}`, the fallback when there is no related tool), `triggers` (`{paths, run, why, edits?}`), `suites` (`{name, cmd, lock?}`).
    No command may switch parallelism off: the project isolates its own suites, and serial runs cost minutes."""
    if not isinstance(tests, dict):
        return ["tests must be an object with related, unit, triggers and suites"]
    errs = [f"tests has unknown key {k}" for k in sorted(set(tests) - {"related", "unit", "triggers", "suites"})]
    cmds = []
    if "related" in tests:
        r = tests["related"]
        if not filled(r) or "{files}" not in r:
            errs.append("tests.related must be a command containing {files}")
        else:
            cmds.append(("related", r))
    if "unit" in tests:
        u = tests["unit"]
        if not filled(u) or "{tests}" not in u:
            errs.append("tests.unit must be a command containing {tests}")
        else:
            cmds.append(("unit", u))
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
            errs += [f"{w} needs a non-empty {k}" for k in need if not filled(e.get(k))]
            if key == "triggers" and not (is_strs(e.get("paths")) and e["paths"] and all(x.strip() for x in e["paths"])):
                errs.append(f"{w} needs paths: a non-empty list of globs")
            if key == "triggers" and "edits" in e and not (is_strs(e["edits"]) and e["edits"] and all(x.strip() and not re.search(r"[*?\[]", x) for x in e["edits"])):
                errs.append(f"{w} edits must be a non-empty list of exact test file paths, no globs")
            if key == "suites" and "lock" in e and not isinstance(e["lock"], bool):
                errs.append(f"{w} lock must be true or false")
            cmds += [(f"{w}.{k}", e[k]) for k in ("run", "cmd") if filled(e.get(k))]
    return errs + [f"{w} switches parallelism off ({SERIAL.search(c).group(0)}): remove the flag, the project isolates its own suites" for w, c in cmds if SERIAL.search(c)]


UX_BOOLS = ("lawsOfUx", "ia", "slop", "impeccable")
UX_PATHS = ("interaction", "glossary", "sitemap", "designSystem", "design", "product")


def ux_errs(plan, plan_path):
    """`uxChecks`: known keys only. lawsOfUx, ia, slop and impeccable are booleans; interaction, glossary, sitemap, designSystem, design and product are
    repo-relative paths that must exist (the repo root is the git top level of the plan, else two folders above it)."""
    ux = plan["uxChecks"]
    if not isinstance(ux, dict):
        return ["uxChecks must be an object"]
    errs = [f"uxChecks has an unknown key {k}: use {', '.join(UX_BOOLS + UX_PATHS)}" for k in sorted(ux) if k not in UX_BOOLS + UX_PATHS]
    errs += [f"uxChecks.{k} must be true or false" for k in UX_BOOLS if k in ux and not isinstance(ux[k], bool)]
    if ux.get("impeccable") and not ux.get("slop"):
        errs.append("uxChecks.impeccable runs inside the slop check: set slop to true or impeccable to false")
    d = os.path.dirname(os.path.abspath(plan_path))
    top = subprocess.run(["git", "-C", d, "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    root = top.stdout.strip() if top.returncode == 0 else os.path.dirname(os.path.dirname(d))
    for k in UX_PATHS:
        if k not in ux:
            continue
        v = ux[k]
        if not isinstance(v, str) or not v.strip() or os.path.isabs(v) or ".." in v.split("/"):
            errs.append(f"uxChecks.{k} must be a repo-relative path")
        elif not os.path.exists(os.path.join(root, v)):
            errs.append(f"uxChecks.{k} names {v}, which does not exist in the repo")
    return errs


def preflight_errs(plan):
    """`preflight` entries are a command string, or {cmd, neededBy}: the commands (and tasks, verify, release, build) that wait while the entry fails."""
    if "preflight" not in plan:
        return []
    pf = plan["preflight"]
    if not isinstance(pf, list):
        return ["preflight must be a list of non-empty strings"]
    errs = []
    for i, e in enumerate(pf):
        if isinstance(e, str):
            if not e.strip():
                errs.append(f"preflight must be a list of non-empty strings (or {{cmd, neededBy}}): entry {i} is empty")
        elif isinstance(e, dict) and set(e) <= {"cmd", "neededBy"} and filled(e.get("cmd")):
            nb = e.get("neededBy", ["build"])
            if not (is_strs(nb) and nb and all(re.fullmatch(TASK_ID, x) or x in NEEDED_BY for x in nb)):
                errs.append(f"preflight[{i}] neededBy must be a list of task ids (T<n>), verify, release or build")
        else:
            errs.append(f"preflight must be a list of non-empty strings (or {{cmd, neededBy}} with a cmd): entry {i} is not")
    return errs


def preflight_cmds(plan):
    return [e if isinstance(e, str) else e.get("cmd") for e in plan.get("preflight", []) if isinstance(e, str) or isinstance(e, dict)]


def production_errs(plan):
    """Refuse the commands an autonomous run must not contain: a task or plan `setup`, the plan's `tests` commands and `preflight` commands that match a production pattern."""
    pats = list(PROD_PATTERNS)
    pr = plan.get("production")
    if isinstance(pr, dict) and is_strs(pr.get("patterns", [])):
        for x in pr.get("patterns", []):
            try:
                re.compile(x)
                pats.append(x)
            except re.error:
                pass
    cmds = [("setup", plan.get("setup"))] + [(f"{m.get('id')}/{t.get('id')} {k}", t.get(k)) for m in plan.get("milestones", []) if isinstance(m, dict)
                                              for t in (m.get("tasks") or []) if isinstance(t, dict) for k in ("setup", "check")]
    tests = plan.get("tests") if isinstance(plan.get("tests"), dict) else {}
    cmds += [("tests.related", tests.get("related")), ("tests.unit", tests.get("unit"))]
    cmds += [(f"tests.{k}[{i}]", e.get(f)) for k, f in (("triggers", "run"), ("suites", "cmd")) for i, e in enumerate(tests.get(k) or []) if isinstance(e, dict)]
    cmds += [(f"preflight[{i}]", c) for i, c in enumerate(preflight_cmds(plan))]
    cmds += [(f"{k}[{i}]", c) for k in ("uxCommands", "hardenerCommands") if is_strs(plan.get(k, [])) for i, c in enumerate(plan.get(k, []))]
    errs = []
    for w, c in cmds:
        hit = next((m for p in pats if isinstance(c, str) and (m := re.search(p, c, re.I))), None)
        if hit:
            errs.append(f"{w} runs a production act ({hit.group(0)}): a run never deploys, migrates or deletes in production, name it in ownerActions for the owner")
    return errs


CHECK_DEFAULT = {"cyclomatic": 10, "crap": 6}  # the ceilings: a plan may be stricter, never looser (a ratchet)


def checks_errs(c, plan=None):
    """The plan's optional `checks` (protected, written by the design step, reviewed by the architect): deterministic checks the milestone's local gate runs.
    `complexity` is {tool, max, metric?, was?}: `metric` is cyclomatic (default, ceiling 10 per function) or crap (ceiling 6); `was` is the limit the repo enforces today, when it has one:
    `max` may only be at or below it (a threshold goes down, never up), else at or below the ceiling. `dependency_rules` is [{from, may_not_import, why?}], path globs.
    The local gate runs suites, so each declared check needs one in `tests.suites`: `check-complexity`, `check-deps`."""
    if not isinstance(c, dict) or not c or set(c) - {"complexity", "dependency_rules"}:
        return ["checks must be {complexity?, dependency_rules?} with at least one"]
    errs = []
    if "complexity" in c:
        x = c["complexity"]
        if not (isinstance(x, dict) and set(x) <= {"tool", "max", "metric", "was"} and filled(x.get("tool"))):
            errs.append("checks.complexity must be {tool, max, metric?, was?} with a non-empty tool")
        else:
            metric = x.get("metric", "cyclomatic")
            whole = lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 1  # noqa: E731
            if metric not in CHECK_DEFAULT:
                errs.append("checks.complexity metric must be cyclomatic or crap")
            elif not whole(x.get("max")) or ("was" in x and not whole(x["was"])):
                errs.append("checks.complexity max (and was) must be a whole number of 1 or more")
            else:
                ceiling = x.get("was", CHECK_DEFAULT[metric])
                if x["max"] > ceiling:
                    errs.append(f"checks.complexity max {x['max']} is above {ceiling}: a threshold only goes down, never up")
    if "dependency_rules" in c:
        rules = c["dependency_rules"]
        glob_ok = lambda g: filled(g) and not g.startswith("/") and ".." not in g.split("/")  # noqa: E731
        if not (isinstance(rules, list) and rules):
            errs.append("checks.dependency_rules must be a non-empty list of {from, may_not_import, why?}")
        else:
            for i, r in enumerate(rules):
                if not (isinstance(r, dict) and set(r) <= {"from", "may_not_import", "why"} and glob_ok(r.get("from")) and glob_ok(r.get("may_not_import"))):
                    errs.append(f"checks.dependency_rules[{i}] must be {{from, may_not_import, why?}} with relative path globs")
                elif r["from"] == r["may_not_import"]:
                    errs.append(f"checks.dependency_rules[{i}] forbids a module from importing itself")
    suites = [x.get("name") for x in ((plan or {}).get("tests") or {}).get("suites", []) if isinstance(x, dict)] if isinstance((plan or {}).get("tests"), dict) else []
    errs += [f"checks.{k} needs a suite named {name} in tests.suites: the gate runs it (references/checks.md)" for k, name in (("complexity", "check-complexity"), ("dependency_rules", "check-deps"))
             if k in c and name not in suites]
    return errs


def keys_errs(plan, plan_path="plan.md"):
    errs = []
    if "uxChecks" in plan:
        errs += ux_errs(plan, plan_path)
    if "approval" in plan and plan["approval"] not in ("plannotator", "chat"):
        errs.append('approval must be "plannotator" or "chat"')
    if "tests" in plan:
        errs += tests_errs(plan["tests"])
    if "allowTestEdits" in plan:
        errs.append("move allowTestEdits into the task that edits them")
    for k in ("hold", "setup", "product", "releaseBranch"):
        if k in plan and (not isinstance(plan[k], str) or not plan[k].strip()):
            errs.append(f"{k} must be a non-empty string")
    for k in ("uxCommands", "hardenerCommands"):  # 2.0 engine: commands the UX verifier and the hardener run
        if k in plan and not (is_strs(plan[k]) and all(x.strip() for x in plan[k])):
            errs.append(f"{k} must be a list of non-empty strings")
    if "adrs" in plan:  # 2.0 engine: the ADR files this change adds under docs/adr; the gate checks each one
        a = plan["adrs"]
        if not (is_strs(a) and all(re.fullmatch(r"docs/adr/\d{4}-[a-z0-9]+(-[a-z0-9]+)*\.md", x) for x in a)):
            errs.append("adrs must be a list of paths like docs/adr/0007-use-a-queue.md (4-digit number, lowercase slug)")
        elif len(set(a)) != len(a):
            errs.append("adrs lists a path twice")
    errs += preflight_errs(plan)
    for k in ("deployOnMerge", "continueOnOpen"):
        if k in plan and not isinstance(plan[k], bool):
            errs.append(f"{k} must be true or false")
    if "spend" in plan and plan["spend"] not in ("none", "release-pr"):
        errs.append('spend must be "none" or "release-pr"')
    for k in ("protected", "ownerActions"):
        if k in plan and not (is_strs(plan[k]) and all(x.strip() for x in plan[k])):
            errs.append(f"{k} must be a list of non-empty strings")
    if "ownerDone" in plan:  # the owner's answer to an owner-action or billing item: valid only in a plan revision the owner approves
        od = plan["ownerDone"]
        if not (isinstance(od, list) and all(isinstance(e, dict) and set(e) <= {"item", "what"} and filled(e.get("item")) and filled(e.get("what")) for e in od)):
            errs.append('ownerDone must be a list of {"item": "<item id or action text>", "what": "<what the owner did>"}')
    if "baselines" in plan:
        b = plan["baselines"]
        if not (isinstance(b, dict) and all(filled(p) and v in ("lower-is-better", "higher-is-better") for p, v in b.items())):
            errs.append('baselines must map a path to "lower-is-better" or "higher-is-better"')
    if "checks" in plan:
        errs += checks_errs(plan["checks"], plan)
    if "production" in plan:
        pr = plan["production"]
        if not (isinstance(pr, dict) and set(pr) <= {"patterns", "env"} and all(is_strs(pr.get(k, [])) and all(x.strip() for x in pr.get(k, [])) for k in ("patterns", "env"))):
            errs.append("production must be {patterns: [regexes], env: [variable names]}")
        else:
            for x in pr.get("patterns", []):
                try:
                    re.compile(x)
                except re.error as e:
                    errs.append(f"production pattern {x} is not a valid regex: {e}")
    if "kind" in plan:
        ms = plan.get("milestones", [])
        if plan["kind"] not in ("bug", "feature"):
            errs.append('kind must be "bug" or "feature"')
        elif len(ms) != 1 or len(ms[0].get("tasks", [])) != 1 or len(plan.get("requirements", [])) > 3:
            errs.append(f"kind {plan['kind']} needs exactly one milestone with one task and at most 3 requirements")
    return errs


def check(plan, plan_path="plan.md"):
    errs = []
    if not re.fullmatch(SLUG, str(plan.get("change", ""))):
        errs.append("change must be the dated slug, like 2026-11-24-search")
    if not str(plan.get("base", "")).strip():
        errs.append("missing base")
    if plan.get("merge", "auto") not in ("auto", "owner"):
        errs.append('merge must be "auto" or "owner"')
    if "integration" in plan:
        integ = plan["integration"]
        if not isinstance(integ, str) or not re.fullmatch(r"[A-Za-z0-9._/-]+", integ) or integ == plan.get("base"):
            errs.append("integration must be a branch name different from base")
    if not isinstance(plan.get("goalTurns"), int) or plan["goalTurns"] <= 0:
        errs.append("goalTurns must be a positive whole number")
    errs += keys_errs(plan, plan_path)
    reqs = set(plan.get("requirements", []))
    if not reqs:
        errs.append("plan has no requirements: list at least one, each ADDED, MODIFIED or REMOVED in delta.md")
    errs += [f"requirement id {r} must look like req-<n>" + (f" (old form: {MIGRATE})" if re.fullmatch(OLD_REQ, r) else "")
             for r in sorted(map(str, reqs)) if not re.fullmatch(REQ_ID, r)]
    ms = plan.get("milestones", [])
    covered, seen_tasks, earlier, last, seen_ms = set(), set(), set(), -1, set()
    for m in ms:
        mid = m.get("id", "?")
        if mid in seen_ms:
            errs.append(f"milestone id {mid} is not unique")
        seen_ms.add(mid)
        if "needs" in m:
            errs.append(f"{mid} needs is not allowed on a milestone: array order is the only milestone dependency")
        layer = m.get("layer")
        if layer not in LAYERS:
            errs.append(f"{mid} unknown layer {layer!r}")
        elif LAYERS.index(layer) < last:
            errs.append(f"{mid} layer {layer} goes backwards")
        else:
            last = LAYERS.index(layer)
        if "ui" in m and not isinstance(m["ui"], bool):
            errs.append(f"{mid} ui must be true or false")
        v = m.get("verifier", {})
        if not isinstance(v, dict) or v.get("model", "opus") not in ("sonnet", "opus") or v.get("effort", "high") not in ("medium", "high"):
            errs.append(f"{mid} verifier must be {{model: sonnet or opus, effort: medium or high}}")
        errs += surface_errs(m, mid) + deferred_errs(m, mid) + may_touch_errs(m, mid) + seams_errs(m, mid) + rule_errs(m, mid) + decision4_errs(m, mid)
        mc = set(m.get("covers", []))
        covered |= mc
        errs += [f"{mid} covers unknown requirement {r}" for r in sorted(mc - reqs)]
        owner, union, ids = {}, set(), set()
        for t in m.get("tasks", []):
            tid = t.get("id", "?")
            if tid in seen_tasks | ids:
                errs.append(f"task id {tid} is not unique")
            ids.add(tid)
            union |= set(t.get("covers", []))
            if "kind" in plan and not t.get("covers"):  # a bug or small feature task must prove a requirement
                errs.append(f"{mid}/{tid} covers no requirement")
            if not str(t.get("check", "")).strip():
                errs.append(f"{mid}/{tid} has an empty check")
            if t.get("effort", "medium") not in ("low", "medium", "high"):
                errs.append(f"{mid}/{tid} effort must be low, medium or high")
            if t.get("model", "sonnet") not in ("haiku", "sonnet", "opus"):
                errs.append(f"{mid}/{tid} model must be haiku, sonnet or opus")
            if not isinstance(t.get("needs", []), list):
                errs.append(f"{mid}/{tid} needs must be a list")
            else:
                errs += [f"{mid}/{tid} needs {n}, not a task of an earlier milestone" for n in t.get("needs", []) if n not in earlier]
            if not is_strs(t.get("allowTestEdits", [])):
                errs.append(f"{mid}/{tid} allowTestEdits must be a list of strings")
            errs += test_changes_errs(t, f"{mid}/{tid}")
            for f in t.get("files", []):
                if f in owner and owner[f] != tid:
                    errs.append(f"{mid} tasks {owner[f]} and {tid} both own {f}")
                owner[f] = tid
        if m.get("tasks") and union != mc:
            errs.append(f"{mid} task coverage {sorted(union)} differs from milestone covers {sorted(mc)}")
        seen_tasks |= ids
        earlier |= ids  # only tasks of finished milestones are visible to the next one
    errs += [f"requirement {r} is covered by no milestone" for r in sorted(reqs - covered)]
    errs += shared_file_errs(ms)
    return errs, len(ms), len(seen_tasks)


def shared_file_errs(ms):
    """Two tasks of different milestones that list the same file need a `needs` path (transitive) from the later task to the earlier one: without it both can be built at once and their merges conflict.
    Exact file strings only (no glob matching); two tasks of one milestone are already refused as owners of the same file."""
    needs = {t.get("id"): [n for n in t.get("needs", []) if isinstance(n, str)] if isinstance(t.get("needs", []), list) else [] for m in ms for t in m.get("tasks", [])}

    def reaches(a, b, seen=()):
        return any(n == b or (n not in seen and reaches(n, b, seen + (n,))) for n in needs.get(a, []))
    listed, errs = {}, []
    for m in ms:
        for t in m.get("tasks", []):
            for f in dict.fromkeys(t.get("files", []) if is_strs(t.get("files", [])) else []):
                for pm, pt in listed.get(f, []):
                    if pm != m.get("id") and not reaches(t.get("id"), pt):
                        errs.append(f"{m.get('id')}/{t.get('id')} and {pm}/{pt} both list {f} and {t.get('id')} does not need {pt} (transitively): "
                                    f"add `\"needs\": [\"{pt}\"]` to {t.get('id')}, or give the file to one task")
                listed.setdefault(f, []).append((m.get("id"), t.get("id")))
    return errs


def rule_errs(m, mid):
    """`securityRounds` is 1 to 3 (default 1). A milestone with `guards` states its access `rule` in one sentence and has exactly one
    `ruleTest` task: the test of that rule across every read path, so a fix starts from the rule and not from one hole at a time."""
    errs, rounds = [], m.get("securityRounds", 1)
    if not (type(rounds) is int and 1 <= rounds <= 3):
        errs.append(f"{mid} securityRounds must be a whole number from 1 to 3")
    if not m.get("guards"):
        return errs
    if not isinstance(m.get("rule"), str) or not m["rule"].strip():
        errs.append(f"{mid} has guards but no rule: write who may read or change the guarded data in one sentence")
    tasks = m.get("tasks") or []
    tests = [t.get("id") for t in tasks if t.get("ruleTest") is True]
    if tasks and len(tests) != 1:
        errs.append(f"{mid} has guards and needs exactly one task with \"ruleTest\": true (it has {len(tests)}): the test of the rule across every read path")
    return errs


def next_step(err, plan_path):
    """The one next step for a refusal (D8): OPEN when only the owner can approve it, FIX <command> when the plan or its files need editing. DECIDE and RETRY come from the scripts that record them."""
    if "owner approves a new revision" in err or "protected path" in err or "does not descend from the owner" in err:
        return f"OPEN record an open item for the owner (task-step.py open): {err[:80]}"
    return f"FIX edit the plan or file named above, then run: python3 check-plan.py {plan_path}"


PATH_IN_TICKS = re.compile(r"`([\w@.\-\[\]()]+(?:/[\w@.\-\[\]()*]+)+\.\w{1,6})`")  # a backticked path with a directory and an extension


def req_files_errs(plan, lines):
    """A requirement whose delta line names a file that no task owns (`files`, `allowTestEdits`) and no milestone's `mayTouch` covers: its gap fix could not own that file, and every round
    spent finding that out is a verifier round (the 0.21 runs lost 18 and 31 hours to it). A protected path is the owner's and never counts."""
    ms = [m for m in plan.get("milestones", []) if isinstance(m, dict)]
    owned = [f for m in ms for t in (m.get("tasks") or []) if isinstance(t, dict) for f in [*(t.get("files") or []), *(t.get("allowTestEdits") or [])] if isinstance(f, str)]
    owned += [g for m in ms for g in (m.get("mayTouch") or []) if isinstance(g, str)]
    covered = lambda p: any(p == f or fnmatch.fnmatch(p, f) or (f.endswith("/") and p.startswith(f)) for f in owned)  # noqa: E731
    return [f"requirement {r} names {p}, which no task owns and no milestone's mayTouch covers: add it to a task's `files` or a milestone's `mayTouch` before approval"
            for r in plan.get("requirements", []) for p in dict.fromkeys(PATH_IN_TICKS.findall(lines.get(r, ""))) if not covered(p) and not is_protected(p, plan)]


# ---- a plan revision carries the run's records ----
LOG_LINE = re.compile(r"^(?:\d\d:\d\d )?(?:GAP-FIX|DECIDED) \S.*$", re.M)  # the progress-log lines the scripts read (`GAP-FIX <M> round=<n> files=...`, `DECIDED <M> <what>: <why>`)


def _show(plan_path, ref, name):
    d = os.path.dirname(os.path.abspath(plan_path))
    pre = subprocess.run(["git", "-C", d, "rev-parse", "--show-prefix"], capture_output=True, text=True).stdout.strip()
    p = subprocess.run(["git", "-C", d, "show", f"{ref}:{pre}{name}"], capture_output=True, text=True)
    return p.stdout if p.returncode == 0 else None


def run_refs(plan_path, plan):
    """The refs that hold what the run recorded: the local integration ref and every milestone branch of the change."""
    d, slug = os.path.dirname(os.path.abspath(plan_path)), plan.get("change", "")
    p = subprocess.run(["git", "-C", d, "for-each-ref", "--format=%(refname)", f"refs/factory/{slug}/integration", f"refs/heads/milestone/{slug}-*"], capture_output=True, text=True)
    return p.stdout.split()


def _entries(plan):
    """[(kind, milestone, task, entry)] of the DECIDED json entries a run writes: a milestone's or task's `decided` list and a task's `testChanges` entries whose why starts with DECIDED."""
    found = []
    for m in plan.get("milestones", []):
        if not isinstance(m, dict):
            continue
        found += [("decided", m.get("id"), None, e) for e in (m.get("decided") if isinstance(m.get("decided"), list) else [])]
        for t in (m.get("tasks") or []):
            if isinstance(t, dict):
                found += [("decided", m.get("id"), t.get("id"), e) for e in (t.get("decided") if isinstance(t.get("decided"), list) else [])]
                found += [("testChanges", m.get("id"), t.get("id"), e) for e in (t.get("testChanges") if isinstance(t.get("testChanges"), list) else [])
                          if isinstance(e, dict) and str(e.get("why", "")).startswith("DECIDED")]
    return found


def missing_records(plan_path, refs):
    """(log lines, entries, fix tasks, fix milestones) that `refs` carry and the working plan.md and fixes.md lack."""
    text = open(plan_path, encoding="utf-8").read()
    bm = block_match(text)
    have_log, have = set(LOG_LINE.findall(text[bm.end():])), _entries(json.loads(bm.group(1)))
    fx_path = os.path.join(os.path.dirname(os.path.abspath(plan_path)), "fixes.md")
    fx = read_fixes(open(fx_path, encoding="utf-8").read()) if os.path.exists(fx_path) else {}
    have_t, have_m = {t.get("id") for t in fx.get("tasks", [])}, {m.get("id") for m in fx.get("milestones", [])}
    lines, entries, tasks, mss = [], [], [], []
    for ref in refs:
        t = _show(plan_path, ref, os.path.basename(plan_path))
        if t:
            try:
                b = block_match(t)
                theirs = _entries(json.loads(b.group(1)))
            except ValueError:
                continue
            lines += [x for x in LOG_LINE.findall(t[b.end():]) if x not in have_log and x not in lines]
            entries += [e for e in theirs if e not in have and e not in entries]
        f = _show(plan_path, ref, "fixes.md")
        if f:
            try:
                d = read_fixes(f)
            except ValueError:
                continue
            tasks += [x for x in d.get("tasks", []) if x.get("id") not in have_t and x.get("id") not in {y.get("id") for y in tasks}]
            mss += [x for x in d.get("milestones", []) if x.get("id") not in have_m and x.get("id") not in {y.get("id") for y in mss}]
    return lines, entries, tasks, mss


def revision_errs(plan_path, plan, refs=None):
    """A revision that drops what the run recorded (GAP-FIX and DECIDED log lines, DECIDED json entries, fixes.md tasks): one error per kind, with the command that carries them over."""
    try:
        lines, entries, tasks, mss = missing_records(plan_path, refs if refs is not None else run_refs(plan_path, plan))
    except (OSError, ValueError):
        return []
    errs = []
    if lines:
        errs.append(f"the plan drops {len(lines)} run record(s) of the progress log, e.g. `{lines[0][:90]}`")
    if entries:
        errs.append(f"the plan drops {len(entries)} DECIDED entr{'y' if len(entries) == 1 else 'ies'}, e.g. {entries[0][0]} of {entries[0][1]}{'/' + entries[0][2] if entries[0][2] else ''}")
    if tasks or mss:
        errs.append(f"fixes.md drops {len(tasks)} fix task(s){' and ' + str(len(mss)) + ' follow-up milestone(s)' if mss else ''}, e.g. {(tasks or mss)[0].get('id')}")
    return errs


def carry(plan_path, refs=None):
    """Write what a revision dropped back into plan.md (log lines, DECIDED entries with the file or glob they allow) and fixes.md (tasks, follow-up milestones); returns (lines, entries, tasks) counts. Idempotent."""
    text = open(plan_path, encoding="utf-8").read()
    plan = json.loads(block_text(text))
    lines, entries, tasks, mss = missing_records(plan_path, refs if refs is not None else run_refs(plan_path, plan))
    kept = 0
    ms = {m.get("id"): m for m in plan.get("milestones", []) if isinstance(m, dict)}
    for kind, mid, tid, e in entries:
        m = ms.get(mid)
        t = next((x for x in (m or {}).get("tasks", []) if x.get("id") == tid), None) if tid else None
        if m is None or (tid and t is None):
            continue  # the revision removed that milestone or task: nothing to hang the entry on
        kept += 1
        if kind == "testChanges":
            t.setdefault("testChanges", []).append(e)
            if e.get("file") and e["file"] not in t.setdefault("allowTestEdits", []):
                t["allowTestEdits"].append(e["file"])
        elif t is not None:
            t.setdefault("decided", []).append(e)
            if e.get("file") and e["file"] not in t.setdefault("files", []):
                t["files"].append(e["file"])
        else:
            m.setdefault("decided", []).append(e)
            if e.get("mayTouch") and e["mayTouch"] not in m.setdefault("mayTouch", []):
                m["mayTouch"].append(e["mayTouch"])
    bm = block_match(text)
    if kept:
        text = text[:bm.start(1)] + json.dumps(plan, indent=1) + "\n" + text[bm.end(1):]
    if lines:
        text = text.rstrip("\n") + "\n" + "\n".join(lines) + "\n"
    open(plan_path, "w", encoding="utf-8").write(text)
    if tasks or mss:
        fx_path = os.path.join(os.path.dirname(os.path.abspath(plan_path)), "fixes.md")
        if os.path.exists(fx_path):
            ftext = open(fx_path, encoding="utf-8").read()
        else:
            ftext = "# Fixes\n\nRun-added fix tasks, carried over by `check-plan.py --carry`.\n\n```json fixes\n" + json.dumps({"milestones": [], "tasks": []}) + "\n```\n"
        d = read_fixes(ftext)
        d["milestones"], d["tasks"] = d.get("milestones", []) + mss, d.get("tasks", []) + tasks
        fm = FIX_BLOCK.search(ftext)
        open(fx_path, "w", encoding="utf-8").write(ftext[:fm.start(1)] + json.dumps(d, indent=1) + "\n" + ftext[fm.end(1):])
    return len(lines), kept, len(tasks) + len(mss)


def main():
    args = sys.argv[1:]
    every = "--all" in args
    args = [a for a in args if a != "--all"]
    vals = {}
    for flag in ("--approved", "--owner", "--approved"):  # the two may come in either order, after the plan path
        if flag not in vals and flag in args and args.index(flag) == len(args) - 2:
            args, vals[flag] = args[:-2], args[-1]
    approved, owner = vals.get("--approved"), vals.get("--owner")
    if len(args) == 3 and args[1] == "--fixes":  # check-plan.py <plan.md> --fixes <fixes.md>
        errs = fixes_errs(load(args[0]), open(args[2], encoding="utf-8").read())
        for e in errs:
            print(f"PLAN FAIL {e}")
            print("NEXT: FIX change fixes.md as the line above says (plan.md is never edited), then run the same command again")
        if not errs:
            print(f"FIXES OK {len(read_fixes(open(args[2], encoding='utf-8').read()).get('tasks', []))} tasks")
        return 1 if errs else 0
    if len(args) >= 2 and args[1] in ("--revises", "--carry"):  # check-plan.py <plan.md> --revises|--carry [<ref>...]: the refs hold the run's records (default: the integration ref and every milestone branch)
        plan_path, refs = args[0], args[2:] or None
        if args[1] == "--carry":
            n = carry(plan_path, refs)
            print(f"CARRIED {n[0]} log line(s), {n[1]} DECIDED entr{'y' if n[1] == 1 else 'ies'}, {n[2]} fix task(s)")
            return 0
        errs = revision_errs(plan_path, load(plan_path), refs)
        for e in errs:
            print(f"PLAN FAIL {e}")
        if errs:
            print(f"NEXT: FIX run `python3 .factory/check-plan.py {plan_path} --carry` (it writes them back into plan.md and fixes.md), commit, then run the same command again")
        else:
            print("REVISION OK nothing the run recorded is dropped")
        return 1 if errs else 0
    if len(args) != 1 or (owner and not approved):
        print("usage: check-plan.py <plan.md> [--all] [--approved <sha> [--owner <sha>]] | <plan.md> --fixes <fixes.md>", file=sys.stderr)
        print("NEXT: FIX run check-plan.py with the plan path and, for a decided revision, --approved <revision> --owner <owner sha>", file=sys.stderr)
        return 2
    errs, nm, nt, notes = validate(args[0], approved, every, owner)
    for n in notes:
        print(f"PLAN NOTE {n}")
    for e in errs:
        print(f"PLAN FAIL {e}")
        print(f"NEXT: {next_step(e, args[0])}")
    if not errs:
        print(f"PLAN OK {nm} milestones {nt} tasks")
        if every and (nxt := next_line(load(args[0]))):
            print(nxt)
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
