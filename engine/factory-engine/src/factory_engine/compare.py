# ruff: noqa: E501
"""Test-output comparison: read the diagnostics of a red command and decide whether the candidate's are a sub-multiset of the base's.

A diagnostic is identified by tool, rule or test id, file, line and normalised message; the same identity twice counts twice.
Parsers: vitest/jest, pytest and go test lines, Playwright, eslint (stylish), tsc and knip. Output no parser can read is
unattributable: the caller treats it as inconclusive. Used by `gate_run`.
"""

from __future__ import annotations

import re
from collections import Counter

# shortcut: a short regex list per runner; a runner it does not know parses to nothing and the comparison is inconclusive
# pytest's `FAILED <id> - <exception>: <message>` is one identity as a whole: the same test failing for another reason is a new failure
FAIL_RES = [
    re.compile(r"^\s*(?:FAIL|[×✗✕])\s+(.+?)\s*$", re.M),
    re.compile(r"^FAILED (\S.*?)\s*$", re.M),
    re.compile(r"--- FAIL: (\S+)"),
]
PARTIAL = re.compile(
    r"stopping after \d+ failures?|Interrupted: \d+ error|\bbail(?:ed)?\b|test run aborted|aborting after",
    re.I,
)
SUMMARY = re.compile(r"\b(\d+) failed\b")
PLAYWRIGHT = re.compile(r"^\s*\d+\) (\[?.+?›.+?)(?:\s+─+)?\s*$")
ESLINT_FILE = re.compile(r"^(\S.*\.[A-Za-z0-9]+)\s*$")
ESLINT_ROW = re.compile(r"^\s+(\d+):\d+\s+error\s+(.*?)\s{2,}(\S+)\s*$")
TSC = [
    re.compile(r"^(\S.*?)\((\d+),\d+\): error (TS\d+): (.*)$"),
    re.compile(r"^(\S.*?):(\d+):\d+ - error (TS\d+): (.*)$"),
]
KNIP_HEAD = re.compile(
    r"^(Unused [A-Za-z /()'-]+|Unlisted [A-Za-z /-]+|Unresolved imports|Duplicate exports|Configuration hints)\s*\(\d+\)\s*$"
)
# go test: `--- FAIL: TestX (0.00s)` followed by indented `file_test.go:12: message` lines; the location and message are part of the identity, a bare name is only a name
GO_FAIL = re.compile(r"^[ \t]*--- FAIL: (\S+)[^\n]*\n((?:[ \t]+[^\n]*\n?)*)", re.M)
SUFFIX = re.compile(r"\s+\d+(?:\.\d+)?m?s$")


def failing_ids(text: str) -> set[str]:
    """The set of failing test names of vitest/jest, pytest and go output."""
    return {SUFFIX.sub("", m) for r in FAIL_RES for m in r.findall(text)}


def partial(text: str) -> bool:
    """True when the failure list is cut short: a fail-fast or bail marker, or a pytest summary counting more failures than FAILED lines name."""
    if PARTIAL.search(text):
        return True
    named, counted = len(FAIL_RES[1].findall(text)), SUMMARY.findall(text)
    return bool(named and counted and named < int(counted[-1]))


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


HEADING = re.compile(
    r"^\s*(?:FAIL|PASS)\b|^\s*●|^\s*\d+\) |^Test Suites:|^Tests:|^\s*\d+ (?:failed|passed|flaky|skipped|did not run)\b"
)
FRAME = re.compile(r"^\s*(?:>?\s*\d+ \||\||at\s|❯)")
JEST_HEAD = re.compile(r"^\s*FAIL\s+(\S+\.[A-Za-z0-9]+)(?:\s+\([^)]*\))?\s*$")
JEST_CASE = re.compile(r"^\s*● (.+?)\s*$")
AT_LOC = re.compile(r"^\s*(?:at\s+.*?\(|at\s+|❯\s+)?([^\s()]+?:\d+)(?::\d+)?\)?\s*$")


def _body(lines: list[str], i: int, keep: int = 4) -> str:
    """The diagnostic text after heading line i: up to `keep` non-blank, non-frame lines before the next heading, plus the first source location a frame names."""
    msg: list[str] = []
    loc = ""
    for ln in lines[i + 1 :]:
        if HEADING.match(ln):
            break
        if (m := AT_LOC.match(ln)) and FRAME.match(ln):
            loc = loc or m.group(1)
        elif ln.strip() and not FRAME.match(ln) and len(msg) < keep:
            msg.append(_norm(ln))
    return " | ".join(msg) + (f" @ {loc}" if loc else "")


def diagnostics(text: str, root: object = None) -> Counter[str]:
    """Counter of full diagnostic identities in `text`; the absolute `root` prefix is stripped so two worktrees compare equal.
    A jest or playwright failure is its test name, message and first location; a heading with no body (nothing says why it failed) is a `heading:` identity the caller treats as inconclusive."""
    if root:
        text = text.replace(str(root).rstrip("/") + "/", "")
    c: Counter[str] = Counter()
    lines = text.splitlines()
    file: str | None = None
    for i, ln in enumerate(lines):
        if h := JEST_HEAD.match(ln):
            file = h.group(1)
            block: list[str] = []
            for x in lines[i + 1 :]:
                if JEST_HEAD.match(x):
                    break
                block.append(x)
            if not any(
                JEST_CASE.match(x) for x in block
            ):  # no named case: what the suite reported, or just its name
                body = _body(lines, i)
                c[f"jest:{file}::{body}" if body else f"heading:{file}"] += 1
        elif (k := JEST_CASE.match(ln)) and file:
            c[f"jest:{file}:{_norm(k.group(1))}:{_body(lines, i)}"] += 1
    for i, ln in enumerate(lines):
        v = FAIL_RES[0].match(ln)
        if v and not JEST_HEAD.match(ln):  # vitest: `FAIL file > suite > test`, then the assertion
            name = SUFFIX.sub("", _norm(v.group(1)))
            c[f"test:{name}:{_body(lines, i)}" if re.search(r"[>›]", name) else f"test:{name}"] += 1
    for m in FAIL_RES[1].findall(text):
        c[f"test:{SUFFIX.sub('', _norm(m))}"] += 1
    for i, ln in enumerate(lines):
        pw = PLAYWRIGHT.match(ln)
        if pw:
            body = _body(lines, i)
            c[
                f"playwright:{_norm(pw.group(1))}:{body}"
                if body
                else f"heading:{_norm(pw.group(1))}"
            ] += 1
    for name, detail in GO_FAIL.findall(text):
        detail = " | ".join(
            _norm(x) for x in detail.splitlines() if x.strip() and not x.strip().startswith("--- ")
        )
        c[f"test:{name} {detail}" if detail else f"goname:{name}"] += 1
    file = None
    for line in text.splitlines():
        row = ESLINT_ROW.match(line)
        if row and file:
            c[f"eslint:{row.group(3)}:{file}:{row.group(1)}:{_norm(row.group(2))}"] += 1
            continue
        if ESLINT_FILE.match(line) and "(" not in line and ":" not in line.split("/")[-1]:
            file = line.strip()
        for rx in TSC:
            t = rx.match(line)
            if t:
                c[f"tsc:{t.group(3)}:{t.group(1)}:{t.group(2)}:{_norm(t.group(4))}"] += 1
    head: str | None = None
    for line in text.splitlines():
        h = KNIP_HEAD.match(line)
        if h:
            head = h.group(1).strip()
        elif not line.strip():
            head = None
        elif head:
            c[f"knip:{head}:{_norm(line)}"] += 1
    return c


def excess(cand: Counter[str], base: Counter[str]) -> dict[str, int]:
    """The identities (with how many extra) the candidate has beyond the base: empty when cand is a sub-multiset of base."""
    return {k: n - base.get(k, 0) for k, n in cand.items() if n > base.get(k, 0)}


ERROR_WORDS = re.compile(r"error|fail|missing|cannot|ELIFECYCLE", re.I)
VOLATILE = re.compile(r"\b[0-9a-f]{8,}\b|__\S+__|\d+")


def error_lines(text: str, root: object = None) -> list[str]:
    """The distinct error lines of output no parser can read, normalised so two checkouts compare
    equal: stack frames dropped, every word holding a `/` (a path or a route) dropped, hashes,
    chunk names and numbers (line, column, counts) replaced by `N`."""
    if root:
        text = text.replace(str(root).rstrip("/") + "/", "")
    out: set[str] = set()
    for ln in text.splitlines():
        s = ln.strip(" \t>|^")
        if s.startswith("at ") or not ERROR_WORDS.search(s):
            continue
        out.add(VOLATILE.sub("N", " ".join(w for w in s.split() if "/" not in w)))
    return sorted(out - {""})[:200]
