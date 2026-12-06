#!/usr/bin/env python3
"""PreToolUse hook for factory runs.
1. Only the factory verifier may touch the hidden tests (~/.factory/<hidden folder>). Any other subagent (builders, the UX verifier) is denied a tool call whose input names that folder,
   by its path, by a relative path that resolves into it from the event's cwd, or by the split form (`cd ~/.factory && cat <folder>/x`). An unrelated `e2e/<folder>/` path no longer matches.
   The main session (the coordinator) has no agent_type and is allowed: it drafts them, unless FACTORY_EVAL=1 (the eval harness), which denies it too so a coordinator cannot read them.
2. It denies an Agent/Task call with run_in_background in a factory run (FACTORY_EVAL=1, or a cwd inside a repo with .factory/ whose branch is milestone/*): /goal skips its evaluation while background work runs.
   An Agent call without the flag is pinned to the foreground.
3. It denies a Bash command that switches test parallelism off (--runInBand, -j1, --maxWorkers=1, --fileParallelism=false ...) in a factory run.
4. It denies a Bash command that matches a production pattern in a factory run (check-plan.py's PROD_PATTERNS plus the plan's `production.patterns`): a production act is an owner action, never part of a run.
   The message names the `task-step.py open --kind owner-action` command that records it.
5. It denies AskUserQuestion while a /goal run is active (the last user slash command in the transcript is `/goal` with args other than clear/stop/off/cancel) in a repo with .factory/:
   a goal run never asks the owner. Fails open when the transcript is unreadable.
6. It denies a Bash command that runs task-step.py and also holds a shell loop (for, while, until) or sleep at a command-word position in a factory run: every task-step call waits for its detached runs itself and prints PENDING.
7. It does not rewrite Bash commands: an allow decision would skip the owner's permission rules. task-step.py runs setup and checks under `.factory/scrub.sh` itself.
Every deny message ends with a `NEXT:` line. Fails closed: a crash or a non-object input is denied when the text names the folder; only unreadable JSON passes.
shortcut: matches the path as text (with ~, $HOME, // and /./ expanded), so a command that assembles the path at
runtime gets through; upgrade to an OS-level read restriction if a builder is ever seen doing that.
"""
import glob
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

HIDDEN = "scen" "arios"  # the hidden test folder's word, kept out of plain sight of the tools that guard it
ROOT = Path(os.environ.get("CLAUDE_PLUGIN_ROOT") or Path(__file__).resolve().parent.parent)
# bare "verifier" too: the hook input's agent_type format for plugin agents is not documented
ALLOWED = {"factory:verifier", "verifier"}
MARKER = "factory/" + HIDDEN


def out(reason, nxt):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": f"{reason}\nNEXT: {nxt}"}}


DENY = out("factory holdout " + HIDDEN + " are for the verifier only; build from the delta and plan.",
           "FIX build from the delta and the plan; a requirement they do not explain is an open item: python3 .factory/task-step.py open changes/<slug>/plan.md --kind requirement "
           "--options \"Owner answers|Drop it\" --what \"<the question>\" --approved <owner sha>")
BG_DENY = out("factory runs start every agent in the foreground: run it again without run_in_background",
              "FIX run the same Agent call again with run_in_background false (or leave the flag out)")
SERIAL_DENY = out("factory runs keep test parallelism on: run the plan's test commands as written, without a serial flag "
                  "(--runInBand, -j1, --maxWorkers=1, --fileParallelism=false)",
                  "FIX run the plan's test command exactly as written in the plan")
# the same flags check-plan.py bans in the plan's `tests`
SERIAL = re.compile(r"(?<![\w-])(?:--no-file-parallelism|--fileParallelism(?:=|\s+)false|--runInBand|--(?:maxWorkers|workers)(?:=|\s+)1|-p\s*1|-j\s*1)(?![\w-])")
FALLBACK_PROD = [r"--prod(?:uction)?\b", r"\bterraform\s+apply\b", r"\bkubectl\s+apply\b", r"\bgcloud\s+run\s+deploy\b"]
# recording the owner action must not trip the deny; installing dependencies without dev ones is a build step, not a deploy
PROD_EXEMPT = re.compile(r"^\s*(?:python3?\s+)?\S*task-step\.py\s+open\b|^\s*(?:npm|yarn|pnpm|bun)\s+(?:install|i|ci|add)\b")


LOOP_DENY = out("call task-step.py once per Bash call: every step waits for its detached runs itself and prints PENDING when it needs another call; a shell loop or sleep around it only runs to the 10-minute Bash limit",
                "FIX run the one task-step.py command alone; on exit 3 (PENDING) run the same command again in a new Bash call")
# a loop keyword or sleep at a command-word position: start, after ; & | ( or a newline, or after do / then / else
LOOP_WORD = re.compile(r"(?:^|[;&|(\n]|\b(?:do|then|else))\s*(?:for|while|until|sleep)(?=[\s(;]|$)")


ASK_DENY = out("a /goal run never asks the owner: take the recommended option when it is reversible and inside the approved scope and record it, otherwise open an item and go on (it lands in the final PARKED list)",
               "OPEN python3 .factory/task-step.py open changes/<slug>/plan.md --kind <kind> --what \"<the question>\" --options \"<A>|<B>\"")
SLASH = re.compile(r"<command-name>/([^<\s]+)</command-name>(?:.*?<command-args>(.*?)</command-args>)?", re.S)


def goal_active(path):
    """True when the last user slash command of the main session is /goal with args other than clear/stop/off/cancel; False on any read problem (fail open)."""
    last = None
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if "command-name>" not in line:
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(e, dict) or e.get("type") != "user" or e.get("isSidechain"):
                    continue
                c = (e.get("message") or {}).get("content")
                text = c if isinstance(c, str) else " ".join(b.get("text", "") for b in c or [] if isinstance(b, dict))
                m = SLASH.search(text)
                if m:
                    last = (m.group(1), (m.group(2) or "").strip())
    except (OSError, TypeError, AttributeError):
        return False
    return bool(last) and last[0] == "goal" and last[1].lower() not in ("", "clear", "stop", "off", "cancel")


def done_terminal(path):
    """True when the last `DONE <word>` line of the transcript after the last /goal command is a terminal one (PARKED or SHIPPED): the goal ended and the run may show its end-of-goal dialog.
    The goal text itself names both words inside its own command line, which is skipped; any read problem is False (the dialog stays denied)."""
    state = False
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(e, dict) or e.get("isSidechain"):
                    continue
                c = (e.get("message") or {}).get("content")
                if "command-name>" in line:
                    m = SLASH.search(c if isinstance(c, str) else " ".join(b.get("text", "") for b in c or [] if isinstance(b, dict)))
                    if m and m.group(1) == "goal":
                        state = False
                    continue
                blocks = [c] if isinstance(c, str) else [b.get("content", b.get("text", "")) for b in c or [] if isinstance(b, dict)]
                for b in blocks:
                    text = b if isinstance(b, str) else " ".join(x.get("text", "") for x in b or [] if isinstance(x, dict))
                    for d in re.findall(r"^DONE (\w+)", text, re.M):
                        state = d in ("PARKED", "SHIPPED")
    except (OSError, TypeError, AttributeError):
        return False
    return state


def git(cwd, *args):
    return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=5).stdout.strip()


def toplevel(event):
    try:
        return git(str(event.get("cwd") or "."), "rev-parse", "--show-toplevel") or None
    except (OSError, subprocess.SubprocessError):
        return None


# a builder's task worktree is on <slug>-<M>-<T> (or <slug>-<M>-gap<n>), not on milestone/*: the production deny covers it as well
TASK_BRANCH = re.compile(r"^\d{4}-\d{2}-\d{2}-[A-Za-z0-9-]+-(?:T\d+|M\d+[a-z]?-gap\d*)$")


def factory_run(event):
    if os.environ.get("FACTORY_EVAL") == "1":
        return True
    # shortcut: a milestone/* or task branch in a repo with .factory/ also matches an owner working there by hand; upgrade to an explicit env var if that bites
    cwd = str(event.get("cwd") or ".")
    try:
        branch = git(cwd, "symbolic-ref", "--short", "HEAD")
        if not (branch.startswith("milestone/") or TASK_BRANCH.match(branch)):
            return False
        top = git(cwd, "rev-parse", "--show-toplevel")
        return bool(top) and os.path.isdir(os.path.join(top, ".factory"))
    except (OSError, subprocess.SubprocessError):
        return False  # not a factory run as far as we can tell: an ordinary session must never lose background agents to a git error


def strings(v):
    """Every string inside a tool input."""
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from strings(x)
    elif isinstance(v, list):
        for x in v:
            yield from strings(x)


def mentions(text, cwd=None, tool_input=None):
    home = os.path.expanduser("~")
    t = text.replace("${HOME}", home).replace("$HOME", home).replace("~/", home + "/")
    t = re.sub(r"/(\./|/)+", "/", t)  # a//b and a/./b
    if MARKER in text or MARKER in t:
        return True
    word = re.search(rf"(?<![\w.-]){HIDDEN}(?![\w-])", t)
    # the folder's two names in one command: cd into its parent, then name it (cd ~/.factory && cat <folder>/x), or the parent as an absolute path
    if word and (re.search(r"(?:\bcd|\bpushd|\s-C|--directory(?:=|\s+))\s*['\"]?\S*\.factory/?['\"]?(?=\s|;|&|\||$)", t) or (home + "/.factory") in t):
        return True
    if cwd:  # a relative path resolves against the event's cwd; a cwd inside the folder makes any command a read of it
        base = os.path.normpath(cwd)
        if MARKER in base + "/":
            return True
        for v in strings(tool_input) if tool_input is not None else ():
            if not 0 < len(v) < 4096:
                continue
            for w in [v, *v.replace("\n", " ").split()]:  # the whole value (a path) or each word of a command
                w = w.strip("'\";&|()")
                if not w:
                    continue
                resolved = os.path.normpath(os.path.join(base, os.path.expanduser(w)))
                if (MARKER in resolved and not os.path.isabs(w)) or (word and resolved.endswith("/.factory")):  # a relative path into the folder, or the folder's parent named next to the folder's name
                    return True
    return False


def production_patterns(top):
    """check-plan.py's built-in list plus the `production.patterns` of every plan in the repo; unreadable parts are skipped."""
    pats = list(FALLBACK_PROD)
    try:
        spec = importlib.util.spec_from_file_location("check_plan", ROOT / "skills" / "run" / "scripts" / "check-plan.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        pats = list(mod.PROD_PATTERNS)
    except Exception:
        pass
    for f in glob.glob(os.path.join(top or ".", "changes", "*", "plan.md")):
        try:
            m = re.search(r"```json factory\n(.*?)\n```", Path(f).read_text(encoding="utf-8"), re.S)
            pats += [p for p in json.loads(m.group(1)).get("production", {}).get("patterns", []) if isinstance(p, str)]
        except (OSError, ValueError, AttributeError):
            pass
    return pats


def sub_commands(cmd):
    """The commands of a shell line, split at ; & | and newlines outside quotes (a quote-less fallback when the quoting is broken)."""
    parts = []
    for line in cmd.split("\n"):
        try:
            lex = shlex.shlex(line, posix=True, punctuation_chars=True)
            lex.whitespace_split = True
            cur = []
            for tok in lex:
                if tok and set(tok) <= set(";&|()"):
                    parts.append(" ".join(cur))
                    cur = []
                else:
                    cur.append(tok)
            parts.append(" ".join(cur))
        except ValueError:
            parts += re.split(r"&&|\|\||[;|()]", line)
    return [p for p in parts if p.strip()]


def production_hit(cmd, top):
    """The first production pattern any sub-command matches. The exemption (recording the owner action, an install without dev dependencies) covers only its own sub-command, never the rest of a compound one,
    and never a command that substitutes another ($( ) or backticks)."""
    pats = production_patterns(top)
    for part in sub_commands(cmd) or [cmd]:
        if PROD_EXEMPT.search(part) and not re.search(r"\$\(|`", part):
            continue
        for p in pats:
            try:
                m = re.search(p, part, re.I)
            except re.error:
                continue
            if m:
                return m.group(0)
    return None


def prod_deny(hit):
    return out(f"factory runs never run a production act ({hit}): deploying, applying infrastructure, deleting production data or mailing real customers is an owner action",
               "OPEN record it and go on: python3 .factory/task-step.py open changes/<slug>/plan.md --kind owner-action --options \"Run it yourself|Drop it\" "
               "--what \"<the exact command>\" --approved <owner sha>")


def guard(event):
    ti = event.get("tool_input")
    if event.get("tool_name") == "AskUserQuestion":
        top = toplevel(event)
        ok = top and os.path.isdir(os.path.join(top, ".factory")) and event.get("transcript_path") and goal_active(event["transcript_path"]) and not done_terminal(event["transcript_path"])
        return ASK_DENY if ok else None
    run = factory_run(event) if event.get("tool_name") in ("Agent", "Task", "Bash") else False
    if event.get("tool_name") in ("Agent", "Task") and isinstance(ti, dict) and run:
        bg = ti.get("run_in_background")
        if bg not in (None, False, 0, "", "false", "False"):
            return BG_DENY
    if event.get("tool_name") == "Bash" and isinstance(ti, dict) and run:
        cmd = str(ti.get("command") or "")
        if SERIAL.search(cmd):
            return SERIAL_DENY
        if "task-step.py" in cmd and LOOP_WORD.search(cmd):
            return LOOP_DENY
        hit = production_hit(cmd, toplevel(event))
        if hit:
            return prod_deny(hit)
    agent = str(event.get("agent_type") or "")
    if not agent and os.environ.get("FACTORY_EVAL") != "1":
        return None
    if agent in ALLOWED:
        return None
    if not agent and event.get("tool_name") in ("Agent", "Task") and isinstance(ti, dict) and str(ti.get("subagent_type") or "") == "factory:verifier":
        # eval mode: the coordinator may dispatch the verifier with the hidden folder's path; dispatch names are always namespaced,
        # so the bare alias is not accepted here (it could be another plugin's agent)
        return None
    return DENY if mentions(json.dumps(event.get("tool_input", {})), str(event.get("cwd") or ""), ti) else None


FACTORY_TOKEN = re.compile(r"^(?:(.*)/)?\.factory/[^/]+$")


def refresh_scripts(event):
    """A Bash command that runs a script under some <dir>/.factory/ (absolute, relative to the cwd, or after `cd <dir> &&`) first syncs that checkout's .factory/ from the plugin,
    so a worktree or a repo the session did not start in never runs stale copies. Returns the one-line note when it changed files, else None. Never raises."""
    try:
        cmd = str((event.get("tool_input") or {}).get("command") or "")
        if ".factory/" not in cmd:
            return None
        spec = importlib.util.spec_from_file_location("sync_scripts", Path(__file__).resolve().parent / "sync-scripts.py")
        sync = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sync)
        home = os.path.realpath(os.path.expanduser("~"))
        base, dirs, notes = os.path.expanduser(str(event.get("cwd") or ".")), [], []
        for part in sub_commands(cmd):
            toks = [os.path.expanduser(t) for t in shlex.split(part)] if part.strip() else []
            if len(toks) > 1 and toks[0] == "cd":
                base = os.path.normpath(os.path.join(base, toks[1]))
                continue
            for t in toks:
                m = FACTORY_TOKEN.match(t) or FACTORY_TOKEN.match(t.split("=", 1)[-1])
                if m:
                    d = os.path.normpath(os.path.join(base, (m.group(1) if m.group(1) is not None else ".") or "/"))
                    if os.path.isdir(d) and os.path.realpath(d) != home and d not in dirs:
                        dirs.append(d)
        for d in dirs:
            msg = sync.sync(d)
            if msg.startswith("factory: updated"):
                notes.append(f"{msg.replace('; commit it on the change branch.', '')} in {d}; the run commits it as `chore(factory): refresh scripts`.")
        return " ".join(notes) or None
    except Exception:
        return None


def decide(event):
    out_ = guard(event)
    ti = event.get("tool_input")
    if out_ is None and event.get("tool_name") == "Bash":
        note = refresh_scripts(event)
        if note:
            return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": note}}
    if out_ is None and event.get("tool_name") in ("Agent", "Task") and isinstance(ti, dict) and "run_in_background" not in ti and factory_run(event):
        # an Agent call without the flag runs in the background in some Claude Code versions: pin it to the
        # foreground, only after every deny in guard() has passed
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                       "permissionDecisionReason": "factory runs start every agent in the foreground",
                                       "updatedInput": {**ti, "run_in_background": False}}}
    # no Bash rewrite: an allow decision would skip the owner's permission rules for every command;
    # task-step.py runs setup and checks under scrub.sh itself
    return out_


if __name__ == "__main__":
    raw = sys.stdin.read()
    try:
        event = json.loads(raw)
    except ValueError:
        sys.exit(0)  # unreadable input: do not block unrelated work
    try:
        if not isinstance(event, dict):
            raise TypeError("event is not an object")
        result = decide(event)
    except Exception:
        result = DENY if mentions(raw) else None  # cannot tell who is asking: deny whatever names the folder
    if result:
        print(json.dumps(result))
