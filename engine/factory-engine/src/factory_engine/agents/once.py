"""An agent's visit is one operation: asked once, billed once, its answer used once.

A `visit` row in the ledger says it was asked before the agent starts, a second one that it
answered. The rows name the call's log and its digest, never the answer: the ledger can be read by
every builder, and what a verifier or the hidden-test writer says must stay in the private logs.
The log is written while the agent talks, so an answer that was finished when the engine was
stopped is in there even when nothing had read it yet.

Only a visit the engine was stopped in (`StepCall.since`) looks for an earlier answer. It counts
when the same was asked, a builder's commits are still in its checkout, and what a review judges
(`candidate`) is unchanged; anything else is asked again."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import threading
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from factory_engine import ledger
from factory_engine.agents import claude, codex
from factory_engine.config import BUILDER_ROLES
from factory_engine.context import RunContext, token_hash
from factory_engine.ports import AgentPort, Result, StepCall
from factory_engine.schema import digest

# what a brief holds that differs each time the same thing is asked: a free port, the number of the
# log, a temporary checkout, and what a stopped visit had committed already
PASSING = {"port", "attempt", "base", "interrupted", "nextRequirement"}
PICTURES = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".webm")


def answer_in(log: Path) -> Result | None:
    """The finished answer a call's log holds, None when the agent did not get that far."""
    from factory_engine.agents.port import _result  # late: port imports the profiles

    try:
        text = log.read_text(errors="replace")
    except OSError:
        return None
    first, _, rest = text.partition("\n")
    if "\n[engine] killed" in text or "\n[engine] exit" in text:
        return None
    of_codex = first.startswith("$ codex")
    if of_codex and '"turn.completed"' not in rest:  # it had more to say
        return None
    parse = codex.parse if of_codex else claude.parse
    res = _result(parse(rest), 0, "")
    return res if res.output is not None and not res.unavailable else None


class Once:
    """The agent port of one run, with every visit on record."""

    def __init__(
        self, agent: AgentPort, ctx: RunContext, slug: str, candidate: Callable[[str], str]
    ) -> None:
        self.agent, self.ctx, self.slug, self.candidate = agent, ctx, slug, candidate
        self.asked: Counter[str] = Counter()
        self.lock = threading.Lock()

    def run(self, call: StepCall) -> Result:
        same, seen = self._same(call), self._judges(call)
        told = _plain([call.feedback, call.correction, call.session], _ports(call))
        what = digest([self.ctx.run_id, same, seen, told])
        with self.lock:  # the same thing may be asked twice in one visit: first, second
            self.asked[f"{call.visit} {what}"] += 1
            op = digest([what, self.asked[f"{call.visit} {what}"]])
        log = self.ctx.log_path(call)
        row = {"t": "visit", "op": op, "same": same, "seen": seen, "run": self.ctx.run_id,
               "step": call.step, "visit": call.visit, "iteration": call.iteration,
               "driver": token_hash(self.ctx.token)[:12],
               "log": str(log.relative_to(self.ctx.repo))}  # fmt: skip

        def note(state: str, **more: str) -> None:
            ledger.add(self.ctx.repo, self.slug, {**row, "state": state, **more})

        res = self._answered(call, op=op, seen=seen)
        if res is None:
            log.unlink(missing_ok=True)  # an older call's words are never this one's answer
            note("asked", head=self._head(call))
            res = self.agent.run(call)
        else:
            note("asked", head=self._head(call))  # this process answers for it now
        if res.output is not None and not res.unavailable:
            note("answered", head=self._head(call), tree=self._tree(call), sum=_sum(log))
        return res

    def recall(self, call: StepCall) -> Result | None:
        """The answer of this very iteration, when the engine was stopped between it and its
        judging. What the agent was told on top (`feedback`) is not known any more, nor needed."""
        seen = self._judges(call)
        return self._answered(
            call, same=self._same(call), seen=seen, iteration=call.iteration, state="answered"
        )

    def _same(self, call: StepCall) -> str:
        ins = {k: v for k, v in call.inputs.items() if k not in PASSING}
        if isinstance(app := ins.get("app"), dict):  # it runs; where, is this visit's own
            ins["app"] = {k: v for k, v in app.items() if k not in ("url", "port", "log")}
        prompt = self.ctx.find(call.name)
        shown = {p: _sum(Path(p)) for p in _strings(ins) if p.lower().endswith(PICTURES)}
        return digest([
            call.step, call.role, call.name, call.iteration, _plain(ins, _ports(call)), shown,
            prompt.read_text() if prompt else "", call.schema, asdict(self.ctx.role(call.role)),
        ])  # fmt: skip

    def _judges(self, call: StepCall) -> str:
        """What the answer is about, for an agent that builds nothing; "" when it is not known."""
        return "" if call.role in BUILDER_ROLES else self.candidate(call.name.partition("/")[0])

    def _answered(self, call: StepCall, **match: Any) -> Result | None:
        builds = call.role in BUILDER_ROLES
        if not call.since or not (builds or match["seen"]):
            return None
        mine = [r for r in ledger.read(self.ctx.repo, self.slug) if r.get("t") == "visit"
                and r["run"] == self.ctx.run_id and r["step"] == call.step
                and call.since <= r["visit"] <= call.visit
                and all(r.get(k) == v for k, v in match.items())]  # fmt: skip
        if not mine:
            return None
        row = mine[-1]
        log = self.ctx.repo / row["log"]
        if row.get("sum", (now := _sum(log))) != now or (res := answer_in(log)) is None:
            return None
        if builds and not all(self._holds(call, c) for c in [row["head"], *res.commits]):
            return None
        # what it left uncommitted is there too, unless a later pass committed on top
        if builds and "tree" in row and row["head"] == self._head(call):
            if row["tree"] != self._tree(call):
                return None
        # its transcript is this call's: proof is judged against the log the call is named by
        if (here := self.ctx.log_path(call)) != log:
            here.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(log, here)
        return res

    def _git(self, call: StepCall, *args: str) -> subprocess.CompletedProcess[str]:
        cwd = call.cwd or str(self.ctx.cwd)
        return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True)

    def _head(self, call: StepCall) -> str:
        return self._git(call, "rev-parse", "-q", "--verify", "HEAD").stdout.strip()

    def _tree(self, call: StepCall) -> str:
        """The uncommitted state of a builder's checkout."""
        if call.role not in BUILDER_ROLES:
            return ""
        return digest([self._git(call, *a).stdout for a in (
            ("status", "--porcelain", "--untracked-files=all", "--", ".", ":(exclude).factory"),
            ("diff", "HEAD"),
        )])  # fmt: skip

    def _holds(self, call: StepCall, commit: str) -> bool:
        return self._git(call, "merge-base", "--is-ancestor", commit, "HEAD").returncode == 0


def _ports(call: StepCall) -> list[str]:
    """The ports the engine picked for this visit: another one means the same."""
    app = call.inputs.get("app")
    url = str(app.get("url") or "") if isinstance(app, dict) else ""
    found = re.findall(r":(\d+)", url)
    return [*found, *([str(p)] if (p := call.inputs.get("port")) else [])]


def _plain(x: Any, ports: list[str]) -> str:
    text = json.dumps(x, sort_keys=True, default=str)
    for p in ports:
        text = re.sub(rf"(?<=:){p}\b", "", text)
    return text


def _strings(x: Any) -> list[str]:
    if isinstance(x, dict | list | tuple):
        parts = x.values() if isinstance(x, dict) else x
        return [s for v in parts for s in _strings(v)]
    return [x] if isinstance(x, str) else []


def _sum(log: Path) -> str:
    try:
        return hashlib.sha256(log.read_bytes()).hexdigest()
    except OSError:
        return ""
