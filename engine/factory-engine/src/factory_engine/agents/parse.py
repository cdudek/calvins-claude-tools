"""Parsers for what the agent CLIs print, and the `<result>` envelope of the final text.

The Claude `stream-json` format is documented. The Codex `--json` events are parsed tolerantly
(thread id and usage are looked up by shape), because the format has changed between versions.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

_ENVELOPE = re.compile(r"<result>(.*?)</result>", re.S)


@dataclass
class AgentRun:
    text: str = ""  # the final text; empty when the run failed
    session: str | None = None
    model: str | None = None
    tokens: int | None = None
    cost: float | None = None
    turns: int | None = None
    first_turn: int | None = None  # input tokens of the first model turn: the context a step loads
    error: str | None = None  # the CLI reported a failure
    denied: list[str] = field(default_factory=list)  # Bash commands the permission profile refused


def extract_envelope(text: str) -> tuple[dict[str, Any] | None, str | None]:
    """The JSON object of the last `<result>...</result>` in `text`, or (None, why not).

    Plain text without an envelope is not accepted: the caller gets no output at all."""
    found = _ENVELOPE.findall(text)
    if not found:
        return None, "the final message has no <result>{...}</result> envelope"
    try:
        value = json.loads(found[-1])
    except ValueError as e:
        return None, f"the <result> envelope is not valid JSON: {e}"
    if not isinstance(value, dict):
        return None, "the <result> envelope must hold a JSON object"
    return value, None


def _events(stdout: str) -> list[dict[str, Any]]:
    events = []
    for line in stdout.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            events.append(e)
    return events


def _int(v: Any) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def parse_claude_stream(stdout: str) -> AgentRun:
    run, last_text = AgentRun(), ""
    got_result = False
    commands: dict[str, str] = {}  # Bash tool_use id -> its command, to name what was refused
    for e in _events(stdout):
        kind = e.get("type")
        if kind == "system" and e.get("subtype") == "permission_denied":
            if e.get("tool_name") == "Bash":
                said = commands.get(str(e.get("tool_use_id"))) or str(e.get("message") or "")
                run.denied.append(said[:200])
        elif kind == "system" and e.get("subtype") == "init":
            run.session = e.get("session_id") or run.session
            run.model = e.get("model") or run.model
        elif kind == "assistant":
            u = (e.get("message") or {}).get("usage")
            if run.first_turn is None and isinstance(u, dict):
                run.first_turn = sum(
                    _int(u.get(k))
                    for k in ("input_tokens", "cache_creation_input_tokens",
                              "cache_read_input_tokens")
                ) or None  # fmt: skip
            blocks = (e.get("message") or {}).get("content")
            if isinstance(blocks, list):
                for b in blocks:
                    if b.get("type") == "tool_use" and b.get("name") == "Bash":
                        cmd = (b.get("input") or {}).get("command")
                        commands[str(b.get("id"))] = str(cmd or "")
                texts = [b.get("text", "") for b in blocks if b.get("type") == "text"]
                last_text = "".join(texts) or last_text
        elif kind == "result":
            got_result = True
            run.session = e.get("session_id") or run.session
            cost = e.get("total_cost_usd")
            run.cost = float(cost) if isinstance(cost, int | float) else run.cost
            u = e.get("usage") or {}
            total = sum(
                _int(u.get(k))
                for k in (
                    "input_tokens", "output_tokens",
                    "cache_creation_input_tokens", "cache_read_input_tokens",
                )
            )  # fmt: skip
            run.tokens = total or run.tokens
            run.turns = _int(e.get("num_turns")) or run.turns
            if e.get("is_error") or str(e.get("subtype", "success")) != "success":
                run.error = (
                    f"claude reported {e.get('subtype') or 'an error'}: "
                    + str(e.get("result") or "")[:300]
                )
            else:
                run.text = str(e.get("result") or last_text)
    if not got_result:
        run.error = "claude printed no result event"
    return run


def parse_codex_stream(stdout: str) -> AgentRun:
    run, texts = AgentRun(), []
    tokens = turns = 0
    for e in _events(stdout):
        kind = e.get("type")
        if kind == "thread.started":
            run.session = e.get("thread_id") or run.session
        elif kind == "item.completed":
            item = e.get("item") or {}
            if item.get("type") == "agent_message":
                texts.append(str(item.get("text", "")))
        elif kind == "turn.completed":
            u = e.get("usage") or {}
            tokens += _int(u.get("input_tokens")) + _int(u.get("output_tokens"))
            turns += 1
            run.first_turn = run.first_turn or _int(u.get("input_tokens")) or None
        elif kind in ("error", "turn.failed"):
            msg = e.get("message") or (e.get("error") or {}).get("message") or kind
            run.error = f"codex reported: {str(msg)[:300]}"
    run.tokens = tokens or None
    run.turns = turns or None
    if run.error is None and not texts:
        run.error = "codex printed no agent message"
    run.text = "" if run.error else texts[-1]
    return run


def tool_runs(log: str) -> list[tuple[str, str]]:
    """Every shell command the agent ran, with its result: (command, output). Reads a run log
    holding Claude stream-json (a `tool_use` named Bash in an assistant event, its `tool_result`
    in a later user event) or Codex JSON (`item.completed` of type `command_execution`)."""
    calls: dict[str, str] = {}
    runs: list[tuple[str, str]] = []
    for e in _events(log):
        kind = e.get("type")
        msg = e.get("message")  # a hook or system event may carry a plain string here
        blocks = msg.get("content") if isinstance(msg, dict) else None
        if kind in ("assistant", "user") and isinstance(blocks, list):
            for b in blocks:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use" and b.get("name") == "Bash":
                    calls[str(b.get("id"))] = str((b.get("input") or {}).get("command", ""))
                elif b.get("type") == "tool_result" and str(b.get("tool_use_id")) in calls:
                    c = b.get("content")
                    text = "".join(x.get("text", "") for x in c if isinstance(x, dict)) \
                        if isinstance(c, list) else str(c or "")  # fmt: skip
                    runs.append((calls[str(b["tool_use_id"])], text))
        elif kind == "item.completed":
            item = e.get("item") or {}
            if item.get("type") == "command_execution":
                runs.append((str(item.get("command", "")), str(item.get("aggregated_output", ""))))
    return runs
