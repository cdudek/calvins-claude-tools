"""Does a spec change say what the approved delta says? (A1-6)

`check` is true when every changed line of a spec file between a merge base and a head is exactly
what the approved delta says for THIS file. An added line is an ADDED or MODIFIED entry (same id,
same new text) listed under this file; a removed line is the prior line of a MODIFIED or REMOVED
entry listed under this file (compared with the quoted `(was) ... (now) ...` prior text when the
delta gives one); a REMOVED id may leave `req-n: removed ...`; blank lines are free, headings only
in a file the patch creates. The file an entry belongs to is the enclosing `## specs/...md`
heading (it stays in force over the ADDED, MODIFIED and REMOVED headings below it). The same
parser and rules the 1.x spec patch used.
"""

from __future__ import annotations

import re
import subprocess

ID = r"(req-\d+|[a-z0-9]+(?:-[a-z0-9]+)*/R\d+)"
SPEC = re.compile(r"(specs/[^\s`)\]]+\.md)")
TAGS = re.compile(r"\s*(\[[a-z]+-\d+(?:,\s*[a-z]+-\d+)*\]\s*)+$")

# (section, id, prior text or None, new text, file or None)
Entry = tuple[str, str, str | None, str, str | None]


QUOTES = str.maketrans("\u201c\u201d\u2018\u2019", "\"\"''")


def norm(t: str) -> str:
    """Whitespace folded, curly quotes made straight (a spec file and a delta differ only there)."""
    return TAGS.sub("", re.sub(r"\s+", " ", t.translate(QUOTES))).strip()


def entries(delta_text: str) -> list[Entry]:
    """The entries of the delta."""
    sect: str | None = None
    level, flevel = 0, 0
    dest: str | None = None
    fdest: str | None = None
    found: list[Entry] = []
    for line in delta_text.splitlines():
        h = re.match(r"(#+)\s*(.*)$", line)
        if h:
            n, text = len(h.group(1)), h.group(2)
            w = re.match(r"(ADDED|MODIFIED|REMOVED)\b", text)
            if w:
                sect, level, dest = w.group(1), n, fdest
                continue
            if sect and n <= level:
                sect, dest = None, None
            if fdest and n <= flevel:
                fdest = None
            if d := SPEC.search(text):
                if sect:
                    dest = d.group(1)  # a file heading inside a section
                else:
                    fdest, flevel = d.group(1), n
            continue
        m = re.match(r"\s*-\s*" + ID + r"\s*:\s*(.*)$", line)
        if m and sect:
            body, prior = m.group(2), None
            if sect == "MODIFIED" and (
                was := re.search(r"\(was\)\s*(.*?)\s*\(now\)\s*(.*)$", body)
            ):
                prior, body = norm(was.group(1)), was.group(2)
            found.append((sect, m.group(1), prior, norm(body), dest))
        elif sect and (d := SPEC.search(line)):
            dest = d.group(1)
    return found


def check(
    repo: str, mb: str, delta: str, path: str, head: str = "HEAD", ents: list[Entry] | None = None
) -> bool:
    def git(*a: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True)

    ents = entries(git("show", delta).stdout) if ents is None else ents
    new_file = git("cat-file", "-e", mb + ":" + path).returncode != 0

    def here(d: str | None) -> bool:
        return d in (None, path)  # an entry under no file heading applies to any file

    for ln in git("diff", "-U0", "--no-renames", f"{mb}...{head}", "--", path).stdout.splitlines():
        if ln[:1] not in "+-" or ln.startswith(("+++", "---")):
            continue
        body = ln[1:].strip()
        if not body:
            continue
        if body.startswith("#"):
            if new_file and ln[0] == "+":
                continue
            return False
        m = re.match(r"-\s*" + ID + r"\s*:\s*(.*)$", body)
        if not m:
            return False
        rid, text = m.group(1), norm(m.group(2))
        if ln[0] == "+":
            if not any(
                e[1] == rid
                and here(e[4])
                and (
                    (e[0] in ("ADDED", "MODIFIED") and e[3] == text)
                    or (e[0] == "REMOVED" and text.startswith("removed"))
                )
                for e in ents
            ):
                return False
        elif not any(
            e[1] == rid
            and here(e[4])
            and e[0] in ("MODIFIED", "REMOVED")
            and (e[2] is None or e[2] == text)
            for e in ents
        ):
            return False
    return bool(ents)
