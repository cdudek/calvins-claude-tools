#!/usr/bin/env python3
"""PreToolUse: agents neither read nor write the run records (~/.sdlc/runs/ or $SDLC_HOME/runs/). Only the runner does.

This hook is the barrier: receipts and checkpoints carry no signature, so nothing but this guard keeps an agent from
writing a pass. It stops a careless or confused agent, not a hostile process of the same user (design 3.2).

Rule for Bash: a command that mentions the sdlc folder in any form is denied unless the WHOLE command is exactly one
invocation of this plugin's own runner, or of the same runner shipped by a sibling kit the owner named in
`<claude config dir>/sdlc-sibling-kits.json` ({"plugins": ["<plugin name>"]}, default: none). A sibling runner counts only at the exact
path `<config dir>/plugins/cache/<marketplace>/<plugin>/<version>/skills/sdlc-run/runner/sdlc.py`, with no symlink anywhere on it. The
sibling list, the installed-plugins registry and the plugin cache are what that decision rests on, so agents may not write them (Write,
Edit, NotebookEdit) nor name them in a command. Deny on a match, stay silent otherwise.

A command that says `.claude` and holds a glob, an expansion, a brace, a backtick or a cd is denied unless every path in it can be read off
the text and stays clear of the real config folder from every directory the command may be in (`config_dir_doubt`).
"""
import fnmatch
import glob
import json
import os
import re
import shlex
import signal
import sys

RUNNER = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "skills", "sdlc-run", "runner", "sdlc.py"))
RUNNER_DIR = os.path.dirname(RUNNER)
OPERATORS = set(";&|<>()")
MODULES = ("contract", "store", "engine", "verify", "discover", "release", "clean", "deps", "board", "graph", "sdlc", "ci")


SUFFIX = os.path.join("skills", "sdlc-run", "runner", "sdlc.py")


def claude_home() -> str:
    return os.path.realpath(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"))


def protected_paths() -> list[str]:
    """What the sibling-runner decision rests on: the owner's list, the registry and the whole plugin cache."""
    out = []
    for base in {claude_home(), os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude"), os.path.expanduser("~/.claude")}:
        out += [os.path.join(base, "sdlc-sibling-kits.json"), os.path.join(base, "plugins", "installed_plugins.json"),
                os.path.join(base, "plugins", "cache")]
    return list(dict.fromkeys(out + [os.path.realpath(p) for p in out]))


def sibling_runners() -> set[str]:
    """Paths of the runner of each named sibling plugin, only where the plugin cache holds it: the literal path
    <config>/plugins/cache/<marketplace>/<name>/<version>/skills/sdlc-run/runner/sdlc.py with no symlink on it. A registry entry or an
    install path elsewhere adds nothing."""
    base = claude_home()
    try:
        with open(os.path.join(base, "sdlc-sibling-kits.json"), encoding="utf-8") as f:
            names = {n for n in (json.load(f).get("plugins") or []) if isinstance(n, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", n)}
    except (OSError, ValueError, AttributeError):
        return set()
    cache = os.path.join(base, "plugins", "cache")
    out = set()
    for n in names:
        for mkt in glob_dirs(cache):
            for ver in glob_dirs(os.path.join(mkt, n)):
                runner = os.path.join(ver, SUFFIX)
                if os.path.realpath(runner) == runner and os.path.isfile(runner):  # nothing on the path is a link
                    out.add(runner)
    return out


def glob_dirs(path: str) -> list[str]:
    try:
        return [os.path.join(path, d) for d in sorted(os.listdir(path)) if os.path.isdir(os.path.join(path, d))]
    except OSError:
        return []


def roots() -> tuple[str, str, str]:
    home = os.environ.get("SDLC_HOME") or os.path.expanduser("~/.sdlc")
    return home, os.path.join(home, "runs"), os.path.realpath(os.path.join(home, "runs"))


def deny(why: str) -> None:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": why}}))


def under(path: str, root: str) -> bool:
    p = os.path.realpath(os.path.expanduser(os.path.expandvars(path))) if path else ""
    return bool(p) and (p == root or p.startswith(root + os.sep))


def glob_reaches(pattern: str, home: str) -> bool:
    """The glob can name the records folder, its runs folder or anything below them: each component of the pattern is
    matched against the same component of <home>/runs (`~/.s?lc/runs/*/contract.json` included)."""
    pat = pattern.split("/")
    for h in {home, os.path.realpath(home), os.path.expanduser("~/.sdlc")}:
        target = (h.rstrip("/") + "/runs").split("/")
        if len(pat) < len(h.rstrip("/").split("/")):  # shorter than the folder itself: an ancestor glob such as `/Users/*`
            continue
        if all(k >= len(target) or fnmatch.fnmatchcase(target[k], comp) for k, comp in enumerate(pat)):
            return True
    return False


def names_protected(cmd: str, words: list[str]) -> bool:
    """The command names the sibling list, the plugin registry or the plugin cache (by path, name or a glob that reaches them)."""
    if "sdlc-sibling-kits" in cmd or "installed_plugins" in cmd or any(p in cmd for p in protected_paths()):
        return True
    for w in words:
        g = os.path.expanduser(os.path.expandvars(w))
        if re.search(r"[*?\[]", g) and any(glob_matches(g, p) for p in protected_paths()):
            return True
    return False


def names_claude_dir(cmd: str) -> bool:
    return ".claude" in cmd or "CLAUDE_CONFIG_DIR" in cmd or claude_home() in cmd


def indirect_claude_dir(cmd: str, words: list[str]) -> bool:
    """A command that names the Claude config dir AND could build or reach a protected path by other means: a glob, an expansion, brace
    or backtick, or a change of directory. Plain, literal commands on the dir (other than the protected paths) are left alone."""
    return names_claude_dir(cmd) and bool(re.search(r"[*?\[${`]", cmd) or any(w in ("cd", "pushd") for w in words) or re.search(r"\b(cd|pushd)\b", cmd))


OPAQUE = {"eval", "source", "xargs", "parallel", "alias", "ln"}  # run text, or make a path, that this hook cannot follow
INTERPRETER = re.compile(r"(python[0-9.]*|perl|ruby|node|deno|bun|php|lua|osascript)")
SHELL = re.compile(r"(ba|z|da|k)?sh|uv|uvx|npx|\.{0,2}/.*")
MODULES_RUN = {"pytest", "unittest", "json.tool", "ruff", "mypy"}  # `python -m` of these takes no code as an argument
TEXT_ONLY = {"bd": {"close", "comment", "comments", "create", "note", "update"}, "orca": {"orchestration"}, "gh": {"pr", "issue"},
             "git": {"add", "commit", "diff", "log", "restore", "show", "status"},
             "cd": None, "echo": None, "ls": None, "cat": None, "grep": None}  # never run their arguments; None: any subcommand
QUOTED = re.compile(r"""\\.|"(?:\\.|[^"\\])*"|'[^']*'""", re.S)
REPEATS = {"for", "while", "until", "select", "repeat", "function", "()"}
CHDIR = re.compile(r"(?:-[A-Za-z]*C|--(?:directory|chdir|cwd|prefix|work-tree))(?:=?(.+))?")  # git, make, tar and env change folder with these
GLOB = re.compile(r"[*?\[]")
FOLLOWS = re.compile(r"-[A-Za-z]*[RL][A-Za-z]*|--(dereference.*|follow|copy-links)")  # grep -R, ls -RL, find -L: walk into links
COPIES = {"cp", "scp", "tar", "zip"}  # these walk into links with -r or -h too


def shell_words(text: str) -> list[str]:
    """Words and operators. A newline ends a command, and a comment is read like code: skipping one could hide a cd."""
    lex = shlex.shlex(text.replace("\\\n", "").replace("\n", " ; "), posix=True, punctuation_chars=True)
    lex.whitespace_split, lex.commenters = True, ""
    return list(lex)


def is_operator(w: str) -> bool:
    return bool(w) and set(w) <= OPERATORS


def nested_words(words: list[str]) -> list[list[str]]:
    """The words, then the words inside each quoted argument (`bash -c "cd ~; ..."`), down to single words."""
    out = [words]
    for w in words:
        if not is_operator(w) and re.search(r"[\s;&|<>()'\"\\]", w):
            try:
                inner = shell_words(w)
            except ValueError:
                inner = re.findall(r"[;&|<>()]+|[^\s;&|<>()]+", re.sub(r"['\"\\]", "", w))
            if inner != [w]:
                out += nested_words(inner)
    return out


def starts_command(words: list[str], i: int) -> bool:
    before = words[i - 1] if i else ";"
    return not is_operator(words[i]) and (is_operator(before) or before in ("do", "then", "else", "!", "env", "exec", "command", "time"))


def quotes_are_text(cmd: str, words: list[str]) -> bool:
    """Every program in the command only stores or prints its arguments, and nothing goes to a file: quoted text is never run."""
    for i, w in enumerate(words):
        subs = TEXT_ONLY.get(w, set())
        if starts_command(words, i) and subs is not None and (i + 1 >= len(words) or words[i + 1] not in subs):
            return False
    return not re.search(r"[#<>]", QUOTED.sub("", cmd))  # after a comment or in a heredoc, quotes do not pair up like the shell's


def blank_quoted(cmd: str) -> str:
    """Blank the `$`, backticks and braces that quotes make plain text."""
    def blank(m: re.Match) -> str:
        t = m.group()
        if t[0] == "'":
            return re.sub(r"[$`{]", " ", t)
        if t[0] == '"':  # only an escaped `$` or backtick is text here
            return re.sub(r"\\.|\{", lambda e: " " if e.group() in ("\\$", "\\`", "{") else e.group(), t, flags=re.S)
        return t
    return QUOTED.sub(blank, cmd)


def config_dirs() -> set[str]:
    named = {os.path.abspath(os.path.expanduser(d)) for d in (os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude", "~/.claude")}
    return named | {os.path.realpath(d) for d in named}


def forms(path: str) -> set[str]:
    """The path as the kernel follows it (links first) and as a shell's logical cd does."""
    return {re.sub("^/+", "/", p) for p in (os.path.realpath(path), os.path.normpath(path))}


def meets_config(path: str) -> bool:
    """The path is the config folder, in it or above it. Case is ignored: macOS file systems do."""
    for p in forms(path):
        p = p.casefold().rstrip("/") + "/"
        if any(p.startswith(c) or c.startswith(p) for c in (d.casefold() + "/" for d in config_dirs())):
            return True
    return False


def word_meets_config(word: str, cwd: str) -> bool:
    w = os.path.expanduser(re.sub("%[^/]*", "*", word))  # %s: a placeholder something else fills in (printf)
    if w.startswith("~"):  # ~+, ~-, an unknown user
        return True
    full = os.path.join(cwd, w)
    if not GLOB.search(full):
        return meets_config(full)
    parts = full.split("/")
    first = next(i for i, c in enumerate(parts) if GLOB.search(c))
    base, rest = "/".join(parts[:first]) or "/", [c for c in parts[first:] if c not in ("", ".")]
    climbs = any(c.startswith(".") and fnmatch.fnmatchcase("..", c) for c in rest)  # `.*` matches `..` in older shells
    if climbs or ("**" in full and any((c + "/").startswith(b.rstrip("/") + "/") for b in forms(base) for c in config_dirs())):
        return True
    for b in forms(base):
        pat = (b.rstrip("/") + "/" + "/".join(rest)).casefold().split("/")
        if any(all(fnmatch.fnmatchcase(t, c) for t, c in zip(d.casefold().split("/"), pat)) for d in config_dirs()):
            return True
    return any(meets_config(hit) for i in range(first, len(parts)) for hit in glob.glob("/".join(parts[:i + 1])))  # through a link


def config_dir_doubt(cmd: str, cwd: str) -> str:
    """Why this command might reach the real Claude config folder; "" only when every path in it is literal and stays clear of it."""
    if "CLAUDE_CONFIG_DIR" in cmd or any(d in cmd for d in config_dirs()):
        return "it names the config folder"
    if "CDPATH" in cmd.upper() or os.environ.get("CDPATH"):
        return "CDPATH decides where its cd goes"
    try:
        text = quotes_are_text(cmd, shell_words(cmd))
        live = (blank_quoted(cmd) if text else cmd).replace("$?", "0")
        levels = [shell_words(live)] if text else nested_words(shell_words(live))
    except (ValueError, RecursionError):
        return "it could not be parsed"
    if m := re.search(r"[$`{]", live):
        return f"it has a live `{m.group()}`, whose value this hook does not know"
    if re.search(r"/[^\s;&|<>()'\"]*\(|[?*+@!]\(", live):
        return "it has a glob group ( ) in a path"
    if "<<" in live:
        return "it has a heredoc, which can hold code"
    dirs, program, writes = {cwd}, "", False
    for words in levels:
        for i, w in enumerate(words):
            nxt = words[i + 1] if i + 1 < len(words) else ";"
            args = words[i + 1:]
            name = os.path.basename(w)
            if starts_command(words, i):
                program = name
                if os.path.isdir(os.path.join(cwd, os.path.expanduser(w))):
                    return f"`{w}` alone changes directory in some shells"
            if w in OPAQUE or (w == "." and starts_command(words, i) and not is_operator(nxt)):
                return f"it uses `{w}`, which this hook cannot follow"
            if re.fullmatch(r"[gmn]?awk", name) or (INTERPRETER.fullmatch(name) and (
                    is_operator(nxt) or (nxt.startswith("-") and not (nxt == "-m" and args[1:] and args[1] in MODULES_RUN)))):
                return f"it gives `{name}` inline code, which can build any path"
            if writes and (INTERPRETER.fullmatch(name) or (starts_command(words, i) and SHELL.fullmatch(w))):
                return f"it writes a file and then runs `{name}`, which could run that file"
            writes = writes or w == "tee" or (is_operator(w) and ">" in w and nxt != "/dev/null" and not (w.endswith("&") and nxt.isdigit()))
            if w not in ("cd", "pushd", "chdir"):
                if (m := CHDIR.fullmatch(w)) and not is_operator(m[1] or nxt):
                    dirs |= {f for d in dirs for f in forms(os.path.join(d, os.path.expanduser(m[1] or nxt)))}
                if FOLLOWS.fullmatch(w) and words[i - 1] not in ("cd", "pushd") and program not in ("gh", "curl"):
                    return f"`{w}` may walk through a link into the config folder (use grep -r, not -R)"
                if name in COPIES and any(re.match(r"-[A-Za-z]*[rh]", a) for a in args):
                    return f"a recursive `{name}` may walk through a link into the config folder"
                continue
            while args and args[0] in ("--", "-P", "-L", "-q"):
                args = args[1:]
            end = next((k for k, a in enumerate(args) if is_operator(a)), len(args))
            if end == 2 and args[1].isdigit() and args[2:] and args[2].startswith(">"):  # cd x 2>/dev/null
                end = 1
            if end != 1 or not args[0] or args[0][0] in "-+" or GLOB.search(args[0]):
                return f"its `{w}` does not have one literal target"
            if not os.path.isabs(os.path.expanduser(args[0])) and any(x in REPEATS or "()" in x for level in levels for x in level):
                return f"its relative `{w}` may run more than once"
            dirs |= {f for d in dirs for f in forms(os.path.join(d, os.path.expanduser(args[0])))}
            if len(dirs) > 64:
                return "it changes directory too often to follow"
    for d in dirs:
        if meets_config(d):
            return f"it runs in {d}, which is the config folder, in it or above it"
    for words in levels:
        pieces = {p for w in words if not is_operator(w) for p in (w, *re.split(r"[=:,]", w))}
        pieces |= {q for p in pieces if p.startswith("-") for q in (p[2:], *re.findall(r"[~/].*", p))}  # -C/path
        for p in sorted(pieces - {""}):
            for d in dirs:
                try:
                    if word_meets_config(p, d):
                        return f"`{p}`, read from {d}, is the config folder, in it or above it"
                except (OSError, ValueError, re.error):
                    return f"`{p}` could not be read as a path"
        if any(expands_into_protected(words, d) for d in dirs):
            return "a word expands onto a protected path"
    return ""


class TooSlow(Exception):
    pass


def checked_doubt(cmd: str, cwd: str) -> str:
    """A crash or the 5 second hook timeout would let the command through, so both count as doubt."""
    def stop(*_: object) -> None:
        raise TooSlow
    signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, 2)
    try:
        return config_dir_doubt(cmd, cwd)
    except Exception:
        return "its paths could not be checked in time or could not be read"
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)


def expands_into_protected(words: list[str], cwd: str) -> bool:
    """Every word, expanded the way the shell would (~, $VAR, then the glob against the file system), may not land on a protected path."""
    allowed = {RUNNER} | sibling_runners()  # the runner being called (this plugin's or a named sibling's) is the one allowed hit
    for w in words:
        e = os.path.expanduser(os.path.expandvars(w))
        if not e or set(e) <= OPERATORS or os.path.realpath(e) in allowed:
            continue
        if not os.path.isabs(e):
            e = os.path.join(cwd, e)
        paths = [e]
        while re.search(r"[*?\[]", paths[-1]) and os.path.dirname(paths[-1]) not in ("", paths[-1]):  # a new file in a directory the glob names
            paths.append(os.path.dirname(paths[-1]))
        try:
            hits = [x for p in paths for x in glob.glob(p)] + ([] if re.search(r"[*?\[]", e) else [e])
        except (OSError, ValueError):
            continue
        if any(inside_protected(x) for x in hits):
            return True
    return False


def glob_matches(pattern: str, target: str) -> bool:
    """Each component of the pattern against the same component of the target; a pattern at or below the target reaches it, one that stops above it (`/Users/*`) does not."""
    pat, tgt = pattern.split("/"), target.split("/")
    return len(pat) >= len(tgt) and all(k >= len(tgt) or fnmatch.fnmatchcase(tgt[k], comp) for k, comp in enumerate(pat))  # not an ancestor glob


def inside_protected(path: str) -> bool:
    p = os.path.realpath(os.path.expanduser(os.path.expandvars(path))) if path else ""
    return bool(p) and any(p == q or p.startswith(q + os.sep) for q in protected_paths())


def mentions(cmd: str, words: list[str], home: str, runs: str, real: str) -> bool:
    if names_protected(cmd, words):
        return True
    if ".sdlc" in cmd or "SDLC_HOME" in cmd or home in cmd or runs in cmd or real in cmd:
        return True
    for w in words:
        if ".sdlc" in w or home in w:
            return True
        if re.search(r"[*?\[]", w):  # a glob that could name the folder: every path component is tested
            g = os.path.expanduser(os.path.expandvars(w))
            base = g.rsplit("/", 1)[-1]
            if base.startswith(".") and fnmatch.fnmatchcase(".sdlc", base):
                return True
            if glob_reaches(g, home):
                return True
    return False


def exec_target(words: list[str]) -> str:
    """The program a simple command really runs, looking through VAR=value prefixes, `env` and `python [flags]`."""
    ws = [w for w in words]
    while ws and (re.match(r"[A-Za-z_]\w*=", ws[0]) or os.path.basename(ws[0]) == "env" or ws[0].startswith("-")):
        ws.pop(0)
    if ws and os.path.basename(ws[0]).startswith("python"):
        ws.pop(0)
        while ws and ws[0].startswith("-"):
            ws.pop(0)
    return ws[0] if ws else ""


def touches_runner(cmd: str, words: list[str]) -> bool:
    """The command runs the runner (sdlc.py, ./sdlc, any copy of it), or is a python program that names its folder or
    imports one of its modules. Prose that merely contains these words is not a touch."""
    if os.path.basename(exec_target(words)) in ("sdlc", "sdlc.py"):
        return True
    program = re.search(r"\bpython[0-9.]*\b|<<| -c\b", cmd)
    if not program:
        return False
    mods = "|".join(MODULES)
    return bool(RUNNER_DIR in cmd or "skills/sdlc-run/runner" in cmd or re.search(r"\bsdlc\.py\b", cmd)
                or re.search(rf"\b(import|from)\s+({mods})\b", cmd)
                or (re.search(r"\b(sys\.path|__import__|importlib|runpy)\b", cmd) and re.search(rf"\b({mods})\b", cmd)))


def names_runner(cmd: str) -> bool:
    """A command that could not be parsed still may not name the runner, its folder or one of its modules."""
    mods = "|".join(MODULES)
    return bool(re.search(r"\bsdlc\.py\b", cmd) or RUNNER_DIR in cmd or "skills/sdlc-run/runner" in cmd or re.search(rf"\b(import|from)\s+({mods})\b", cmd))


def is_exact_runner(cmd: str, words: list[str]) -> bool:
    """One simple command, no chaining, no expansion, and argv resolves to this plugin's own runner or an installed sibling kit's."""
    if "\n" in cmd or "\r" in cmd or "`" in cmd or "$" in cmd:
        return False
    if any(set(w) <= OPERATORS for w in words) or not words:
        return False
    argv = words
    if os.path.basename(argv[0]).startswith("python") and len(argv) > 1:
        argv = argv[1:]
    first = os.path.expanduser(argv[0])
    # a relative `./sdlc.py` is not the plugin's runner; a sibling kit's runner counts at its installed path only
    return os.path.isabs(first) and (os.path.realpath(first) == RUNNER or os.path.realpath(first) in sibling_runners())


def main() -> None:
    try:
        ev = json.load(sys.stdin)
    except ValueError:
        return
    home, runs, real = roots()
    ti, tool = ev.get("tool_input") or {}, ev.get("tool_name")
    cwd = ev.get("cwd") or os.getcwd()
    msg = f"The run records under {runs} belong to the sdlc runner; use `sdlc.py` instead of reading or editing them."
    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit") and inside_protected(ti.get("file_path") or ti.get("notebook_path") or ""):
        deny("The sibling-kit list, the installed-plugins registry and the plugin cache decide which runner may touch the run records: "
             "they belong to the owner, not to an agent.")
    elif tool in ("Write", "Edit", "MultiEdit", "NotebookEdit", "Read"):
        if under(ti.get("file_path") or ti.get("notebook_path") or "", real):
            deny(msg)
    elif tool in ("Grep", "Glob"):
        p = ti.get("path") or ""
        pat = ti.get("pattern") or ""
        rp = os.path.realpath(os.path.expanduser(p)) if p else ""
        ancestor = bool(rp) and real.startswith(rp.rstrip(os.sep) + os.sep)  # a recursive search from above reaches the records
        if under(p, real) or ancestor or ".sdlc" in pat or under(pat, real):
            deny(msg)
    elif tool == "Bash":
        cmd = ti.get("command") or ""
        try:
            lex = shlex.shlex(cmd, posix=True, punctuation_chars=True)
            lex.whitespace_split = True
            words = list(lex)
            parsed = True
        except ValueError:
            words, parsed = [], False
        doubt = checked_doubt(cmd, cwd) if indirect_claude_dir(cmd, words) else ""
        if doubt:
            return deny(f"This command might reach the real Claude config folder: {doubt}. That folder holds the sibling-kit list, the plugin registry "
                        "and the plugin cache, which decide who may touch the run records. A project's own .claude folder is fine when every path and "
                        "cd in the command can be read off its text and stays clear of the config folder.")
        if parsed and expands_into_protected(words, cwd):
            return deny("A word of this command expands onto the sibling-kit list, the plugin registry or the plugin cache. They decide who may touch "
                        "the run records and belong to the owner, not to an agent.")
        if "SDLC_GATE_CMD" in cmd:  # the owner's approval program is not an agent's to set
            return deny("SDLC_GATE_CMD may not be set: the approval gate is a fixed command.")
        inside = under(cwd, real) or inside_protected(cwd)
        runner = touches_runner(cmd, words) if parsed else names_runner(cmd)
        if not (mentions(cmd, words, home, runs, real) or inside or runner):
            return
        if parsed and is_exact_runner(cmd, words):
            if "boards" in words and mentions(cmd, words, home, runs, real):  # boards writes files: never into the records
                return deny("`sdlc boards` may not name the run records folder (index, rows and --out write files).")
            return
        if runner and not (mentions(cmd, words, home, runs, real) or inside):
            return deny("The sdlc runner or its modules are only run as exactly one plain call of the plugin's own runner by its absolute path: "
                        "no env prefix (HOME=, PATH=, PYTHONPATH=, env), no python -c or heredoc importing it, no relative ./sdlc.")
        if names_protected(cmd, words) or inside_protected(cwd):
            return deny("This command names, or runs inside, the sibling-kit list, the plugin registry or the plugin cache. They decide who may touch "
                        "the run records and belong to the owner, not to an agent.")
        deny(msg + (" (the command could not be parsed)" if not parsed else " (only one plain runner call may touch them)"))


main()
