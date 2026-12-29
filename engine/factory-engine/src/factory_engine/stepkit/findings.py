"""Review findings and the rule for which ones block (a port of sous's review/findings.ts).

A review reports findings in one fixed shape; code decides the outcome. An output with no
`findings` array is not a review, never a clean one.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Callable
from pathlib import Path
from typing import Any

BLOCKING_SEVERITIES = frozenset({"blocker", "major"})
SEVERITIES = ("blocker", "major", "minor", "nit")


def is_blocking(finding: dict[str, Any]) -> bool:
    return finding["severity"] in BLOCKING_SEVERITIES


# A command that only reads files is not a reproduction, it is advice. Everything that exercises
# behaviour (curl, a test runner, a script, the app's CLI) counts. shortcut: a fixed verb list,
# extend it when a reviewer reads files with a verb that is missing here.
READ_ONLY = frozenset(
    "cat head tail sed nl less more ls grep egrep fgrep rg wc file stat tree cut sort "
    "uniq diff".split()
)
READ_ONLY_GIT = frozenset("show diff log blame ls-files grep cat-file status rev-parse".split())
NEUTRAL = frozenset("cd echo pwd true export set".split())  # runs nothing under test
SHELLS = frozenset({"bash", "sh", "zsh"})


def _verbs(cmd: str) -> list[str] | None:
    """The command of each pipeline segment, `git <sub>` as one word; None if it cannot be read."""
    try:
        whole = shlex.split(cmd)
    except ValueError:
        whole = []
    flag = next((i for i, w in enumerate(whole) if re.fullmatch(r"-\w*c", w)), None)
    if whole and whole[0] in SHELLS and flag is not None and flag + 1 < len(whole):
        return _verbs(whole[flag + 1])  # bash -lc '<cmd>'
    verbs: list[str] = []
    for seg in re.split(r"\|\||&&|[;|\n]", cmd):
        try:
            words = shlex.split(seg)
        except ValueError:
            return None
        while words and re.match(r"\w+=", words[0]):  # leading VAR=value
            words.pop(0)
        if words and words[0] == "git":
            rest = iter(words[1:])
            sub = ""
            for w in rest:
                if w in ("-C", "-c"):
                    next(rest, None)
                elif not w.startswith("-"):
                    sub = w
                    break
            verbs.append(f"git {sub}")
        elif words:
            verbs.append(words[0])
    return verbs


def only_reads(cmd: str) -> bool:
    verbs = _verbs(cmd)
    if verbs is None:  # unreadable quoting: do not call it a reproduction
        return True
    return all(
        v in NEUTRAL or v in READ_ONLY or (v.startswith("git ") and v[4:] in READ_ONLY_GIT)
        for v in verbs
    )


def _compact(s: Any) -> str:
    return re.sub(r"\s+", "", str(s or ""))


_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def _output(out: str) -> list[str]:
    """A run's output as a person saw it, in both forms a builder quotes: the text as printed
    (`"Enter a name."`, a browser tool's JSON string with its quotes) and decoded once
    (`Enter a name.`), terminal colour codes removed, whitespace ignored."""
    text = _ANSI.sub("", out.strip())
    forms = [_compact(text)]
    if text.startswith('"'):
        try:
            forms.append(_compact(json.loads(text)))
        except ValueError:
            pass
    return forms


def _is_run_of(command: str, ran: str) -> bool:
    """The whole command, never a prefix of a longer one (`curl /o/1` is not `curl /o/10`): the
    whole invocation. A step of a `a && b` chain is not accepted: the output is the chain's, not
    the step's (output is not captured per command)."""
    wrapped = re.fullmatch(r"\s*\S*sh\s+-l?c\s+(['\"])(.*)\1\s*", ran, re.S)  # codex's shell
    ran = wrapped.group(2) if wrapped else ran
    return " ".join(ran.split()) == command


def ran_and_saw(command: Any, observed: Any, runs: list[tuple[str, str]]) -> bool:
    """Is `command` one of the transcript's own runs, and does that run's output contain all of
    `observed`? Whitespace is ignored. Used by a reviewer's repro and a builder's proof."""
    cmd = " ".join(str(command or "").split())
    seen = _compact(_ANSI.sub("", str(observed or "")))
    return bool(cmd and seen) and any(
        _is_run_of(cmd, ran) and any(seen in f for f in _output(out)) for ran, out in runs
    )


def prove(f: dict[str, Any], runs: list[tuple[str, str]] | None) -> tuple[bool, str]:
    """Did the reviewer run `repro.command` itself, and did its result show `repro.observed`?
    `runs` is the (command, result) of every Bash call in the reviewer's own transcript for this
    visit (None: no transcript). Returns (reproduced, why). Code decides; a `reproduced` or
    `reproduction` the reviewer wrote is overwritten."""
    repro = f.get("repro")
    if not isinstance(repro, dict):
        return False, "no repro"
    cmd = " ".join(str(repro.get("command") or "").split())
    seen = _compact(repro.get("observed"))
    if not cmd or not seen:
        return False, "repro has no command or observed"
    if only_reads(cmd):
        return False, "repro only read files"
    if runs is None:
        return False, "no transcript to check the repro against"
    if ran_and_saw(cmd, seen, runs):
        return True, "reproduced"
    return False, "repro not found in the transcript"


def reproduced(f: dict[str, Any]) -> bool:
    """Code's own mark (`prove`, set by the review's eval), never the reviewer's words."""
    return f.get("reproduced") is True


DOC_FILE = re.compile(r"(?:\.mdx?$|^docs/|(?:^|/)README)", re.I)


def doc_ok(f: dict[str, Any], root: Path, added: dict[str, set[int]]) -> bool:
    """A doc-contradiction finding (`doc: {file, line, quote}`) stands only when code finds the
    run in the reviewer's transcript (`reproduced`), the file is documentation, its quoted line
    is a line this change added or changed, and the quote is on that line at the head."""
    doc = f.get("doc")
    if not isinstance(doc, dict) or not reproduced(f):
        return False
    path, line, quote = str(doc.get("file") or ""), doc.get("line"), _compact(doc.get("quote"))
    if not DOC_FILE.search(path) or not quote or line not in added.get(path, ()):
        return False
    try:
        text = (root / path).read_text(errors="replace").splitlines()[int(str(line)) - 1]
    except (OSError, IndexError, ValueError):
        return False
    return quote in _compact(text)


def touches(f: dict[str, Any], changed: set[str]) -> bool:
    """Does the reproduction concern a path this change changed: a path the finding points at, or
    one its command or observed text names. A finding that names no path (a route, a command)
    counts as touched: only a finding whose named paths all lie outside the diff is the base's."""
    repro = f["repro"] if isinstance(f.get("repro"), dict) else {}
    named = [p for p in finding_files(f) if p]
    text = " ".join([*named, str(repro.get("command") or ""), str(repro.get("observed") or "")])
    return not named or any(p in text for p in changed)


def judge(
    f: dict[str, Any], root: Path, added: dict[str, set[int]], changed: set[str] | None
) -> None:
    """What the change's diff says about a finding, recorded on it by code like `reproduced`:
    `docOk` for a doc contradiction; `touched` False for a reproduction that concerns nothing the
    diff changed (the same failure is there on the base), which then does not block."""
    if isinstance(f.get("doc"), dict):
        f["docOk"] = doc_ok(f, root, added)
        if not f["docOk"]:
            f["why"] = "the doc line is not one this change added or changed, or no run shows it"
    elif changed is not None and reproduced(f) and not touches(f, changed):
        f["touched"], f["why"] = False, "reproduces on the base: nothing in the diff touches it"


def blocks(f: dict[str, Any]) -> bool:
    """A blocker or major blocks a security or standards review only when code found the
    reviewer's own run of its reproduction in its transcript (and the diff touches what it
    reproduces), or found the repo rule it cites in the repo's rule files and its `file:line`
    among the change's added lines (`ruled`, set by code like `reproduced`), or, for a doc
    contradiction, a doc line this change added or changed that the run contradicts (`docOk`).
    Everything else is advice."""
    if not is_blocking(f):
        return False
    if isinstance(f.get("doc"), dict):
        return f.get("docOk") is True
    return (reproduced(f) and f.get("touched") is not False) or f.get("ruled") is True


def why_advice(f: dict[str, Any]) -> str:
    return str(f.get("why") or "no repro")


def advice(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The blockers and majors of a review whose reproduction did not fail, as open items."""
    return [
        {"reason": f"{format_finding(f)} ({why_advice(f)}: advice)", "finding": f}
        for f in findings
        if is_blocking(f) and not blocks(f)
    ]


def format_finding(f: dict[str, Any]) -> str:
    """`severity file:line message`, one line, for eval logs and comments."""
    line = f":{f['line']}" if f.get("line") is not None else ""
    more = [p for p in finding_files(f) if p != f["file"]]
    fix = f" (the fix touches {', '.join(more)})" if more else ""
    return f"{f['severity']} {f['file']}{line} {f['message']}{fix}"


def finding_files(f: dict[str, Any]) -> list[str]:
    """Every path a finding points at: its `file`, then the other paths its fix touches."""
    extra = [p for p in f.get("files") or [] if isinstance(p, str) and p]
    return list(dict.fromkeys([f["file"], *extra]))


# the paths list `format_finding` writes; a path may hold one level of parentheses, `(app)/`
FIX_TOUCHES = re.compile(r"\(the fix touches ((?:[^()]|\([^()]*\))*)\)")
_INSTANCE = re.compile(r"\s*([^\s:]+\.\w+):\d")


def touched_line(rep: Any, named: Callable[[str], bool] = lambda p: True) -> str:
    """`(the fix touches a, b)`: the paths a failed verify names, in its blocking findings and in
    the instances of its failing requirements. Paths only, so a builder may read it (the
    messages may quote a hidden scenario), and only those that may be `named`; the fix round is
    granted these files."""
    if not isinstance(rep, dict):
        return ""
    paths = [p for f in findings_of(rep) or [] if is_blocking(f) for p in finding_files(f)]
    for row in rep.get("requirements") or []:
        if isinstance(row, dict) and str(row.get("result")).upper() == "FAIL":
            found = (_INSTANCE.match(str(i)) for i in row.get("instances") or [])
            paths += [m[1] for m in found if m]
    paths = [
        p for p in dict.fromkeys(paths)
        if p != "-" and not re.search(r"[\s,*?]", p) and not p.endswith("/") and named(p)
    ]  # fmt: skip
    return f"(the fix touches {', '.join(paths)})" if paths else ""


def _is_finding(v: Any) -> bool:
    if not isinstance(v, dict) or not all(
        isinstance(v.get(k), str) for k in ("severity", "message")
    ):
        return False
    if not isinstance(v.get("file"), str):
        if v["severity"] not in BLOCKING_SEVERITIES:
            return False
        v["file"] = "-"  # a blocker or major without a file stays visible, in place
    return True


def findings_of(output: Any) -> list[dict[str, Any]] | None:
    """Recognises a review by shape: any output with a `findings` array. Entries that are not
    findings are dropped (a blocker or major without `file` gets "-"). None: not a review."""
    if not isinstance(output, dict) or not isinstance(output.get("findings"), list):
        return None
    return [f for f in output["findings"] if _is_finding(f)]


def open_items(output: Any, schema: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """What a review left unfixed, as open items: its blocking findings, and each entry of an
    output field its own schema declares with `openItem: <label>` (the architecture check's
    stale sections and decisions without an ADR). An entry with a `verdict` (a UX check) counts
    only when it is FAIL."""
    items = [{"reason": format_finding(f), "finding": f}
             for f in findings_of(output) or [] if is_blocking(f)]  # fmt: skip
    props = (schema or {}).get("properties") or {}
    if isinstance(output, dict):
        for key, spec in props.items():
            if (
                isinstance(spec, dict)
                and spec.get("openItem")
                and isinstance(output.get(key), list)
            ):
                items += [
                    {"reason": f"{spec['openItem']}: {_entry(x)}"}
                    for x in output[key]
                    if not (isinstance(x, dict) and x.get("verdict", "FAIL") != "FAIL")
                ]
    return items


def _entry(x: Any) -> str:
    if isinstance(x, dict) and "check" in x:
        where = f" ({x['file']})" if x.get("file") else ""
        return f"{x['check']}{where}: {x.get('evidence', '')}"
    return str(x)


NOT_A_REVIEW = "the output is not a review (no findings array)"
