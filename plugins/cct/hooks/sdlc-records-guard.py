#!/usr/bin/env python3
"""PreToolUse: agents neither read nor write the run records (~/.sdlc/runs/ or $SDLC_HOME/runs/). Only the runner does.

This hook is the barrier: receipts and checkpoints carry no signature, so nothing but this guard keeps an agent from
writing a pass. It stops a careless or confused agent, not a hostile process of the same user (design 3.2).

Rule for Bash: a command that mentions the sdlc folder in any form is denied unless the WHOLE command is exactly one
invocation of this plugin's own runner, or of the same runner shipped by a sibling kit the owner named in
`<claude config dir>/sdlc-sibling-kits.json` ({"plugins": ["<plugin name>"]}, default: none). A sibling runner counts only at the exact
path `<config dir>/plugins/cache/<marketplace>/<plugin>/<version>/skills/sdlc-run/runner/sdlc.py`, with no symlink anywhere on it. The
sibling list and the plugin cache are what that decision rests on, so agents may not write them (Write, Edit, NotebookEdit) nor name them
in a command: each word is resolved like the shell would (~, known variables, globs) from the working folder and every folder a plain cd
leads to. Prose in quotes is not a path, and a path hidden on purpose (in a script, a runtime value) gets past. Deny on a match, stay silent
otherwise.
"""
import fnmatch
import functools
import glob
import json
import os
import re
import shlex
import sys

RUNNER = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "skills", "sdlc-run", "runner", "sdlc.py"))
RUNNER_DIR = os.path.dirname(RUNNER)
OPERATORS = set(";&|<>()")
MODULES = ("contract", "store", "engine", "verify", "discover", "release", "clean", "deps", "board", "graph", "sdlc", "ci")
KITS = "sdlc-sibling-kits.json"
GLOB = re.compile(r"[*?\[]")
INTERPRETER = re.compile(r"python[\d.]*|node|perl|ruby|(ba|z|da)?sh|eval")
HEREDOC = re.compile(r"^(.*<<-?[ \t]*(['\"]?)(\w+)\2.*\n)([\s\S]*?)^[ \t]*\3[ \t]*$", re.M)


SUFFIX = os.path.join("skills", "sdlc-run", "runner", "sdlc.py")


def claude_home() -> str:
    return os.path.realpath(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"))


@functools.lru_cache(maxsize=None)
def protected_paths() -> list[str]:
    """What the sibling-runner decision rests on: the owner's list and the whole plugin cache."""
    out = []
    for base in {claude_home(), os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude"), os.path.expanduser("~/.claude")}:
        out += [os.path.join(base, KITS), os.path.join(base, "plugins", "cache")]
    return list(dict.fromkeys(out + [os.path.realpath(p) for p in out]))


def sibling_runners() -> set[str]:
    """Paths of the runner of each named sibling plugin, only where the plugin cache holds it: the literal path
    <config>/plugins/cache/<marketplace>/<name>/<version>/skills/sdlc-run/runner/sdlc.py with no symlink on it. A registry entry or an
    install path elsewhere adds nothing."""
    base = claude_home()
    try:
        with open(os.path.join(base, KITS), encoding="utf-8") as f:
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


def path_words(cmd: str) -> list[str]:
    """The words to judge as paths. Quoted text stays one word, so prose passes. Code is split into pieces: a program given to an
    interpreter (-c, -e, a heredoc), a quoted $(...) and a command that cannot be parsed. Any other heredoc body is text."""
    code: list[str] = []

    def body(m: re.Match) -> str:
        if any(INTERPRETER.fullmatch(os.path.basename(w)) for w in re.split(r"[\s|;&()]+", m[1])):
            code.append(m[4])
        return m[1]
    cmd = HEREDOC.sub(body, cmd.replace("\\\n", " "))
    lex = shlex.shlex(re.sub(r"(?m)^\s*#.*$", "", cmd), posix=True, punctuation_chars=";&|<>()\n")
    lex.whitespace_split, lex.whitespace, lex.commenters = True, " \t\r", ""
    out, interpreter, program = [], False, False
    try:
        for w in lex:
            if set(w) <= OPERATORS | {"\n"}:
                interpreter = program = False
            elif INTERPRETER.fullmatch(os.path.basename(w)):
                interpreter, program = True, w == "eval"
            elif interpreter and re.fullmatch(r"-\w*[ce]", w):
                program = True
            (code if program or "$(" in w else out).append(w)
    except ValueError:
        code.append(cmd)
    return out + [p for c in code for p in re.split(r"[\s'\"`(),;|&<>]+", c) if p]


def expand(word: str, folder: str) -> str:
    """The word as the shell would see it in `folder`; {a,b} counts as a glob. A variable the hook does not know stays as it is."""
    env = {**os.environ, "PWD": folder}
    word = re.sub(r"\$(?:\{(\w+)\}|(\w+))", lambda m: env.get(m[1] or m[2], m[0]), word)
    word = re.sub(r"\$\{(\w+):?-([^{}]*)\}", lambda m: env.get(m[1]) or m[2], word)
    word = re.sub(r"\{[^{}]*,[^{}]*\}", lambda m: ".*" if re.search(r"[{,]\.", m[0]) else "*", word)
    return os.path.join(folder, os.path.expanduser(word))


def expands_into_protected(words: list[str], cwd: str) -> str:
    """The first word that names a protected path, or resolves to one from the working folder or a folder a plain cd leads to; else ""."""
    folders = [cwd]
    for i, w in enumerate(words):
        if w in ("cd", "pushd", "-C"):
            to = next((x for x in words[i + 1:] if not x.startswith("-")), "~")
            to = "~" if set(to) <= OPERATORS | {"\n"} else to
            found = [os.path.normpath(x) for f in folders for x in glob.glob(expand(to, f))]
            folders += [x for x in dict.fromkeys(found) if os.path.isdir(x) and x not in folders]
    for w in words:
        for p in filter(None, [w.strip("`"), *re.split("[=:]", w)[1:]]):  # --out=PATH, X=PATH and -v x:PATH too
            prose = bool(re.search(r"\s", p))
            if not prose and (os.path.basename(p) == KITS or ("$" in expand(p, cwd) and "plugins/cache" in p)):  # a variable it cannot know
                return p
            for e in (expand(p, f) for f in folders):
                if not prose and GLOB.search(e) and any(glob_matches(os.path.normpath(e), q) for q in protected_paths()):
                    return p
                paths = [e]
                while GLOB.search(e):  # a new file in a directory the glob names
                    paths += glob.glob(e)
                    e = os.path.dirname(e)
                if any(inside_protected(x) and (not prose or os.path.lexists(x) or x in protected_paths()) for x in paths):
                    return p
    return ""


def glob_matches(pattern: str, target: str) -> bool:
    """Each component of the pattern against the same component of the target; a pattern at or below the target reaches it, one that stops above it (`/Users/*`) does not. A wildcard skips dot names, as in the shell."""
    pat, tgt = pattern.split("/"), target.split("/")
    return len(pat) >= len(tgt) and all(k >= len(tgt) or (fnmatch.fnmatchcase(tgt[k], comp) and (comp[:1] == "." or tgt[k][:1] != "."))
                                        for k, comp in enumerate(pat))  # not an ancestor glob


def inside_protected(path: str) -> bool:
    p = os.path.realpath(os.path.expanduser(os.path.expandvars(path))) if path else ""
    return bool(p) and any(p == q or p.startswith(q + os.sep) for q in protected_paths())


def mentions(cmd: str, words: list[str], home: str, runs: str, real: str) -> str:
    """What in the command names the run records, or ""."""
    for name in (".sdlc", "SDLC_HOME", home, runs, real):
        if name in cmd:
            return name
    for w in words:
        if ".sdlc" in w or home in w:
            return w
        if GLOB.search(w):  # a glob that could name the folder: every path component is tested
            g = os.path.expanduser(os.path.expandvars(w))
            base = g.rsplit("/", 1)[-1]
            if base.startswith(".") and fnmatch.fnmatchcase(".sdlc", base):
                return w
            if glob_reaches(g, home):
                return w
    return ""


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
    return bool(re.search(r"\bpython[0-9.]*\b|<<| -c\b", cmd)) and names_runner(cmd)


def names_runner(cmd: str) -> bool:
    """The text names the runner, its folder or an import of one of its own modules (`from other_package import store` is not one)."""
    mods = "|".join(MODULES)
    found = re.findall(r"\b(?:from\s+([\w.]+)\s+import|import[ \t]+([\w., \t]+))", cmd)
    tops = {re.split(r"[.\s]", x.strip())[0] for a, b in found for x in (a or b).split(",")}
    return bool(tops & {*MODULES, "runner"} or RUNNER_DIR in cmd or "skills/sdlc-run/runner" in cmd or re.search(r"\bsdlc\.py\b", cmd)
                or (re.search(r"\b(__import__|importlib|runpy)\b", cmd) and re.search(rf"['\"]([\w./-]*\brunner[./])?({mods})(\.py)?\\?['\"]", cmd)))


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
    msg = f"The run records under {runs} belong to the sdlc runner; use `sdlc.py` instead of reading or editing them"
    trust = "is or leads to the sibling-kit list or the plugin cache, which decide which runner may touch the run records and belong to the owner."
    path = ti.get("file_path") or ti.get("notebook_path") or ""
    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit") and inside_protected(path):
        deny(f"`{path}` {trust}")
    elif tool in ("Write", "Edit", "MultiEdit", "NotebookEdit", "Read"):
        if under(path, real):
            deny(f"{msg} (`{path}` is one of them).")
    elif tool in ("Grep", "Glob"):
        p = ti.get("path") or ""
        pat = ti.get("pattern") or ""
        rp = os.path.realpath(os.path.expanduser(p)) if p else ""
        ancestor = bool(rp) and real.startswith(rp.rstrip(os.sep) + os.sep)  # a recursive search from above reaches the records
        if under(p, real) or ancestor or ".sdlc" in pat or under(pat, real):
            deny(f"{msg} (the search for `{pat}` in `{p or cwd}` reaches them).")
    elif tool == "Bash":
        cmd = ti.get("command") or ""
        try:
            lex = shlex.shlex(cmd, posix=True, punctuation_chars=True)
            lex.whitespace_split = True
            words = list(lex)
            parsed = True
        except ValueError:
            words, parsed = [], False
        exact = parsed and is_exact_runner(cmd, words)
        own = {RUNNER} | sibling_runners() if exact else set()  # the runner of a plain call is the one word that may be in the cache
        hit = expands_into_protected([w for w in path_words(cmd) if os.path.realpath(os.path.expanduser(w)) not in own], cwd)
        if hit:
            return deny(f"`{hit[:120]}` {trust}")
        if "SDLC_GATE_CMD" in cmd:  # the owner's approval program is not an agent's to set
            return deny("SDLC_GATE_CMD may not be set: the approval gate is a fixed command.")
        inside = under(cwd, real) or inside_protected(cwd)
        runner = touches_runner(cmd, words) if parsed else names_runner(cmd)
        named = mentions(cmd, words, home, runs, real)
        if not (named or inside or runner):
            return
        if exact:
            if "boards" in words and named:  # boards writes files: never into the records
                return deny(f"`sdlc boards` may not name the run records folder (`{named[:120]}`): index, rows and --out write files.")
            return
        if runner and not (named or inside):
            return deny("The sdlc runner or its modules are only run as exactly one plain call of the plugin's own runner by its absolute path: "
                        "no env prefix (HOME=, PATH=, PYTHONPATH=, env), no python -c or heredoc importing it, no relative ./sdlc.")
        if inside and not named and inside_protected(cwd):
            return deny(f"The working folder `{cwd}` {trust}")
        why = f"the command names `{named[:120]}`" if named else f"the working folder is {cwd}"
        deny(f"{msg} ({why}{'' if parsed else ' and could not be parsed'}; only one plain runner call may touch them).")


main()
