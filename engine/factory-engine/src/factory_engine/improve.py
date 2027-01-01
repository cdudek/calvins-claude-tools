"""`factory improve`: rank the failure patterns across every run record, in code, no model.

A signal is one thing that went wrong in one run (a finding, a failed verdict, an exhausted step, an
open item, a park, an owner answer, a human commit or PR comment). A pattern is a normalised key
over signals, such as step + rule source + file glob. Score = frequency x mean severity weight +
recency, so a frequent, severe, recent pattern ranks first. `--propose N` then lets one headless
agent per top pattern draft the fix; code decides where it may go and checks the result.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import time
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from factory_engine import ledger, metrics
from factory_engine.agents.port import AgentRouter
from factory_engine.ci_bootstrap import arm_auto_merge
from factory_engine.config import Role, load_auto_merge, load_roles
from factory_engine.context import RunContext
from factory_engine.ports import AgentPort, StepCall
from factory_engine.questions import ANSWERED, ITEM
from factory_engine.record import RunRecord
from factory_engine.runs import list_runs
from factory_engine.stepkit.checks import configured
from factory_engine.stepkit.kit import RealShell, Shell

PROMPT = "improve_prompt.md"
REPO, FACTORY = "repo", "factory"
# The only paths an app-repo fix may touch: the agent files and the standards docs.
ALLOWED = (
    "AGENTS.md",
    "**/AGENTS.md",
    "CLAUDE.md",
    "**/CLAUDE.md",
    "docs/**",
    "specs/standards/**",
)
# The repo's own tooling, as an ordinary PR: lint configs and test files. Code accepts such a
# change only when the repo's check fails on the evidence and passes on base (`check_proves`).
CHECK_PATHS = (
    "eslint.config.*", "**/eslint.config.*", ".eslintrc*", "**/.eslintrc*", "biome.json*",
    "**/biome.json*", "ruff.toml", "**/ruff.toml", ".ruff.toml", "**/.ruff.toml",
)  # fmt: skip
TEST_PATHS = (
    "tests/**", "**/tests/**", "test/**", "**/test/**", "__tests__/**", "**/__tests__/**",
    "e2e/**", "**/e2e/**", "test_*.py", "**/test_*.py", "*.test.*", "**/*.test.*",
    "*.spec.*", "**/*.spec.*", "*_test.*", "**/*_test.*",
)  # fmt: skip
# One list: what the agent may edit and what the post-edit validation accepts.
EDITABLE = (*ALLOWED, *CHECK_PATHS, *TEST_PATHS)
SEVERITY = {"blocker": 5, "critical": 5, "major": 3, "important": 3, "minor": 1, "nit": 1}
BAD_OUTCOMES = {
    "exhausted": 4,
    "bug": 4,
    "failed": 2,
    "refused": 3,
    "unverified": 3,
}
BAD_VERDICTS = {"FAIL": 3, "UNPROVEN": 2, "UNVERIFIED": 2}
HALF_LIFE_DAYS = 7.0
RECENCY_MAX = 2.0
EVIDENCE_CAP = 10
OUTPUT = {
    "type": "object",
    "required": ["summary", "evidenceRuns"],
    "properties": {
        "summary": {"type": "string"},  # what changed and why, two sentences
        "evidenceRuns": {"type": "array", "items": {"type": "string"}},  # run slugs it relied on
        "proposal": {"type": "string"},  # factory patterns: the proposal, markdown
        "diff": {"type": "string"},  # factory patterns: the suggested unified diff
        "badRef": {"type": "string"},  # a lint rule or test: the commit or branch of the bad change
    },
}


@dataclass
class Signal:
    key: str
    cls: str
    weight: float
    run: str
    at: float
    where: str
    quote: str


@dataclass
class Pattern:
    key: str
    cls: str
    signals: list[Signal] = field(default_factory=list)
    score: float = 0.0

    @property
    def runs(self) -> list[str]:
        return sorted({s.run for s in self.signals})

    def as_dict(self, rank: int) -> dict[str, Any]:
        n = len(self.signals)
        return {
            "rank": rank,
            "key": self.key,
            "class": self.cls,
            "score": self.score,
            "count": n,
            "weight": round(sum(s.weight for s in self.signals) / n, 2),
            "runs": self.runs,
            "evidence": [
                {"run": s.run, "where": s.where, "quote": s.quote}
                for s in self.signals[:EVIDENCE_CAP]
            ],
        }


def glob_of(file: str) -> str:
    """src/modules/greeting/server.ts -> src/modules/greeting/*.ts"""
    d, _, name = file.rpartition("/")
    ext = Path(name).suffix
    return f"{d}/*{ext}" if d else f"*{ext}"


def rule_source(rule: str) -> str:
    return (rule.split(":", 1)[0] if ":" in rule else rule)[:40].strip() or "none"


def _norm(text: str) -> str:
    return re.sub(r"\d+", "N", re.sub(r"[`\"'].*?[`\"']", "", text)).strip()[:60]


def _item_signal(it: dict[str, Any]) -> tuple[str, str, float, str, str]:
    """(key, class, weight, where, quote) of one open item."""
    reason, step = str(it.get("reason", "")), str(it.get("step", "?"))
    f = it.get("finding")
    if isinstance(f, dict):
        rule = str(f.get("rule") or f.get("axis") or "none")
        file = str(f.get("file") or "")
        key = f"finding|{step}|{rule_source(rule)}|{glob_of(file) if file else '-'}"
        where = f"{file}:{f['line']}" if file and f.get("line") else file or step
        return (
            key,
            REPO,
            SEVERITY.get(str(f.get("severity")), 2),
            where,
            str(f.get("message", ""))[:200],
        )
    if reason.startswith("plan contradicts repo rule"):
        m = re.search(r"\(([^)\s]+)\) vs plan", reason)
        return f"conflict|{m.group(1) if m else '?'}", REPO, 3, step, reason[:200]
    if m := re.match(r"`([^`]+)` used its", reason):
        return f"exhausted|{m.group(1)}", FACTORY, 4, m.group(1), reason[:200]
    return f"item|{step}|{_norm(reason)}", FACTORY, 2, step, reason[:200]


def _signals(
    repo: Path, runs: list[tuple[str, RunRecord]], root: str, started: float, shell: Shell
) -> list[Signal]:
    out: list[Signal] = []

    def add(key: str, cls: str, weight: float, where: str, quote: str) -> None:
        out.append(Signal(key, cls, weight, root, started, where, quote))

    for _, rec in (r for r in runs if r[0] == root or r[0].startswith(f"{root}/")):
        for it in rec.items:
            add(*_item_signal(it))
        for step, oc in rec.outcomes.items():
            if oc in BAD_OUTCOMES:
                key = f"exhausted|{step}" if oc == "exhausted" else f"outcome|{step}|{oc}"
                add(key, FACTORY, BAD_OUTCOMES[oc], step, f"{step} ended {oc}")
        for q in rec.questions:
            if q["kind"] != ITEM and str(q["text"]).startswith("Take "):
                add(
                    f"park|{q.get('step') or rec.current or '?'}",
                    FACTORY,
                    2,
                    "park",
                    str(q["text"])[:200],
                )
            elif q["status"] == ANSWERED:
                add(
                    f"owner|{q['kind']}", FACTORY, 2, q["id"], f"{q['text'][:120]} -> {q['answer']}"
                )
    for r in ledger.read(repo, root):
        t, where = r.get("t"), str(r.get("M") or "")
        if t == "verify" and str(r.get("result", "")).upper() in BAD_VERDICTS:
            res = str(r["result"]).upper()
            add(
                f"verdict|{res}",
                FACTORY,
                BAD_VERDICTS[res],
                f"{where} {r.get('req', '')}".strip(),
                f"verifier {res} for {r.get('req')}",
            )
        elif t == "nochange":
            add(
                "nochange|fix",
                FACTORY,
                3,
                f"{where} {r.get('T', '')}".strip(),
                "a fix round changed nothing",
            )
        elif t == "open":
            add(f"open|{r.get('kind', '?')}", FACTORY, 2, where, str(r.get("what", ""))[:200])
    return out


def _metric_signals(data: dict[str, Any], started: dict[str, float]) -> list[Signal]:
    out: list[Signal] = []
    for row in data["runs"]:
        run, at = row["run"], started.get(row["run"], 0.0)
        for x in row["interventions"]:
            if x["kind"] in ("resume", "commit"):
                cls = REPO if x["kind"] == "commit" else FACTORY
                out.append(
                    Signal(
                        f"intervention|{x['kind']}",
                        cls,
                        3 if cls == REPO else 2,
                        run,
                        at,
                        "release PR" if cls == REPO else "run",
                        x["evidence"][:200],
                    )
                )
        for _ in range(row.get("humanComments") or 0):
            out.append(
                Signal(
                    "pr-comment|release-pr",
                    REPO,
                    3,
                    run,
                    at,
                    "release PR",
                    "a person commented on the release PR",
                )
            )
    return out


def rank(signals: list[Signal], now: float) -> list[Pattern]:
    by: dict[str, Pattern] = {}
    for s in signals:
        by.setdefault(s.key, Pattern(s.key, s.cls)).signals.append(s)
    for p in by.values():
        newest = max(s.at for s in p.signals)
        days = max(now - newest, 0) / 86400
        recency = RECENCY_MAX * 0.5 ** (days / HALF_LIFE_DAYS)
        mean = sum(s.weight for s in p.signals) / len(p.signals)
        p.score = round(len(p.signals) * mean + recency, 3)
    return sorted(by.values(), key=lambda p: (-p.score, p.key))


def collect(
    repo: Path, since: float | None = None, shell: Shell | None = None, now: float | None = None
) -> list[Pattern]:
    shell = shell or RealShell()
    runs = list_runs(repo)
    roots = {i: r for i, r in runs if "/" not in i and (since is None or r.started >= since)}
    signals: list[Signal] = []
    for root, rec in roots.items():
        signals += _signals(repo, runs, root, rec.started, shell)
    signals += _metric_signals(
        metrics.collect(repo, since, shell), {i: r.started for i, r in roots.items()}
    )
    return rank(signals, now if now is not None else time.time())


def report_md(patterns: list[dict[str, Any]], date: str) -> str:
    lines = [
        f"# Factory improve report, {date}",
        "",
        "| # | score | n | class | pattern |",
        "|--|--|--|--|--|",
    ]
    lines += [
        f"| {p['rank']} | {p['score']} | {p['count']} | {p['class']} | `{p['key']}` |"
        for p in patterns
    ]
    for p in patterns:
        lines += [
            "",
            f"## {p['rank']}. `{p['key']}`",
            "",
            f"- **Score:** {p['score']} ({p['count']} occurrences, mean weight {p['weight']})",
            f"- **Class:** {p['class']}",
            f"- **Runs:** {', '.join(p['runs'])}",
            "- **Evidence:**",
        ]
        lines += [f"  - {e['run']} {e['where']}: {e['quote']}" for e in p["evidence"]]
    return "\n".join(lines) + "\n"


def write_report(repo: Path, patterns: list[Pattern], date: str) -> list[dict[str, Any]]:
    rows = [p.as_dict(i) for i, p in enumerate(patterns, 1)]
    out = repo / ".factory" / "improve"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"report-{date}.json").write_text(json.dumps(rows, indent=1, sort_keys=True) + "\n")
    (out / f"report-{date}.md").write_text(report_md(rows, date))
    return rows


# ---- proposals ----


def is_check_path(path: str) -> bool:
    return any(fnmatchcase(path, g) for g in (*CHECK_PATHS, *TEST_PATHS))


def path_ok(path: str) -> bool:
    return (
        not path.startswith("/")
        and ".." not in path.split("/")
        and any(fnmatchcase(path, g) for g in EDITABLE)
    )


def check_proves(shell: Shell, repo: Path, wt: Path, files: list[str], bad: str, base: str) -> str:
    """ "" when the repo's check command, with the proposal's `files` laid over the tree, FAILS at
    `bad` (the change the finding came from) and PASSES at `base`; else why not."""
    cmds = [str(c["command"]) for c in configured(repo)]
    if not cmds:
        return "the repo has no check command to run"
    if not bad:
        return "the answer names no `badRef`, the change the finding came from"
    for ref, want_fail in ((bad, True), (base, False)):
        box = Path(tempfile.mkdtemp(prefix="factory-improve-check-")) / "t"
        try:
            if _git(shell, repo, "worktree", "add", "--detach", str(box), ref)[0] != 0:
                return f"cannot check out {ref}"
            for f in files:
                (box / f).parent.mkdir(parents=True, exist_ok=True)
                (box / f).write_text((wt / f).read_text())
            from factory_engine.gate_run import heavy_slot

            with heavy_slot(repo, "a proposed check"):
                failed = shell.run(["bash", "-c", " && ".join(cmds)], box)[0] != 0
        finally:
            _git(shell, repo, "worktree", "remove", "--force", str(box))
            shutil.rmtree(box.parent, ignore_errors=True)
        if failed != want_fail:
            return f"the check {'passes' if want_fail else 'fails'} at {ref}"
    return ""


def _body(p: dict[str, Any], summary: str) -> str:
    ev = "\n".join(f"- **{e['run']}:** {e['where']}: {e['quote']}" for e in p["evidence"][:5])
    return (
        f"## Pattern\n\n- **Key:** `{p['key']}`\n- **Score:** {p['score']} "
        f"({p['count']} occurrences in {len(p['runs'])} run(s))\n\n## Evidence\n\n"
        f"- **Runs:** {', '.join(p['runs'])}\n{ev}\n\n## Change\n\n{summary}\n\n"
        "## Review\n\n- **Merge:** squash-merges itself once CI is green (`autoMerge: false` in "
        "factory.yaml leaves it to a person).\n"
    )


def _context(repo: Path, roles: dict[str, Role], n: int, date: str) -> RunContext:
    role = roles.get("builder") or Role()
    roles = {
        **roles,
        "builder": replace(role, kind="claude", model="opus", model_set=True),
        "improver": replace(roles.get("improver") or Role(), kind="claude", model="opus"),
    }
    return RunContext(
        repo=repo, run_id=f"improve-{date}", roles=roles, step_dirs=(Path(__file__).parent,)
    )


def _git(shell: Shell, cwd: Path, *args: str) -> tuple[int, str]:
    return shell.run(["git", *args], cwd)


def _base(shell: Shell, repo: Path) -> str:
    rc, out = _git(shell, repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    return out.strip() if rc == 0 and out.strip() else "HEAD"


def _call(p: dict[str, Any], n: int, role: str, cwd: Path, extra: dict[str, Any]) -> StepCall:
    return StepCall(
        step="improve",
        phase="run",
        name=PROMPT,
        visit=1,
        iteration=n,
        inputs={"pattern": p, **extra},
        role=role,
        cwd=str(cwd),
        schema=OUTPUT,
    )


def _cited(out: dict[str, Any] | None, p: dict[str, Any]) -> bool:
    return bool(out) and bool(set(out.get("evidenceRuns") or []) & set(p["runs"]))  # type: ignore[union-attr]


def _propose_repo(
    repo: Path, p: dict[str, Any], n: int, date: str, agent: AgentPort, shell: Shell
) -> str:
    branch = f"factory-improve/{date}-{n}"
    base = _base(shell, repo)
    work = Path(tempfile.mkdtemp(prefix="factory-improve-"))
    rc, out = _git(shell, repo, "worktree", "add", "-b", branch, str(work / "wt"), base)
    if rc != 0:
        shutil.rmtree(work, ignore_errors=True)
        return f"{p['key']}: no worktree: {out.strip()[-200:]}"
    wt = work / "wt"
    try:
        res = agent.run(
            _call(p, n, "builder", wt, {"editOnly": list(EDITABLE), "allowed": list(EDITABLE)})
        )
        _git(shell, wt, "add", "-A")
        _, names = _git(shell, wt, "diff", "--cached", "--name-only")
        changed = names.split()
        if res.output is None:
            return f"{p['key']}: no answer from the agent: {res.log[-200:]}"
        if not changed:
            return f"{p['key']}: the agent changed nothing"
        if bad := [c for c in changed if not path_ok(c)]:
            return f"{p['key']}: rejected, outside the allowed paths: {', '.join(bad)}"
        if not _cited(res.output, p):
            return f"{p['key']}: rejected, the answer cites none of the pattern's evidence runs"
        if checks := [c for c in changed if is_check_path(c)]:
            if why := check_proves(
                shell, repo, wt, checks, str(res.output.get("badRef") or ""), base
            ):
                return f"{p['key']}: check rejected, {why}"
        msg = (
            f"{'chore' if checks else 'docs'}: {p['key']} (factory improve, score {p['score']})\n\n"
            "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
        )
        if _git(shell, wt, "commit", "-m", msg)[0] != 0:
            return f"{p['key']}: commit failed"
        head = _git(shell, wt, "rev-parse", "HEAD")[1].strip()
        rc, out = _git(shell, wt, "push", "-u", "origin", branch)
        if rc != 0:
            return f"{p['key']}: push failed: {out.strip()[-200:]}"
        body = (
            _body(p, str(res.output.get("summary", "")))
            + "\n🤖 Generated with [Claude Code](https://claude.com/claude-code)\n"
        )
        rc2, url = shell.run(
            [
                "gh",
                "pr",
                "create",
                "--head",
                branch,
                "--title",
                f"docs: fix pattern {p['key']}",
                "--body",
                body,
            ],
            wt,
        )
        if rc2 != 0:
            return f"{p['key']}: gh failed: {url.strip()[-200:]}"
        link = url.strip().splitlines()[-1] if url.strip() else ""
        if not link or not load_auto_merge(repo):
            return f"{p['key']}: PR {link or '(none)'}"
        refused = arm_auto_merge(shell, wt, link, head)
        return f"{p['key']}: PR {link}, " + (refused or "merging when CI is green")
    finally:
        _git(shell, repo, "worktree", "remove", "--force", str(wt))
        shutil.rmtree(work, ignore_errors=True)


def _propose_factory(repo: Path, p: dict[str, Any], n: int, date: str, agent: AgentPort) -> str:
    res = agent.run(_call(p, n, "improver", repo, {}))
    if res.output is None:
        return f"{p['key']}: no answer from the agent: {res.log[-200:]}"
    if not _cited(res.output, p):
        return f"{p['key']}: rejected, the answer cites none of the pattern's evidence runs"
    out = repo / ".factory" / "improve" / "proposals"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{date}-{n}.md"
    diff = str(res.output.get("diff") or "").strip()
    head = _body(p, str(res.output.get("summary", ""))).split("## Review")[0]
    text = head + f"## Proposal\n\n{res.output.get('proposal', '')}\n"
    path.write_text(text + (f"\n## Suggested diff\n\n```diff\n{diff}\n```\n" if diff else ""))
    return f"{p['key']}: proposal {path}"


def propose(
    repo: Path,
    rows: list[dict[str, Any]],
    count: int,
    date: str,
    agent: AgentPort | None = None,
    shell: Shell | None = None,
) -> list[str]:
    shell = shell or RealShell()
    agent = agent or AgentRouter(_context(repo, load_roles(repo), count, date))
    done = []
    for n, p in enumerate(rows[:count], 1):
        done.append(
            _propose_repo(repo, p, n, date, agent, shell)
            if p["class"] == REPO
            else _propose_factory(repo, p, n, date, agent)
        )
    return done


def cmd_improve(
    repo: Path,
    since: str | None,
    as_json: bool,
    count: int = 0,
    shell: Shell | None = None,
    agent: AgentPort | None = None,
    now: float | None = None,
) -> int:
    now = now if now is not None else time.time()
    date = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d")
    pats = collect(repo, metrics.since_epoch(since) if since else None, shell, now)
    rows = write_report(repo, pats, date)
    if as_json:
        print(json.dumps(rows, indent=1, sort_keys=True))
    else:
        print(
            *(
                f"{p['rank']:>2}. {p['score']:>7}  n={p['count']:<3} {p['class']:<7} {p['key']}"
                for p in rows[:15]
            ),
            sep="\n",
        )
        print(f"report: {repo / '.factory' / 'improve' / f'report-{date}.md'}")
    if count:
        print(*propose(repo, rows, count, date, agent, shell), sep="\n")
    return 0
