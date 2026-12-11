#!/usr/bin/env python3
"""Usage: factory-status.py --json [--roots DIR ...]
       factory-status.py --repo DIR --line
       factory-status.py --stats [--roots DIR ...]
The one reader of factory state. It stores nothing (only a 60 s `gh` cache in ~/.factory/cache/) and derives everything from what the factory writes:
the `json factory` block and the progress log in changes/<slug>/plan.md, <worktree>/.factory/state/<M>.json, `git worktree list`, and `gh pr list`.
Needs python3 and git; `gh` is optional (without it `prs` is empty and a waiting release PR is not seen). Env FACTORY_HOME overrides ~/.factory.

--json   every git repo under the roots (default ~/projects, depth 3, dot folders, node_modules and .worktrees skipped) that has a factory change under changes/ (a plan with a `json factory` block, or an intent.md with outcome-<n> ids):
  {"generated": iso, "warnings": [str], "projects": [{"repo", "name", "changes": [{"slug", "title", "column", "stage", "approved": bool, "approvedSha", "approvedAt", "integration", "doneAt",
     "outcomes": [{"id", "text"}], "requirementCount", "milestones": [{"id", "title", "layer", "risky", "requirements", "branch", "state", "tasks": [{"id", "state", "title", "model", "effort"}],
     "gapRound", "gapRounds", "verifier": {"result", "sha", "reqs"}, "security": {"result", "sha", "round"} | null}], "current": {...} | null, "needs": need | null, "needsAll": [need],
     "questions": [{"id", "milestone", "text", "source", "open", "at"}], "failures": [{"milestone", "text", "sha", "at", "kind", "reqs"}],
     "run": {"state", "lastActivity", "lastEndState" (WAITING while the run waits for a producer), "waiting": {"what", "since"} | null, "worktree", "logLines"}, "prs": [{"number", "url", "title", "state"}]}]}]}
  need = {"kind", "text", "cmd", "where", "since", "milestone", "short", "agent"}. `short`: the ask as a label of at most 32 chars (the ledger item's own `question`, else the text with markdown, ids, URLs, parentheses and a leading `Question:`/`Owner` stripped, first clause, cut at a word).
  `agent`: true when the ask is factory work, not an owner decision (kind in RUN_KINDS, or a test/gate-defect text that is not on the CLOSED list; approve-plan, release-pr, gallery, hold-review, owner-action, billing, credential and paid never). Display only. Full contract: references/board.md.
  column: needs-you | building | ready | backlog | done. stage: intent | plan | ready | building | done. need kind: approve-plan | blocked | parked | carried | hold-review | gallery | release-pr | question.
  milestone state: pending | building | incomplete | blocked | hold | merged | shipped. task state: pending | building | done | failed. pr state: open | draft. Unknown values are null, never invented.
--stats  one line per change with a ledger: first-pass acceptance (milestones whose first verifier report was a PASS / milestones reported on), question rate (owner items per milestone with tasks), time per milestone (first ledger record to its merge), run-score hits per scorer id (`scores`, only when there are any).
         The same numbers are `stats` {firstPass: {passed, total}, parks: {count, milestones}, durations: [{id, seconds}]} on each change in --json.
--line   the band line for the repo DIR (a worktree is fine): one segment per change that is building, needs you or is PARKED, ask first, joined by "  |  ", each at most ~45 chars:
         `acme-web M4a 10/27 · T2/6 · 38m` | `acme-web M4a 10/27 · gap fix 2/3 · 38m` | `acme-web M3 · ❗ Approve the visual review? · 14m` | `acme-web M4a 10/27 · T2/6 · ❗ 6 asks · 7d`
         | `acme-web M1 · fixing: flaky test · 12m` (agent work only, no ❗) | `acme-web · M4 parked`. The age after an ask is how long it has waited. Nothing, exit 0, when nothing qualifies.

2.0 runs (the engine's run record at refs/factory/<run-id>/run in the repo's git, one JSON document): a repo that has one is read from the record instead of the 1.x ledger, and every run becomes a card
  in `changes` with `engine: {status, step, visit, started, stats}` (run id as slug with `/` as `-`, a child run `<parent>/<milestone>` as milestone). `needs` holds the open question of a blocked or parked run, and `❗` means exactly that
  (the record mirrors the issue's factory:blocked / factory:parked label and wins). The band segment is `<project> [<milestone>] · <step> #<visit> · ❗ <short question> · <age>`; --stats prints visits, questions, cost and time from events.jsonl.
  1.x runs are read as before.

How state is read (the log is free text, so these are the rules, most conservative reading wins):
- approved: the plan's progress log has `approved: <sha>`. No such line, no approval.
- A progress entry starts at a heading or a dated line (else at each paragraph). Its first milestone id (M<n>[letter], the heading's first) is its subject. Its state is the
  last SHIPPED / HOLD / BLOCKED / INCOMPLETE in its heading line or at the start of a later line (`BLOCKED: ...`, `State: HOLD`); `HOLD pending` does not count; `HOLD-MERGED <M>` marks it merged. The last entry for a milestone wins; a later entry that gives no end state (or says it `supersedes the BLOCKED`) turns a blocked or incomplete milestone back to building.
  Verifier: `VERIFY <M> PASS|FAIL <sha>` lines, or the bullet `- **Verifier on <sha>:** ...` (FAIL when it says FAIL or `Bugs:`, else PASS); the latest wins. Security: the latest `SECURITY-REVIEW <M> round=<n> sha=<sha> result=<R>`.
  Task titles: a JSON `title`, else the heading text of `- **T1 title (effort).**` / `- **T1:** Title.`; never a `Covers ...` line.
  The freshest copy of plan.md (main checkout or a milestone worktree) wins, older copies fill the gaps.
- building: the milestone's state file changed in the last 15 minutes, or an unmerged task worktree (branch <slug>-<M>-<T>) of the current milestone exists.
  A task is done when the state file records it merged (or empty) or its `factory-merge: <branch>` commit is on the milestone branch. `since` is when the state file was created (else last changed).
- board lines (QUESTION, ANSWERED, DECIDED, VERIFY, ERROR) are read one per line, each once; `[NEEDS CLARIFICATION: ...]` in delta.md is an open question.
- gap rounds: the highest `GAP-FIX <M> round=<n>` line; the cap is the milestone's gapRounds (default 3).
- Not read: whether an approved revision still matches the files (that needs check-plan.py --approved), a PR's merged state, deploy state.
"""
import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

BLOCK = re.compile(r"^```json c?factory[ \t]*\n(.*?)^```", re.S | re.M)  # check-plan.py's fence, plus the old plugin name `cfactory`; no import, this file runs from ~/.factory/bin too
ACTIVE_SECS = 15 * 60
CACHE_SECS = 60
MS = r"M\d+[a-z]?(?:-fix)?"  # `M<x>-fix`: a follow-up milestone the run defined in fixes.md
STATE_RE = re.compile(r"\b(SHIPPED|BLOCKED|INCOMPLETE|HOLD)\b(?!-)(?!\s+pending)")  # "(HOLD pending)" says a hold is coming, not that it is here
LINE_STATE = re.compile(r"^\s*(?:[-*]\s*)?(?:state|status)?\s*:?\s*(SHIPPED|BLOCKED|INCOMPLETE|HOLD)\b(?!-)(?!\s+pending)", re.I)
SUPERSEDES = re.compile(r"\bsupersed\w*\s+(?:the\s+)?(?:SHIPPED|BLOCKED|INCOMPLETE|HOLD)\b")
MERGED_RE = re.compile(r"\bHOLD-MERGED\s+(" + MS + r")\b")
STATE_NAME = {"SHIPPED": "shipped", "BLOCKED": "blocked", "INCOMPLETE": "incomplete", "HOLD": "hold"}
DONE = ("shipped", "merged")
SKIP_DIRS = {".worktrees", "node_modules", ".git"}


def home():
    return Path(os.environ.get("FACTORY_HOME") or Path.home() / ".factory")


def read(path):
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None


def run(cmd, cwd, timeout=10):
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.stdout if p.returncode == 0 else None


def as_int(v, default):
    """Plan files are untrusted: a count is an int or the default, never a string that could carry markup."""
    return v if isinstance(v, int) and not isinstance(v, bool) else default


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def find_repos(roots, depth=3):
    found = []
    for root in roots:
        root = Path(root).expanduser()
        base = len(root.parts)
        for d, dirs, _ in os.walk(root):
            if (Path(d) / ".git").is_dir():  # a main checkout; a linked worktree has a .git file and is reached through its repo
                if (Path(d) / "changes").is_dir() or any(Path(d).glob(".worktrees/*/changes")) or run_refs(Path(d)):
                    found.append(Path(d))
                dirs[:] = []
            elif len(Path(d).parts) - base >= depth:
                dirs[:] = []
            else:
                dirs[:] = [x for x in dirs if x not in SKIP_DIRS and not x.startswith(".")]
    return sorted(set(found))


def worktrees(repo):
    """[(path, branch)] from `git worktree list`, the main checkout included; branch is '' when detached."""
    out = run(["git", "-C", str(repo), "worktree", "list", "--porcelain"], None) or ""
    res = []
    for block in out.split("\n\n"):
        path = branch = ""
        for line in block.splitlines():
            if line.startswith("worktree "):
                path = line[9:]
            elif line.startswith("branch refs/heads/"):
                branch = line[18:]
        if path:
            res.append((Path(path), branch))
    return res or [(Path(repo), "")]


def open_prs(repo):
    """Open PRs of the repo from `gh` (cached 60 s); [] when gh is missing, fails or is slow."""
    cache = home() / "cache" / f"gh-{hashlib.sha1(str(repo).encode()).hexdigest()[:12]}.json"
    try:
        if time.time() - cache.stat().st_mtime < CACHE_SECS:
            return json.loads(cache.read_text())
    except (OSError, ValueError):
        pass
    out = run(["gh", "pr", "list", "--state", "open", "--limit", "100", "--json", "number,title,url,headRefName,isDraft,reviewDecision"], str(repo))
    try:
        prs = json.loads(out) if out else []
    except ValueError:
        prs = []
    if out is not None and isinstance(prs, list):
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(prs))
        except OSError:
            pass
    return prs if isinstance(prs, list) else []


ENTRY_START = r"#{1,6}\s|\s*(?:[-*]\s+)?\W*\d{4}-\d{2}-\d{2}"
TS_RE = re.compile(r"(\d{4}-\d{2}-\d{2})(?:[ T,]+(\d{1,2}:\d{2}))?")
HM_RE = re.compile(r"^\W*(\d{1,2}:\d{2})\b")
LEAD_TS = re.compile(r"^(?:\d{4}-\d{2}-\d{2}[ T,]*)?(?:\d{1,2}:\d{2}\s*[-:,]?\s*)?")
REQS = r"(req-\d+(?:[ ,]+req-\d+)*)"
LINE_KINDS = (
    ("question", re.compile(r"QUESTION (" + MS + r") (q\d+):\s*(.+)")),
    ("answered", re.compile(r"ANSWERED (" + MS + r") (q\d+):\s*(.+)")),
    ("decided", re.compile(r"DECIDED (" + MS + r") (q\d+):\s*(.+)")),  # the run took the recommended option itself: closed, listed as decided, never a need
    ("verify-pass", re.compile(r"VERIFY (" + MS + r") PASS ([0-9a-f]{7,40})\b")),
    ("verify-fail", re.compile(r"VERIFY (" + MS + r") FAIL ([0-9a-f]{7,40}) " + REQS + r":\s*(.+)")),
    ("error", re.compile(r"ERROR (" + MS + r"):\s*(.+)")),
    ("parked", re.compile(r"PARKED (" + MS + r"):\s*(.+)")),  # a milestone the run parked and went on without: needs the owner's choice
    ("carried", re.compile(r"CARRIED (" + MS + r") -> (" + MS + r"):\s*(.+)")),  # a finding the run carried into the next milestone: attention until RESOLVED
    ("resolved", re.compile(r"RESOLVED (" + MS + r") (\S+)")),
    ("security", re.compile(r"(?:[A-Za-z ]+:\s*)?SECURITY-REVIEW (" + MS + r") round=(\d+) sha=([0-9a-f]{7,40}) result=(\w+)")),
)
VERIFIER_RE = re.compile(r"Verifier(?: on ([0-9a-f]{7,40}))?:\s*(.+)")  # the prose bullet `- **Verifier on <sha>:** req-1 PASS; ...`


def to_iso(date, hm=None):
    """Log times carry no zone: a date with a time is read as this machine's local time and written as UTC; a bare date stays `YYYY-MM-DD`."""
    if not hm:
        return date
    try:
        return datetime.strptime(f"{date} {hm}", "%Y-%m-%d %H:%M").astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return date


def stamp_of(line, head_ts):
    """The line's own time when it carries one (`2026-11-28 10:05` or `19:44` after the entry's date), else the entry heading's, else None."""
    m = TS_RE.search(line[:40])
    if m:
        return to_iso(m.group(1), m.group(2))
    h = HM_RE.match(line)
    if h and head_ts:
        return to_iso(head_ts[0], h.group(1))
    return head_ts and to_iso(*head_ts)


def log_entries(log):
    """The progress log as entries (lists of lines): each starts at a heading or dated line, else at each paragraph."""
    log = re.sub(r"<!--.*?-->", "", log, flags=re.S)
    lines = log.splitlines()
    marked = any(re.match(ENTRY_START, ln) for ln in lines)
    entries, prev_blank = [], True
    for ln in lines:
        starts = re.match(ENTRY_START, ln) if marked else (prev_blank and ln.strip())
        if starts or not entries:
            entries.append([])
        entries[-1].append(ln)
        prev_blank = not ln.strip()
    return entries


def entry_milestones(e, ids):
    """The milestones an entry names: those of its heading, else of its text; the first is its subject."""
    head = re.sub(r"[*_`]", "", e[0])
    return [m for m in re.findall(r"\b(" + MS + r")\b", head) if m in ids] or [m for m in re.findall(r"\b(" + MS + r")\b", "\n".join(e)) if m in ids]


def log_events(log, ids):
    """([(milestone, state, note, at)] in log order, {milestone: highest GAP-FIX round}) from the free-text progress log."""
    entries = log_entries(log)
    events = []
    for e in entries:
        text = "\n".join(e)
        head = re.sub(r"[*_`]", "", e[0])
        hm = TS_RE.search(head)
        head_ts = (hm.group(1), hm.group(2)) if hm else None
        at = head_ts and to_iso(*head_ts)
        head_state = SUPERSEDES.sub("", head)  # "supersedes the BLOCKED of ..." retires a state, it does not set one
        cand = [(i, STATE_RE.findall(head_state)[-1]) for i in [0] if STATE_RE.search(head_state)]  # the entry's heading names its state anywhere in the line
        for i, ln in enumerate(e[1:], 1):  # a later line only when it starts with the state word ("BLOCKED: ...", "State: HOLD")
            lm = LINE_STATE.match(re.sub(r"[*_`]", "", ln))
            if lm and lm.group(1) == lm.group(1).upper():
                cand.append((i, lm.group(1)))
        found = entry_milestones(e, ids)
        if found and cand:
            i, st = cand[-1]
            events.append((found[0], STATE_NAME[st], re.sub(r"[*_`#>]+", "", e[i]).strip()[:200], stamp_of(re.sub(r"[*_`#>]+", "", e[i]).strip(), head_ts) if i else at))
        elif found:
            events.append((found[0], "progress", "", at))  # a later entry with no end state: it retires an older BLOCKED / INCOMPLETE
        events += [(m, "merged", "", at) for m in MERGED_RE.findall(text) if m in ids]
    gaps = {}
    gap_files = {}
    for m, r, f in re.findall(r"^GAP-FIX (" + MS + r")(?: round=(\d+))?(?: files=(\S*))?", re.sub(r"<!--.*?-->", "", log, flags=re.S), re.M):
        gaps[m] = max(gaps.get(m, 0), int(r or 1))
        gap_files[(m, int(r or 1))] = f
    return events, gaps, gap_files


def log_records(log, ids):
    """The board's fixed one-line formats, in log order, each once (plan.md copies repeat the log):
    {"questions": [{id, milestone, text, at}], "answered": {(milestone, id): text}, "verifies": [{milestone, result, sha, reqs, text, at}], "errors": [{milestone, text, at}]}."""
    out = {"questions": [], "answered": {}, "verifies": [], "errors": [], "security": [], "parked": [], "carried": [], "resolved": set()}
    seen = set()
    for e in log_entries(log):
        hm = TS_RE.search(re.sub(r"[*_`]", "", e[0]))
        head_ts = (hm.group(1), hm.group(2)) if hm else None
        subject = (entry_milestones(e, ids) or [None])[0]
        for ln in e:
            plain = re.sub(r"[*_`]", "", ln).strip()
            plain = re.sub(r"^[-*]\s+", "", plain)
            body = plain[LEAD_TS.match(plain).end():]
            vm = VERIFIER_RE.match(body)
            if vm and subject and (vm.group(1) or "PASS" in vm.group(2) or "FAIL" in vm.group(2)):
                key = ("verifier-prose", subject, body)
                if key not in seen:
                    seen.add(key)
                    txt = vm.group(2)
                    failed = "FAIL" in txt or "Bugs:" in txt
                    reqs = re.findall(r"(req-\d+)\s+FAIL", txt)
                    out["verifies"].append({"milestone": subject, "result": "FAIL" if failed else "PASS" if "PASS" in txt else None, "sha": vm.group(1), "reqs": reqs,
                                            "text": f"Verifier {'FAIL' if failed else 'PASS'}" + (f" on {vm.group(1)[:7]}" if vm.group(1) else "") + f": {txt.strip()[:300]}", "at": stamp_of(plain, head_ts), "n": len(seen)})
                continue
            for kind, rx in LINE_KINDS:
                m = rx.match(body)
                if not m or m.group(1) not in ids:
                    continue
                key = (kind,) + m.groups()
                if key in seen:
                    break
                seen.add(key)
                n = len(seen)
                at = stamp_of(plain, head_ts)
                g = m.groups()
                if kind == "question":
                    out["questions"].append({"id": g[1], "milestone": g[0], "text": g[2].strip()[:300], "at": at, "n": n})
                elif kind == "answered":
                    out["answered"][(g[0], g[1])] = g[2].strip()[:300]
                elif kind == "decided":
                    out["answered"][(g[0], g[1])] = g[2].strip()[:300]
                    q = next((x for x in out["questions"] if (x["milestone"], x["id"]) == (g[0], g[1])), None)
                    if q:
                        q["decided"] = True
                    else:
                        out["questions"].append({"id": g[1], "milestone": g[0], "text": g[2].strip()[:300], "at": at, "n": n, "decided": True})
                elif kind == "security":
                    out["security"].append({"milestone": g[0], "result": g[3].upper(), "sha": g[2][:7], "round": int(g[1])})
                elif kind == "verify-pass":
                    out["verifies"].append({"milestone": g[0], "result": "PASS", "sha": g[1], "reqs": [], "text": f"Verifier PASS on {g[1][:7]}.", "at": at, "n": n})
                elif kind == "verify-fail":
                    reqs = re.findall(r"req-\d+", g[2])
                    out["verifies"].append({"milestone": g[0], "result": "FAIL", "sha": g[1], "reqs": reqs, "text": f"Verifier FAIL {', '.join(reqs)}: {g[3].strip()[:300]}", "at": at, "n": n})
                elif kind == "parked":
                    out["parked"].append({"milestone": g[0], "text": g[1].strip()[:300], "at": at})
                elif kind == "carried":
                    out["carried"].append({"milestone": g[1], "from": g[0], "rule": g[2].split(":")[0].strip(), "text": g[2].strip()[:300], "at": at})
                elif kind == "resolved":
                    out["resolved"].add((g[0], g[1]))
                else:
                    out["errors"].append({"milestone": g[0], "text": g[1].strip()[:300], "at": at, "n": n})
                break
    return out


def merged_into_target(repo, change, plan, mid):
    """True when milestone/<change>-<mid> is an ancestor of the plan's target (integration, else base), by local refs only: origin/ first, then local. Never raises."""
    target = plan.get("integration") or plan.get("base")
    if not isinstance(target, str) or not target:
        return False
    branch = f"milestone/{change}-{mid}"
    for pre in ("origin/", ""):
        if run(["git", "-C", str(repo), "rev-parse", "--verify", "-q", f"{pre}{branch}"], None, 3) is None or run(["git", "-C", str(repo), "rev-parse", "--verify", "-q", f"{pre}{target}"], None, 3) is None:
            continue
        try:
            tips = [run(["git", "-C", str(repo), "rev-parse", f"{pre}{x}"], None, 3) for x in (branch, target)]
            # a branch still at the target's tip was just cut, not merged (shortcut: a fast-forward merge reads as not merged until the target moves on)
            return tips[0] != tips[1] and subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", f"{pre}{branch}", f"{pre}{target}"], capture_output=True, timeout=5).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False
    return False


def fmt_age(secs):
    m = max(int(secs // 60), 0)
    return f"{m}m" if m < 60 else f"{m // 60}h{m % 60:02d}m" if m < 24 * 60 else f"{m // 1440}d"


def _after_block(text):
    m = BLOCK.search(text or "")
    return text[m.end():] if m else ""


def _blank(slug):
    return {"slug": slug, "title": slug, "column": "backlog", "stage": "intent", "approved": False, "approvedSha": None, "approvedAt": None,
            "integration": None, "doneAt": None, "stats": None, "outcomes": [], "requirementCount": 0, "milestones": [], "current": None,
            "needs": None, "needsAll": [], "items": [], "waitCount": 0, "runCount": 0, "questions": [], "failures": [],
            "run": {"state": "idle", "lastActivity": None, "lastEndState": None, "worktree": None, "logLines": []}, "prs": []}


def _short(text, n):
    text = re.sub(r"[*_`]", "", text or "").strip()
    return text[:n].rstrip() or None


def prose_titles(text):
    """({milestone: title}, {task: title}) from the plan's prose (before the json block): `### M1 layer: Title` headings and `- **T1:** Title. ...` bullets. Absent -> missing, never invented."""
    ms, ts = {}, {}
    for ln in (text or "").splitlines():
        m = re.match(r"#{2,5}\s+(?:Milestone\s+)?(" + MS + r")\b[\s:—–-]*(.*)$", ln)
        if m and _short(m.group(2), 120):
            ms.setdefault(m.group(1), _short(m.group(2), 120))
        t = re.match(r"\s*[-*]\s+\*\*(T\d+)\b([^*]*)\*\*\s*(.*)$", ln)
        if t:
            label = re.sub(r"\([^)]*\)", "", t.group(2)).strip(" :.—–-")  # `**T60 rule test (high effort, 1 file).**` -> "rule test"
            first = re.split(r"\.\s|\sCovers\b|\sOwns\b", t.group(3), maxsplit=1)[0].rstrip(".")
            title = label or ("" if re.match(r"Covers\b", first) else first)  # never a requirements line
            if _short(title, 100):
                ts.setdefault(t.group(1), _short(title, 100))
    return ms, ts


def intent_outcomes(text):
    return [{"id": i, "text": _short(t, 300) or ""} for i, t in re.findall(r"^\s*-\s*(outcome-\d+)\s*:\s*(.+)$", text or "", re.M)]


def _has_github(repo):
    return "github.com" in (run(["git", "-C", str(repo), "remote", "get-url", "origin"], None) or "")


def ledger_records(repo, slug):
    """The run's ledger (git ref refs/factory/<slug>/ledger, file ledger.jsonl) as a list of records; [] when there is none. Same fold as ledger.py, copied: this file runs from ~/.factory/bin too."""
    text = run(["git", "-C", str(repo), "show", f"refs/factory/{slug}/ledger:ledger.jsonl"], None) or ""
    out = []
    for ln in text.splitlines():
        try:
            r = json.loads(ln)
            if isinstance(r, dict) and isinstance(r.get("t"), str):
                out.append(r)
        except ValueError:
            pass
    return out


def ledger_items(recs):
    """[open item records] in the ledger: an `open` record with no `resolve` that names its id (or its `M:rule` key)."""
    found = {}
    for r in recs:
        if r["t"] == "open" and isinstance(r.get("id"), str):
            found[r["id"]] = r
        elif r["t"] == "resolve":
            for i in list(found.values()):
                if r.get("id") == i["id"] or (r.get("key") and r["key"] == f"{i.get('M')}:{i.get('rule')}"):
                    found.pop(i["id"], None)
        elif r["t"] == "escalate" and r.get("id") in found:  # a run-class item the run gave up on: only the owner clears it now
            found[r["id"]] = {**found[r["id"]], "escalated": True}
    return list(found.values())


RUN_KINDS = ("builder", "setup", "ux", "suite", "conflict", "flaky")  # copied from task-step.py: this file runs from ~/.factory/bin
NEEDS = re.compile(r"\bNeeds?:\s*([^\n]*)", re.I)
SAME = re.compile(r"\bsame (?:choice |decision |question )?as ((?:[a-z]+-)+\d+)", re.I)
OWNER_KINDS = ("owner-action", "billing")  # the closed-list constants below are copied from task-step.py
CLOSED = re.compile(r"\b(production release|release to production|delete (?:the )?(?:production )?data|drop (?:the )?(?:table|database)|real secret|accept(?:ing)?\b[^|]{0,80}\b(?:High|Critical)\b)", re.I)
WIDER = re.compile(r"approve (?:the |these )?files in a plan revision|protected path", re.I)
BUDGET = re.compile(r"fix rounds? (?:are |is )?spent|rounds? (?:are |is )?spent|budget (?:is )?spent|\bgap round|finish refuses|security round", re.I)
FILE_CHECK = re.compile(r"\btest -[fde]\b|\[ -[fde] |\bgit -C \S+ (?:fetch|show|cat-file|ls-tree|rev-parse)\b")


def item_class(i, plan_ids):
    """`wait`, `run`, `park`, `artifact`, `owner` (the closed list only) or `decide` (the run takes the recommended option at `done`): the same rule as task-step.py's item_class."""
    if i.get("kind") == "wait" or (i.get("kind") in ("requirement", "other") and i.get("T") and not i.get("req") and not i.get("retry")
                                   and (clause := NEEDS.search(i.get("what") or "")) and (ids := re.findall(r"\b(?:T\d+|M\d+[a-z]?)\b", clause.group(1)))
                                   and all(x in plan_ids for x in ids) and [x for x in ids if x not in (i["T"], i.get("M"))]):
        return "wait"
    if i.get("kind") in RUN_KINDS:
        return "park" if i.get("escalated") else "run"
    if i.get("kind") in OWNER_KINDS or i.get("kind") == "paid":
        return "owner"
    if i.get("kind") == "credential":
        return "artifact" if FILE_CHECK.search(str(i.get("cmd") or "")) else "owner"
    text = " ".join([str(i.get("what") or ""), *map(str, i.get("options") or [])])
    if CLOSED.search(text) or (WIDER.search(text) and not BUDGET.search(str(i.get("what") or ""))):
        return "owner"
    if any(str(o).strip().lower() != "owner decides" for o in i.get("options") or []):
        return "decide"
    return "park" if i.get("kind") in ("requirement", "verify", "security", "builder", "other") and BUDGET.search(str(i.get("what") or "")) else "owner"


def fold(its):
    """[(head, [folded])]: an item folds under an earlier one with the same (M, req) or that its text names (`same as <id>`); same fold as task-step.py."""
    heads, home, key = [], {}, {}
    for i in its:
        ref = SAME.search(i.get("what") or "")
        tgt = home.get(ref.group(1)) if ref else None
        if tgt is None and i.get("M") and i.get("req"):
            tgt = key.get((i["kind"], i["M"], i["req"]))
        if tgt is None:
            heads.append((i, []))
            tgt = i.get("id")
            if i.get("M") and i.get("req"):
                key[(i["kind"], i["M"], i["req"])] = tgt
        else:
            next(h for h in heads if h[0].get("id") == tgt)[1].append(i)
        home[i.get("id")] = tgt
    return heads


NEVER_AGENT = ("approve-plan", "release-pr", "gallery", "hold-review", "owner-action", "billing", "credential", "paid")  # always the owner's
LATER = re.compile(r"\bbefore (?:the )?release(?: PR)?\b|\bwith owner-action-\d+|^\s*hold:", re.I)  # a to-do for the release or a standing hold rule, not an ask now
FACTORY_DEFECT = re.compile(r"time[sd]? ?out|timed? out|flaky|fails only|passes \d+ of \d+|load average|refused (?:the )?commit|test-integrity|pre-commit hook|gate'?s candidate run", re.I)


def _label(text, n=32):
    """The ask as a glanceable label of at most n characters: markdown, ids, URLs, parentheses and the leading `Question:` / `Owner` stripped, first clause, cut at a word."""
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", str(text or ""))
    t = re.sub(r"[*_`#>]", "", re.sub(r"https?://\S+", "", t))
    t = re.sub(r"^\s*(?:question|owner(?: action)?)\b[:\s]*", "", t, flags=re.I)
    t = re.sub(r"\([^)]*\)?", "", t)
    t = re.sub(r"\b(?:[a-z]+-)+\d+\b|\bM\d+[a-z]?(?:-fix)?\b", "", t, flags=re.I)
    t = re.sub(r"\s+([?,.])", r"\1", re.sub(r"\s+", " ", t))
    cl = [c.strip(" \t\n,.:;-—") for c in re.split(r"\.\s|:\s|;|(?<=\?)\s|\s—\s|\bOptions:", t) if re.search(r"\w", c)]
    t = next((c for c in cl if len(c) >= 8), cl[0] if cl else "")  # a one-word first clause (`hold: ...`) says nothing
    if len(t) > n:
        cut = t[:n - 1]
        if t[n - 1] != " " and " " in cut:
            cut = cut.rsplit(" ", 1)[0]
        t = cut.rstrip(" ,.;:-—") + "…"
    return (t[:1].upper() + t[1:]) or "Open question"


def _need(kind, text, cmd, where, since=None, milestone=None, question=None):
    """`short` is the label of `question` (a ledger item's own) else of `text`; `agent` is True when the ask is factory work, not an owner decision (display only: item_class decides what the run does)."""
    agent = kind not in NEVER_AGENT and (kind in RUN_KINDS or bool(FACTORY_DEFECT.search(text) and not CLOSED.search(text)))
    return {"kind": kind, "text": text, "cmd": cmd, "where": where, "since": since, "milestone": milestone, "short": _label(question or text), "agent": agent}


def analyze(repo, slug, wts, now, warns, prs_fn):
    """One change (a slug found in the main checkout or any worktree) -> its card, or None when it is not a factory change.
    The freshest copy of its folder (newest plan.md) supplies title, plan block and intent."""
    where = f"{repo.name}/changes/{slug}"
    card = _blank(slug)
    lrecs = ledger_records(repo, slug)  # the run's ledger wins over the log lines it replaces (blocked, hold, parked, carried)
    litems = ledger_items(lrecs)
    dirs = [Path(w) / "changes" / slug for w, _ in wts if (Path(w) / "changes" / slug).is_dir()]
    stamp = lambda d: max([(d / n).stat().st_mtime for n in ("plan.md", "intent.md") if (d / n).is_file()] or [0])  # noqa: E731
    dirs.sort(key=stamp)
    cdir = dirs[-1]
    for n in ("plan.md", "intent.md"):
        t = read(cdir / n)
        h = t and re.search(r"^#\s+(.+)$", t, re.M)
        if h:
            card["title"] = re.sub(r"^Plan:\s*", "", h.group(1).strip()) or h.group(1).strip()
            break
    intents = [d / "intent.md" for d in dirs if (d / "intent.md").is_file()]
    card["outcomes"] = intent_outcomes(read(intents[-1])) if intents else []
    deltas = [d / "delta.md" for d in dirs if (d / "delta.md").is_file()]
    delta_qs = [{"id": f"d{i}", "milestone": None, "text": _short(t, 300), "source": "delta.md", "open": True, "at": None}
                for i, t in enumerate(re.findall(r"\[NEEDS CLARIFICATION:\s*(.{1,400}?)\]", read(deltas[-1]) or "", re.S), 1) if _short(t, 300)] if deltas else []
    run_cmd = f"/factory:run {shlex.quote(slug)}"
    in_repo = f"Paste it in a new Claude session in {repo.name}."
    copies = [d / "plan.md" for d in dirs if (d / "plan.md").is_file()]
    text = next((t for t in (read(p) for p in reversed(copies)) if BLOCK.search(t or "")), None)
    m = BLOCK.search(text or "")
    if not m:
        # no plan block: a draft is backlog, but only when intent.md has factory ids; other tools' changes/ folders are not ours
        if not any(re.search(r"^\s*-\s*(?:outcome|constraint)-\d+\s*:", read(d / "intent.md") or "", re.M) for d in dirs):
            return None
        _intent_needs(card, delta_qs, run_cmd, repo)
        return card
    try:
        plan = json.loads(m.group(1))
        mss = [x for x in plan["milestones"] if isinstance(x, dict) and re.fullmatch(MS, str(x.get("id")))]
        if not isinstance(plan, dict) or not mss:
            raise ValueError("no milestones")
    except (ValueError, KeyError, TypeError) as e:
        warns.append(f"{where}: plan block unreadable ({e})")
        _intent_needs(card, delta_qs, run_cmd, repo)
        return card
    fx = next((t for t in (read(d / "fixes.md") for d in reversed(dirs)) if t), None)
    if fx:  # the run's own fix tasks (fixes.md, a json `fixes` block): shown under their milestone, marked run-added; plan.md is never edited
        try:
            fd = json.loads(re.search(r"^```json fixes[ \t]*\n(.*?)^```", fx, re.S | re.M).group(1))
            for fm in fd.get("milestones", []):
                if isinstance(fm, dict) and re.fullmatch(MS, str(fm.get("id"))) and fm["id"] not in [x["id"] for x in mss]:
                    mss.append({"layer": "rest", **{k: v for k, v in fm.items() if k != "tasks"}, "tasks": [], "fix": True})
            for ft in fd.get("tasks", []):
                host = next((x for x in mss if isinstance(ft, dict) and x["id"] == ft.get("M")), None)
                if host is not None and re.fullmatch(r"F\d+", str(ft.get("id"))):
                    host.setdefault("tasks", []).append({**{k: v for k, v in ft.items() if k != "M"}, "fix": True, "title": str(ft.get("why") or ft.get("item") or "fix")})
                    if host.get("fix"):
                        host["covers"] = sorted(set(host.get("covers", [])) | {r for r in ft.get("covers", []) if isinstance(r, str)})
        except (AttributeError, ValueError, TypeError):
            warns.append(f"{where}: fixes.md is not readable")
    log = "\n".join(_after_block(read(p)) for p in copies)
    ids = [x["id"] for x in mss]
    events, gaps, gap_files = log_events(log, set(ids))
    recs = log_records(log, set(ids))
    ms_titles, task_titles = prose_titles(text[:m.start()])
    logstate = {}
    for mid, st, note, at in events:
        if st == "progress":  # only a stuck state is retired; a shipped, merged or held milestone stays so
            if (logstate.get(mid) or ("",))[0] in ("blocked", "incomplete"):
                logstate[mid] = ("building", "", at)
        else:
            logstate[mid] = (st, note, at)
    for mid in ids:  # an older run merged without HOLD-MERGED lines: git knows; stop at the first milestone that is not merged
        if (logstate.get(mid) or ("",))[0] in ("shipped", "merged", "hold"):
            continue
        if not merged_into_target(repo, str(plan.get("change") or slug), plan, mid):
            break
        logstate[mid] = ("merged", "", None)
    am = re.search(r"\bapproved:\s*`?([0-9a-f]{7,40})", log, re.I)
    card["approved"] = bool(am)
    if am:
        card["approvedSha"] = am.group(1)[:7]
        for e in log_entries(log):
            if re.search(r"\bapproved:\s*`?[0-9a-f]{7,40}", "\n".join(e), re.I):
                hm = TS_RE.search(re.sub(r"[*_`]", "", e[0]))
                card["approvedAt"] = to_iso(hm.group(1), hm.group(2)) if hm else None
                break
    change = str(plan.get("change") or slug)
    card["integration"] = plan["integration"] if isinstance(plan.get("integration"), str) and plan["integration"] else None
    card["requirementCount"] = len([r for r in plan.get("requirements", []) if isinstance(r, str)]) if isinstance(plan.get("requirements"), list) else 0
    # state files and task worktrees
    sfiles, building, wt_of = {}, {}, {}
    for path, branch in wts:
        sm = re.fullmatch(re.escape("milestone/" + change) + "-(" + MS + ")", branch)
        if sm:
            wt_of[sm.group(1)] = Path(path)
            f = Path(path) / ".factory" / "state" / f"{sm.group(1)}.json"
            try:
                st = json.loads(f.read_text())
                s = f.stat()
                sfiles[sm.group(1)] = (st if isinstance(st, dict) else {}, s.st_mtime, getattr(s, "st_birthtime", s.st_mtime))
            except OSError:
                pass
            except ValueError:
                warns.append(f"{where}: state file {f.name} is not valid JSON")
        tm = re.fullmatch(re.escape(change) + "-(" + MS + ")-(T\\d+|F\\d+|gap\\d*)", branch)
        if tm:
            name = tm.group(2)
            if name.startswith("gap"):
                name = f"{tm.group(1)}-gap{name[3:] or 1}"
            building.setdefault(tm.group(1), []).append(name)
    rows = []
    open_ms = next((ms["id"] for ms in mss if (logstate.get(ms["id"]) or ("",))[0] not in ("shipped", "merged", "hold")), None)  # the current milestone
    subjects = {}
    last_verify = {}
    for v in recs["verifies"]:
        if v["result"]:
            last_verify[v["milestone"]] = v
    last_security = {s["milestone"]: s for s in recs["security"]}
    any_active = False
    for ms in mss:
        mid = ms["id"]
        sf = sfiles.get(mid)
        ptasks = [t for t in ms.get("tasks", []) if isinstance(t, dict) and "id" in t]
        tasks = [t["id"] for t in ptasks]
        done = {t for t, v in ((sf or ({},))[0].get("tasks") or {}).items() if isinstance(v, dict) and (v.get("merged") or v.get("empty"))}
        ls = logstate.get(mid)
        finished = bool(ls) and ls[0] in ("shipped", "merged", "hold")
        live = []
        if mid == open_ms and building.get(mid):  # a leftover worktree of a merged task is not work: only an unmerged one of the current milestone is
            if mid not in subjects:
                subjects[mid] = set((run(["git", "-C", str(repo), "log", "--first-parent", "--format=%s", f"refs/heads/milestone/{change}-{mid}"], None) or "").splitlines())
            for t in building[mid]:
                name = f"{change}-{mid}-{t}" if t[0] in "TF" else f"{change}-{t}"
                if f"factory-merge: {name}" in subjects[mid]:
                    done.add(t)
                else:
                    live.append(t)
        active = not finished and (bool(live) or (sf is not None and now - sf[1] < ACTIVE_SECS))
        any_active = any_active or active
        if finished and ls[0] in DONE:
            state, done = ls[0], set(tasks)
        elif finished:
            state, done = "hold", set(tasks)
        elif active:
            state = "building"
        elif ls:
            state = ls[0]
        else:
            state = "incomplete" if done else "pending"
        tstate = [{"id": t, "state": "done" if t in done else "building" if t in live else "pending"} for t in tasks]
        for t, ts in zip(ptasks, tstate):
            ts["title"] = _short(t["title"], 100) if isinstance(t.get("title"), str) else task_titles.get(t["id"])
            ts["model"] = t["model"] if t.get("model") in ("haiku", "sonnet", "opus") else None
            ts["effort"] = t["effort"] if t.get("effort") in ("low", "medium", "high") else None
            if t.get("fix"):
                ts["runAdded"] = True  # a fix task the run added itself (fixes.md), not part of the owner's plan
        gr = gaps.get(mid, 0)
        v = last_verify.get(mid)
        gtasks = []
        for n in range(1, gr + 1):
            gid = f"{mid}-gap{n}"
            files = gap_files.get((mid, n)) or ""
            gst = "building" if gid in live else "failed" if (n == gr and v and v["result"] == "FAIL") else "done"
            gtasks.append({"id": gid, "state": gst, "title": f"Fix round {n}" + (f": {', '.join(files.split(',')[:2])}" + (f" (+{len(files.split(',')) - 2} more)" if len(files.split(',')) > 2 else "") if files else ""), "model": None, "effort": None})
        layer = ms.get("layer") if ms.get("layer") in ("components", "layouts", "backend", "screens", "rest") else None
        rows.append({"id": mid, "title": ms_titles.get(mid) or (_short(ms["title"], 120) if isinstance(ms.get("title"), str) else None), "layer": layer,
                     "risky": ms.get("risky") is True, "requirements": [r for r in ms.get("covers", []) if isinstance(r, str) and re.fullmatch(r"req-\d+", r)],
                     "branch": f"milestone/{change}-{mid}", "state": state, "tasks": tstate, "gapRound": gr, "gapRounds": as_int(ms.get("gapRounds"), 3),
                     "verifier": {"result": v["result"] if v else None, "sha": v["sha"] if v else None, "reqs": v["reqs"] if v else []},
                     "security": {k: last_security[mid][k] for k in ("result", "sha", "round")} if mid in last_security else None,
                     "_live": live, "_since": (sf[2] if sf else None), "_note": (ls[1] if ls else ""), "_at": (ls[2] if ls else None), "_gtasks": gtasks})
    card["milestones"] = [{**{k: v for k, v in r.items() if not k.startswith("_")}, "tasks": r["tasks"] + r["_gtasks"]} for r in rows]
    states = [r["state"] for r in rows]
    cur = next((r for r in rows if r["state"] == "building"), None) or next((r for r in rows if r["state"] in ("blocked", "hold")), None)
    needs = []
    if "building" in states:
        card["column"] = "building"
    elif not card["approved"]:
        card["column"] = "needs-you"
        try:
            since = iso(max((p.stat().st_mtime for p in copies)))
        except (OSError, ValueError):
            since = None
        needs.append(_need("approve-plan", "The plan is written and waits for your approval.", run_cmd, f"{in_repo} It shows the plan and asks for approval.", since, question="Approve the plan"))
    else:
        card["column"] = "ready"
    prs = []
    if card["approved"] or card["column"] == "building":
        prs = [p for p in prs_fn() if isinstance(p, dict) and _mine(str(p.get("headRefName", "")), change, plan)]
        card["prs"] = [{"number": p.get("number"), "url": p.get("url"), "title": p.get("title"), "state": "draft" if p.get("isDraft") else "open"} for p in prs]
    if card["column"] != "building" and card["approved"]:
        blocked = [r for r in rows if r["state"] == "blocked"]
        held = [r for r in rows if r["state"] == "hold"]
        if blocked or held:
            card["column"] = "needs-you"
        for r in [] if lrecs else blocked:
            needs.append(_need("blocked", r["_note"] or "The run stopped on a decision only you can make.", run_cmd, f"{in_repo} Fix the cause first, it resumes the run.", r["_at"], r["id"]))
        for r in [] if lrecs else held:
            sha = (re.findall(r"\b[0-9a-f]{7,40}\b", r["_note"]) or [None])[0] or (run(["git", "-C", str(repo), "rev-parse", "--short", f"refs/heads/{r['branch']}"], None) or "").strip() or None
            cmd = f"gh browse --branch {shlex.quote(r['branch'])}" if _has_github(repo) else f"git log -1 {shlex.quote(sha or r['branch'])}"
            needs.append(_need("hold-review", r["_note"] or "A held milestone is pushed and waits for you.", cmd,
                               f"Paste it in a terminal in {repo.name}. " + ("It opens the branch on GitHub." if cmd.startswith("gh ") else "It prints the held commit."), r["_at"], r["id"], question="Review the held milestone"))
        if not blocked and not held and (release := _release(prs, plan, mss)) is not None:
            gal = any(g.is_file() for w, _ in wts for g in (Path(w) / "changes" / slug / "evidence").glob("*/gallery.md"))
            url = str(release.get("url") or "")
            ref = url if url.startswith("https://") else str(release.get("number"))
            card["column"] = "needs-you"
            needs.append(_need("gallery" if gal else "release-pr", (f"Review the gallery, then merge release PR #{release['number']}." if gal else f"Release PR #{release['number']} waits for your merge."),
                               f"gh pr view {shlex.quote(ref)} --web", f"Paste it in a terminal in {repo.name}. It opens the pull request in your browser.", question="Review the gallery" if gal else "Merge the release PR"))
        elif not blocked and not held and all(s in DONE for s in states):
            card["column"] = "done"
    if card["column"] == "done":
        card["doneAt"] = next((at for _, st, _, at in reversed(events) if st in DONE), None)
    shipped = {r["id"] for r in rows if r["state"] in DONE}
    _questions(card, delta_qs, recs["questions"], recs["answered"], {r["id"]: r["state"] for r in rows}, shipped, run_cmd, f"Answer it in a new Claude session in {repo.name}.", needs)
    pids = {x for mm in mss for x in [mm["id"]] + [t.get("id") for t in mm.get("tasks", []) if isinstance(t, dict)]}
    classes = {i.get("id"): item_class(i, pids) for i in litems}
    owner_items = [h for h, _ in fold([i for i in litems if classes[i.get("id")] == "owner"])]  # only the owner's questions, folded: waits and run items are counts
    card["waitCount"], card["runCount"] = sum(1 for v in classes.values() if v == "wait"), sum(1 for v in classes.values() if v == "run")
    if (owner_items or (recs["parked"] and not lrecs)) and card["column"] != "building":
        card["column"] = "needs-you"
    def wiz(i):  # the board tells the owner to paste `bash <path>`: only a plain changes/<slug>/wizards/<id>.sh path is shown
        w = i.get("wizard")
        return w if isinstance(w, str) and re.fullmatch(r"changes/[A-Za-z0-9._-]+/wizards/[A-Za-z0-9._-]+\.sh", w) else None
    for i in owner_items:  # one need per folded owner item, by kind: the run went on without it
        opts = " | ".join(i.get("options", []))
        needs.append(_need(i.get("kind") if isinstance(i.get("kind"), str) else "other", f"{i.get('what') or i.get('id')}" + (f" Options: {opts}." if opts else "") + (f" Run: bash {wiz(i)}" if wiz(i) else ""), run_cmd,
                           f"{in_repo} Answer it; the next run turns the answer into a revision.", i.get("ts"), i.get("M") if i.get("M") in ids else None, question=i.get("question") if isinstance(i.get("question"), str) else None))
    card["stats"] = run_stats(lrecs, mss, pids)
    card["items"] = [{"id": i.get("id"), "kind": i.get("kind"), "milestone": i.get("M"), "what": i.get("what"), "options": i.get("options", []), "wizard": wiz(i), "class": classes[i.get("id")]} for i in litems]
    for x in [] if lrecs else recs["parked"]:
        needs.append(_need("parked", f"{x['milestone']} is parked: {x['text']}", run_cmd, f"{in_repo} Pick an option, the rest of the run is done.", x["at"], x["milestone"]))
    for x in [] if lrecs else recs["carried"]:
        if (x["milestone"], x["rule"]) not in recs["resolved"]:
            needs.append(_need("carried", f"{x['from']} carried into {x['milestone']}: {x['text']}", run_cmd, f"{in_repo} The next milestone fixes it first.", x["at"], x["milestone"]))
    _set_needs(card, needs)
    # failures, newest (last in the log) first
    fails = [{"milestone": v["milestone"], "text": v["text"], "sha": v["sha"], "at": v["at"], "kind": "verify", "reqs": v["reqs"], "n": v["n"]} for v in recs["verifies"] if v["result"] == "FAIL"]
    fails += [{"milestone": e["milestone"], "text": e["text"], "sha": None, "at": e["at"], "kind": "error", "reqs": [], "n": e["n"]} for e in recs["errors"]]
    card["failures"] = sorted(fails, key=lambda f: -f.pop("n"))
    # run, stage, current
    acts = [iso(sf[1]) for sf in sfiles.values()] + [x["at"] for x in recs["verifies"] + recs["errors"] + recs["questions"] if x["at"]] + [at for _, _, _, at in events if at]
    endmap = {"shipped": "SHIPPED", "merged": "HOLD", "hold": "HOLD", "blocked": "BLOCKED", "incomplete": "INCOMPLETE"}
    wt = wt_of.get((cur or {}).get("id") or open_ms or "")
    try:
        rel = wt.relative_to(repo).as_posix() if wt else None
    except ValueError:
        rel = None
    end_state = next((endmap[st] for _, st, _, _ in reversed(events) if st in endmap), None)
    if lrecs:  # the ledger knows the end: a release merge or final handoff is SHIPPED, open items with nothing building is PARKED
        shipped_l = any((r["t"] == "merged" and r.get("kind") == "release") or (r["t"] == "handoff" and r.get("final")) for r in lrecs)
        end_state = "SHIPPED" if shipped_l and not litems else "PARKED" if litems and not any_active else end_state
    wait = next((r for r in reversed(lrecs or []) if r["t"] in ("wait", "waitend")), None)  # a run waiting for a producer is neither parked nor stopped: WAITING, with the reason and since when
    waiting = {"what": wait.get("what"), "since": wait.get("ts")} if wait and wait["t"] == "wait" else None
    end_state = "WAITING" if waiting else end_state
    plain = [re.sub(r"^[-*]\s+", "", re.sub(r"[*_`]", "", ln).strip()) for ln in log.splitlines()]
    seen_ll, lines = set(), []
    for ln in plain:
        if re.match(r"(?:GAP-FIX|VERIFY|QUESTION|ANSWERED|DECIDED|ERROR|HOLD-MERGED|approved:)", ln) and ln not in seen_ll:
            seen_ll.add(ln)
            lines.append(ln[:300])
    card["run"] = {"state": "running" if any_active else "stopped" if card["approved"] and card["column"] != "done" and any(s != "pending" for s in states) else "idle",
                   "lastActivity": max(acts) if acts else None, "lastEndState": end_state, "waiting": waiting, "worktree": rel, "logLines": lines[-12:]}
    card["stage"] = "done" if card["column"] == "done" else "plan" if not card["approved"] else "building" if (card["column"] == "building" or any(s != "pending" for s in states)) else "ready"
    if card["column"] in ("building", "needs-you") and cur is not None:
        card["current"] = _current(cur, rows, mss)
    return card


def _secs(a, b):
    try:
        return int((datetime.strptime(b, "%Y-%m-%dT%H:%M:%SZ") - datetime.strptime(a, "%Y-%m-%dT%H:%M:%SZ")).total_seconds())
    except (TypeError, ValueError):
        return None


def run_stats(lrecs, milestones, plan_ids):
    """What the ledger says about how the run went, nothing stored: {"firstPass": {passed, total}, "parks": {count, milestones}, "durations": [{id, seconds}]}.
    firstPass: of the milestones the verifier reported on, those whose first report was a PASS. parks: owner-class items (a question the run could not decide or a closed-list act),
    over the milestones with tasks. durations: first record of the milestone to its milestone merge, in seconds (a milestone not merged yet has none). None without a ledger."""
    if not lrecs:
        return None
    first = {}
    for r in lrecs:
        if r["t"] == "verify" and r.get("req") == "*report*" and r.get("M") and r["M"] not in first:
            first[r["M"]] = r.get("result")
    escalated = {r.get("id") for r in lrecs if r["t"] == "escalate"}
    parks = sum(1 for r in lrecs if r["t"] == "open" and item_class({**r, "escalated": r.get("id") in escalated}, plan_ids) in ("owner", "park"))
    began, durations = {}, []
    for r in lrecs:
        m = r.get("M")
        if m and m not in began and r.get("ts"):
            began[m] = r["ts"]
        if r["t"] == "merged" and r.get("kind") == "milestone" and m in began:
            durations.append({"id": m, "seconds": _secs(began[m], r.get("ts"))})
    st = {"firstPass": {"passed": sum(1 for v in first.values() if v == "PASS"), "total": len(first)},
          "parks": {"count": parks, "milestones": len([m for m in milestones if m.get("tasks")])},
          "durations": durations}
    scores = {}
    for r in lrecs:  # run scores (references/scorers.md): hits per scorer id, `none` (a clean milestone) not counted
        if r["t"] == "score" and r.get("scorer") not in (None, "none"):
            scores[r["scorer"]] = scores.get(r["scorer"], 0) + 1
    return {**st, "scores": scores} if scores else st


def stats_text(card):
    """`first pass 3/4 · questions 0.5 per milestone (2/4) · M1 12m, M2 1h05m`, or "" when the run has no ledger."""
    st = card.get("stats")
    if not st:
        return ""
    fp, pk = st["firstPass"], st["parks"]
    parts = [f"first pass {fp['passed']}/{fp['total']}", f"questions {pk['count'] / pk['milestones']:.1f} per milestone ({pk['count']}/{pk['milestones']})" if pk["milestones"] else f"questions {pk['count']}"]
    parts += [", ".join(f"{d['id']} {fmt_age(d['seconds'])}" for d in st["durations"] if d["seconds"] is not None)]
    parts += ["scores " + ", ".join(f"{k} x{v}" for k, v in sorted(st["scores"].items()))] if st.get("scores") else []
    return " · ".join(x for x in parts if x)


def _set_needs(card, needs):
    if card["column"] in ("ready", "backlog") and any(n["kind"] == "question" for n in needs):
        card["column"] = "needs-you"
    card["needsAll"] = needs
    card["needs"] = needs[0] if needs else None


def _intent_needs(card, delta_qs, run_cmd, repo):
    needs = []
    _questions(card, delta_qs, [], {}, {}, set(), run_cmd, f"Answer it in a new Claude session in {repo.name}.", needs)
    _set_needs(card, needs)


def _questions(card, delta_qs, log_qs, answered, mstate, shipped, run_cmd, where, needs=None):
    """card["questions"] (every question, open or answered) and, in `needs`, one question need per milestone with an open one on a milestone that is not shipped."""
    qs = [{"id": q["id"], "milestone": q["milestone"], "text": q["text"], "source": "log", "open": (q["milestone"], q["id"]) not in answered, "decided": bool(q.get("decided")), "at": q["at"]} for q in log_qs] + delta_qs
    card["questions"] = qs
    if needs is None or card["column"] == "done":
        return
    groups = {}
    for q in qs:
        if q["open"] and q["milestone"] not in shipped:
            groups.setdefault(q["milestone"], []).append(q)
    for mid, g in groups.items():
        more = f" (+{len(g) - 1} more)" if len(g) > 1 else ""
        needs.append(_need("question", f"Question: {g[0]['text']}{more}", run_cmd, where, g[0]["at"], mid))


def _mine(head, change, plan):
    return head.startswith(f"milestone/{change}-") or head == f"plan/{change}" or (bool(plan.get("integration")) and head == plan["integration"])


def _release(prs, plan, mss):
    """The open, non-draft PR a human must merge: the release PR (with `integration`) or the milestone PR, when the plan says the owner merges."""
    owner = plan.get("merge") == "owner" or plan.get("deployOnMerge") is True or any(m.get("risky") for m in mss)
    pick = [p for p in prs if not p.get("isDraft") and (p.get("headRefName") == plan["integration"] if plan.get("integration") else True)]
    return pick[0] if owner and pick else None


def _current(cur, rows, mss):
    ms = next(m for m in mss if m["id"] == cur["id"])
    tasks = [t["id"] for t in ms.get("tasks", []) if isinstance(t, dict) and "id" in t]
    live = cur["_live"]
    task = live[0] if live else next((t["id"] for t in cur["tasks"] if t["state"] != "done"), None)
    idx = tasks.index(task) + 1 if task in tasks else None
    since = cur["_since"]
    return {"milestone": cur["id"], "milestoneIndex": [r["id"] for r in rows].index(cur["id"]) + 1, "milestoneCount": len(rows),
            "task": task, "taskIndex": idx, "taskCount": len(tasks), "gapRound": cur["gapRound"], "gapRounds": cur["gapRounds"],
            "since": iso(since) if since else None}


def run_refs(repo):
    """The 2.0 run refs of the repo: ["refs/factory/<run-id>/run"], sorted; [] without git or without any."""
    out = run(["git", "-C", str(repo), "for-each-ref", "--format=%(refname)", "refs/factory/"], None) or ""
    return sorted(r for r in out.split() if r.endswith("/run"))


def engine_records(repo):
    """The 2.0 run records of the repo as dicts, read straight from the ref's one JSON file; an unreadable one is skipped."""
    recs = []
    for ref in run_refs(repo):
        try:
            rec = json.loads(run(["git", "-C", str(repo), "cat-file", "blob", f"{ref}:run.json"], None))
        except (TypeError, ValueError):
            continue
        if isinstance(rec, dict) and isinstance(rec.get("run_id"), str):
            recs.append(rec)
    return recs


def engine_events(repo, run_id):
    try:
        lines = (Path(repo) / ".factory" / "runs" / run_id / "events.jsonl").read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return []
    out = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except ValueError:
            pass  # a half-written last line
    return [e for e in out if isinstance(e, dict)]


def _ask_short(text, n=32):
    t = str(text or "").strip().rstrip("?.")
    return t if len(t) <= n else t[:n].rsplit(" ", 1)[0].rstrip(",;:")


def run_card(repo, rec):
    """One 2.0 run as a change card, so the board and the band read it like any other change."""
    rid, status = rec["run_id"], rec.get("status")
    ms = rid.rsplit("/", 1)[1] if "/" in rid else ""
    step = rec.get("current") if isinstance(rec.get("current"), str) else None
    visit = as_int((rec.get("visits") or {}).get(step), 0)
    started = rec.get("started") if isinstance(rec.get("started"), (int, float)) and rec.get("started") else None
    issue = (rec.get("issue") or {}).get("id")
    qs = [q for q in rec.get("questions") or [] if isinstance(q, dict)]
    ask = next((q for q in qs if q.get("status") == "open"), None) if status in ("blocked", "park") else None
    needs = []
    if ask:
        cmd = f"factory answer {issue or rid} {ask.get('id')}=<option> --rev {ask.get('digest')}"
        n = _need("parked" if status == "park" else "blocked", str(ask.get("text")), cmd, "Answer it on the issue, or in a terminal in this repo.",
                  iso(ask["at"]) if isinstance(ask.get("at"), (int, float)) else None, ms or None)
        needs = [{**n, "short": _ask_short(ask.get("text")), "agent": False}]
    ev = engine_events(repo, rid)
    card = _blank(rid.replace("/", "-"))  # the board routes by slug: no slash in it
    done, ready = status == "done", status == "ready"  # ready: GO set it up, `factory run` has not started it
    card.update({
        "title": f"{rid} ({rec.get('flow')})", "approved": True, "stage": "done" if done else "ready" if ready else "building",
        "column": "done" if done else "ready" if ready else "needs-you" if status in ("blocked", "park") else "building",
        "needs": needs[0] if needs else None, "needsAll": needs, "ms": ms,
        "current": None if done or ready else {"milestone": ms or rid, "milestoneIndex": 1, "milestoneCount": 1, "task": step, "taskIndex": visit, "taskCount": visit,
                                      "gapRound": 0, "gapRounds": 0, "since": iso(started) if started else None},
        "engine": {"status": status, "reason": rec.get("reason") or "", "step": step, "visit": visit, "started": iso(started) if started else None,
                   "stats": {"visits": sum(as_int(v, 0) for v in (rec.get("visits") or {}).values()),
                             "asksOpen": sum(1 for q in qs if q.get("status") == "open"), "asksAnswered": sum(1 for q in qs if q.get("status") == "answered"),
                             "cost": round(sum(e["cost"] for e in ev if isinstance(e.get("cost"), (int, float))), 4),
                             "seconds": round(sum(e["end"] - e["start"] for e in ev if isinstance(e.get("end"), (int, float)) and isinstance(e.get("start"), (int, float))), 1)}},
    })
    card["run"].update({"state": "running" if status == "running" else "idle" if done or ready else "stopped", "lastActivity": iso(started) if started else None,
                        "lastEndState": "PARKED" if status == "park" else "SHIPPED" if done else None})
    if done:
        card["column"] = "done"
    return card


def engine_stats_text(card):
    st = card["engine"]["stats"]
    return " · ".join([f"{st['visits']} visits", f"questions {st['asksOpen']} open, {st['asksAnswered']} answered", f"cost ${st['cost']:.2f}", f"took {fmt_age(st['seconds'])}"])


def project(repo, now=None, warns=None, with_prs=True):
    """{"repo", "name", "changes"} for one main checkout, or None when it holds no change folder."""
    now, warns = now or time.time(), warns if warns is not None else []
    wts = worktrees(repo)
    if not any(Path(w) == Path(repo) for w, _ in wts):
        wts.append((Path(repo), ""))
    memo = []

    def prs_fn():
        if not memo:
            memo.append(open_prs(repo) if with_prs else [])
        return memo[0]

    changes = []
    slugs = sorted({p.name for w, _ in wts if (Path(w) / "changes").is_dir() for p in (Path(w) / "changes").iterdir() if p.is_dir()})
    recs = engine_records(repo)
    claimed = {r["run_id"].split("/")[0] for r in recs} | {(r.get("plan") or {}).get("change") for r in recs}  # a change a 2.0 run works on is read from its record, not its 1.x plan
    for slug in slugs:
        if slug in claimed:
            continue
        try:
            card = analyze(Path(repo), slug, wts, now, warns, prs_fn)
        except Exception as e:  # one broken folder must not hide the others
            warns.append(f"{repo.name}/changes/{slug}: {type(e).__name__}: {e}")
            continue
        if card:
            changes.append(card)
    for rec in recs:  # 2.0 runs: the record replaces the 1.x ledger
        try:
            changes.append(run_card(repo, rec))
        except Exception as e:
            warns.append(f"{repo.name}/refs/factory/{rec.get('run_id')}: {type(e).__name__}: {e}")
    return {"repo": str(repo), "name": Path(repo).name, "changes": changes} if changes else None


def status(roots):
    warns, projects, now = [], [], time.time()
    for repo in find_repos(roots):
        p = project(repo, now, warns)
        if p:
            projects.append(p)
    return {"generated": iso(now), "warnings": warns, "projects": projects}


def _age(since, now):
    try:
        return fmt_age(now - datetime.strptime(since, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()) if since else ""
    except (TypeError, ValueError):
        return ""


def _segment(name, c, now):
    """One change as `<project> <M> <idx/count> · <T i/n | gap fix r/n> · ❗ <ask> · <age>`; None when it has nothing to show."""
    cur, needs = c.get("current"), c.get("needsAll") or []
    owner, agent = [n for n in needs if not n["agent"] and not LATER.search(n["text"])], [n for n in needs if n["agent"]]
    building = c["column"] == "building"
    parked = c["run"]["lastEndState"] == "PARKED"
    if not (building or c["column"] == "needs-you" or parked) or (c["run"]["lastEndState"] == "SHIPPED" and not building):  # shipped: every ledger item closed, old log questions are not asks
        return None
    ms = (cur or {}).get("milestone") or next((n["milestone"] for n in owner + agent if n.get("milestone")), None)
    head = " ".join([name, *([ms] if ms else []), *([f"{cur['milestoneIndex']}/{cur['milestoneCount']}"] if building and cur else [])])
    tail = []
    if building and cur and cur["task"]:
        gap = re.search(r"gap(\d+)", cur["task"])  # the live gap task names its round
        tail.append(f"gap fix {max(cur['gapRound'], int(gap[1]))}/{cur['gapRounds']}" if gap else f"T{cur['taskIndex'] or cur['task'].lstrip('T')}/{cur['taskCount']}")
    if owner:  # the age is the ask's, not the build's
        tail += ["❗ " + (owner[0]["short"] if len(owner) == 1 else f"{len(owner)} asks"), _age(min((n["since"] for n in owner if n.get("since")), default=None), now)]
    elif building:
        tail.append(_age((cur or {}).get("since"), now))
    elif parked:
        return f"{name} · {ms} parked" if ms else f"{name} · parked"
    elif agent:
        tail += [f"fixing: {agent[0]['short']}", _age(agent[0].get("since"), now)]
    else:
        return None
    return " · ".join([head, *filter(None, tail)])


def _run_segment(name, c, now):
    """One 2.0 run as `<project> [<milestone>] · <step> #<visit> · ❗ <short question> · <age>`; None when it is done."""
    eng = c["engine"]
    if c["column"] == "done":
        return None
    head = " ".join(x for x in (name, c.get("ms")) if x)
    if eng["status"] == "ready":
        return f"{head} · ready"
    tail = [f"{eng['step'] or '?'} #{eng['visit']}"]
    if c["needsAll"]:
        tail += ["❗ " + c["needsAll"][0]["short"], _age(c["needsAll"][0].get("since"), now)]
    else:
        tail += [eng["status"] if eng["status"] in ("blocked", "park") else "", _age(eng["started"], now)]
    return " · ".join([head, *filter(None, tail)])


def line(repo_arg):
    p = run(["git", "-C", repo_arg, "rev-parse", "--path-format=absolute", "--git-common-dir"], None)
    repo = Path(p.strip()).parent if p else Path(repo_arg)
    proj = project(repo, with_prs=False)
    now = time.time()
    segs = [(s, "❗" in s) for c in (proj or {}).get("changes", []) if (s := (_run_segment if c.get("engine") else _segment)(proj["name"], c, now))]
    return "  |  ".join(s for s, _ in sorted(segs, key=lambda x: not x[1]))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Reads factory state; see the file header.")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--line", action="store_true")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--repo")
    ap.add_argument("--roots", nargs="+")
    a = ap.parse_args(argv)
    if a.line:
        try:
            out = line(a.repo or os.getcwd())
        except Exception:  # a status line must never break its host
            out = ""
        if out:
            print(out)
        return 0
    if a.stats:
        for p in status(a.roots or [Path.home() / "projects"])["projects"]:
            for c in p["changes"]:
                if c.get("engine"):
                    print(f"{p['name']}/{c['slug']}: {engine_stats_text(c)}")
                elif stats_text(c):
                    print(f"{p['name']}/{c['slug']}: {stats_text(c)}")
        return 0
    if a.json:
        print(json.dumps(status(a.roots or [Path.home() / "projects"]), indent=1))
        return 0
    ap.print_usage(sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
