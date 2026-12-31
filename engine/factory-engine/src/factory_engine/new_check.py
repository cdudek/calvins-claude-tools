"""Does the base know this check at all? A suite the change itself brings (its npm script, its file
or an option of its script) has nothing to be compared with there: the base can only answer "no
such script" or "unknown option". The answer is never kinder than a comparison: a red candidate of
a new check is a failure, whatever the base would have said."""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from pathlib import Path, PurePosixPath

_NPM = ("npm", "pnpm", "yarn", "bun")
_SHELL = {"if", "then", "else", "elif", "fi", "for", "while", "until", "do", "done", "case", "[",
          "[[", "test", "!", "{", "}", "(", ")"}  # fmt: skip  # logic, not a check it runs
_OPTION = re.compile(r"^--([a-z][\w-]*)", re.I)
# the runner did not know the script or an option: it never got as far as a test
UNKNOWN = re.compile(
    r"unknown (?:option|argument|flag)|unrecogni[sz]ed (?:option|argument)|no such option"
    r"|missing script|ERR_PNPM_NO_SCRIPT|ERR_PARSE_ARGS_UNKNOWN_OPTION|unexpected argument '--",
    re.I,
)


def _show(repo: Path, rev: str, path: str) -> str | None:
    p = subprocess.run(["git", "-C", str(repo), "show", f"{rev}:{path}"], capture_output=True)
    return p.stdout.decode(errors="replace") if p.returncode == 0 else None


def _commands(line: str) -> list[list[str]]:
    lex = shlex.shlex(line, posix=True, punctuation_chars="&|;")
    lex.whitespace_split = True
    out: list[list[str]] = [[]]
    for word in lex:
        if word and not word.strip("&|;"):
            out.append([])
        else:
            out[-1].append(word)
    return [c for c in out if c]


def _script(repo: Path, rev: str, folder: str, name: str) -> str | None:
    text = _show(repo, rev, str(PurePosixPath(folder, "package.json")))
    try:
        found = json.loads(text or "{}").get("scripts", {}).get(name)
    except (ValueError, AttributeError):
        return None
    return found if isinstance(found, str) else None


def why(repo: Path, cmd: str, base: str, head: str = "HEAD") -> str:
    """What `cmd` needs that `head` has and `base` lacks, "" when nothing was found. Only what the
    files themselves say; a command it cannot read is not called new."""
    try:
        commands = _commands(cmd)
    except ValueError:
        return ""
    folder = ""
    for words in commands:
        if words[0] == "cd" and len(words) == 2:
            folder = str(PurePosixPath(folder, words[1]))
            continue
        if words[0] in _SHELL:
            continue
        options = [m[1] for w in words if (m := _OPTION.match(w))]
        if len(words) > 2 and words[0] in _NPM and words[1] == "run":
            now = _script(repo, head, folder, words[2])
            if now is None:
                continue
            if _script(repo, base, folder, words[2]) is None:
                return f"the script `{words[2]}`"
            try:
                words = shlex.split(now)
            except ValueError:
                continue
        for word in words:
            path = str(PurePosixPath(folder, word))
            if word.startswith(("-", "/")) or ".." in path or path == ".":
                continue
            now = _show(repo, head, path)
            if now is None:
                continue
            was = _show(repo, base, path)
            if was is None:
                return f"`{path}`"
            for name in options:
                known = re.compile(rf"(?<![\w-])(?:--)?{re.escape(name)}(?![\w-])")
                if known.search(now) and not known.search(was):
                    return f"the option `--{name}`"
    return ""
