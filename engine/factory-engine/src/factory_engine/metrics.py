"""`factory metrics`: what a run cost, how often a human had to step in, and what happened to its
release PR afterwards. Code computes every number from the run records, events.jsonl, the ledger
and `gh`; no model is involved. A figure that cannot be read (no `gh`, no network, the branches are
gone) is None and prints `unknown`: it is never counted as 0.
"""

from __future__ import annotations

import json
import re
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory_engine import ledger, naming, sample
from factory_engine.context import FACTORY_EMAIL
from factory_engine.loader import SHIPPED, load_flow, load_stepdefs
from factory_engine.questions import ANSWERED, ITEM, OWNER
from factory_engine.record import RunRecord
from factory_engine.runs import list_runs
from factory_engine.schema import SchemaError
from factory_engine.stepkit.kit import RealShell, Shell

CACHE = "metrics-gh.json"
_SHA = re.compile(r"^[0-9a-f]{40}$")
_PR = re.compile(r"github\.com/([^/]+/[^/]+)/pull/(\d+)")
UNKNOWN = "unknown"
PR_FIELDS = "state,createdAt,mergedAt,mergeCommit,baseRefName,comments,reviews,commits"


def _family(runs: list[tuple[str, RunRecord]], root: str) -> list[tuple[str, RunRecord]]:
    return [(i, r) for i, r in runs if i == root or i.startswith(f"{root}/")]


def _raw_events(repo: Path, run_id: str) -> list[dict[str, Any]]:
    path = repo / ".factory" / "runs" / run_id / "events.jsonl"
    out: list[dict[str, Any]] = []
    for text in path.read_text().splitlines() if path.is_file() else []:
        try:
            out.append(json.loads(text))
        except ValueError:
            continue  # a half-written last line
    return out


def _events(repo: Path, root: str, family: list[tuple[str, RunRecord]]) -> list[dict[str, Any]]:
    """Every event of one change: its runs, and its planning stream (`plan-<root>`, which has no
    run record of its own), once."""
    return [e for i in [f"plan-{root}", *(i for i, _ in family)] for e in _raw_events(repo, i)]


def _sum_into(table: dict[str, dict[str, float]], key: str, e: dict[str, Any]) -> None:
    row = table.setdefault(key, {"cost": 0.0, "tokens": 0})
    row["cost"] += e.get("cost", 0.0)
    row["tokens"] += e.get("tokens", 0)


def _usage(events: list[dict[str, Any]]) -> dict[str, Any]:
    by_model: dict[str, dict[str, float]] = {}
    by_step: dict[str, dict[str, float]] = {}
    for e in events:
        if "end" not in e or "step" not in e:  # a span has an `end`; marks have an `at`
            continue
        _sum_into(by_model, e.get("model") or UNKNOWN, e)
        _sum_into(by_step, e["step"], e)
    return {
        "cost": round(sum(r["cost"] for r in by_model.values()), 4),
        "tokens": int(sum(r["tokens"] for r in by_model.values())),
        "byModel": by_model,
        "byStep": by_step,
    }


LAST_RUNS = 10  # the window of recent visits a step is judged on
NO_FINDING = {"clean", "passed", "current", "holds"}  # an evaluator's explicit "nothing found"
BLOCKING = {None, "blocked", "refused", "exhausted", "environment"}  # a stop, not a verdict


def proceed_map() -> dict[str, str | None]:
    """Flow step id -> its step's proceed outcome (what a visit that found nothing answers), from
    the shipped flows. A repo's own flow overrides are not read: their ids are unknown here."""
    defs = load_stepdefs(SHIPPED / "steps")
    out: dict[str, str | None] = {}
    for path in sorted((SHIPPED / "flows").glob("*.yaml")):
        try:
            flow = load_flow(path)
        except (OSError, SchemaError):
            continue
        for sid, st in flow.by_id().items():
            if st.uses in defs:
                out.setdefault(sid, defs[st.uses].proceed_outcome)
    return out


def step_yield(
    spans: list[dict[str, Any]],
    proceed: dict[str, str | None],
    last: int = LAST_RUNS,
    waits: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """Per step: visits, seconds and tokens over all spans, and over its last `last` visits how
    many stopped (`blocked`) and whether every one only answered its proceed outcome
    (`caughtNothing`: it cost that much and changed nothing). Only an evaluator or check step whose
    proceed outcome is an explicit no-finding one (`NO_FINDING`) is judged: a builder answering
    `done` delivered something. A step with fewer than `last`
    visits is never flagged: there is no verdict yet."""
    rows = []
    waits = waits or {}
    for step in sorted({e["step"] for e in spans} | set(waits)):
        mine = sorted((e for e in spans if e["step"] == step), key=lambda e: e["start"])
        # a poll of a live job, a skipped step or the start of an owner's fix round is no visit
        quiet = ("pending", "skipped", "fix-round")
        visits = [e for e in mine if not e.get("poll") and e.get("outcome") not in quiet]
        window = visits[-last:]
        ok = proceed.get(step)
        rows.append({
            "step": step,
            "visits": len(visits),
            "seconds": round(sum(e["seconds"] if "seconds" in e else e["end"] - e["start"]
                                 for e in mine), 1),
            "tokens": int(sum(e.get("tokens", 0) for e in mine)),
            "heavyWaitSeconds": waits.get(step, 0.0),
            "firstTurnMedian": _median([e.get("firstTurn") for e in mine]),
            "blocked": sum(1 for e in window if e.get("outcome") in BLOCKING),
            "caughtNothing": ok in NO_FINDING and len(window) >= last
            and all(e.get("outcome") == ok for e in window),
        })  # fmt: skip
    return rows


def timings(repo: Path) -> list[dict[str, Any]]:
    """The gate's timing journal, read once. It lives under the MAIN checkout (where the gate jobs
    write it), also when `repo` is one of its linked worktrees."""
    path = sample.shared_root(repo) / ".factory" / "state" / "timings.jsonl"
    out: list[dict[str, Any]] = []
    for text in path.read_text().splitlines() if path.is_file() else []:
        try:
            out.append(json.loads(text))
        except ValueError:
            continue
    return out


def heavy_waits(
    repo: Path, root: str, journal: list[dict[str, Any]] | None = None
) -> dict[str, float]:
    """Seconds this change's suites queued behind the machine-wide heavy lock (job enqueued to job
    started: the worker starts its clock only after it holds the lock), by the step that launched
    the job; a line without a step id counts under "unknown". `journal` is `timings(repo)`, passed
    when many changes are measured."""
    out: dict[str, float] = {}
    for t in timings(repo) if journal is None else journal:
        if t.get("kind") == "job" and t.get("heavy") and t.get("change") == root \
                and t.get("enqueue") is not None and t.get("start") is not None:  # fmt: skip
            step = str(t.get("step") or "unknown")
            out[step] = out.get(step, 0.0) + max(0.0, t["start"] - t["enqueue"])
    return {k: round(v, 1) for k, v in out.items()}


def _ends(events: list[dict[str, Any]]) -> list[float]:
    return [e["end"] if "end" in e else e["at"] for e in events if "end" in e or "at" in e]


def _git(shell: Shell, repo: Path, *args: str) -> tuple[int, str]:
    return shell.run(["git", "-C", str(repo), *args], None)


def _human_commits(
    shell: Shell, repo: Path, root: str, rec: RunRecord, family: list[tuple[str, RunRecord]]
) -> list[dict[str, str]] | None:
    """Commits on the run's branches that the factory did not make, or None when they cannot be
    found. A commit is the factory's when its author or committer email is `factory@localhost`:
    the engine and every agent step commit under that identity (`RunContext.child_env`).
    shortcut: commits made before that change carry the repo's identity, so the commits the
    ledger or a run record names (builder, merged, verified head), with their ancestors, also
    count as the factory's. Remove that fallback (`named`, `own`) once no run older than the
    identity stamp is left to measure."""
    records = ledger.read(repo, root)
    base = next((r["baseOid"] for r in reversed(records) if r.get("baseOid")), None)
    if not base:
        return None
    shipping = rec.plan.get("shipping") or {}
    patterns = [f"refs/heads/milestone/{root}-*", f"refs/factory/{root}/integration"]
    if shipping.get("integration"):
        patterns.append(f"refs/heads/{shipping['integration']}")
    rc, out = _git(shell, repo, "for-each-ref", "--format=%(objectname)", *patterns)
    tips = out.split() if rc == 0 else []
    if not tips:
        return None
    # the start of a piece of work names what it was given (a base, a merge), not what it made
    made = [r for r in records if r.get("state") != "begun" and r.get("t") not in ("visit", "out")]
    named = {v for r in made for v in r.values() if isinstance(v, str) and _SHA.match(v)}
    named |= {c for _, fr in family for d in fr.data.values() for c in d.get("commits", [])}
    known = [
        s for s in sorted(named) if _git(shell, repo, "cat-file", "-e", f"{s}^{{commit}}")[0] == 0
    ]
    own: set[str] = set()
    if known:
        rc, out = _git(shell, repo, "rev-list", *known, f"^{base}")
        own = set(out.split()) if rc == 0 else set()
    rc, out = _git(shell, repo, "log", "--format=%H%x09%ae%x09%ce%x09%an%x09%s", *tips, f"^{base}")
    if rc != 0:
        return None
    found = []
    for text in out.splitlines():
        sha, ae, ce, an, subject = (text.split("\t") + [""] * 5)[:5]
        if sha in own or FACTORY_EMAIL in (ae, ce):
            continue
        found.append({"sha": sha[:12], "author": an, "subject": subject})
    return found


# ---- gh ----


def _values(out: str) -> list[Any]:
    """The JSON values in `out`. The shell joins stderr to stdout and gh adds hints, so text
    around the JSON is skipped: a value starts at a line that begins with `{` or `[`."""
    dec, found, pos = json.JSONDecoder(), [], 0
    while pos < len(out):
        if out[pos] in "{[" and (pos == 0 or out[pos - 1] == "\n"):
            try:
                value, pos = dec.raw_decode(out, pos)
                found.append(value)
                continue
            except ValueError:
                pass
        pos += 1
    return found


def _json(shell: Shell, argv: list[str]) -> Any:
    rc, out = shell.run(argv, None)
    values = _values(out) if rc == 0 else []
    return values[0] if values else None


def _jsonl(shell: Shell, argv: list[str]) -> list[Any] | None:
    rc, out = shell.run(argv, None)
    return _values(out) if rc == 0 else None


def _is_bot(who: dict[str, Any] | None) -> bool:
    who = who or {}
    return bool(
        who.get("is_bot") or who.get("type") == "Bot" or str(who.get("login", "")).endswith("[bot]")
    )


def _ts(text: str | None) -> float | None:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() if text else None


def pr_facts(shell: Shell, url: str, verified_head: str, started: float) -> dict[str, Any] | None:
    """What happened to one release PR. A part gh cannot answer is None inside the dict; the whole
    PR is None when gh is missing or fails."""
    m = _PR.search(url)
    if not m:
        return None
    slug, number = m.groups()
    view = _json(shell, ["gh", "pr", "view", url, "--json",
                         PR_FIELDS])  # fmt: skip
    if not isinstance(view, dict):
        return None
    inline = _jsonl(shell, ["gh", "api", f"repos/{slug}/pulls/{number}/comments", "--paginate",
                            "--jq", ".[] | {login: .user.login, type: .user.type}"])  # fmt: skip
    humans = None if inline is None else (
        sum(1 for c in view.get("comments") or [] if not _is_bot(c.get("author")))
        + sum(1 for r in view.get("reviews") or []
              if r.get("body") and not _is_bot(r.get("author")))
        + sum(1 for c in inline if not _is_bot(c))
    )  # fmt: skip
    commits = view.get("commits") or []
    oids = [c.get("oid") for c in commits]
    after: list[dict[str, str]] | None = None
    if verified_head and verified_head in oids:
        after = [
            {"sha": c["oid"][:12], "subject": c.get("messageHeadline", "")}
            for c in commits[oids.index(verified_head) + 1 :]
        ]
    merged = view.get("state") == "MERGED"
    merged_at = _ts(view.get("mergedAt"))
    merge_oid = (view.get("mergeCommit") or {}).get("oid")
    reverted: bool | None = False if not merged else None
    if merged and merge_oid and merged_at:
        since = datetime.fromtimestamp(merged_at, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        later = _jsonl(shell, ["gh", "api", f"repos/{slug}/commits?sha={view.get('baseRefName')}"
                               f"&since={since}&per_page=100", "--jq",
                               ".[] | {sha: .sha, message: .commit.message}"])  # fmt: skip
        if later is not None:
            reverted = any(
                c["sha"] != merge_oid
                and (f"This reverts commit {merge_oid}" in c["message"]
                     or f"Reverts {slug}#{number}" in c["message"])
                for c in later
            )  # fmt: skip
    created = _ts(view.get("createdAt"))
    return {
        "url": url,
        "state": view.get("state"),
        "merged": merged,
        "humanComments": humans,
        "commitsAfterHandoff": after,
        "secondsToPr": None if created is None else round(created - started, 1),
        "secondsToMerge": round(merged_at - started, 1) if merged and merged_at else None,
        "reverted": reverted,
    }


def _prs(
    shell: Shell, repo: Path, root: str, family: list[tuple[str, RunRecord]], started: float
) -> list[dict[str, Any]]:
    handoffs = [
        (str(d["output"]["url"]), str(d["output"].get("verifiedHead") or ""))
        for _, r in family
        for d in r.data.values()
        if isinstance(d.get("output"), dict) and d["output"].get("url")
        and d["output"].get("status") == "handoff"
    ]  # fmt: skip
    cache_path = repo / ".factory" / "runs" / root / CACHE
    try:
        cache = json.loads(cache_path.read_text()) if cache_path.is_file() else {}
    except ValueError:
        cache = {}
    out = []
    for url, head in dict.fromkeys(handoffs):
        facts = cache.get(url) or pr_facts(shell, url, head, started)
        if facts and facts.get("state") in ("MERGED", "CLOSED"):  # an open PR still changes
            cache[url] = facts
        out.append(facts or {"url": url, "unknown": True})
    if cache and out:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(cache, sort_keys=True, indent=1) + "\n")
    return out


# ---- per run ----


def _answers(family: list[tuple[str, RunRecord]]) -> list[dict[str, str]]:
    return [
        {"kind": "item-resolved" if q["kind"] == ITEM else "answer",
         "evidence": f"{i}: {q['id']}={q['answer']} ({q['text']})"}
        for i, r in family for q in r.questions
        if q["status"] == ANSWERED and q.get("by", OWNER) == OWNER  # a default is no intervention
    ]  # fmt: skip


def run_metrics(
    shell: Shell,
    repo: Path,
    runs: list[tuple[str, RunRecord]],
    root: str,
    journal: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    family = _family(runs, root)
    rec = next(r for i, r in family if i == root)
    events = _events(repo, root, family)
    use = _usage(events)
    ends = _ends(events)
    interventions = _answers(family)
    interventions += [
        {"kind": "resume", "evidence": f"{e.get('why', 'resume')} at {e.get('step')}"}
        for e in events if e.get("type") == "owner.resume"
    ]  # fmt: skip
    commits = _human_commits(shell, repo, root, rec, family)
    interventions += [
        {"kind": "commit", "evidence": f"{c['sha']} {c['author']}: {c['subject']}"}
        for c in commits or []
    ]
    items = {str(it.get("reason")) for _, r in family for it in r.items}
    parks = sum(
        1 for _, r in family for q in r.questions
        if q["kind"] != ITEM and str(q["text"]).startswith("Take ")
    )  # fmt: skip
    prs = _prs(shell, repo, root, family, rec.started)
    known = [p for p in prs if not p.get("unknown")]
    return {
        "run": root,
        "status": rec.status,
        "started": rec.started,
        "intake": rec.intake or rec.started,
        "engine": rec.engine,
        "off": rec.off,
        "wallSeconds": round(max(ends) - rec.started, 1) if ends else None,
        "heavyWaitSeconds": round(sum(heavy_waits(repo, root, journal).values()), 1),
        **use,
        "fixRounds": sum(n for _, r in family for s, n in r.visits.items() if s.startswith("fix")),
        "openItems": len(items),
        "parks": parks,
        "interventions": interventions,
        "commitsKnown": commits is not None,
        "prs": prs,
        "merged": (
            None if not prs or len(known) < len(prs) else all(p["merged"] for p in known)
        ),
        "humanComments": _total(known, "humanComments", len(prs)),
        "commitsAfterHandoff": _total(known, "commitsAfterHandoff", len(prs)),
        "secondsToPr": _first(known, "secondsToPr"),
        "secondsToMerge": _first(known, "secondsToMerge"),  # from GO, the first merge
        "ownerSecondsToMerge": _owner_seconds(rec, prs, known),
        "reverted": None if not known or any(p["reverted"] is None for p in known)
        else any(p["reverted"] for p in known),
    }  # fmt: skip


def _owner_seconds(
    rec: RunRecord, prs: list[dict[str, Any]], known: list[dict[str, Any]]
) -> float | None:
    """The owner's wait: from intake to the LAST release PR's merge. None while any PR is open,
    closed unmerged or unreadable. `secondsToMerge` counts from GO, so GO's own offset is added."""
    if not prs or len(known) < len(prs) or not all(p["merged"] for p in known):
        return None
    last = max(p["secondsToMerge"] for p in known if p.get("secondsToMerge") is not None)
    return float(round(last + rec.started - (rec.intake or rec.started), 1))


def _total(prs: list[dict[str, Any]], key: str, wanted: int) -> int | None:
    vals = [p[key] for p in prs]
    if len(prs) < wanted or any(v is None for v in vals) or not prs:
        return None
    return sum(len(v) if isinstance(v, list) else v for v in vals)


def _first(prs: list[dict[str, Any]], key: str) -> float | None:
    vals = [p[key] for p in prs if p.get(key) is not None]
    return min(vals) if vals else None


# ---- totals and output ----


def _median(vals: list[float | None]) -> float | None:
    known = [v for v in vals if v is not None]
    return statistics.median(known) if known else None


def totals(rows: list[dict[str, Any]]) -> dict[str, Any]:
    merged = [r for r in rows if r["merged"]]
    judged = [r for r in merged if r["reverted"] is not None]
    return {
        "runs": len(rows),
        "interventionsPerRun": round(sum(len(r["interventions"]) for r in rows) / len(rows), 2)
        if rows else None,
        "merged": len(merged),
        "costPerMergedPr": round(sum(r["cost"] for r in rows) / len(merged), 4) if merged else None,
        "medianSecondsToPr": _median([r["secondsToPr"] for r in rows]),
        "medianSecondsToMerge": _median([r["secondsToMerge"] for r in merged]),
        "medianOwnerSecondsToMerge": _median([r["ownerSecondsToMerge"] for r in merged]),
        "revertRate": round(sum(1 for r in judged if r["reverted"]) / len(judged), 3)
        if judged else None,
    }  # fmt: skip


def collect(
    repo: Path, since: float | None = None, shell: Shell | None = None, last: int = LAST_RUNS
) -> dict[str, Any]:
    shell = shell or RealShell()
    runs = list_runs(repo)
    roots = [i for i, r in runs if "/" not in i and (since is None or r.started >= since)]
    journal = timings(repo)
    rows = [run_metrics(shell, repo, runs, root, journal) for root in roots]
    spans = [
        e for r in roots for e in _events(repo, r, _family(runs, r)) if "end" in e and "step" in e
    ]
    waits: dict[str, float] = {}
    for r in roots:
        for step, secs in heavy_waits(repo, r, journal).items():
            waits[step] = waits.get(step, 0.0) + secs
    steps = step_yield(spans, proceed_map(), last, waits)
    return {"runs": rows, "totals": totals(rows), "steps": steps}


def _dur(secs: float | None) -> str:
    if secs is None:
        return UNKNOWN
    m = int(secs // 60)
    return f"{m}m" if m < 60 else f"{m // 60}h{m % 60:02d}m" if m < 1440 else f"{m // 1440}d"


def _opt(v: Any, fmt: str = "{}") -> str:
    return UNKNOWN if v is None else fmt.format(v)


def _yn(v: bool | None) -> str:
    return UNKNOWN if v is None else "yes" if v else "no"


def _miss_lines(m: dict[str, Any] | None) -> list[str]:
    if not m:
        return []
    if m["rate"] is None:
        return [f"miss rate (30 days): {UNKNOWN} (merged light PRs: {_opt(m['merged'])})"]
    flag = f", ABOVE {MISS_LIMIT:.0%}" if m["flag"] else ""
    return [
        f"miss rate (30 days): {m['rate']:.1%} = ({m['reverted']} reverted + {m['fixForward']} "
        f"fix-forward + {m['misses']} misses) / {m['merged']} merged light PRs{flag}",
        f"fuzz findings filed (30 days, not in the rate): {m['fuzz']}",
    ]


def _step_lines(steps: list[dict[str, Any]]) -> list[str]:
    if not steps:
        return []
    out = ["", "step                      visits  time    tokens   stopped  lock-wait  flag"]
    for s in steps:
        flag = "caught nothing" if s["caughtNothing"] else "blocked" if s["blocked"] else ""
        out.append(f"{s['step']:<25} {s['visits']:>6}  {_dur(s['seconds']):<6} {s['tokens']:>8} "
                   f"{s['blocked']:>8}  {_dur(s['heavyWaitSeconds']):>9}  {flag}")  # fmt: skip
    return out


def render(data: dict[str, Any]) -> str:
    head = ["run", "status", "wall", "cost", "interv", "fixes", "items", "parks", "pr-cmts",
            "pr-commits", "to-PR", "to-merge", "merged", "reverted"]  # fmt: skip
    table = [head] + [
        [r["run"], r["status"], _dur(r["wallSeconds"]), f"${r['cost']:.2f}",
         str(len(r["interventions"])), str(r["fixRounds"]), str(r["openItems"]), str(r["parks"]),
         _opt(r["humanComments"]), _opt(r["commitsAfterHandoff"]), _dur(r["secondsToPr"]),
         _dur(r["secondsToMerge"]) if r["merged"] is not False else "-", _yn(r["merged"]),
         _yn(r["reverted"]) if r["merged"] is not False else "-"]
        for r in data["runs"]
    ]  # fmt: skip
    widths = [max(len(row[i]) for row in table) for i in range(len(head))]
    lines = ["  ".join(c.ljust(w) for c, w in zip(row, widths, strict=True)) for row in table]
    for r in data["runs"]:
        for x in r["interventions"]:
            lines.append(f"  {r['run']}: {x['kind']}: {x['evidence']}")
        if r["heavyWaitSeconds"]:
            lines.append(f"  {r['run']}: heavy-lock wait: {r['heavyWaitSeconds']:.0f}s")
        if r["off"]:
            lines.append(f"  {r['run']}: stations off: {', '.join(r['off'])}")
        if not r["commitsKnown"]:
            lines.append(f"  {r['run']}: commits by people: {UNKNOWN} (no base or branches)")
    t = data["totals"]
    lines += [
        "",
        f"runs {t['runs']}, merged {t['merged']}",
        f"interventions per run: {_opt(t['interventionsPerRun'])}",
        f"cost per merged PR: {_opt(t['costPerMergedPr'], '${:.2f}')}",
        f"median GO to release PR: {_dur(t['medianSecondsToPr'])}",
        f"median GO to merge: {_dur(t['medianSecondsToMerge'])}",
        f"median owner clock (intake to last merge): {_dur(t['medianOwnerSecondsToMerge'])}",
        f"revert rate: {_opt(t['revertRate'])}",
        *_step_lines(data.get("steps") or []),
        *_miss_lines(data.get("missRate")),
        *(sample.render(data["sample"]) if "sample" in data else []),
    ]
    return "\n".join(lines)


MISS_DAYS, MISS_LIMIT = 30, 0.02  # owner 2026-12-13: a 1-2% miss rate after merge is fine
LIGHT_MARK = "**Final check:** code-run"  # the release PR body of a light run says so


def miss_rate(repo: Path, shell: Shell, now: float | None = None) -> dict[str, Any]:
    """Of the light PRs merged in the last 30 days: (reverted PRs + fix-forward issues + `factory
    miss` findings) / merged, each distinct miss counted once. A `factory miss` is its sample-log
    entry and its "Add a check:" issue (joined by issue id, or the issue alone on another machine),
    for a light PR; the PR that fixes it is the same miss. A fix-forward is an issue that links a
    merged light PR and is named (`#N`, `/issues/N`) by a PR MERGED in the window: one issue is one
    miss however many PRs fix it. `fuzz` issues (weekly `factory fuzz`) are not light-PR misses:
    they are counted on their own (`fuzz`). `rate` is None without `gh` or without a merged light
    PR: unknown, never 0."""
    cutoff = datetime.fromtimestamp((now or time.time()) - MISS_DAYS * 86400, UTC)
    day = cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")
    prs = _json(shell, ["gh", "pr", "list", "--state", "all", "--limit", "200", "--json",
                        "number,title,body,createdAt,mergedAt"])  # fmt: skip
    issues = _json(shell, ["gh", "issue", "list", "--state", "all", "--limit", "200", "--json",
                           "number,title,body,createdAt"])  # fmt: skip
    if prs is None or issues is None:
        return {"merged": None, "reverted": None, "fixForward": None, "misses": None,
                "fuzz": None, "rate": None, "flag": None}  # fmt: skip
    light = [p for p in prs if (p.get("mergedAt") or "") >= day and LIGHT_MARK in (p["body"] or "")]
    titles = {f'Revert "{p["title"]}"' for p in light}
    reverted = sum(1 for p in prs if p.get("mergedAt") and p["title"] in titles)
    refs = [f"#{p['number']}" for p in light] + [f"/pull/{p['number']}" for p in light]

    def links(i: dict[str, Any]) -> bool:
        return any(re.search(rf"{re.escape(r)}\b", i["body"] or "") for r in refs)

    plain = [
        i
        for i in issues
        if not (naming.is_check(i["title"]) or i["title"].startswith("fuzz ")) and links(i)
    ]
    fuzz = sum(1 for i in issues if i["title"].startswith("fuzz ")
               and (i.get("createdAt") or day) >= day)  # fmt: skip
    fixes = [p for p in prs if (p.get("mergedAt") or "") >= day and p["title"] not in titles]
    forward = {
        str(i["number"]) for i in plain
        if any(re.search(rf"(?:#|/issues/){i['number']}\b", p["body"] or "") for p in fixes)
    }  # fmt: skip
    log = repo / ".factory" / "sample" / "log.jsonl"
    recs = [json.loads(x) for x in log.read_text().splitlines()] if log.is_file() else []
    cohort = {p["number"] for p in light}
    logged = [r for r in recs if r.get("t") == "miss" and r.get("at", "") >= day
              and r.get("pr") in cohort]  # fmt: skip
    # a `factory miss` is one entry in the log and one `Add a check:` issue (on another machine
    # only the issue is there): joined by issue id, each counted once
    misses = {str(i["number"]) for i in issues if naming.is_check(i["title"])
              and links(i)} | {str(r["issue"]) if r.get("issue") else f"log-{n}"
                               for n, r in enumerate(logged)}  # fmt: skip
    rate = round((reverted + len(forward) + len(misses)) / len(light), 3) if light else None
    return {"merged": len(light), "reverted": reverted, "fixForward": len(forward),
            "misses": len(misses),
            "fuzz": fuzz, "rate": rate,
            "flag": None if rate is None else rate > MISS_LIMIT}  # fmt: skip


def since_epoch(text: str) -> float:
    return datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=UTC).timestamp()


def cmd_metrics(
    repo: Path, since: str | None, as_json: bool, shell: Shell | None = None, last: int = LAST_RUNS
) -> int:
    data = collect(repo, since_epoch(since) if since else None, shell, last)
    data["sample"] = sample.stats(repo)
    data["missRate"] = miss_rate(repo, shell or RealShell())
    print(json.dumps(data, indent=1, sort_keys=True) if as_json else render(data))
    return 0
