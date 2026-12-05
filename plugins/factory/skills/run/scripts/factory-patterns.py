#!/usr/bin/env python3
"""Usage: factory-patterns.py [--roots DIR ...] [--repo DIR ...] [--json] [--lines] [--top N] [--redact NAME ...]
The cross-run aggregator of the self-improvement loop (skills/improve, references/scorers.md). Read-only, stores nothing.
Reads every run it can find (the repos under --roots, default ~/projects when no --repo is given, found the way factory-status finds them, plus any --repo): the ledger's `score`
records and the `scorer: <id>` tags in changes/<slug>/retro.md. Counts hits by scorer id: hits, runs, first and last date, up to three examples.
A pattern is a candidate at 3 or more hits in 2 or more runs, else it is `watching`. Each candidate gets a proposal draft: the likely factory file and the change. Drafts never edit anything.
Privacy: run data comes from private repos, the factory repo is public. Everything printed passes `scrub`: repo names, run slugs, `--redact` names, file paths and
secret-looking values are replaced, runs are numbered run-1.. by date, so only scorer ids, counts, dates and anonymised descriptions leave. (scrub.sh only cleans a command's
environment, so text is scrubbed here.)
Output: a text report; --json the same as JSON; --lines only `IMPROVE <id> seen <n> times in <r> runs` for the top N candidates (the end message uses it).
"""
import argparse
import importlib.util
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MIN_HITS, MIN_RUNS = 3, 2
CAUSE = {  # scorer id -> (the factory file most likely behind it, the proposed change)
    "redundant-test": ("agents/builder.md and references/test-strategy.md", "tell the builder to list the tests that already cover a behaviour before it adds one, and add a duplicate-assertion check to the test review"),
    "test-weakened": ("scripts/test-integrity.sh", "add a deterministic check that fails when an assertion is removed or loosened without a requirement behind it"),
    "owner-decides-park": ("scripts/task-step.py (decision sheet) and references/goal-briefing.md", "refuse to open a park whose options are fewer than two distinct acts, in the script, not in prose"),
    "question-not-self-contained": ("scripts/task-step.py (question text) and references/grilling.md", "make `open` reject a question without what, why, options and a recommendation"),
    "factory-defect-as-owner-ask": ("scripts/task-step.py (fault path) and SKILL.md", "route a script, hook or commit refusal to a filed fault and a retry, never to the owner sheet"),
    "scope-creep": ("agents/builder.md and scripts/task-step.py (finish)", "fail `finish` when a changed file is outside the task's `files`, `mayTouch` and widen grants, and say so in the builder brief"),
    "gate-workaround": ("scripts/task-step.py (gate) and references/run-stations.md", "count repeated attempts on one failing check and open an item at the second instead of a third retry"),
    "rework-round": ("references/plan-standard.md and references/grilling.md", "add the missed requirement's kind to the grilling questions and to the plan checklist"),
}
TAG = re.compile(r"\bscorer:\s*`?([a-z][a-z-]*)`?", re.I)


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def find_repos(roots):
    """The repos factory-status finds under the roots; none (and no error) when that script is not next to this one."""
    try:
        return load("factory_status", "factory-status.py").find_repos(roots)
    except (OSError, ImportError, AttributeError):
        return []


def change_dirs(repo):
    """{slug: [changes/<slug> folders]} of the main checkout and its worktrees."""
    found = {}
    for base in [repo, *sorted(repo.glob(".worktrees/*"))]:
        for d in sorted(base.glob("changes/*")):
            if d.is_dir():
                found.setdefault(d.name, []).append(d)
    return found


def scrub(text, names):
    """Names, paths and secret-looking values out of a sentence that came from a private repo."""
    for n in sorted({n for n in names if n and len(n) > 2}, key=len, reverse=True):
        text = re.sub(re.escape(n), "<app>", text, flags=re.I)
    text = re.sub(r"(?i)\b(?:sk|pk|ghp|gho|xox[bap]|AKIA)[-_A-Za-z0-9]{8,}", "[REDACTED]", text)
    text = re.sub(r"(?i)\b(token|secret|password|passwd|key|apikey|api_key)\b(\s*[:=]\s*)\S+", r"\1\2[REDACTED]", text)
    text = re.sub(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b", "[REDACTED]", text)
    text = re.sub(r"(?:[\w.~-]*/)+[\w.-]+(?::\d+)?", "<path>", text)  # any path, relative or absolute
    return re.sub(r"\b[\w-]+\.(?:py|js|ts|tsx|jsx|rb|go|rs|java|md|json|ya?ml|sh|css|html)(?::\d+)?\b", "<file>", text).strip()


def collect(repos):
    """[{repo, slug, date, hits: [{scorer, M, evidence, ts}]}] for every run that has a score record or a tagged retro line."""
    ledger = load("ledger", "ledger.py")
    runs = []
    for repo in repos:
        for slug, dirs in change_dirs(repo).items():
            recs = [r for r in ledger.read(repo, slug) if r["t"] == "score"]
            hits = [{"scorer": r["scorer"], "M": r.get("M"), "evidence": r.get("evidence", ""), "ts": r.get("ts", "")} for r in recs if r["scorer"] != "none"]
            retro = next((d / "retro.md" for d in dirs if (d / "retro.md").is_file()), None)
            if retro:
                hits += [{"scorer": m.group(1).lower(), "M": None, "evidence": ln.strip(" -*"), "ts": ""} for ln in retro.read_text().splitlines() if (m := TAG.search(ln)) and m.group(1).lower() in CAUSE]
            if recs or hits:
                runs.append({"repo": str(repo), "slug": slug, "date": min([r["ts"] for r in recs if r.get("ts")] or [""])[:10], "hits": hits})
    return sorted(runs, key=lambda r: (r["date"], r["slug"]))


def aggregate(runs, redact=()):
    names = {Path(r["repo"]).name for r in runs} | {r["slug"] for r in runs} | {re.sub(r"^\d{4}-\d{2}-\d{2}-", "", r["slug"]) for r in runs} | set(redact)
    by = {}
    for n, run in enumerate(runs, 1):
        for h in run["hits"]:
            p = by.setdefault(h["scorer"], {"hits": 0, "runs": set(), "dates": [], "examples": []})
            p["hits"] += 1
            p["runs"].add(n)
            p["dates"] += [d for d in [h["ts"][:10] or run["date"]] if d]
            if len(p["examples"]) < 3 and h["evidence"]:
                p["examples"].append((n, h["M"], h["evidence"]))
    pats = []
    for pid, p in by.items():
        file, change = CAUSE.get(pid, ("unknown", "read the examples and decide"))
        pats.append({"id": pid, "hits": p["hits"], "runs": len(p["runs"]), "first": min(p["dates"], default=None), "last": max(p["dates"], default=None),
                     "examples": [f"run-{n}" + (f" {m}" if m else "") + f": {scrub(ev, names)}" for n, m, ev in p["examples"]],
                     "candidate": p["hits"] >= MIN_HITS and len(p["runs"]) >= MIN_RUNS,
                     "proposal": {"pattern": pid, "cause": file, "change": change}})
    pats.sort(key=lambda p: (-p["hits"], p["id"]))
    return {"runs": len(runs), "candidates": [p for p in pats if p["candidate"]], "watching": [p for p in pats if not p["candidate"]]}


def report(agg):
    out = [f"RUNS {agg['runs']}", f"CANDIDATES {len(agg['candidates'])} (at least {MIN_HITS} hits in {MIN_RUNS} runs)"]
    for p in agg["candidates"]:
        out += [f"- {p['id']}: {p['hits']} hits in {p['runs']} runs, {p['first']} to {p['last']}", *[f"    e.g. {e}" for e in p["examples"]],
                f"    cause: {p['proposal']['cause']}", f"    change: {p['proposal']['change']}"]
    out.append(f"WATCHING {len(agg['watching'])}")
    out += [f"- {p['id']}: {p['hits']} hits in {p['runs']} runs" for p in agg["watching"]]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Counts run-score hits by scorer id across runs; see the file header.")
    ap.add_argument("--roots", nargs="+")
    ap.add_argument("--repo", nargs="+", default=[])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--lines", action="store_true")
    ap.add_argument("--top", type=int, default=3)
    ap.add_argument("--redact", nargs="+", default=[])
    a = ap.parse_args(argv)
    found = find_repos(a.roots or [Path.home() / "projects"]) if a.roots or not a.repo else []
    agg = aggregate(collect(sorted({*found, *(Path(r).resolve() for r in a.repo)})), a.redact)
    if a.lines:
        for p in agg["candidates"][:a.top]:
            print(f"IMPROVE {p['id']} seen {p['hits']} times in {p['runs']} runs")
    elif a.json:
        print(json.dumps(agg, indent=1))
    else:
        print(report(agg))
    return 0


if __name__ == "__main__":
    sys.exit(main())
