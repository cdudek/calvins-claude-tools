"""Test integrity: what a builder's commits may and may not change (the four kept 1.x rules).

Input is explicit, never read from plan.md: the diff `base...HEAD` of a checkout and a `Scope`
(the task's files, its grants from the ledger, the plan's protected paths and baselines). Output
is a `Result` of violations, each `fix` (back to the builder as refusal text) or `owner` (only the
owner may approve it).

1. No weakened tests: an existing test file may not be edited or deleted unless the task lists it
   in `allowTestEdits`, and then its test blocks may not drop (renames and removals go through a
   `testChanges` entry); no added skip/only/`|| true`; no added lint suppression.
2. Scope: every changed path is a file of the task, a new file or test beside them (the same
   folder, not a file the plan gives another task), an allowed test edit, or (a repair round) a
   path the ledger granted or the milestone's `mayTouch` covers.
   A path a base sync brought in (HEAD equals the merged-in side there, or git's merge of it into
   the milestone's base) is not the builder's.
3. Protected paths (`profiles.PROTECTED`, the plan's `protected`, the `scripts` of package.json)
   belong to the owner, unless the task's `files` lists exactly that path.
4. Baselines the plan declares may change only when no entry gets worse.

The coordinator exemptions (milestone scope with `change` set, as in 1.x): the engine's own writes
are not a builder's. `changes/<slug>/plan.md` may differ below its json block; the run's files in
the change folder (evidence, checks, kickoff, handover, decisions, fixes) are free; a file-based
tracker's own folder (`.beans/`, `.beads/` under `tracker.path`) is free; `delta.md` may
gain appended addenda; a `specs/` file may equal exactly the approved delta applied
(`spec_patch.check`); architecture docs and agent files only on the paths an architecture-fix
grant names; whatever the approval commit itself carried (`approved`).

Dropped on purpose from 1.x (a floor the verifier and the review already cover): assertion counts,
strict-to-loose matchers, raised timeouts, early exits, `--pin`, `--checked`, the plan re-check,
the gap-round cap and DECIDED plan lines. Known limit: a line-based block reader, not a parser, so
`it.each` and dynamic titles are not counted at all.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections import Counter
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import Any

from factory_engine import spec_patch
from factory_engine.plancheck import BLOCK
from factory_engine.profiles import PROTECTED, is_architecture_path
from factory_engine.trackers.config import load_tracker_config

# The subject `finish` gives a task's merge: a Conventional Commit, so a repo's commit-message
# check on HEAD passes on the engine's own merge. Runs begun before 2.20 wrote the old form.
MERGE_PREFIX = "chore(factory): merge "
OLD_MERGE_PREFIX = "factory-merge: "


def merge_subjects(name: str) -> tuple[str, str]:
    """Both subjects a merge of the task `name` may carry: new first, then the pre-2.20 form."""
    return MERGE_PREFIX + name, OLD_MERGE_PREFIX + name


def merged_task(subject: str) -> str | None:
    """The task name a merge subject carries, in either form; None for any other subject."""
    for prefix in (MERGE_PREFIX, OLD_MERGE_PREFIX):
        if subject.startswith(prefix):
            return subject[len(prefix) :]
    return None


SKIPS = (
    "|| true", ".skip(", ".skip.each", ".skip.for(", "it.only(", "test.only(", "describe.only(",
    "it.only.", "test.only.", "describe.only.", "@pytest.mark.skip",
)  # fmt: skip
XIT = re.compile(r"(^|[^A-Za-z0-9_$.])xit\(")  # the jasmine skip, never `exit(` or `sys.exit(` (17)
SUPPRESSIONS = (
    "biome-ignore", "eslint-disable", "oxlint-disable", "@ts-ignore", "@ts-expect-error", "# noqa",
)  # fmt: skip
TEST = re.compile(
    r"(?:^|/)(?:tests?|__tests__|e2e)/|\.(?:test|spec)\.|_test\.|(?:^|/)test_[^/]*\.py$"
)
JS_BLOCK = re.compile(
    r"^[ \t]*x?(?:it|test|describe)(?:\.\w+)*\s*\(\s*([\"'`])((?:\\.|(?!\1).)*)\1", re.M
)
# `test.each(TABLE)('name'`, `it.each`a | b`('name'`: the title follows a table of any length, so
# the table is scanned token by token (comments and strings first: they may hold parentheses).
# shortcut: a regex literal or a nested template in a table can hide its block; parse JS if it does
JS_EACH = re.compile(r"^[ \t]*x?(?:it|test|describe)(?:\.\w+)*\.(?:each|for)\b", re.M)
JS_GENERIC = re.compile(r"\s*(?:<[^(`]*>)?\s*")  # `it.each<[string, number]>(`
JS_TOKEN = re.compile(
    r"//[^\n]*|/\*[\s\S]*?\*/|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`|[()]"
)
JS_TITLE = re.compile(r"\s*\(\s*([\"'`])((?:\\.|(?!\1).)*)\1")
PY_BLOCK = re.compile(r"^\s*(?:async\s+)?def (test_\w*)", re.M)
ADDENDA = re.compile(r"^## Addenda \(decided during the run\)[ \t]*$", re.M)
RUN_FILES = ("checks-*.md", "kickoff-*.md", "handover-*.md", "decisions.md", "decision-sheet.md",
             "fixes.md", "change.md")  # fmt: skip
JS_EXT = ("js", "jsx", "ts", "tsx", "mjs", "cjs", "mts", "cts")


@dataclass(frozen=True)
class Violation:
    kind: str  # "fix": the builder repairs it; "owner": only the owner approves it
    why: str
    path: str = ""  # the file an owner violation is about: what `owner_ok` must name

    def __str__(self) -> str:
        return self.why


@dataclass
class Result:
    violations: list[Violation] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.violations

    @property
    def owner(self) -> list[Violation]:
        return [v for v in self.violations if v.kind == "owner"]

    @property
    def text(self) -> str:
        return "\n".join(f"INTEGRITY FAIL {v.why}" for v in self.violations)


HINT_CAP = 30
# Both lists together: a builder gets a refusal's last 1,500 characters, with the refused path.
HINT_CHARS = 1100


def _listed(items: list[str], room: int) -> str:
    n = min(len(items), HINT_CAP)
    while n > 1 and len(", ".join(items[:n])) > room:
        n -= 1
    return ", ".join(items[:n]) + (f", …and {len(items) - n} more" if len(items) > n else "")


def _home_hint(scope: Scope) -> str:
    """The second line of an "outside" refusal: where a new file may go."""
    files = _listed(scope.files, HINT_CHARS // 2)
    text = f"  {scope.label} may change only: {files or '(nothing)'}"
    if not scope.allow_test_edits:
        return text + ". Ask for the plan to list the new file."
    tests = _listed(scope.allow_test_edits, HINT_CHARS - len(files))
    text += f"; and add blocks to these tests: {tests}"
    return (
        text + ". Put new test code in one of those test files,"
        " or ask for the plan to list the new file."
    )


@dataclass
class Scope:
    """What one check may allow. `files` are the owned paths (exact, `dir/` prefix or glob)."""

    files: list[str]
    label: str = "task"  # "task T1" or "milestone M1" in the refusal text
    repair: bool = False  # a gap/fix round: new tests anywhere, grants and mayTouch count
    grants: list[str] = field(default_factory=list)  # exact paths the ledger granted this round
    may_touch: list[str] = field(default_factory=list)  # the milestone's approved narrow globs
    # files the plan gives to the other tasks: a new file beside an owned one is never theirs
    others: list[str] = field(default_factory=list)
    allow_test_edits: list[str] = field(default_factory=list)
    test_changes: list[dict[str, Any]] = field(default_factory=list)
    # a one-test grant (file -> the one block the issue's sentence changes): the edit stays in it
    granted: dict[str, set[str]] = field(default_factory=dict)
    granted_delete: list[str] = field(default_factory=list)  # test files a grant lets go whole
    granted_retire: dict[str, set[str]] = field(default_factory=dict)  # blocks that may go whole
    protected: list[str] = field(default_factory=list)  # the plan's extra protected globs
    settled: frozenset[str] = frozenset()  # what the engine itself wrote after the gate
    owner_ok: list[str] = field(default_factory=list)  # protected paths the owner approved
    baselines: dict[str, str] = field(default_factory=dict)  # path -> lower|higher-is-better
    target: str | None = None  # a test is new when absent here (else: status A)
    approved: str | None = (
        None  # a path the approval itself added, unchanged since, is not a change
    )
    change: str | None = None  # the slug: a milestone scope, enables the engine-write rules
    arch: list[str] = field(default_factory=list)  # paths an architecture-fix grant names
    # the commit before this change (the approved plan): a repair round may edit a test absent
    # there, one this change wrote (owner, 2026-12-12); tests from before the change stay locked
    before: str | None = None


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    # never a decode crash on a binary file; whether two versions differ is asked of blob ids
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, errors="replace"
    )


def _show(repo: Path, ref: str, path: str) -> str | None:
    p = _git(repo, "show", f"{ref}:{path}")
    return p.stdout if p.returncode == 0 else None


def in_files(path: str, files: list[str]) -> bool:
    return any(
        path.startswith(g) if g.endswith("/") else path == g or fnmatchcase(path, g) for g in files
    )


def _static(g: str) -> bool:  # a glob needs a static first segment and no `**`
    return (
        bool(g)
        and not g.startswith("/")
        and ".." not in g.split("/")
        and "**" not in g
        and (not re.search(r"[*?\[]", g.split("/")[0]))
    )


def may_touch(path: str, globs: list[str]) -> bool:
    """`*` never crosses `/`: a glob matches a path with the same number of segments; a trailing
    `/` is a directory prefix."""
    parts = path.split("/")
    for g in globs:
        if not _static(g):
            continue
        if g.endswith("/"):
            if path.startswith(g):
                return True
        elif len(g.split("/")) == len(parts) and all(
            fnmatchcase(a, b) for a, b in zip(parts, g.split("/"), strict=True)
        ):
            return True
    return False


def _file_dirs(files: list[str]) -> list[str]:
    """The directory of each task file's glob (its static prefix): a new test sits beside the
    code it covers. "" is the repo root."""
    out = []
    for g in files:
        d = g.rstrip("/") if g.endswith("/") else g.rpartition("/")[0]
        if re.search(r"[*?\[]", d):
            d = d[: re.search(r"[*?\[]", d).start()]  # type: ignore[union-attr]
            d = d.rstrip("/") if d.endswith("/") else d.rpartition("/")[0]
        out.append(d)
    return out


def _table_end(text: str, pos: int) -> int | None:
    """Where the `.each` table that opens at `pos` (a template or a `(...)`) ends."""
    if text[pos : pos + 1] not in ("(", "`"):
        return None
    depth = 0
    for m in JS_TOKEN.finditer(text, pos):
        depth += {"(": 1, ")": -1}.get(m[0], 0)
        if not depth:
            return m.end()
    return None


def _titles(text: str, py: bool) -> list[tuple[int, str]]:
    """(start, name) of every test block, in file order."""
    if py:
        return [(m.start(), m[1]) for m in PY_BLOCK.finditer(text)]
    found = {m.start(): m[2] for m in JS_BLOCK.finditer(text)}
    for head in JS_EACH.finditer(text):
        found.pop(head.start(), None)  # a string table is not the title
        gap = JS_GENERIC.match(text, head.end())
        end = _table_end(text, gap.end() if gap else head.end())
        if end is not None and (title := JS_TITLE.match(text, end)):
            found[head.start()] = title[2]
    return sorted(found.items())


def _blocks(text: str, py: bool) -> Counter[str]:
    return Counter(" ".join(n.split()) for _, n in _titles(text, py))


ASSERTS = re.compile(r"\b(?:assert\w*|expect|should|raises)\b")


def _asserts(text: str, py: bool) -> dict[str, Counter[str]]:
    """Per test block (the text up to the next block), its assertion lines."""
    found = _titles(text, py)
    out: dict[str, Counter[str]] = {}
    for i, (start, title) in enumerate(found):
        end = found[i + 1][0] if i + 1 < len(found) else len(text)
        lines = (" ".join(ln.split()) for ln in text[start:end].splitlines())
        name = " ".join(title.split())
        out.setdefault(name, Counter()).update(ln for ln in lines if ASSERTS.search(ln))
    return out


def _granted_edit(
    old: str, new: str, path: str, blocks: set[str], retire: set[str] | frozenset[str] = frozenset()
) -> list[str]:
    """A granted test edit stays inside its blocks: no other block loses an assertion, and each
    named block gains at least as many assertions as it loses. A `retire` block may be gone
    whole; one still there is judged like any granted block."""
    py = path.endswith(".py")
    ob, nb = _asserts(old, py), _asserts(new, py)
    errs = []
    for name, was in ob.items():
        if name in retire and name not in nb:
            continue
        lost = was - nb.get(name, Counter())
        if name not in blocks and lost:
            errs.append(f"{path}: block {name}: not the granted block, an assertion was removed")
        elif name in blocks and lost.total() > (nb.get(name, Counter()) - was).total():
            errs.append(f"{path}: block {name}: an assertion went without one of the new behaviour")
    return errs


# where a recorded error stands, the hash of its file, and the entry it was moved from
POSITION = ("line", "source_sha256", "rekeyed_from")


def _entry_key(x: Any) -> str:
    """A list entry as compared: a recorded error (file, line and message) without its position,
    which moves when its file only gains lines."""
    if isinstance(x, dict) and {"file", "line", "message"} <= x.keys():
        x = {k: v for k, v in x.items() if k not in POSITION}
    return json.dumps(x, sort_keys=True)


def _worse(old: Any, new: Any, lower: bool, at: str = "") -> str | None:
    if isinstance(old, dict) and isinstance(new, dict):
        old, new = dict(old), dict(new)
        for a in [k for k in old if k not in new]:  # a removed key and a new one with the same
            if b := next((k for k in new if k not in old and new[k] == old[a]), None):  # value are
                del old[a], new[b]  # one entry re-keyed (a hash key changes with the code)
        for k in old:
            if k not in new and not lower:  # lower-is-better: a removed key (deleted file) shrank
                return f"{at}/{k} was removed"  # a dropped threshold is the worst a floor gets
        for k, v in new.items():
            if k not in old:
                return f"{at}/{k} is new"
            if w := _worse(old[k], v, lower, f"{at}/{k}"):
                return w
        return None
    if isinstance(old, list) and isinstance(new, list):
        if lower:  # counted: one more of the same error is a new one
            grew = Counter(map(_entry_key, new)) - Counter(map(_entry_key, old))
            return f"{at} grew" if grew else None
        a = {json.dumps(x, sort_keys=True) for x in old}
        b = {json.dumps(x, sort_keys=True) for x in new}
        return None if a <= b else f"{at} shrank"
    if isinstance(old, int | float) and isinstance(new, int | float) and not isinstance(old, bool):
        return f"{at} got worse ({old} to {new})" if (new > old if lower else new < old) else None
    if isinstance(old, str) and isinstance(new, str):
        return None  # a hash or label has no direction; its numeric siblings carry the verdict
    return None if old == new else f"{at} changed"


def _apply_moves(old: Any, new: Any, moves: dict[str, str], lower: bool) -> tuple[Any, Any]:
    """A key removed under path A and present under path B, where A to B is a rename in the same
    diff and B's value is no worse than A's, is the same entry: drop both before comparing."""
    if not (isinstance(old, dict) and isinstance(new, dict)):
        return old, new
    old, new = dict(old), dict(new)
    by_old = {a: b for b, a in moves.items()}
    for k in [k for k in old if k not in new]:
        bare = k.removeprefix("./").lstrip("/")
        if bare in by_old:
            t = k[: len(k) - len(bare)] + by_old[bare]
            if t in new and t not in old and _worse(old[k], new[t], lower) is None:
                del old[k], new[t]
    for k in old.keys() & new.keys():
        old[k], new[k] = _apply_moves(old[k], new[k], moves, lower)
    return old, new


def _kept(old: Any, new: Any) -> bool:  # a JSON fixture may only gain keys and list items
    if isinstance(old, dict):
        return isinstance(new, dict) and all(k in new and _kept(v, new[k]) for k, v in old.items())
    if isinstance(old, list):
        return isinstance(new, list) and all(any(_kept(x, y) for y in new) for x in old)
    return bool(old == new)


def check(repo: Path, base: str, scope: Scope) -> Result:
    """The diff `base...HEAD` of `repo` against `scope`."""
    out = Result()

    def bad(kind: str, why: str, path: str = "") -> None:
        out.violations.append(Violation(kind, why, path))

    for ref in (base, "HEAD"):
        if _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").returncode:
            bad("fix", f"cannot resolve {ref} in {repo}")
            return out
    tgt = scope.target
    if tgt and _git(repo, "rev-parse", "--verify", "--quiet", f"{tgt}^{{commit}}").returncode:
        bad("fix", f"cannot resolve target {tgt} in {repo}")
        return out
    names = _git(repo, "diff", "--no-renames", "--name-status", f"{base}...HEAD")
    if names.returncode:
        bad("fix", "git diff failed")
        return out
    mb = _git(repo, "merge-base", base, "HEAD").stdout.strip() or base
    moves = _renames(repo, base)
    rows = [ln.split("\t", 1) for ln in names.stdout.splitlines() if "\t" in ln]
    synced = _synced(repo, mb, [p for _, p in rows])
    changed = {p: s for s, p in rows if p not in synced}
    allow = set(scope.allow_test_edits)
    tracker = _tracker_dir(repo) if scope.change else None
    dirs = _file_dirs(scope.files)
    scan: list[str] = []  # test files and package.json: where a skip or `|| true` weakens a test
    code: list[str] = []  # non-test source: where a lint suppression hides a defect

    def is_new(status: str, path: str) -> bool:
        if scope.repair and scope.before:
            if _git(repo, "cat-file", "-e", f"{scope.before}:{path}").returncode != 0:
                return True
        if tgt:
            return _git(repo, "cat-file", "-e", f"{tgt}:{path}").returncode != 0
        return status.startswith("A")

    def owned(path: str) -> bool:
        return in_files(path, scope.files) or (
            scope.repair and (path in scope.grants or may_touch(path, scope.may_touch))
        )

    def outside(status: str, path: str) -> None:
        if owned(path) or path in allow:
            return
        beside_owned = (
            status.startswith("A")
            and not in_files(path, scope.others)
            and any(d and path.rpartition("/")[0] == d for d in dirs)
        )  # a file the task added in a folder where it owns a file (a split of its own module)
        if beside_owned:
            return
        test = bool(TEST.search(path))
        if test and is_new(status, path):
            beside = any(
                (d == "" and "/" not in path) or (d and path.startswith(f"{d}/")) for d in dirs
            )
            if beside or scope.repair:  # a gap round adds a test where the bug is (defect 66)
                return
        if test and not is_new(status, path):
            return  # reported below as an existing test change
        bad("fix", f"outside {scope.label}: {path}\n{_home_hint(scope)}")

    approved = set()
    if scope.approved:
        diff = _git(repo, "diff", "--name-only", f"{base}...{scope.approved}")
        approved = {
            p
            for p in diff.stdout.splitlines()
            if _blob(repo, "HEAD", p) == _blob(repo, scope.approved, p)
        }
    for path, status in changed.items():
        if (tracker and path.startswith(tracker)) or path in scope.settled:
            continue
        if path in approved or _engine_write(repo, mb, path, scope):
            continue
        # a repair round that puts a granted test back to the target's content weakens nothing
        restored = scope.repair and tgt and TEST.search(path) and path in scope.files
        if restored and _blob(repo, "HEAD", path) == _blob(repo, str(tgt), path):
            continue
        if path in scope.baselines:
            approved_by_owner = path in scope.owner_ok
            _baseline(
                repo, mb, path, status, scope.baselines, changed, moves,
                (lambda *_: None) if approved_by_owner else bad,
            )  # fmt: skip
            continue
        if fnmatchcase(path, ".fitness/*") or fnmatchcase(path, "*baseline*.json"):
            if path not in scope.owner_ok:
                bad("owner", f"baseline changed: {path}", path)
            continue
        if any(fnmatchcase(path, g) for g in scope.protected) or any(
            fnmatchcase(path, g) for g in PROTECTED
        ):
            # a built-in path the task's approved `files` lists exactly is its own (defect 9);
            # a path the plan itself marks protected never is
            own = path in scope.files and not any(fnmatchcase(path, g) for g in scope.protected)
            if not own and path not in scope.owner_ok:
                bad("owner", f"protected path changed: {path}", path)
            continue
        if path.rsplit("/", 1)[-1] == "package.json":
            old = _scripts(repo, mb, path)
            changed_scripts = old is not None and old != _scripts(repo, "HEAD", path)
            if changed_scripts and path not in scope.owner_ok:
                bad("owner", f"protected path changed: the scripts of {path}", path)
            outside(status, path)
            if not status.startswith("D"):
                scan.append(path)
                code.append(path)
            continue
        outside(status, path)
        deleted, doc = status.startswith("D"), path.endswith(".md")
        new = is_new(status, path)
        if new and not deleted and not doc:  # every new file gets both scans
            scan.append(path)
            code.append(path)
        if not TEST.search(path):
            if not deleted and not doc and path not in code:
                code.append(path)
            continue
        if not deleted and path not in scan:
            scan.append(path)
        if not new and path not in allow:
            bad("fix", f"existing test changed or deleted: {path}")
    for path in sorted(allow & changed.keys()):
        retire = scope.granted_retire.get(path, set())
        gone = [{"file": path, "block": b, "remove": True} for b in retire]
        for why in _add_only(
            repo, mb, path, [*scope.test_changes, *gone],
            path in scope.granted, path in scope.granted_delete,
        ):  # fmt: skip
            bad("fix", f"add-only gate: {why}")
        was, now = _show(repo, mb, path), _show(repo, "HEAD", path)
        if scope.granted.get(path) and was is not None and now is not None:
            for why in _granted_edit(was, now, path, scope.granted[path], retire):
                bad("fix", f"granted test edit: {why}")
    added = _added(repo, base, scan, moves)
    for pat in SKIPS:
        if pat in added:
            bad("fix", f"added line contains {pat}")
    if XIT.search(added):
        bad("fix", "added line contains xit(")
    for path in code:  # one file at a time: a fix round is granted the file the line names
        sup = _added(repo, base, [path], moves)
        for pat in SUPPRESSIONS:
            if pat in sup:
                bad("fix", f"added lint suppression {pat} in {path}")
    return out


def _plan_block(text: str | None) -> Any:
    m = BLOCK.search(text or "")
    try:
        return json.loads(m.group(1)) if m else None
    except ValueError:
        return None


def delta_same(then: str | None, now: str | None) -> bool:
    """delta.md may differ from the approved text only by addendum lines appended to the final
    `## Addenda (decided during the run)` section; every other line is unchanged."""
    if then == now:
        return True
    if then is None or now is None:
        return False

    def cut(t: str) -> tuple[str, list[str] | None]:
        m = ADDENDA.search(t)
        return (t[: m.start()], t[m.end() :].splitlines()) if m else (t, None)

    (hm, am), (hn, an) = cut(then), cut(now)
    if am is None:  # the first addendum: the text before the new section is the approved text
        return an is not None and hm.rstrip("\n") == hn.rstrip("\n")
    return an is not None and hm == hn and an[: len(am)] == am


def _tracker_dir(repo: Path) -> str | None:
    """The folder a file-based tracker (beans, beads) writes its issues into, as git names it."""
    cfg = load_tracker_config(repo)
    if cfg.type not in ("beans", "beads"):
        return None
    return f"{PurePosixPath(cfg.path or '.') / f'.{cfg.type}'}/"


def _engine_write(repo: Path, mb: str, path: str, scope: Scope) -> bool:
    """True for a path the engine itself writes in a milestone scope (see the module doc)."""
    slug, ref = scope.change, scope.approved
    if not slug:
        return False
    folder = f"changes/{slug}/"
    rest = path.removeprefix(folder) if path.startswith(folder) else None
    if rest is not None:
        if rest.startswith("evidence/") or ("/" not in rest and any(
            fnmatchcase(rest, g) for g in RUN_FILES
        )):  # fmt: skip
            return True
        if ref and rest == "plan.md":  # only below the block: the block is the approved one
            then = _plan_block(_show(repo, ref, path))
            return then is not None and then == _plan_block(_show(repo, "HEAD", path))
        if ref and rest == "delta.md":
            return delta_same(_show(repo, ref, path), _show(repo, "HEAD", path))
    if ref and path.startswith("specs/"):
        return spec_patch.check(str(repo), mb, f"{ref}:{folder}delta.md", path)
    return path in scope.arch and is_architecture_path(path)


def _synced(repo: Path, mb: str, paths: list[str]) -> set[str]:
    """Paths that came in by a base sync (main or the integration tip merged into the checkout):
    HEAD holds what the merged-in side holds there, or what git's own merge of that side into the
    milestone's base holds (both changed the file apart from the milestone), so they are not the
    builder's change. A task's `factory-merge:` is not a sync; a conflict resolved to new content
    is the builder's."""
    log = _git(repo, "log", "--merges", "--format=%P%x09%s", f"{mb}..HEAD").stdout
    refs = [
        parent
        for ln in log.splitlines()
        for parents, _, subject in [ln.partition("\t")]
        if merged_task(subject) is None
        for parent in parents.split()[1:]
    ]
    for tip in list(refs):  # the merged tree comes first in the output, conflicts or not
        refs += _git(repo, "merge-tree", "--write-tree", mb, tip).stdout.split()[:1]
    return {p for p in paths if any(_blob(repo, "HEAD", p) == _blob(repo, r, p) for r in refs)}


def _blob(repo: Path, ref: str, path: str) -> str:
    return _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}:{path}").stdout.strip() or "gone"


def _renames(repo: Path, base: str) -> dict[str, str]:
    """new path -> old path for every rename git detects in `base...HEAD`."""
    out = _git(repo, "diff", "--find-renames", "--name-status", f"{base}...HEAD").stdout
    rows = [ln.split("\t") for ln in out.splitlines() if ln.startswith("R")]
    return {r[2]: r[1] for r in rows if len(r) == 3}


def _added(repo: Path, base: str, paths: list[str], moves: dict[str, str]) -> str:
    if not paths:
        return ""
    # the pathspec holds a moved file's source too, or git cannot pair the rename and the whole
    # file reads as added
    paths = [*paths, *(moves[p] for p in paths if p in moves)]
    patch = _git(repo, "diff", "--find-renames", "-U0", f"{base}...HEAD", "--", *paths).stdout
    lines = patch.splitlines()
    return "\n".join(ln for ln in lines if ln.startswith("+") and not ln.startswith("+++"))


def _scripts(repo: Path, ref: str, path: str) -> Any:
    text = _show(repo, ref, path)
    if text is None:
        return None  # a package.json the base lacks has no test command to weaken (18)
    try:
        return json.loads(text).get("scripts")
    except (ValueError, AttributeError):
        return "unparseable"


def _baseline(
    repo: Path, mb: str, path: str, status: str, declared: dict[str, str],
    changed: dict[str, str], moves: dict[str, str], bad: Any,
) -> None:  # fmt: skip
    """A path-only rename (a declared baseline deleted and a file with the same blob added, or the
    reverse) is fine; else it may change only when no entry gets worse."""

    def blob(ref: str, p: str) -> str:
        return _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}:{p}").stdout.strip()

    for p, s in changed.items():
        if status.startswith("D") and s.startswith("A") and blob("HEAD", p) == blob(mb, path):
            return
        if status.startswith("A") and s.startswith("D") and p in declared:
            if blob(mb, p) == blob("HEAD", path):
                return
    direction = declared[path]
    if status.startswith("D"):
        bad("owner", f"declared baseline deleted: {path}", path)
        return
    old, new = _show(repo, mb, path), _show(repo, "HEAD", path)
    lower = direction == "lower-is-better"
    try:
        why = (
            "was added or deleted"
            if old is None or new is None
            else _worse(*_apply_moves(json.loads(old), json.loads(new), moves, lower), lower)
        )
    except ValueError:
        why = "is not valid JSON"
    if why:
        bad("owner", f"declared baseline got worse: {path} {why}", path)


def _add_only(
    repo: Path, mb: str, path: str, changes: list[dict[str, Any]], granted: bool = False,
    delete_ok: bool = False,
) -> list[str]:  # fmt: skip
    """An existing test file the task may edit may only grow: block counts never drop."""
    old, new = _show(repo, mb, path), _show(repo, "HEAD", path)
    if old is None or _blob(repo, "HEAD", path) == _blob(repo, mb, path):
        return []  # a new file has nothing to keep, an untouched one nothing to verify
    ext = path.rsplit(".", 1)[-1]
    py = ext == "py"
    mine = [e for e in changes if e.get("file") == path]
    if new is None:
        if delete_ok:  # a grant for the whole file: the issue or delta sentence is on the ledger
            return []
        if not any(e.get("deleteFile") is True and e.get("removed") for e in mine):
            return [f"{path}: the file is deleted"]
        listed = {" ".join(str(x).split()) for e in mine for x in e.get("removed") or []}
        gone = sorted(n for n in _blocks(old, py) if n not in listed)
        what = f"the deleted file has test blocks no `removed` entry names: {', '.join(gone[:5])}"
        return [f"{path}: {what}"] if gone else []
    if ext == "json":
        try:
            return (
                []
                if _kept(json.loads(old), json.loads(new))
                else [f"{path}: a JSON fixture may only gain keys and list items"]
            )
        except ValueError:
            return [f"{path}: a JSON fixture may only gain keys and list items"]
    if not py and ext not in JS_EXT:  # a grant lets it through; publish never auto-merges it
        return [] if granted else [f"{path}: unsupported file type, cannot verify"]
    ob, nb = _blocks(old, py), _blocks(new, py)
    ren = {
        " ".join(e["block"].split()): " ".join(e["to"].split())
        for e in mine
        if isinstance(e.get("block"), str) and isinstance(e.get("to"), str) and "remove" not in e
    }
    rem = {
        " ".join(e["block"].split())
        for e in mine
        if isinstance(e.get("block"), str) and e.get("remove") is True and "to" not in e
    }
    errs = []
    for name, n in ob.items():
        target = ren.get(name, name)
        if target != name and target in ob:
            errs.append(f"{path}: block {name}: rename target {target} already exists")
        elif target not in nb:
            if name not in rem or name in ren:
                errs.append(f"{path}: block {name}: test block removed or renamed")
        elif nb[target] < n:
            errs.append(f"{path}: block {name}: block count dropped from {n} to {nb[target]}")
    return errs
