#!/usr/bin/env python3
"""PreToolUse: agents neither read nor write the run records (~/.sdlc/runs/ or $SDLC_HOME/runs/). Only the runner does.

This hook is the barrier: receipts and checkpoints carry no signature, so nothing but this guard keeps an agent from
writing a pass. It stops a careless or confused agent, not a hostile process of the same user (design 3.2).

Rule for Bash: a command that mentions the sdlc folder in any form is denied unless the WHOLE command is exactly one
invocation of this plugin's own runner, or of the same runner shipped by a sibling kit the owner named in
`<claude config dir>/sdlc-sibling-kits.json` ({"plugins": ["<plugin name>"]}, default: none). A sibling runner counts only at the exact
path `<config dir>/plugins/cache/<marketplace>/<plugin>/<version>/skills/sdlc-run/runner/sdlc.py`, with no symlink anywhere on it. The
sibling list and the plugin cache are what that decision rests on, so agents may not write them (Write, Edit, NotebookEdit) nor name them
in a command: a word is resolved like the shell would from the folder that plain cds lead to. Quoted prose passes, and so does a path that
is hidden on purpose (in a script, a runtime value). One exception: a script of an installed skill (not of sdlc-run) may be RUN, as the
program or right after a bare interpreter (without_skill_scripts). Deny on a match, stay silent otherwise.
"""
import fnmatch
import functools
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
KITS = "sdlc-sibling-kits.json"
GLOB = re.compile(r"[*?\[]")
INTERPRETER = re.compile(r"python[\d.]*|node|perl|ruby|(ba|z|da)?sh")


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


def written(code: str) -> str:
    """A protected path that inline code writes out, or ""."""
    forms = [re.escape(KITS), r"(?:\.claude|CLAUDE_CONFIG_DIR\}?)/plugins/cache", *map(re.escape, protected_paths())]
    return (re.findall(rf"(?:{'|'.join(forms)})(?![\w-]|\.\w)", code) or [""])[0]


def split_heredocs(cmd: str) -> tuple[str, str]:
    """The command without heredoc bodies, and the bodies an interpreter runs. Any other body is text."""
    out, code, end, runs = [], [], "", False
    for line in cmd.split("\n"):
        if end:
            code += [line] if runs else []
            end = "" if line.strip() == end else end
        else:
            out.append(line)
            end = (re.findall(r"(?<!<)<<-?\s*['\"]?(\w+)", line) or [""])[0]
            runs = any(INTERPRETER.fullmatch(os.path.basename(w)) for w in re.split(r"[\s|;&()<]+", line))
    return cmd if end else "\n".join(out), "\n".join(code)


@functools.lru_cache(maxsize=None)
def resolve(word: str, folder: str) -> str:
    """The word as the shell would see it in `folder`, links followed up to the first wildcard."""
    word = re.sub(r"\$(PWD\b|\{PWD\})", lambda _: folder, word)
    e = os.path.join(folder, os.path.expanduser(os.path.expandvars(word)))
    m = GLOB.search(e)
    cut = e.rfind("/", 0, m.start()) if m else len(e)
    return os.path.normpath(os.path.realpath(e[:cut] or "/").rstrip("/") + e[cut:])


def protected_word(cmd: str, folder: str, skip: int) -> str:
    """The first word after `skip` that is or leads to a protected path, or ""."""
    cmd, code = split_heredocs(cmd.replace("\\\n", " "))
    if hit := written(code):
        return hit
    cmd = re.sub(r"(?<=[^\s;&|<>()])#", "_", cmd)  # shlex takes a # inside a word for a comment, the shell does not
    lex = shlex.shlex(cmd, posix=True, punctuation_chars=";&|<>()\n")
    lex.whitespace_split, lex.whitespace = True, " \t\r"
    try:
        words = list(lex)[skip:]
    except ValueError:
        return written(cmd)
    outer, runs = [], False
    for i, w in enumerate(words):
        runs = (runs or bool(INTERPRETER.fullmatch(os.path.basename(w)))) and not set(w) <= OPERATORS | {"\n"}
        if runs and re.fullmatch(r"-\w*[ce]", words[i - 1]) and (hit := written(w)):
            return hit
        if set(w) <= OPERATORS | {"\n"}:
            outer += [folder] * w.count("(")  # a subshell gets its folder back at its end
            for _ in range(min(w.count(")"), len(outer))):
                folder = outer.pop()
        elif w in ("cd", "pushd"):
            to = next((x for x in words[i + 1:] if not x.startswith("-")), "")
            folder = resolve("~" if set(to) <= OPERATORS | {"\n"} else to, folder)
        for p in [w, *re.split("[=:]", w)[1:]]:  # --out=PATH, X=PATH and -v x:PATH too
            space = re.search(r"\s", p)
            e = resolve(p, folder) if not space or p[0] in "/~.$" else ""  # any other quoted text is prose
            if any(glob_matches(e, q) for q in protected_paths()) or (not space and "$" in e and (KITS in e or "plugins/cache" in e)):
                return p
    return ""


# The only shell text a skill script may be run in: plain or quoted words, `$HOME`, `; && || | newline` and `> >> 2>&1`.
# Anything else (other `$`, backticks, parentheses, `<`, `#`, wildcards, backslashes, `&`) keeps the plain rule.
HOMEVAR = r"\$(?:HOME(?![\w:\[])|\{HOME\}(?![:\[]))"
TOKEN = re.compile(rf"""(?P<blank>[ \t]+)|(?P<sep>&&|\|\||\|&?|;|\n)|(?P<redir>[0-9]*>&[0-9]|[0-9]*>>?(?!\|))|(?P<word>(?:'[^']*'|"(?:[^"\\$`!]|\\[^\n]|{HOMEVAR})*"|{HOMEVAR}|[\w@%+=:,./~-])+)""")
INTERPRETERS = ("bash", "sh", "zsh", "python3", "node")
# What may stand beside a skill script: none of these can change which program a later word runs.
BESIDE = ("cd", "head", "tail", "grep", "egrep", "wc", "sort", "uniq", "cut", "tr", "jq", "cat", "echo", "true", "ls")


def is_skill_script(word: str) -> bool:
    """The word is literally an existing file under <config>/plugins/cache/<mkt>/<plugin>/<version>/skills/<skill>/scripts/, never of sdlc-run."""
    if "'" in word and "$" in word:
        return False
    path = os.path.expandvars("".join(shlex.split(word)))
    if word.startswith("~"):
        path = os.path.expanduser(path)
    cache = os.path.join(claude_home(), "plugins", "cache", "")
    if not path.startswith(cache) or GLOB.search(path) or path != os.path.realpath(path) or not os.path.isfile(path):
        return False
    parts = path[len(cache):].split("/")
    low = [p.casefold() for p in parts]  # macOS opens SDLC-RUN as sdlc-run
    return len(parts) > 6 and parts[3] == "skills" and parts[5] == "scripts" and "sdlc-run" not in low and low[-1] != "sdlc.py"


def without_skill_scripts(cmd: str) -> str:
    """The command with each skill script that stands where the program stands blanked out, so that running it passes. The
    command comes back unchanged when it is not wholly of the plain form, holds another program, or still names the cache."""
    commands, pos = [[]], 0
    while pos < len(cmd):
        m = TOKEN.match(cmd, pos)
        if not m:
            return cmd
        pos = m.end()
        if m["sep"]:
            commands.append([])
        elif not m["blank"]:
            commands[-1].append(m)
    spans = []
    for tokens in filter(None, commands):
        words = [m[0] for m in tokens]
        n = 1 if words[0] in INTERPRETERS else 0
        if words[:2] == ["uv", "run"]:
            n = 3 if words[2:3] == ["python3"] else 2
        if n < len(words) and tokens[n]["word"] and is_skill_script(words[n]):
            spans.append(tokens[n].span())
        elif words[0] not in BESIDE:
            return cmd
    rest = cmd
    for start, end in reversed(spans):
        rest = rest[:start] + "_skill_script_" + rest[end:]
    return cmd if "plugins/cache" in rest or KITS in rest else rest


def glob_matches(pattern: str, target: str) -> bool:
    """Each component of the pattern against the same component of the target; a pattern at or below the target reaches it, one that stops above it (`/Users/*`) does not."""
    pat, tgt = pattern.split("/"), target.split("/")
    return len(pat) >= len(tgt) and all(k >= len(tgt) or fnmatch.fnmatchcase(tgt[k], comp) for k, comp in enumerate(pat))  # not an ancestor glob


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
            if (base.startswith(".") and fnmatch.fnmatchcase(".sdlc", base)) or glob_reaches(g, home):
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
    if not re.search(r"\bpython[0-9.]*\b|<<| -c\b", cmd):
        return False
    loads = re.search(r"\b(sys\.path|__import__|importlib|runpy)\b", cmd) and "factory_engine" not in cmd  # that package has modules of the same names
    return names_runner(cmd) or bool(loads and re.search(rf"\b({'|'.join(MODULES)})\b", cmd))


def names_runner(cmd: str) -> bool:
    """The text names the runner, its folder or an import of one of its modules."""
    cmd = re.sub(r"\bfrom\s+factory_engine[\w.]*\s+import\b", "", cmd)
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


def too_slow(*_) -> None:
    deny("The command is too large for the records guard to check in time: split it, or write the text to a file with the Write tool.")
    sys.exit()


def main() -> None:
    signal.signal(signal.SIGALRM, too_slow)
    signal.alarm(3)  # the hook's own limit is 5 s, and a hook that runs out lets the command through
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
        # only the program of a plain runner call may be in the cache, never its arguments
        seen = cmd if inside_protected(cwd) else without_skill_scripts(cmd)
        if hit := protected_word(seen, cwd, 1 + os.path.basename(words[0]).startswith("python") if exact else 0):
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
        if not named and inside_protected(cwd):
            return deny(f"The working folder `{cwd}` {trust}")
        why = f"the command names `{named[:120]}`" if named else f"the working folder is {cwd}"
        deny(f"{msg} ({why}{'' if parsed else ' and could not be parsed'}; only one plain runner call may touch them).")


main()
