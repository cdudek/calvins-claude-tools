#!/usr/bin/env python3
"""PreToolUse hook that the executor puts in every step profile (D8). Standard library only.

It replaces plugins/factory/hooks/guard-scenarios.py for 2.0 steps. Every Claude child the engine
starts has this hook, so every call it sees is part of a factory run.

1. Holdouts. Only a child whose environment carries FACTORY_ROLE=verifier and a FACTORY_TOKEN whose
   sha256 equals the `token_hash` of the run record may name a holdout: the holdout store
   (factory/<hidden folder>), a per-visit mount (.factory/runs/<id>/holdout) or the verifier's logs
   (.factory/runs/<id>/private-logs). The match is on the path as text (with ~, $HOME, // and /./
   expanded and relative paths resolved against the event's cwd), so a command that assembles
   the path at run time gets through: the filesystem is the second wall (the mount exists only
   during the verifier visit). Fails closed: no record, no hash, no match means no access.
2. A Bash command that switches test parallelism off is denied.
3. A Bash command that matches a production pattern is denied (PROD_PATTERNS plus the plan's
   `production.patterns` from the run record): a production act is an owner action.
4. An Agent/Task call with run_in_background is denied.
5. A Bash command that runs agent-browser with a `file:` URL (any case, also `file%3A`) is denied:
   the browser driver runs outside the OS sandbox and could read any file the wall hides.

   The same call is denied when it passes an option that launches other code or loads files
   (--executable-path, --extension, --config, --profile, --args ...), is set up by an
   AGENT_BROWSER_* variable, or runs `upload` (see DRIVER_OPTS).

6. A Bash command that mixes an agent-browser command with any other command (a pipe into `tail`,
   `cd x &&`) is denied: only a call made of agent-browser commands alone runs outside the OS
   sandbox, so the mix cannot start Chrome.

A record that is there and cannot be read denies every Bash call and holdout path until it can.
Every deny message ends with a `NEXT:` line. Unreadable JSON passes (nothing can be decided); a
crash or a non-object input is denied when the text names a holdout.

Usage as a hook:  scenarios.py --repo <dir> --ref refs/factory/<slug>/run   (record in a git ref)
                  scenarios.py --record-file <run.json>                      (record in a file)
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Iterator, Mapping
from typing import Any

HIDDEN = "scenarios"  # the hidden folder's word, kept out of plain sight of the tools it guards
MARKER = "factory/" + HIDDEN
# a milestone's and the release's run lie below their parent's: `runs/<id>/M1/private-logs`
# (deeper, or below `wt`, lies a checkout with files of its own)
RUN_MARKER = re.compile(
    r"\.factory/runs/[^/\s'\"]+/(?:(?!wt/)[^/\s'\"]+/)?(?:holdout|private-logs)(?![\w-]|\.\w)"
)
ROLE_VAR, TOKEN_VAR, VERIFIER = "FACTORY_ROLE", "FACTORY_TOKEN", "verifier"
READ_TRIES, READ_TIMEOUT = 2, 2.0  # two git calls a try, inside the hook's own 10 s
MATCHER = "Read|Grep|Glob|Bash|Edit|Write|NotebookEdit|Agent|Task"


def out(reason: str, nxt: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": f"{reason}\nNEXT: {nxt}",
        }
    }


DENY = out(
    "factory holdouts are for the verifier only; build from the delta and the plan.",
    "FIX build from the delta and the plan; a requirement they do not explain goes in your "
    "result as an open item",
)
RECORD_DENY = out(
    "the run record could not be read just now, so this call cannot be checked against the plan",
    "FIX run the same call again; if it stays refused, say so in your result as an open item",
)
BG_DENY = out(
    "factory runs start every agent in the foreground: run it again without run_in_background",
    "FIX run the same Agent call again with run_in_background false (or leave the flag out)",
)
SERIAL_DENY = out(
    "factory runs keep test parallelism on: run the plan's test commands as written, without a "
    "serial flag (--runInBand, -j1, --maxWorkers=1, --fileParallelism=false)",
    "FIX run the plan's test command exactly as written in the plan",
)
# the flags the plan check bans in the plan's `tests`
SERIAL = re.compile(
    r"(?<![\w-])(?:--no-file-parallelism|--fileParallelism(?:=|\s+)false|--runInBand"
    r"|--(?:maxWorkers|workers)(?:=|\s+)1|-p\s*1|-j\s*1)(?![\w-])"
)
FILE_URL_DENY = out(
    "factory runs never open a file: URL in the browser driver: serve the page over http(s) "
    "from the running app instead",
    "FIX run the app, then open its http://127.0.0.1:<port>/ URL with agent-browser",
)
FILE_URL = re.compile(r"(?<![a-z0-9])file(?::|%3a)", re.I)  # a scheme, not "Profile:"
DRIVER_DENY = out(
    "factory runs never pass the browser driver an option, an AGENT_BROWSER_* variable or an "
    "upload that launches other code, loads files or sends local files to a page",
    "FIX run agent-browser with its plain commands (open, snapshot, click, fill, screenshot)",
)
# options (agent-browser --help) that pick the executable, load code or files, reuse a profile or
# state, or change how Chrome starts (--args can switch its sandbox off)
DRIVER_OPTS = re.compile(
    r"(?<![\w-])--(?:executable-path|extension|init-script|config|profile|args|state|engine"
    r"|allow-file-access|ca-cert|cdp|auto-connect|provider|action-policy|download-path"
    r"|session-name|restore)(?![\w-])"
)
ALONE_DENY = out(
    "agent-browser runs outside the OS sandbox only when the call is made of agent-browser "
    "commands alone: a pipe, `cd` or another command in the same call puts Chrome in the "
    "sandbox, where it cannot start",
    "FIX run each agent-browser command as its own Bash call, with no pipe, `cd` or `&&` around it",
)
DRIVER_ENV = re.compile(r"(?<![\w])AGENT_BROWSER_\w+\s*=")


def driver_denied(cmd: str) -> bool:
    """agent-browser runs outside the OS sandbox, so its code and file inputs are closed."""
    if DRIVER_ENV.search(cmd):
        return True
    for p in sub_commands(cmd) or [cmd]:
        if "agent-browser" in p and (DRIVER_OPTS.search(p) or "upload" in p.split()):
            return True
    return False


# the plan check's production patterns
PROD_PATTERNS = [
    r"--prod(?:uction)?\b", r"\bgcloud\s+run\s+deploy\b", r"\bterraform\s+apply\b",
    r"\bkubectl\s+apply\b", r"\bprisma\s+migrate\s+deploy\b", r"\bsupabase\s+db\s+push\b",
    r"\bfly\s+deploy\b", r"\bDROP\s+DATABASE\b", r"\bDATABASE_URL=\S*prod",
]  # fmt: skip
# installing dependencies without dev ones is a build step, not a deploy
PROD_EXEMPT = re.compile(r"^\s*(?:npm|yarn|pnpm|bun)\s+(?:install|i|ci|add)\b")


def prod_deny(hit: str) -> dict[str, Any]:
    return out(
        f"factory runs never run a production act ({hit}): deploying, applying infrastructure, "
        "deleting production data or mailing real customers is an owner action",
        "OPEN do not run it: name the exact command in your result as an owner action and go on",
    )


def strings(v: Any) -> Iterator[str]:
    """Every string inside a tool input."""
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from strings(x)
    elif isinstance(v, list):
        for x in v:
            yield from strings(x)


def _marker(t: str) -> bool:
    return MARKER in t or bool(RUN_MARKER.search(t))


def mentions(text: str, cwd: str | None = None, tool_input: Any = None) -> bool:
    home = os.path.expanduser("~")
    t = text.replace("${HOME}", home).replace("$HOME", home).replace("~/", home + "/")
    t = re.sub(r"/(\./|/)+", "/", t)  # a//b and a/./b
    if _marker(text) or _marker(t):
        return True
    word = re.search(rf"(?<![\w.-]){HIDDEN}(?![\w-])", t)
    # the folder's two names in one command: cd into its parent, then name it, or the parent as an
    # absolute path
    cd_parent = (
        r"(?:\bcd|\bpushd|\s-C|--directory(?:=|\s+))\s*['\"]?\S*\.factory/?['\"]?(?=\s|;|&|\||$)"
    )
    if word and (re.search(cd_parent, t) or (home + "/.factory") in t):
        return True
    if cwd:  # a relative path resolves against the event's cwd
        base = os.path.normpath(cwd)
        if _marker(base + "/"):
            return True
        for v in strings(tool_input) if tool_input is not None else ():
            if not 0 < len(v) < 4096:
                continue
            for w in [v, *v.replace("\n", " ").split()]:  # the value (a path) or each word
                w = w.strip("'\";&|()")
                if not w:
                    continue
                resolved = os.path.normpath(os.path.join(base, os.path.expanduser(w)))
                if (_marker(resolved) and not os.path.isabs(w)) or (
                    word and resolved.endswith("/.factory")
                ):  # a relative path into the folder, or its parent named next to its name
                    return True
    return False


def sub_commands(cmd: str) -> list[str]:
    """The commands of a shell line, split at ; & | and newlines outside quotes."""
    parts: list[str] = []
    for line in cmd.split("\n"):
        try:
            lex = shlex.shlex(line, posix=True, punctuation_chars=True)
            lex.whitespace_split = True
            cur: list[str] = []
            for tok in lex:
                if tok and set(tok) <= set(";&|()"):
                    parts.append(" ".join(cur))
                    cur = []
                else:
                    cur.append(tok)
            parts.append(" ".join(cur))
        except ValueError:  # broken quoting: a quote-less split
            parts += re.split(r"&&|\|\||[;|()]", line)
    return [p for p in parts if p.strip()]


def production_hit(cmd: str, extra: list[str]) -> str | None:
    """The first production pattern any sub-command matches. The install exemption covers only
    its own sub-command, never the rest of a compound one and never a command substitution."""
    for part in sub_commands(cmd) or [cmd]:
        if PROD_EXEMPT.search(part) and not re.search(r"\$\(|`", part):
            continue
        for p in [*PROD_PATTERNS, *extra]:
            try:
                m = re.search(p, part, re.I)
            except re.error:
                continue  # an invalid pattern in the plan is skipped
            if m:
                return m.group(0)
    return None


def is_verifier(env: Mapping[str, str], record: Mapping[str, Any]) -> bool:
    expected, token = record.get("token_hash"), env.get(TOKEN_VAR, "")
    if env.get(ROLE_VAR) != VERIFIER or not token or not isinstance(expected, str) or not expected:
        return False
    return hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), expected)


def guard(
    event: dict[str, Any], env: Mapping[str, str], record: Mapping[str, Any]
) -> dict[str, Any] | None:
    tool, ti = event.get("tool_name"), event.get("tool_input")
    if tool in ("Agent", "Task") and isinstance(ti, dict):
        if ti.get("run_in_background") not in (None, False, 0, "", "false", "False"):
            return BG_DENY
    if tool == "Bash" and isinstance(ti, dict):
        cmd = str(ti.get("command") or "")
        if SERIAL.search(cmd):
            return SERIAL_DENY
        if any("agent-browser" in p and FILE_URL.search(p) for p in sub_commands(cmd) or [cmd]):
            return FILE_URL_DENY
        if driver_denied(cmd):
            return DRIVER_DENY
        parts = [p for p in sub_commands(cmd) if p.strip()]
        if any(p.startswith("agent-browser ") for p in parts) and not all(
            p.startswith("agent-browser ") for p in parts
        ):
            return ALONE_DENY
        plan = record.get("plan")
        patterns = (
            (plan.get("production") or {}).get("patterns", []) if isinstance(plan, dict) else []
        )
        hit = production_hit(cmd, [p for p in patterns if isinstance(p, str)])
        if hit:
            return prod_deny(hit)
    if is_verifier(env, record):
        return None
    cwd = str(event.get("cwd") or "")
    return DENY if mentions(json.dumps(ti if ti is not None else {}), cwd, ti) else None


class Unreadable(Exception):
    """There is a run record and it could not be read: what it says is unknown, not empty."""


def _git(repo: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", repo, *args], capture_output=True, text=True, timeout=READ_TIMEOUT
    )


def _from_ref(repo: str, ref: str) -> str | None:
    """The record in the git ref, None when git says there is no such ref."""
    for _ in range(READ_TRIES):
        try:
            p = _git(repo, "cat-file", "blob", f"{ref}:run.json")
            if p.returncode == 0:
                return p.stdout
            if _git(repo, "show-ref", "--verify", "--quiet", ref).returncode == 1:
                return None
        except (OSError, subprocess.SubprocessError):
            pass
    raise Unreadable(ref)


def load_record(argv: list[str]) -> dict[str, Any]:
    """The run record the hook was told about; {} when there is none (then nobody is the
    verifier). Unreadable when there is one and it cannot be read."""
    opts = dict(zip(argv[::2], argv[1::2], strict=False))
    text: str | None
    try:
        if "--record-file" in opts:
            with open(opts["--record-file"], encoding="utf-8") as f:
                text = f.read()
        elif "--ref" in opts and "--repo" in opts:
            text = _from_ref(opts["--repo"], opts["--ref"])
        else:
            return {}
        if text is None:
            return {}
        rec = json.loads(text)
        if not isinstance(rec, dict):
            raise ValueError("the run record is not an object")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise Unreadable(str(e)) from e
    return rec


def unread(event: dict[str, Any], env: Mapping[str, str]) -> dict[str, Any] | None:
    """The answer without a record: what it could decide (a Bash command the plan calls a production
    act, who the verifier is) is refused for now; every other call is judged as always."""
    result = guard(event, env, {})
    return RECORD_DENY if result is DENY or (result is None and event.get("tool_name") == "Bash") \
        else result  # fmt: skip


def main(argv: list[str]) -> int:
    raw = sys.stdin.read()
    try:
        event = json.loads(raw)
    except ValueError:
        return 0  # unreadable input: nothing can be decided
    try:
        if not isinstance(event, dict):
            raise TypeError("event is not an object")
        try:
            result = guard(event, os.environ, load_record(argv))
        except Unreadable:
            result = unread(event, os.environ)
    except Exception:
        result = DENY if mentions(raw) else None  # cannot tell who is asking: deny what names it
    if result:
        print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
