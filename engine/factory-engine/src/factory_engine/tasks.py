"""The task lifecycle of one milestone checkout: target, runnable, start, finish, attempt, drop.

The native form of the 1.x task commands of the same names. A run's facts live where
1.x kept them, so a run adopted from 1.x continues: the ledger ref, one task branch
and worktree per task (`.worktrees/<slug>-<M>-<T>`, merged as `factory-merge: <name>`), and
`<checkout>/.factory/state/<M>.json` (`target`, `checked`, `tasks`, `setup`).

`finish` returns the refusal text a builder is told, typed: `kind` is `accepted`, `nochange`,
`refused` (the builder repairs it) or `owner` (a protected path: only the owner approves it).
Hand-back tests run in the calling thread, one command after the other. Shortcut: a failing
command is a refusal (1.x also compared its failures with the base's); the milestone's suites and
gate still compare candidate and base, so a red base cannot ship.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol

import yaml

from factory_engine import integrity, ledger, leftovers
from factory_engine.basetip import cut_ref, is_sha
from factory_engine.integrity import MERGE_PREFIX, merge_subjects
from factory_engine.node_pin import missing, node_env
from factory_engine.plancheck import _glob_re as glob_re
from factory_engine.plancheck import read_plan_block
from factory_engine.settings import settings_file
from factory_engine.stepkit.app import is_rewrite, recorded_dirt, restore_recorded_dirt
from factory_engine.stepkit.checks import credited, known_red, spec_ids
from factory_engine.stepkit.receipts import KEPT, SETTLED, merged, outcome, waived
from factory_engine.stepkit.standing import already_holds

SETTLES = "Settles"  # the trailer of a task merge: the tasks it settled
SESSION = "all"  # the light path's one builder session builds every task of the milestone here
# Retries allowed after a failed pass, per kind; the first failure past the number is spent.
RETRIES = {
    "builder": 3, "ux": 3, "gap": 5, "flaky": 1, "preflight": 1, "setup": 1,
    "conflict": 1, "release_fix": 2, "hidden": 12, "proof": 6,
}  # fmt: skip
TIMEOUT = 900  # one setup or hand-back command
ROUND = re.compile(r"(M\d+[a-z]?)-gap(\d*)")
REPAIR = re.compile(r"M\d+[a-z]?-repair\d+")
# the checkout lacks what the plan's setup installs: not a result of the code
ENV_FAIL = re.compile(
    r"MODULE_NOT_FOUND|Cannot find module|ModuleNotFoundError|command not found"
    r"|(?:ENOENT|No such file or directory)[^\n]*node_modules|error while loading shared libraries",
    re.I,
)
# the tool found no project in the checkout (it does not exist there yet): group name = the
# manifest it would need at the checkout root
NO_PROJECT = re.compile(
    r"(?P<package_json>ERR_PNPM_NO_IMPORTER_MANIFEST_FOUND|ENOENT[^\n]*package\.json"
    r"|No package\.json (?:was )?found|Could not read package\.json)"
    r"|(?P<Cargo_toml>could not find `Cargo\.toml`)"
    r"|(?P<go_mod>go\.mod file not found)",
    re.I,
)


MISSING = re.compile(r"Cannot find module ['\"]([^'\"\n]+)['\"]")


def env_failure(rx: re.Pattern[str], text: str, wt: Path) -> bool:
    """True when `text` says the checkout lacks what setup installs. A file missing outside the
    checkout (a test's own temp folder) is no install's work: that is the test's failure."""
    missing = MISSING.findall(text)
    homes = (str(wt), str(wt.resolve()))
    if missing and all(
        m.startswith("/") and "node_modules" not in m and not m.startswith(homes) for m in missing
    ):
        text = MISSING.sub("", text).replace("MODULE_NOT_FOUND", "")
    return bool(rx.search(text))


def no_project(text: str, wt: Path) -> bool:
    """True when `text` says the tool found no project and `wt` really has no manifest at its
    root (a task that deleted or never added it is judged by the code, not skipped)."""
    m = NO_PROJECT.search(text)
    return bool(m) and any(
        v and not (wt / k.replace("_", ".")).exists() for k, v in m.groupdict().items()
    )


TEST_FILE = re.compile(
    r"(?:\.(?:test|spec)\.[^/]+|(?:^|/)test_[^/]+\.py|_test\.(?:py|go)"
    r"|(?:^|/)(?:tests?|__tests__)/[^/]+)$"
)
MANIFESTS = {
    "package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lockb", "uv.lock",
    "poetry.lock", "pyproject.toml", "requirements.txt", "Gemfile.lock", "go.sum", "Cargo.lock",
    "composer.lock",
}  # fmt: skip
_LOCKS: dict[str, threading.RLock] = {}


OWNER_PATHS = (
    "OWNER PATHS "  # the last line of an `owner` finish: [{path, why}], for the owner item
)


def owner_note(res: integrity.Result) -> str:
    """The owner violations of a refused pass as one machine line, last in the text so the
    build step's tail keeps it."""
    return "\n" + OWNER_PATHS + json.dumps([{"path": v.path, "why": v.why} for v in res.owner])


@dataclass
class Out:
    """One command's answer. `kind` (finish): accepted | nochange | blocked | refused | owner |
    waiting | pending | unavailable (the tests ran out of time: no result, the task stays open);
    (start): started | merged | conflict (it cannot take the milestone head)."""

    ok: bool
    text: str = ""
    kind: str = ""
    path: Path | None = None  # start: the task worktree
    reqs: list[str] = field(default_factory=list)  # start: what each covered requirement needs
    n: int = 0  # attempt: the number of this failure
    spent: bool = False  # attempt: the retries are used up
    dirty: bool = False  # finish: refused for uncommitted work, so HEAD is not what the builder ran
    waiting: dict[str, str] = field(default_factory=dict)  # finish: task -> what a person must do

    def tail(self, n: int = 3) -> str:
        return "\n".join(self.text.splitlines()[-n:])


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, errors="replace"
    )


def _out(cwd: Path, *args: str) -> str | None:
    p = _git(cwd, *args)
    return p.stdout.strip() if p.returncode == 0 else None


def _changed(cwd: Path, a: str, b: str) -> list[str]:
    """The paths that differ between `a` and `b` (three-dot: since their merge base)."""
    names = _out(cwd, "diff", "--name-only", f"{a}...{b}") or ""
    return [f for f in names.splitlines() if f]


def items(recs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The `open` records no `resolve` has closed yet."""
    closed = {r.get("id") for r in recs if r.get("t") == "resolve"}
    gone = ledger.pruned(recs)
    return [
        r
        for r in recs
        if r.get("t") == "open" and r.get("id") not in closed and r.get("n") not in gone
    ]


def since_retry(recs: list[dict[str, Any]], ms: str) -> list[dict[str, Any]]:
    """The records after the owner's latest retry of milestone `ms`: attempts before it no longer
    count, so a retry buys a fresh fix budget."""
    marks = [i for i, r in enumerate(recs) if r.get("t") == "retry" and r.get("M") == ms]
    return recs[marks[-1] + 1 :] if marks else recs


def next_round(recs: list[dict[str, Any]], ms: str) -> int:
    """The next repair round of a milestone: one past the highest `<M>-gap<n>` the ledger knows
    (`<M>-gap` is round 1), whatever kind of failure made the earlier rounds (defect 37)."""
    seen = [
        int(m[2] or 1) for r in recs if (m := ROUND.fullmatch(str(r.get("T") or ""))) and m[1] == ms
    ]
    return max(seen, default=0) + 1


def same_visit(row: Mapping[str, Any] | None, by: list[Any], since: int) -> bool:
    """`row` was written by the visit `by` ([run, step, number]) before the engine was stopped in
    it: `since` is the first of the visits in a row it was stopped in (`StepCall.since`)."""
    was = (row or {}).get("by")
    return bool(since and was and was[:2] == by[:2] and was[2] >= since)


def mark_retry(tasks: Any, ms: Any, said: Any) -> None:
    """The owner's retry on record, once for each decision (`said` names it): a visit that starts
    over after a stop finds it there."""
    known = said if isinstance(said, str) else ""
    if known and any(r.get("t") == "retry" and r.get("M") == ms and r.get("id") == known
                     for r in tasks.records()):  # fmt: skip
        return
    tasks.add({"t": "retry", "M": ms, **({"id": known} if known else {})})


def open_round(recs: list[dict[str, Any]], ms: str) -> str | None:
    """The milestone's newest repair round when it began and never ended: the engine was stopped in
    it, so its branch may hold work nothing has judged. `builder_fix` marks both (`round`); for a
    round of an engine before 2.25.19 the sign is that only its file grants are on record."""
    if (n := next_round(recs, ms) - 1) < 1:
        return None
    mine = [r for r in recs if r.get("M") == ms and (m := ROUND.fullmatch(str(r.get("T") or "")))
            and int(m[2] or 1) == n]  # fmt: skip
    marks = [r["state"] for r in mine if r.get("t") == "round"]
    stopped = marks[-1] != "ended" if marks else all(
        r.get("t") == "grant" and r.get("kind") == "gap" for r in mine
    )  # fmt: skip
    return str(mine[-1]["T"]) if stopped else None


def grant_files(
    recs: list[dict[str, Any]], ms: str, kind: str, task: str | None = None
) -> list[str]:
    """The files the ledger granted milestone `ms`: a `grant` of this kind (a repair round's own
    files, a docs-only architecture visit, an owner-approved protected path) or a 1.x `widen`;
    `task` limits it to one round's grant."""
    out: list[str] = []
    for r in recs:
        if r.get("M") != ms or r.get("t") not in ("grant", "widen"):
            continue
        what = "widen" if r["t"] == "widen" else r.get("kind")
        if what == kind and (task is None or r.get("T") in (None, task)):
            out += [f for f in r.get("files") or [] if f not in out]
    return out


def granted_blocks(recs: list[dict[str, Any]], ms: str) -> dict[str, set[str]]:
    """Test file -> every block the milestone's `test` grants name (none: a file the checker
    cannot read, or a whole-file removal)."""
    out: dict[str, set[str]] = {}
    for r in recs:
        if r.get("t") == "grant" and r.get("kind") == "test" and r.get("M") == ms:
            for f in r.get("files") or []:
                out.setdefault(f, set()).update(b for b in [r.get("block")] if b)
    return out


def granted_deletes(recs: list[dict[str, Any]], ms: str) -> list[str]:
    """Test files a `test` grant of the milestone lets the builder delete whole."""
    return [
        f
        for r in recs
        if r.get("t") == "grant"
        and r.get("kind") == "test"
        and r.get("M") == ms
        and r.get("delete")
        for f in r.get("files") or []
    ]


def granted_retires(recs: list[dict[str, Any]], ms: str) -> dict[str, set[str]]:
    """Test file -> the blocks a `test` grant of the milestone lets the builder remove whole."""
    return granted_blocks([r for r in recs if r.get("retire")], ms)


# the builder's request, left untracked in its worktree
TEST_EDIT_REQUEST = ".factory-test-edit.json"


AMBIGUOUS = "test edit ambiguous: "  # the refusal prefix finish parks for the owner


ENGINE_ERROR = "engine error:"  # a finish no builder can change: the build parks
NOT_A_SENTENCE = "is not a sentence of the issue or delta"


def exclude_request(wt: Path) -> None:
    """Keep the request file out of every `git add` in the worktree (shared info/exclude)."""
    ex = Path(_out(wt, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude") or "")
    if ex.name and TEST_EDIT_REQUEST not in (ex.read_text() if ex.is_file() else ""):
        ex.parent.mkdir(parents=True, exist_ok=True)
        with ex.open("a") as f:
            f.write(f"{TEST_EDIT_REQUEST}\n")


def _read_request(wt: Path) -> Any:
    """The builder's request file. A grant deletes it (`_done`, so it never rides into a commit);
    a refusal keeps it, so the builder amends the one item the refusal names."""
    file = wt / TEST_EDIT_REQUEST
    if not file.is_file():
        return None
    try:
        ask = json.loads(file.read_text())
    except ValueError:
        ask = None
    return ask if isinstance(ask, dict) else {}


def _done(wt: Path) -> None:
    (wt / TEST_EDIT_REQUEST).unlink(missing_ok=True)


def owner_named(recs: list[dict[str, Any]]) -> dict[str, str]:
    """File -> the open owner finding (`factory finding`) naming it: the owner's own instruction,
    so a test edit there needs no issue sentence. Read from the ledger's `owner-finding` rows,
    whose text is `findings.format_finding`."""
    from factory_engine.stepkit import receipts
    from factory_engine.stepkit.findings import FIX_TOUCHES

    still = set(receipts.owner_open(recs))
    out: dict[str, str] = {}
    for r in recs:
        if r.get("t") != "owner-finding" or r.get("id") not in still:
            continue
        text = str(r.get("finding") or "")
        head = text.split(maxsplit=2)
        files = [re.sub(r":\d+$", "", head[1])] if len(head) > 1 else []
        files += [p for group in FIX_TOUCHES.findall(text) for p in group.split(", ")]
        out.update({f: text for f in files})
    return out


def _check_request(
    wt: Path, issue: str, base: str, ask: dict[str, Any], recs: list[dict[str, Any]], ms: str,
    many: bool = False, target: str | None = None,
) -> tuple[str | None, str, str]:  # fmt: skip
    from factory_engine.stepkit.native import issue_sentence  # native imports this module

    test, quote, block = ask.get("test"), ask.get("quote"), ask.get("block")
    if not isinstance(test, str) or not isinstance(quote, str):
        return (
            None,
            "test edit request: name one test file (`test`), an issue `quote`, a `block`",
            "",
        )
    ext = test.rsplit(".", 1)[-1]
    gone = ask.get("delete") is True  # the whole file pins the old behaviour: it goes
    parsed = not gone and (ext == "py" or ext in integrity.JS_EXT)  # else owner sample
    if parsed and not isinstance(block, str):
        return None, "test edit request: name the one test `block` the issue changes", ""
    named = owner_named(recs)
    removes = gone or ask.get("retire") is True  # a finding asks for a fix, not a removal
    sentence = (not removes and named.get(test)) or issue_sentence(issue, quote)
    if not sentence and many:  # a redesign quotes the clause that changes: verbatim, 4+ words
        from factory_engine.stepkit.native import _bare

        if len(_bare(quote).split()) >= 4 and _bare(quote) in _bare(" ".join(issue.split())):
            sentence = " ".join(quote.split())
    if not sentence:
        return (
            None,
            f"test edit refused: the quote for {test} {NOT_A_SENTENCE}"
            + (" (copy it verbatim, at least 4 words)" if many else "")
            + ". If no sentence of the issue or delta states the new behaviour, the test is right"
            ": change the code back instead of the test",
            "",
        )
    # the target too: a test the milestone itself removed may be restored and edited
    refs = [base, *([target] if target else [])]
    if not integrity.TEST.search(test) or all(
        _git(wt, "cat-file", "-e", f"{r}:{test}").returncode for r in refs
    ):
        return None, f"test edit refused: {test} is not an existing test file", ""
    others = any(f != test for f in grant_files(recs, ms, "test"))
    if not many and test not in named and others:
        return None, "test edit refused: this milestone already edits another test (one only)", ""
    if not parsed:
        return test, sentence, ""
    block = " ".join(str(block).split())
    n = 0
    for ref in refs:  # the first that holds the block at all decides
        old = _out(wt, "show", f"{ref}:{test}") or ""
        if n := integrity._blocks(old, test.endswith(".py"))[block]:
            break
    if n != 1:
        why = (
            f"{test} has {n} test blocks named {block!r}, so no one block is the one to edit"
            if n
            else f"{test} has no test block named {block!r}, neither at the "
            "milestone's head nor at its target, so there is nothing to edit"
        )
        return None, f"{AMBIGUOUS}{why}", ""
    return test, sentence, block


def test_edit_grant(
    wt: Path, issue: str, base: str, recs: list[dict[str, Any]], ms: str, target: str | None = None
) -> tuple[str | None, str, str]:
    """A builder's request to edit ONE existing test because the issue changes what it pins:
    `{"test": <path>, "quote": <an issue sentence>, "block": <the one test block that pins it>}`
    in `TEST_EDIT_REQUEST`. (path, why, block) when code grants it, (None, refusal, "") when not,
    (None, "", "") with no request. The quote must be a whole line or sentence of the issue; the
    test must be a test file that exists at `base` or `target`; a milestone grants one test only. A
    test an open owner finding names needs neither the quote nor that limit (`owner_named`). A
    block name that is not exactly one block of the file (at `base`, or at `target` when `base`
    has none) is ambiguous (`AMBIGUOUS`): the owner decides."""
    ask = _read_request(wt)
    if ask is None:
        return None, "", ""
    got = _check_request(wt, issue, base, ask, recs, ms, target=target)
    if got[0]:
        _done(wt)
    return got


def test_edit_grants(
    wt: Path, issue: str, base: str, recs: list[dict[str, Any]], ms: str, target: str | None = None
) -> tuple[list[tuple[str, str, str, bool, bool]], str]:
    """`test_edit_grant` for a change that retires many tests: `{"tests": [{test, quote, block},
    ...]}`, each item checked like a single request (a quote from the issue or the approved delta,
    an existing test file, one unambiguous block) and a whole-file removal as `"delete": true`
    instead of a `block`, the removal of one block of removed code as `"retire": true` beside its
    `block`. ([(path, why, block, delete, retire)], "") when all are granted, ([], refusal)
    when any is refused (nothing is granted), ([], "") with no request. A request without `tests`
    is the single form, still one test per milestone. Every grant lands in the ledger with its
    sentence, and the PR is sampled by the owner, so the changed tests are reported and reviewed."""
    ask = _read_request(wt)
    if ask is None:
        return [], ""
    items = ask.get("tests")
    if not isinstance(items, list) or not items:
        path, why, block = _check_request(wt, issue, base, ask, recs, ms, target=target)
        if path:
            _done(wt)
        flags = ask.get("delete") is True, ask.get("retire") is True
        return ([(path, why, block, *flags)], "") if path else ([], why)
    out: list[tuple[str, str, str, bool, bool]] = []
    for item in items:
        got = _check_request(
            wt, issue, base, item if isinstance(item, dict) else {}, recs, ms, True, target
        )
        if not got[0]:
            return [], got[1]
        out.append((*got, item.get("delete") is True, item.get("retire") is True))
    _done(wt)
    return out, ""


def ms_merged(recs: list[dict[str, Any]], ms: str) -> bool:
    """The milestone, or the release, is merged (into the tip, or its PR into base)."""
    return merged(recs, ms) or any(
        r.get("t") == "merged" and r.get("kind") == "release" for r in recs
    )


def milestone_scope(
    plan: Mapping[str, Any], m: Mapping[str, Any], recs: list[dict[str, Any]], target: str | None,
    approved: str | None = None, slug: str | None = None,
) -> integrity.Scope:  # fmt: skip
    """What the whole milestone's merged work may change: every task's files, every repair round's
    grant, the architecture visit's and the owner's. Rounds may add a test anywhere and touch
    `mayTouch` (the gate's integrity, not `finish`'s). Dropped from 1.x: the check that each
    implementation file's blob sits in a commit `finish` merged."""
    ms = str(m.get("id"))
    tasks = list(m.get("tasks") or [])
    rounds = [*grant_files(recs, ms, "gap"), *grant_files(recs, ms, "widen")]
    allow = [f for t in tasks for f in t.get("allowTestEdits") or []]
    allow += grant_files(recs, ms, "test")  # the one test the issue's own sentence changes
    return integrity.Scope(
        files=[*(f for t in tasks for f in t.get("files") or []), *rounds],
        label=f"milestone {ms}",
        repair=any(
            r.get("t") == "grant" and r.get("kind") == "gap" and r.get("M") == ms for r in recs
        ),
        grants=[*grant_files(recs, ms, "arch"), *grant_files(recs, ms, "widen")],
        may_touch=list(m.get("mayTouch") or []),
        allow_test_edits=allow,
        granted=granted_blocks(recs, ms),
        granted_delete=granted_deletes(recs, ms),
        granted_retire=granted_retires(recs, ms),
        test_changes=[
            e
            for t in tasks
            for e in t.get("testChanges") or []
            if isinstance(e, dict) and e.get("file") in allow
        ],  # fmt: skip
        protected=[g for g in plan.get("protected") or [] if isinstance(g, str)],
        owner_ok=grant_files(recs, ms, "owner"),
        baselines={k: str(v) for k, v in (plan.get("baselines") or {}).items()},
        target=target,
        approved=approved,
        change=slug,
        arch=grant_files(recs, ms, "arch"),
        before=approved,
    )


def _base_tips(repo: Path, slug: str, integration: Any, base: str) -> list[str]:
    """The commits whose content is not a milestone's own: the run's integration or cut ref, and
    without an integration branch origin's base, fetched first (a fetch also puts back a tracking
    ref that was moved by hand; an origin that does not answer adds nothing)."""
    refs = [f"refs/factory/{slug}/{'integration' if integration else 'cut'}"]
    if not integration and not is_sha(base):
        ref = cut_ref(base)
        if not _git(repo, "fetch", "-q", "origin", f"+refs/heads/{base}:{ref}").returncode:
            refs.append(ref)
    shas = [_out(repo, "rev-parse", "--verify", "--quiet", f"{r}^{{commit}}") for r in refs]
    return [s for s in shas if s]


def _untouched(repo: Path, target: str, tip: str) -> bool:
    """HEAD is a plain commit of `tip`'s own line: no task was merged since `target`."""
    head = _out(repo, "rev-parse", "HEAD")
    line = (_out(repo, "rev-list", "--first-parent", f"{target}..{tip}") or "").split()
    said = (_out(repo, "log", "--format=%s", f"{target}..HEAD") or "").splitlines()
    return head in line and all(integrity.merged_task(s) is None for s in said)


def repin(
    repo: Path, slug: str, integration: Any, base: str, target: str, tips: list[str] | None = None
) -> str:
    """The base the milestone's own work is measured from. A target recorded before the run's merge
    cut existed is the bare base, and one recorded before the integration tip or origin's base
    moved is the old tip: once HEAD took the newer one (refresh, a retry, a conflict a builder
    settled, a builder that merged it), what arrived through it is not the milestone's. The
    merge-base of HEAD and a tip is the newest of that tip HEAD holds; it is the target while it
    descends from the recorded one. The gate, the fix step, `finish` and the integrity check share
    this, so they agree on when the base moved. `tips` replaces the run's refs, for a caller that
    must not trust them (`own_base`)."""
    for sha in _base_tips(repo, slug, integration, base) if tips is None else tips:
        if sha == target:
            continue
        if _git(repo, "merge-base", "--is-ancestor", "HEAD", sha).returncode == 0 and (
            integration or not _untouched(repo, target, sha)
        ):
            continue  # HEAD is itself in the tip: this milestone is integrated, nothing to re-pin
        held = _out(repo, "merge-base", "HEAD", sha)
        if (
            held
            and held != target
            and _git(repo, "merge-base", "--is-ancestor", target, held).returncode == 0
        ):
            target = held
    return target


def revision(repo: Path, recs: list[dict[str, Any]], approved: str) -> str:
    """The newest `decide` revision that descends from the approved commit and is under HEAD."""
    for r in reversed(recs):
        sha = r.get("revisionSha") if r.get("t") == "decide" else None
        if (
            sha
            and _git(repo, "merge-base", "--is-ancestor", approved, sha).returncode == 0
            and _git(repo, "merge-base", "--is-ancestor", sha, "HEAD").returncode == 0
        ):
            return str(sha)
    return approved


def _runnable(file: Path) -> bool:
    """A changed test file a runner can be given: it exists and is no picture or other binary
    (git's own rule: a NUL byte near the start)."""
    if not file.is_file():
        return False
    with file.open("rb") as f:
        return b"\0" not in f.read(8000)


def nearby_tests(wt: Path, changed: list[str]) -> list[str]:
    """Test files for the changed files, for stacks with no related-tests tool: the changed tests
    themselves plus every tracked test whose name contains a changed source file's stem.
    Shortcut: stems under 3 characters are skipped; a long shared stem over-selects, never
    under-selects. Go tests become their package directory."""
    tracked = [f for f in (_out(wt, "ls-files") or "").splitlines() if TEST_FILE.search(f)]
    picked = {f for f in changed if TEST_FILE.search(f) and _runnable(wt / f)}
    for f in changed:
        stem = Path(f).stem.split(".")[0]
        if not TEST_FILE.search(f) and len(stem) >= 3 and (wt / f).exists():
            picked |= {t for t in tracked if stem in Path(t).name}

    def pkg(t: str) -> str:
        return "./" + (str(Path(t).parent) if str(Path(t).parent) != "." else "")

    return sorted({pkg(t) if t.endswith("_test.go") else t for t in picked})


def derive_unit(related: Any) -> str | None:
    """The file runner a plan with only `tests.related` implies: `... vitest related <flags>
    {files}` -> `... vitest run <flags> {tests}`, `... jest <flags> --findRelatedTests {files}`
    -> `... jest <flags> {tests}`. Any other command derives nothing."""
    if not isinstance(related, str):
        return None
    if m := re.fullmatch(r"(.*\bvitest) related (.*) \{files\}", related):
        return re.sub(r" --run(?= )", "", f"{m[1]} run {m[2]} {{tests}}")
    if m := re.fullmatch(r"(.*\bjest\b.*?) --findRelatedTests \{files\}", related):
        return f"{m[1]} {{tests}}"
    return None


def hand_back_cmds(
    tests: Mapping[str, Any], wt: Path, changed: list[str], planned: set[str] | None = None
) -> list[str]:
    """What `finish` runs: with a `tests.unit` file runner the task's own changed tests and the
    nearby tests of each changed source, `tests.related` only on sources with none; without one
    `related` on the changed files; plus every trigger whose glob matches. Each command once.
    A trigger that names a file a plan task writes and that is not in the checkout yet waits for
    that task (nymphes M1: the M13 visual spec blocked the first UI task)."""

    def q(fs: list[str]) -> str:
        return " ".join(shlex.quote(f) for f in fs)

    cmds: list[str] = []
    unit = tests.get("unit") or derive_unit(tests.get("related"))
    if changed and unit:
        found = set(nearby_tests(wt, [f for f in changed if TEST_FILE.search(f)]))
        bare: list[str] = []
        for f in changed:
            if TEST_FILE.search(f):
                continue
            hit = nearby_tests(wt, [f])
            found |= set(hit)
            if not hit and (wt / f).exists():
                bare.append(f)
        if found:
            cmds.append(unit.replace("{tests}", q(sorted(found))))
        if bare and tests.get("related"):
            cmds.append(tests["related"].replace("{files}", q(bare)))
    elif changed and tests.get("related"):
        cmds.append(tests["related"].replace("{files}", q(changed)))
    for t in tests.get("triggers", []):
        res = [glob_re(g) for g in t["paths"]]
        unwritten = [
            w for w in shlex.split(t["run"]) if w in (planned or ()) and not (wt / w).exists()
        ]
        if (
            any(r.fullmatch(f) for r in res for f in changed)
            and t["run"] not in cmds
            and not unwritten
        ):
            cmds.append(t["run"])
    return cmds


FAIL_LINE = re.compile(r"FAIL|\u2717|\u00d7|\u276f|\bnot ok\b|Error", re.I)
PATH_WORD = re.compile(r"[\w@.\-/]+")


def failing_tests(text: str, wt: Path) -> tuple[set[str], set[str]]:
    """(test files, other paths) named on the failing lines of a test run's output; a passing
    line (`PASS`, a check mark) names nothing. Shortcut: lines are read by their words, so a
    runner that prints failures without any of them defers nothing; sharpen per runner."""
    tests: set[str] = set()
    other: set[str] = set()
    for ln in text.replace(f"{wt}/", "").splitlines():
        if not FAIL_LINE.search(ln) or re.match(r"\s*(?:PASS|\u2713|\u2714)", ln):
            continue
        for w in PATH_WORD.findall(ln):
            (tests if TEST_FILE.search(w) else other).add(w.strip(".").removeprefix("./"))
    return tests, other


def deferred(recs: list[dict[str, Any]], ms: str | None = None) -> list[dict[str, Any]]:
    """The `deferred` records: a task's hand-back failed only in another task's test."""
    return [r for r in recs if r.get("t") == "deferred" and (ms is None or r.get("M") == ms)]


def waits_for(said: Any, order: list[str]) -> dict[str, str]:
    """The tasks of `order` the builder's result reports as waiting for a person (`waiting`), each
    with its question on one line."""
    rows = said.get("waiting") if isinstance(said, Mapping) else None
    return {
        str(r["task"]): " ".join(str(r.get("question") or "").split())[:240]
        or "the builder named no question"
        for r in (rows if isinstance(rows, list) else [])
        if isinstance(r, dict) and r.get("task") in order
    }


def own_work(
    repo: Path, base: str, head: str, order: list[str], tasks: list[dict[str, Any]]
) -> set[str]:
    """The tasks of `order` with a change of their own between `base` and `head`: a commit that
    names the task in its `Factory-Task` trailer, or a changed file no other task of `tasks` lists.
    The only task there is owns whatever changed.
    shortcut: a tagged change that was taken back counts while its file still differs, compare
    contents if a builder ever does that."""
    changed = set(_changed(repo, base, head))
    if len(tasks) == 1:
        return set(order) if changed else set()
    own: set[str] = set()
    mark = "@@ Factory-Task: "
    form = f"{mark}%(trailers:key=Factory-Task,valueonly,separator=%x2C)"
    log = _out(repo, "log", "--no-merges", f"--format={form}", "--name-only", f"{base}..{head}")
    for entry in f"\n{log or ''}".split(f"\n{mark}")[1:]:
        named, _, files = entry.partition("\n")
        if changed & set(files.split("\n")):
            own |= set(re.split(r"[,\s]+", named))
    for f in changed:
        mine = [str(t["id"]) for t in tasks if integrity.in_files(f, t.get("files") or [])]
        own |= set(mine) if len(mine) == 1 else set()
    return own & set(order)


def never_built(
    repo: Path, recs: list[dict[str, Any]], milestones: list[dict[str, Any]]
) -> list[tuple[str, str]]:
    """`(milestone, task)` of each task an engine before 2.25.18 accepted with the merge of a
    session that held no change of its own, and whose requirement fails its latest verify. Both
    must hold: a task without a change whose requirements pass is delivered."""
    plan = {str(t["id"]): t for m in milestones for t in m.get("tasks") or []}
    result = {r.get("req"): r.get("result") for r in recs if r.get("t") == "verify"}
    gone = waived(recs)
    last = {(r.get("M"), r.get("T")): r for r in recs if r.get("t") == "accepted"}
    merges: dict[tuple[str, str, str], list[str]] = {}
    for r in last.values():  # a task built again since is judged by its own merge
        if r.get("T") in plan and r.get("merged"):
            key = (str(r.get("M")), str(r.get("builder")), str(r["merged"]))
            merges.setdefault(key, []).append(str(r["T"]))
    out = []
    for (ms, built, merge), ids in merges.items():
        base = _out(repo, "merge-base", f"{merge}^1", built) if len(ids) > 1 else None
        if not base:  # its own merge, or commits this clone does not hold
            continue
        own = own_work(repo, base, built, ids, [plan[t] for t in ids])
        out += [
            (ms, t) for t in ids
            if t not in own and outcome(recs, ms, t) == "accepted"
            and any(result.get(q) == "FAIL" for q in plan[t].get("covers") or [] if q not in gone)
        ]  # fmt: skip
    return out


DONE_STATUS = ("built", "done")  # what a builder's own result says when it finished the task


class TasksPort(Protocol):
    """What the native steps call: the real `Tasks`, or a fake in the step tests."""

    def records(self) -> list[dict[str, Any]]: ...

    def add(self, rec: dict[str, Any]) -> dict[str, Any]: ...

    def target(self, resume: bool = False) -> Out: ...

    def runnable(self) -> list[str]: ...

    def start(self, task: str) -> Out: ...

    def finish(self, task: str, said: Mapping[str, Any] | None = None) -> Out: ...

    def session_tasks(self) -> list[str]: ...

    def settle_merged(self) -> None: ...

    def finish_session(self, order: list[str], said: Mapping[str, Any] | None = None) -> Out: ...

    def attempt(
        self, kind: str, what: str = "", task: str | None = None, by: list[Any] | None = None,
        since: int = 0,
    ) -> Out: ...  # fmt: skip

    def grant(
        self, kind: str, files: list[str], why: str, task: str | None = None, block: str = ""
    ) -> None: ...

    def next_round(self) -> int: ...

    def set_milestone(self, milestone: dict[str, Any]) -> None: ...

    def drop(self, task: str) -> Out: ...

    def target_moved(self) -> bool: ...

    def integrity_now(self) -> integrity.Result: ...


def approved_block(cwd: Path, plan: Mapping[str, Any]) -> dict[str, Any]:
    """The plan block of the approved commit `plan["change"]` names; {} when it cannot be read."""
    info = dict(plan.get("change") or {})
    text = _out(cwd, "show", f"{info.get('approved')}:{info.get('planPath')}")
    try:
        return read_plan_block(text or "")
    except ValueError:
        return {}


class Tasks:
    """The task commands of one milestone, run in `cwd` (the milestone or release checkout)."""

    @classmethod
    def for_run(
        cls,
        cwd: Path,
        plan: Mapping[str, Any],
        ms: str,
        milestone: Mapping[str, Any] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> Tasks:
        """With the keys the engine plan does not carry (`tests`, `protected`, `baselines`, the
        base and integration branch) read from the approved plan commit."""
        return cls(cwd, {**approved_block(cwd, plan), **plan}, ms, milestone, env)

    def __init__(
        self,
        cwd: Path,
        plan: Mapping[str, Any],
        ms: str,
        milestone: Mapping[str, Any] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        info = dict(plan.get("change") or {})
        ship = dict(
            plan.get("shipping") or {k: plan[k] for k in ("base", "integration") if k in plan}
        )
        self.repo = Path(_out(cwd, "rev-parse", "--show-toplevel") or cwd)
        common = _out(self.repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
        self.root = Path(common).parent if common else self.repo  # the main checkout
        self.plan, self.ms = dict(plan), ms
        self.slug, self.approved = str(info.get("slug", "")), str(info.get("approved", ""))
        self.base, self.integration = str(ship.get("base") or "main"), ship.get("integration")
        self.milestones: list[dict[str, Any]] = list(plan.get("milestones") or [])
        self.m = dict(
            milestone or next((m for m in self.milestones if m.get("id") == ms), {"id": ms})
        )
        self.env = {**(env if env is not None else os.environ), "CI": "true"}
        self.lock = _LOCKS.setdefault(str(self.repo), threading.RLock())

    def set_milestone(self, milestone: dict[str, Any]) -> None:
        """The light path: the builder's change.md gave the milestone its requirements, files."""
        self.m = dict(milestone)
        self.milestones = [self.m if m.get("id") == self.ms else m for m in self.milestones]

    # -- facts
    @property
    def branch(self) -> str:
        return _out(self.repo, "branch", "--show-current") or ""

    def records(self) -> list[dict[str, Any]]:
        return ledger.read(self.repo, self.slug)

    def add(self, rec: dict[str, Any]) -> dict[str, Any]:
        return ledger.add(self.repo, self.slug, rec)

    def name(self, task: str) -> str:
        round_ = ROUND.fullmatch(task) or REPAIR.fullmatch(task)
        return f"{self.slug}-{task}" if round_ else f"{self.slug}-{self.ms}-{task}"

    def worktree(self, task: str) -> Path:
        return self.root / ".worktrees" / self.name(task)

    def task_plan(self, task: str) -> dict[str, Any] | None:
        return next((t for t in self.m.get("tasks", []) if t.get("id") == task), None)

    def valid(self, task: str) -> bool:
        round_ = ROUND.fullmatch(task) or REPAIR.fullmatch(task)
        return bool(
            task == SESSION or self.task_plan(task) or (round_ and task.startswith(self.ms + "-"))
        )

    def tip_ref(self) -> str:
        """What milestones are cut from and merged into: the local integration ref when there is an
        integration branch and the ref exists, else origin's target. A run without integration whose
        approved commit carries code has a merge cut of base and approved: that is its tip."""
        local = f"refs/factory/{self.slug}/integration"
        if self.integration and _out(self.repo, "rev-parse", "--verify", "--quiet", local):
            return local
        cut = f"refs/factory/{self.slug}/cut"
        if not self.integration and _out(self.repo, "rev-parse", "--verify", "--quiet", cut):
            return cut
        return f"refs/remotes/origin/{self.integration}" if self.integration else cut_ref(self.base)

    def target_ok(self, sha: str | None) -> bool:
        """The recorded target is a commit of the integration tip the checkout descends from."""
        if not sha or not re.fullmatch(r"[0-9a-f]{40}", sha):
            return False
        if self.tip_ref().startswith("refs/remotes/"):
            _git(self.repo, "fetch", "-q", "--", "origin")
        return (
            _git(self.repo, "merge-base", "--is-ancestor", sha, self.tip_ref()).returncode == 0
            and _git(self.repo, "merge-base", "--is-ancestor", sha, "HEAD").returncode == 0
        )

    # -- state file, as 1.x wrote it
    @property
    def state_file(self) -> Path:
        return self.repo / ".factory" / "state" / f"{self.ms}.json"

    def state(self) -> dict[str, Any]:
        try:
            st = json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            st = {}
        return {"target": None, "pin": None, "checked": [], "tasks": {}, **st}

    def save(self, st: dict[str, Any]) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        (self.state_file.parent / ".gitignore").write_text("*\n")  # ignores itself
        self.state_file.write_text(json.dumps(st, indent=1) + "\n")

    # -- setup
    def run_setup(self, path: Path) -> bool:
        cmd = self.plan.get("setup")
        if not cmd:
            return True
        from factory_engine import gate_run  # lazy: gate_run imports this module

        try:
            with gate_run.heavy_slot(self.repo, "setup"):  # two milestones never install at once
                p = subprocess.run(
                    ["bash", "-c", str(cmd)], cwd=path, env=node_env(self.env, path),
                    capture_output=True, timeout=TIMEOUT,
                )  # fmt: skip
        except (OSError, subprocess.SubprocessError):
            return False
        return p.returncode == 0

    def left_by_setup(self, path: Path, untracked: str = "all") -> list[str]:
        """`git status -z` entries, unstripped: " M file" keeps its leading space."""
        p = _git(path, "status", "--porcelain", "-z", f"--untracked-files={untracked}")
        return [x for x in p.stdout.split("\0") if x] if p.returncode == 0 else []

    def setup_current(self, st: dict[str, Any]) -> None:
        """Run the plan's setup in the milestone checkout once, and again when its dependency
        manifests changed since (a task added package.json after `target` ran)."""
        if not self.plan.get("setup"):
            return
        tree = _out(self.repo, "ls-tree", "-r", "HEAD") or ""
        fp = ",".join(
            sorted(
                f"{ln.split()[3]}={ln.split()[2]}"
                for ln in tree.splitlines()
                if len(ln.split()) >= 4 and Path(ln.split("\t")[-1]).name in MANIFESTS
            )
        )
        have = st.get("setup", {})
        if "milestone" in have and have.get("milestone_fp", fp) == fp:
            return
        if self.run_setup(self.repo):
            st.setdefault("setup", {}).update(
                milestone=self.left_by_setup(self.repo), milestone_fp=fp
            )

    # -- target
    def target(self, resume: bool = False) -> Out:
        """Record the integration tip as the milestone's target SHA and run `setup` once."""
        if why := leftovers.why_no_git(self.repo):
            return Out(False, why)
        ref = self.tip_ref()
        if ref.startswith("refs/remotes/"):
            _git(self.repo, "fetch", "-q", "--", "origin")
        sha = (
            _out(self.repo, "merge-base", "HEAD", ref)
            if resume
            else _out(self.repo, "rev-parse", "--verify", ref)
        )
        if not sha:
            return Out(False, f"cannot resolve {ref}: create the integration branch first")
        # The tip moved on after the branch was cut: it is no ancestor of HEAD, so target_ok would
        # refuse every finish. The merge-base is the commit this milestone was cut from.
        if _git(self.repo, "merge-base", "--is-ancestor", sha, "HEAD").returncode != 0:
            sha = _out(self.repo, "merge-base", "HEAD", ref) or sha
        with self.lock:
            st = self.state()
            st["target"] = sha
            self.setup_current(st)
            self.save(st)
        return Out(True, sha)

    def target_moved(self) -> bool:
        """The recorded target is stale: the gate re-pins it and records the new one."""
        target = str(self.state().get("target") or "")
        return bool(target) and self.repin(self.repo, target) != target

    def integrity_now(self) -> integrity.Result:
        """The gate's integrity check over the milestone's scope, run again here."""
        target = str(self.state().get("target") or "")
        if not target:
            return integrity.Result()
        target = self.repin(self.repo, target)  # as the gate measured it
        recs = self.records()
        approved = revision(self.repo, recs, self.approved)
        scope = milestone_scope(self.plan, self.m, recs, target, approved, self.slug)
        return integrity.check(self.repo, target, scope)

    def repin(self, repo: Path, target: str) -> str:
        return repin(repo, self.slug, self.integration, self.base, target)

    def own_base(self, wt: Path, branch: str, task: str) -> str:
        """The commit a worktree's own work starts from: the milestone head, or the newer base
        commit the builder took on top of it (a fast-forward leaves no merge to see it by). A
        builder can write the repository's refs, so none of the run's own is read: the base is
        origin's, freshly fetched, or with an integration branch the tip `start` recorded."""
        held = _out(wt, "merge-base", "HEAD", branch) or ""
        if not held:
            return ""
        tips = []
        if self.integration:
            tips = [t for t in [self.state().get("tips", {}).get(task)] if t]
        elif not is_sha(self.base):
            ref = cut_ref(self.base)
            if not _git(wt, "fetch", "-q", "origin", f"+refs/heads/{self.base}:{ref}").returncode:
                tips = [_out(wt, "rev-parse", "--verify", f"{ref}^{{commit}}") or held]
        return repin(wt, self.slug, self.integration, self.base, held, tips)

    # -- runnable
    def holding(self, recs: list[dict[str, Any]], task: str) -> dict[str, Any] | None:
        """An open item that stops the task: a missing credential holds only what needs it."""
        for i in items(recs):
            if i.get("kind") == "credential":
                if "build" in i.get("neededBy", ["build"]) or task in i.get("neededBy", []):
                    return i
            elif i.get("M") == self.ms and i.get("T") == task:
                return i
        return None

    def runnable(self) -> list[str]:
        """The tasks that can start now: not settled, every `needs` accepted and merged into the
        integration tip, no open item on them. Milestone order is the engine's, not this call's."""
        recs = self.records()
        owner = {t["id"]: m["id"] for m in self.milestones for t in m.get("tasks", [])}
        go = []
        for t in self.m.get("tasks", []):
            if outcome(recs, self.ms, t["id"]) in SETTLED:
                continue  # accepted, empty, or dropped (never rebuilt)
            if any(
                not ((nm := owner.get(n)) and outcome(recs, nm, n) in KEPT and ms_merged(recs, nm))
                for n in t.get("needs", [])
            ):
                continue
            if self.holding(recs, t["id"]):
                continue
            go.append(t["id"])
        return go

    # -- start
    def task_merged(self, task: str) -> bool:
        """The task branch is the second parent of a merge on the milestone branch's first-parent
        chain (a branch just cut from the head does not count)."""
        into = self.branch
        tip = _out(self.repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{self.name(task)}")
        if (
            not (into and tip)
            or _git(self.repo, "merge-base", "--is-ancestor", tip, into).returncode
        ):
            return False
        # `finish` merges as `chore(factory): merge <name>` (`factory-merge: <name>` before
        # 2.20): a plain merge of a commit the task branch
        # happens to sit on (the integration tip the milestone took) is no task merge
        log = _out(self.repo, "log", "--first-parent", "--format=%P%x09%s", into) or ""
        want = merge_subjects(self.name(task))
        return any(
            len(parents := ln.split("\t", 1)[0].split()) > 1
            and tip in parents[1:]
            and ln.partition("\t")[2] in want
            for ln in log.splitlines()
        )

    def open_conflict(self) -> dict[str, Any] | None:
        return next(
            (i for i in items(self.records()) if i.get("conflict") and i.get("M") == self.ms), None
        )

    def proved_by(self, head: str) -> dict[str, str]:
        """{requirement id: command} of each `checks:` entry that `proves` it and applies to this
        change: one with `when:` only when the diff from the approved plan touches that folder, one
        listed as known red never."""
        file = settings_file(self.repo)
        raw = yaml.safe_load(file.read_text()) if file.is_file() else None
        listed = raw.get("checks") if isinstance(raw, dict) else None
        checks = [
            c for c in listed or [] if isinstance(c, dict) and isinstance(c.get("command"), str)
        ]
        changed: list[str] = []
        if any(c.get("when") for c in checks):
            changed = (
                _out(self.repo, "diff", "--name-only", f"{self.approved}...{head}") or ""
            ).splitlines()
        found: dict[str, str] = {}
        red = {e["command"] for e in known_red(self.repo, dict(self.plan))}
        own = spec_ids(self.repo)  # a bare change id never counts; `<slug>:req-n` names it
        for c in checks:
            if c["command"] in red:
                continue
            folder = str(c.get("when") or "").strip("/")
            if not folder or any(p == folder or p.startswith(f"{folder}/") for p in changed):
                proves = c if isinstance(c.get("proves"), list) else {}
                for r in credited(proves, own, self.slug):
                    found.setdefault(r, c["command"])
        return found

    def req_marks(self, task: str) -> list[str]:
        """Per requirement the task covers (or a repair round repairs): the check that proves it
        (a test reading the config as text proves nothing), or `needs a test`."""
        covers = (
            (self.task_plan(task) or {}).get("covers")
            or self.under_repair(task)
            or (self.m.get("covers") if task == SESSION else [])
        )
        if not covers:
            return []
        proved = self.proved_by("HEAD")
        return [
            f"{r} proved by the check `{proved[r]}`: write no test for it"
            if r in proved
            else f"{r} needs a test"
            for r in covers
        ]

    def under_repair(self, task: str) -> list[str]:
        """The requirements a repair round fixes: each one the milestone covers whose latest verify
        row FAILed."""
        if not ROUND.fullmatch(task):
            return []
        last = {
            r["req"]: r.get("result")
            for r in self.records()
            if r.get("t") == "verify" and r.get("M") == self.ms
        }
        return [r for r in self.m.get("covers", []) if last.get(r) == "FAIL"]

    def start(self, task: str) -> Out:
        """A task branch and worktree at the milestone head, `setup` run, a surviving task branch
        reattached."""
        if not self.valid(task):
            return Out(False, f"{task} is not a task of {self.ms}")
        branch, path, name = self.branch, self.worktree(task), self.name(task)
        if why := leftovers.why_no_git(self.repo):  # before the ledger is read through it
            return Out(False, why)
        recs = self.records()
        if REPAIR.fullmatch(task) and not self.open_conflict():
            return Out(False, f"{self.ms} has no open merge-conflict item to repair")
        head = _out(self.repo, "rev-parse", "--verify", f"refs/heads/{branch}") if branch else None
        if not head:
            return Out(False, f"cannot resolve the milestone branch {branch!r}")
        if task != SESSION and outcome(recs, self.ms, task) != "dropped" and self.task_merged(task):
            return Out(True, f"{task} already merged into {branch}", "merged")
        reattach = False
        with self.lock:
            if path.exists() and (why := leftovers.why_no_git(path)):
                return Out(False, why)
            if not path.exists():
                have = _out(self.repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}")
                if have is None:
                    if _git(self.repo, "branch", "--", name, head).returncode:
                        return Out(False, f"git branch {name} failed")
                elif _git(self.repo, "merge-base", "--is-ancestor", name, head).returncode:
                    reattach = True  # a surviving task branch with its own commits: keep them
                elif _git(self.repo, "branch", "-f", "--", name, head).returncode:
                    return Out(False, f"git branch -f {name} failed")
                code, said = leftovers.worktree_git(self.repo, "add", "--", str(path), name)
                if code:
                    return Out(False, f"could not create the worktree {path}: {said.strip()[:200]}")
                if not reattach and _out(path, "rev-parse", "HEAD") != head:
                    return Out(False, f"{path} HEAD is not the milestone head {head}")
                exclude_request(path)
                if not self.plan.get("setup"):
                    self.cow_ignored(path)
                fresh = True
            else:
                fresh = False
            # the tip as it was before this task's first builder, in a file no builder can write:
            # `finish` measures by this, never by the ref, and a retry never records it again
            st = self.state()
            if task not in st.get("tips", {}) and (
                tip := _out(self.repo, "rev-parse", "--verify", "--quiet", self.tip_ref())
            ):
                st.setdefault("tips", {})[task] = tip
                self.save(st)
        # a worktree or branch from an earlier round sits behind a milestone head that took the base
        if _git(path, "merge-base", "--is-ancestor", head, "HEAD").returncode:
            took = _git(
                path, "-c", "user.name=factory", "-c", "user.email=factory@localhost",
                "merge", "--no-edit", "-m", "chore(factory): sync milestone head into task", head,
            )  # fmt: skip
            if took.returncode:
                names = ""
                if _out(path, "rev-parse", "-q", "--verify", "MERGE_HEAD") == head:  # it began
                    names = _out(path, "diff", "--name-only", "--diff-filter=U") or ""
                    _git(path, "merge", "--abort")
                said = " ".join((took.stdout + took.stderr).split())[:200]
                return Out(
                    False,
                    f"{task} could not take the milestone head {head[:12]}: "
                    + (f"conflicts in {', '.join(names.split())}" if names else said),
                    "conflict" if names else "",
                )
        st = self.state()
        if fresh or task not in st.get("setup", {}):
            with self.lock:  # what is on record is of a worktree that is gone
                st = self.state()
                if st.get("setup", {}).pop(task, None) is not None:
                    self.save(st)
            if not self.run_setup(path):
                charged = self.attempt("setup", f"setup fails for {task}", task)
                return Out(
                    False,
                    f"{task} setup `{self.plan.get('setup')}` failed in {path}\n"
                    f"{missing(self.env, path)}".rstrip(),
                    n=charged.n,
                )
            with self.lock:
                st = self.state()
                st.setdefault("setup", {})[task] = self.left_by_setup(path)
                self.save(st)
        if REPAIR.fullmatch(task) and fresh and (item := self.open_conflict()):
            n = sum(
                1
                for r in recs
                if r.get("t") == "attempt"
                and r.get("kind") == "repair"
                and r.get("item") == item["id"]
            )
            self.add(
                {
                    "t": "attempt",
                    "kind": "repair",
                    "item": item["id"],
                    "M": self.ms,
                    "T": task,
                    "what": item.get("what", ""),
                    "n": n + 1,
                }
            )
        return Out(True, f"{task} {path} {head}", "started", path, self.req_marks(task))

    def cow_ignored(self, path: Path) -> None:
        """A plan without `setup` copies the ignored build output (node_modules) copy-on-write
        when worktrunk is installed. Best effort, never a failure."""
        if shutil.which("wt"):
            before = set(self.left_by_setup(path))
            try:
                subprocess.run(
                    ["wt", "step", "copy-ignored"], cwd=path, capture_output=True, timeout=300
                )
            except (OSError, subprocess.SubprocessError):
                pass
            # a repo with no .gitignore shows the copy as untracked: the paths the copy added are
            # build output, never the task's work, so git is told to ignore them (shared exclude)
            new = sorted({x[3:].split("/")[0] for x in set(self.left_by_setup(path)) - before})
            ex = Path(_out(path, "rev-parse", "--path-format=absolute", "--git-path",
                           "info/exclude") or "")  # fmt: skip
            have = ex.read_text().splitlines() if ex.is_file() else []
            add = [f"/{n}" for n in new if f"/{n}" not in have]
            if ex.name and add:
                ex.parent.mkdir(parents=True, exist_ok=True)
                with ex.open("a") as f:
                    f.write("".join(f"{a}\n" for a in add))

    # -- attempt
    def attempt(
        self, kind: str, what: str = "", task: str | None = None, by: list[Any] | None = None,
        since: int = 0,
    ) -> Out:  # fmt: skip
        """Count one failed pass of this kind; `spent` once the kind's retries are used up. `by`:
        the visit that is charged; one the engine was stopped in (`since`) keeps its charge."""
        kind = kind.replace("-", "_")
        if kind not in RETRIES:
            return Out(False, f"kind must be one of {', '.join(sorted(RETRIES))}")
        fields = {k: v for k, v in {"M": self.ms, "T": task}.items() if v}

        paid: list[int] = []

        def build(recs: list[dict[str, Any]]) -> list[dict[str, Any]]:
            paid[:] = [
                r["n"] for r in since_retry(recs, self.ms)
                if r.get("t") == "attempt" and r.get("kind") == kind and same_visit(r, by, since)
                and all(r.get(k) == v for k, v in fields.items())
            ] if by else []  # fmt: skip
            if paid:
                return []
            n = sum(
                1
                for r in since_retry(recs, self.ms)
                if r.get("t") == "attempt"
                and r.get("kind") == kind
                and all(r.get(k) == v for k, v in fields.items())
                and (task or not r.get("T"))  # a task's refusals never spend the milestone's own
            )
            row = {"t": "attempt", "kind": kind, **fields, "what": what, "n": n + 1}
            return [{**row, "by": by} if by else row]

        new = ledger.append(self.repo, self.slug, build)
        n = new[0]["n"] if new else paid[-1]
        spent = n > RETRIES[kind]
        word = "the retries are used up" if spent else f"retries allowed: {RETRIES[kind]}"
        return Out(not spent, f"{kind} failure {n} ({word})", n=n, spent=spent)

    # -- grants and rounds
    def grant(
        self, kind: str, files: list[str], why: str, task: str | None = None, block: str = ""
    ) -> None:
        """Write what a round may touch into the ledger (never into plan.md)."""
        self.add(self.grant_rec(kind, files, why, task, block))

    def grant_rec(
        self, kind: str, files: list[str], why: str, task: str | None, block: str,
        delete: bool = False, retire: bool = False,
    ) -> dict[str, Any]:  # fmt: skip
        rec: dict[str, Any] = {"t": "grant", "kind": kind, "M": self.ms, "files": files, "why": why}
        if (
            kind == "test"
        ):  # no block: a stack the add-only check cannot read, for the owner's sample
            rec["block"] = block
            rec["unchecked"] = not block
            if delete:  # the whole file pins the old behaviour and goes
                rec["delete"] = True
            if retire and block:  # the block's code is gone: the block may go whole
                rec["retire"] = True
        if task:
            rec["T"], rec["round"] = task, int(m[2] or 1) if (m := ROUND.fullmatch(task)) else 0
        return rec

    def next_round(self) -> int:
        return next_round(self.records(), self.ms)

    def planned_files(self) -> set[str]:
        """Every file a task of the plan writes, in any milestone."""
        return {
            f for m in self.milestones for t in m.get("tasks") or [] for f in t.get("files") or []
        }

    # -- finish
    def scope(self, task: str, st: dict[str, Any], changed: list[str]) -> integrity.Scope:
        recs = self.records()
        plan_task = self.task_plan(task)
        mine = self.m.get("tasks", []) if task == SESSION else [plan_task or {}]
        repair = bool(ROUND.fullmatch(task))
        # a repair round fixes the milestone's own work: it may edit what any of its tasks may
        # (the milestone gate's scope allows the same), still add-only
        edits_from = self.m.get("tasks", []) if repair else mine
        allow = [e for t in edits_from for e in t.get("allowTestEdits") or []]
        for t in (self.plan.get("tests") or {}).get("triggers", []):  # approved with the plan
            if t.get("edits") and any(
                glob_re(g).fullmatch(f) for g in t.get("paths", []) for f in changed
            ):
                allow += [e for e in t["edits"] if e not in allow]
        allow += [f for f in grant_files(recs, self.ms, "test", task) if f not in allow]
        files = (
            grant_files(recs, self.ms, "gap", task)
            if repair
            else [
                *(f for t in mine for f in t.get("files") or []),
                *grant_files(recs, self.ms, "widen", task),  # a finished milestone's, asked for
            ]
        )
        return integrity.Scope(
            files=files,
            others=[
                f
                for m in [self.m, *(x for x in self.milestones if x.get("id") != self.ms)]
                for t in m.get("tasks") or []
                if not (m is self.m and (task == SESSION or t.get("id") == task))
                for f in t.get("files") or []
            ],  # fmt: skip
            label=f"milestone {self.ms}" if task == SESSION else f"task {task}",
            repair=repair,
            grants=[*grant_files(recs, self.ms, "arch"), *grant_files(recs, self.ms, "widen")]
            if repair
            else [],
            may_touch=list(self.m.get("mayTouch") or []) if repair else [],
            allow_test_edits=allow,
            granted=granted_blocks(recs, self.ms),
            granted_delete=granted_deletes(recs, self.ms),
            granted_retire=granted_retires(recs, self.ms),
            test_changes=[
                e
                for t in mine
                for e in t.get("testChanges") or []
                if isinstance(e, dict) and e.get("file") in allow
            ],  # fmt: skip
            protected=[g for g in self.plan.get("protected") or [] if isinstance(g, str)],
            owner_ok=grant_files(recs, self.ms, "owner"),
            baselines={k: str(v) for k, v in (self.plan.get("baselines") or {}).items()},
            target=st.get("target"),
            approved=self.approved or None,
            change=self.slug or None,  # the engine's own files in the change folder (change.md)
            before=self.approved or None,
        )

    def refuse(self, task: str, why: str, kind: str = "builder") -> Out:
        """A pass the builder must repair: charged to its budget."""
        n = self.attempt(kind, f"{task} {why.splitlines()[0]}"[:200], task)
        left = "" if n.spent else f" (retry {n.n} of {RETRIES[kind]})"
        return Out(False, f"{task} refused{left}:\n{why}", "refused", n=n.n, spent=n.spent)

    def repair_problems(self, wt: Path, task: str = "") -> str | None:
        """None when a repair worktree holds the integration tip and changed nothing beyond the
        conflict: a path that differs from both the milestone head and the tip must be one the
        milestone's tasks own, a conflicting path of the item, or sit beside one."""
        tip = self.state().get("tips", {}).get(task) or self.tip_ref()  # as `start` saw it
        if _git(wt, "merge-base", "--is-ancestor", tip, "HEAD").returncode:
            return f"does not contain {tip}"
        head = _out(self.repo, "rev-parse", f"refs/heads/{self.branch}")
        a = set((_out(wt, "diff", "--name-only", head or "", "HEAD") or "").splitlines())
        b = set((_out(wt, "diff", "--name-only", tip, "HEAD") or "").splitlines())
        paths = list((self.open_conflict() or {}).get("conflict", []))
        near = {os.path.dirname(x) for x in paths}
        owned = [glob_re(g) for t in self.m.get("tasks", []) for g in t.get("files", [])]
        bad = sorted(
            f for f in a & b
            if f not in paths
            and os.path.dirname(f) not in near
            and not any(r.fullmatch(f) for r in owned)
        )  # fmt: skip
        return (
            f"changes {', '.join(bad[:5])}, which no task of {self.ms} owns and no conflict names"
            if bad
            else None
        )

    def tracked_dirty(self, wt: Path, task: str) -> list[str]:
        left = self.state().get("setup", {}).get(task, [])
        return leftovers.beyond(self.left_by_setup(wt, "no"), left)

    def release_worktree(self, task: str) -> None:
        wt = self.worktree(task)
        if wt.exists():
            self.remove(task, wt)

    def remove(self, task: str, wt: Path) -> bool:
        """`leftovers.remove_worktree` for `task`'s checkout: what setup left there may go."""
        # under the main checkout: a milestone checkout may itself be removed one day
        common = _out(self.repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
        main = Path(common).parent if common else self.repo
        return leftovers.remove_worktree(
            self.repo, wt, main / ".factory" / "kept" / wt.name,
            self.state().get("setup", {}).get(task, []),
        )  # fmt: skip

    def finish(self, task: str, said: Mapping[str, Any] | None = None) -> Out:
        """Integrity, the hand-back tests, then the merge into the milestone branch and the
        ledger's `accepted`. A refusal comes back as text for the builder (defect 33). `said` is
        the builder's own result: an empty task counts as `nochange` only when it says done."""
        if not self.valid(task):
            return Out(False, f"{task} is not a task of {self.ms}", "refused")
        st = self.state()
        branch, wt, recs = self.branch, self.worktree(task), self.records()
        if not self.target_ok(st.get("target")):
            return Out(False, "no valid target SHA recorded: run target first", "refused")
        if not branch:
            return Out(False, "run finish from the milestone checkout on its branch", "refused")
        if not wt.exists():
            subjects = (
                _out(self.repo, "log", "--first-parent", "--format=%s", "HEAD") or ""
            ).splitlines()
            merged = any(s in subjects for s in merge_subjects(self.name(task)))
            if outcome(recs, self.ms, task) in KEPT or (
                outcome(recs, self.ms, task) is None and merged
            ):
                return Out(True, f"{task} already merged", "accepted")
            return Out(False, f"no worktree {wt}: start {task} first", "refused")
        base = self.own_base(wt, branch, task)
        # nothing of it merges before the person answered; the worktree keeps what is there, and
        # the next pass goes on in it with the milestone's newest head
        if waiting := waits_for(said, [task]):
            asks = f"{task} waits for a person: {waiting[task]}"
            return Out(False, asks, "waiting", waiting=waiting)
        if _out(wt, "rev-parse", "HEAD") == base:  # no commit of its own
            dirty = leftovers.beyond(self.left_by_setup(wt), st.get("setup", {}).get(task, []))
            if dirty:
                return Out(
                    False,
                    f"{task} uncommitted changes in an empty task: {', '.join(sorted(dirty)[:5])}",
                    "refused",
                    dirty=True,
                )
            if refused := self.empty_refused(task, wt, said):
                return refused
            self.record_empty(task, said is not None)
            self.remove(task, wt)
            return Out(True, f"{task} no changes (nothing to merge)", "nochange")
        changed = [
            f for f in (_out(wt, "diff", "--name-only", f"{base}...HEAD") or "").splitlines() if f
        ]
        cmds: list[str] = []
        if REPAIR.fullmatch(task):  # a repair holds the tip and a resolved conflict
            if why := self.repair_problems(wt, task):
                return self.refuse(task, why, "conflict")
        else:
            if refused := self.grant_test_edit(task, wt, str(base)):
                return refused
            res = self.check_scope(wt, base, self.scope(task, st, changed))
            if res.owner:  # only the owner approves it: another builder pass changes nothing
                return Out(
                    False,
                    f"{task} integrity: owner decision needed\n{res.text}{owner_note(res)}",
                    "owner",
                )
            if not res.ok:
                return self.refuse(task, res.text)
            changed = _changed(wt, str(base), "HEAD")  # a dropped rewrite is no longer in it
            cmds = hand_back_cmds(self.plan.get("tests") or {}, wt, changed, self.planned_files())
        checked = _out(wt, "rev-parse", "HEAD") or ""  # the tests may wait long for their turn
        if refused := self.hand_back(task, wt, cmds, str(base), changed):
            return refused
        return self.merge(task, wt, st, checked)

    def grant_test_edit(self, task: str, wt: Path, base: str) -> Out | None:
        """The builder's test edit request (finish and finish_session alike): recorded as the
        task's grants, or a refusal for the builder. The issue and the approved delta are what a
        quote may come from."""
        delta = unread = ""
        if self.approved:  # never the builder's checkout: it could write the sentence it quotes
            sha = revision(self.repo, self.records(), self.approved)
            path = f"changes/{self.slug}/delta.md"
            read = _git(self.repo, "show", f"{sha}:{path}")
            listed = _git(self.repo, "ls-tree", str(sha), "--", path)
            if not read.returncode:
                delta = read.stdout
            elif listed.returncode or listed.stdout:  # not simply an approval without a delta
                why = read.stderr.strip()[:200]
                unread = f"cannot read the approved {sha}:{path} ({why})"
        issue = f"{self.plan.get('issueText') or ''}\n\n{delta}"
        target = self.state().get("target")
        grants, why = test_edit_grants(wt, issue, base, self.records(), self.ms, target)
        if unread and NOT_A_SENTENCE in why:  # no quote of it can ever pass: not the builder's
            return Out(
                False,
                f"{task} blocked: {ENGINE_ERROR} {unread}; no builder can fix this",
                "blocked",
            )
        if grants:  # checked and written in one ledger step: parallel tasks cannot both be granted
            taken: list[bool] = []
            many = len(grants) > 1

            def build(recs: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
                taken.clear()
                have = grant_files(recs, self.ms, "test")
                one = not many and grants[0][0] not in owner_named(recs)
                if one and any(f != grants[0][0] for f in have):
                    taken.append(True)
                    return None
                mine = [  # one grant per block: a file may hold several
                    (f, r.get("block"), bool(r.get("retire")))  # a retire may follow an edit
                    for r in recs
                    if r.get("t") == "grant" and r.get("kind") == "test" and r.get("M") == self.ms
                    and r.get("T") in (None, task)
                    for f in r.get("files") or []
                ]  # fmt: skip
                return [
                    self.grant_rec("test", [path], why, task, block, gone, retire)
                    for path, why, block, gone, retire in grants
                    if (path, block, retire and bool(block)) not in mine
                ] or None

            ledger.append(self.repo, self.slug, build)
            if taken:
                return self.refuse(
                    task, "test edit refused: this milestone already edits another test (one only)"
                )
        elif why:
            if why.startswith(AMBIGUOUS):
                return Out(False, f"{task} {why}", "owner")
            return self.refuse(task, why)
        return None

    def check_scope(self, wt: Path, base: str, scope: integrity.Scope) -> integrity.Result:
        """`integrity.check`, except that when every refusal is a path the app's start recorded as
        its own dirt (a dev server's rewrite the builder committed), code puts those paths back to
        the task's base in one commit and checks again. Any other refusal stands. A worktree that
        took a newer base than the milestone holds calls a test new when that base lacks it."""
        if _git(wt, "merge-base", "--is-ancestor", base, str(self.branch)).returncode:
            scope = replace(scope, target=base)
        res = integrity.check(wt, base, scope)
        prefix = f"outside {scope.label}: "
        paths = [
            v.why[len(prefix) :].split("\n")[0] for v in res.violations if v.why.startswith(prefix)
        ]
        if res.ok or len(paths) != len(res.violations):
            return res
        known = recorded_dirt(self.repo, wt)
        if not all(
            p in known and is_rewrite(_out(wt, "rev-parse", f"HEAD:{p}") or "", known[p])
            for p in paths
        ):  # only the app's exact rewrite is dropped: any other content at the path stands refused
            return res
        for p in paths:
            if _git(wt, "cat-file", "-e", f"{base}:{p}").returncode:
                _git(wt, "rm", "-q", "-f", "--", p)
            else:
                _git(wt, "checkout", base, "--", p)
        _git(
            wt, "-c", "user.name=factory", "-c", "user.email=factory@localhost", "commit", "-q",
            "-m", f"chore(factory): drop the app's own rewrite of {', '.join(paths)}", "--", *paths,
        )  # fmt: skip
        return integrity.check(wt, base, scope)

    def empty_refused(self, task: str, wt: Path, said: Mapping[str, Any] | None) -> Out | None:
        """An empty task is `nochange` only when the builder said it was done and the task's own
        check passes on the unchanged base. Anything else (blocked, failed, partial, no word) is a
        failed attempt that carries the builder's notes, never a settled task. None without a
        builder verdict (not a builder visit)."""
        if said is None:
            return None
        status = str(said.get("status") or "").strip().lower()
        notes = " ".join(str(said.get("notes") or "").split())[:300]
        if status not in DONE_STATUS:
            self.remove(task, wt)
            why = f"the builder said {status or 'nothing'} and committed nothing: {notes}"
            self.attempt("builder", f"{task} blocked: {why}"[:200], task)
            return Out(False, f"{task} blocked: {why}".rstrip(": "), "blocked")
        if check := str((self.task_plan(task) or {}).get("check") or ""):
            from factory_engine.gate_run import heavy_slot  # lazy: gate_run imports this module

            with heavy_slot(self.repo, f"the check of {task}"):
                p = subprocess.run(
                    ["bash", "-c", check], cwd=wt, env=node_env(self.env, wt),
                    capture_output=True, text=True, errors="replace",
                )  # fmt: skip  # no `no_project` skip: no project is no pass
            if p.returncode:
                tail = f"{(p.stdout + p.stderr)[-900:]}\n{missing(self.env, wt)}".rstrip()
                return self.refuse(task, f"no commit, and the task's check fails: {check}\n{tail}")
        return None

    def record_empty(self, task: str, said: bool = False) -> None:
        with self.lock:
            st = self.state()
            st["tasks"][task] = {"builder": None, "merged": None, "empty": True}
            self.save(st)
        self.add({"t": "nochange", "M": self.ms, "T": task, **({"said": "done"} if said else {})})

    def foreign_tests(
        self, task: str, wt: Path, base: str, changed: list[str], text: str
    ) -> list[str]:
        """The failing test files of `text` when the hand-back failed ONLY in tests another task
        of this change committed (in `base`, absent from the approved plan, not this task's own
        files or test edits, not touched by it); [] when anything else failed."""
        tests, other = failing_tests(text, wt)
        mine = [*(self.task_plan(task) or {}).get("files", []), *self.allowed(task)]
        if task == SESSION or not tests or not base or other & set(changed):
            return []
        for f in tests:
            if (
                f in changed
                or integrity.in_files(f, mine)
                or _git(wt, "cat-file", "-e", f"{base}:{f}").returncode
                or (
                    self.approved
                    and not _git(wt, "cat-file", "-e", f"{self.approved}:{f}").returncode
                )
            ):
                return []
        return sorted(tests)

    def allowed(self, task: str) -> list[str]:
        return [*(self.task_plan(task) or {}).get("allowTestEdits", []),
                *grant_files(self.records(), self.ms, "test", task)]  # fmt: skip

    def owner_task(self, path: str) -> str:
        """The plan task that writes `path` (any milestone), or ''."""
        return next(
            (
                str(t["id"])
                for m in self.milestones
                for t in m.get("tasks") or []
                if integrity.in_files(path, t.get("files") or [])
            ),
            "",
        )

    def hand_back(
        self, task: str, wt: Path, cmds: list[str], base: str = "", changed: list[str] | None = None
    ) -> Out | None:
        """Run the hand-back commands in `wt`: a refusal for the builder, or None when all pass.
        A run that fails only in tests another task committed is no builder fault: the task
        merges, the failure is recorded (`deferred`) and the milestone's suites decide."""
        if not cmds:
            return None
        from factory_engine.gate_run import heavy_slot  # lazy: gate_run imports this module

        with heavy_slot(self.repo, f"tests of {task}"):
            return self._hand_back(task, wt, cmds, base, changed)

    def _hand_back(
        self, task: str, wt: Path, cmds: list[str], base: str, changed: list[str] | None
    ) -> Out | None:
        for cmd in cmds:
            try:
                p = subprocess.run(
                    ["bash", "-c", cmd], cwd=wt, env=node_env(self.env, wt), capture_output=True,
                    text=True, errors="replace", timeout=TIMEOUT,
                )  # fmt: skip
                code, text = p.returncode, p.stdout + p.stderr
            except subprocess.TimeoutExpired:  # no result of the code: nothing is charged
                why = f"{task} could not be checked: stopped after {TIMEOUT} s: `{cmd[:200]}`"
                return Out(False, why, "unavailable")
            if code == 0:
                continue
            if note := missing(self.env, wt):
                text = f"{text.rstrip()}\n{note}"
            if no_project(text, wt):  # no project in the checkout yet: nothing to test, skipped
                continue
            if env_failure(ENV_FAIL, text, wt):  # not a result of the code: nothing is charged
                return Out(
                    False,
                    f"{task} tests: {cmd}: the environment lacks what setup makes\n{text[-900:]}",
                    "refused",
                )
            if files := self.foreign_tests(task, wt, base, changed or [], text):
                self.add(
                    {
                        "t": "deferred", "M": self.ms, "T": task, "files": files,
                        "owners": {f: self.owner_task(f) for f in files},
                        "blobs": {f: _out(wt, "rev-parse", f"{base}:{f}") or "" for f in files},
                        "why": f"`{cmd}` fails only in {', '.join(files)}, committed by another "
                        "task: left to the milestone's suites",
                    }
                )  # fmt: skip
                continue
            return self.refuse(task, f"tests fail: {cmd}\n{text[-1500:]}")
        return None

    def merge(
        self, task: str, wt: Path, st: dict[str, Any], built: str, settles: list[str] | None = None
    ) -> Out:
        """Merge `built`, the worktree head that was checked, as `task`'s own `factory-merge`.
        `settles` (the session's tasks) are all accepted by that one merge."""
        if (now := _out(wt, "rev-parse", "HEAD")) != built:
            why = f"{task}: a commit came after the checks ({built[:7]} is now {(now or '')[:7]})"
            return Out(False, f"{why}: nothing is merged, hand it back again", "refused")
        with self.lock:
            for _ in range(2):  # the app may rewrite its dirt between the restore and the merge
                restore_recorded_dirt(self.repo, wt)  # a dev server's rewrite is not the builder's
                m = _git(
                    self.repo, "-c", "user.name=factory", "-c", "user.email=factory@localhost",
                    "merge", "--no-ff", "--no-log", "-q", "-m",
                    f"{MERGE_PREFIX}{self.name(task)}\n\n{SETTLES}: {' '.join(settles or [task])}",
                    built,
                )  # fmt: skip
                if not m.returncode or "would be overwritten" not in m.stdout + m.stderr:
                    break
            if m.returncode:
                _git(self.repo, "merge", "--abort")
                out = self.attempt("conflict", f"{task} does not merge into the milestone", task)
                why = f"{task} merge of {built} failed: {(m.stdout + m.stderr).strip()[:200]}"
                return Out(
                    False,
                    why
                    + (
                        ""
                        if out.spent
                        else f"\nin {wt} run `git merge {self.branch}`, resolve, commit"
                    ),
                    "refused",
                )
            merged = _out(self.repo, "rev-parse", "HEAD") or ""
            self.record_merge(built, merged, settles or [task])
        gone = self.remove(task, wt)
        return Out(
            True,
            f"{task} INTEGRITY OK builder={built} merged={merged}"
            + (" worktree removed" if gone else ""),
            "accepted",
        )

    def record_merge(self, built: str, merged: str, settles: list[str]) -> None:
        """The state file and the ledger learn that the merge `merged` of `built` settled these."""
        st = self.state()
        if built not in st["checked"]:
            st["checked"].append(built)
        for t in settles:
            st["tasks"][t] = {"builder": built, "merged": merged}
        self.save(st)
        code = ledger.code_sha(self.repo, merged)
        for t in settles:
            self.add({"t": "accepted", "M": self.ms, "T": t, "codeSha": code,
                      "builder": built, "merged": merged})  # fmt: skip

    def settle_merged(self) -> None:
        """Record every task merge on the milestone branch that the ledger does not name: the
        engine was stopped right after the merge. The merge says itself what it settled; one an
        older engine made does not, and stays as it is."""
        recs = self.records()
        known = {(r.get("T"), r.get("merged")) for r in recs if r.get("t") == "accepted"}
        form = f"--format=%H%x09%P%x09%s%x09%(trailers:key={SETTLES},valueonly,separator=%x20)"
        cut = self.state().get("target")  # what was merged before the milestone began is not its
        log = _git(
            self.repo, "-c", "log.showSignature=false", "-c", "trailer.separators=:", "log",
            "--first-parent", "--reverse", form, f"{cut}..HEAD" if cut else "HEAD", "--",
        )  # fmt: skip
        if log.returncode:  # never read as "nothing merged": that would build it again
            raise RuntimeError(f"git log failed in {self.repo}: {log.stderr.strip()[-200:]}")
        for line in log.stdout.splitlines():
            sha, parents, subject, settles = [*line.split("\t"), ""][:4]
            name = integrity.merged_task(subject) or ""
            mine = [t for t in settles.split() if (t, sha) not in known and self.valid(t)
                    and name in (self.name(t), self.name(SESSION))]  # fmt: skip
            if mine and len(parents.split()) > 1:
                self.record_merge(parents.split()[1], sha, mine)

    # -- the light path: one builder session builds the whole change and merges as one unit
    def session_tasks(self) -> list[str]:
        """The tasks the session still owes, in plan order: not settled. A held task (an open item
        or a missing credential) holds the whole session: the session is one unit, and a later
        task may need the held one."""
        recs = self.records()
        todo = [
            t["id"]
            for t in self.m.get("tasks", [])
            if outcome(recs, self.ms, t["id"]) not in SETTLED
        ]
        return [] if any(self.holding(recs, t) for t in todo) else todo

    def finish_session(self, order: list[str], said: Mapping[str, Any] | None = None) -> Out:
        """Finish the one builder pass over `order` in the session worktree: integrity against the
        union of the tasks' files, the hand-back tests, then the tested HEAD merges into the
        milestone branch as ONE `factory-merge` that accepts every task with a change of its own.
        One the builder reports as `waiting` for a person stays open, with the tasks that need it;
        any other without a change must be shown to hold already (`idle_refused`). A refusal merges
        nothing and the builder continues in the same worktree."""
        st, branch, wt = self.state(), self.branch, self.worktree(SESSION)
        if not self.target_ok(st.get("target")):
            return Out(False, "no valid target SHA recorded: run target first", "refused")
        if not branch or not wt.exists():
            return Out(False, f"no worktree {wt}: start the session first", "refused")
        left = leftovers.beyond(self.left_by_setup(wt), st.get("setup", {}).get(SESSION, []))
        if left:  # untracked included: a new file the builder never added is unfinished work
            names = ", ".join(sorted(left)[:5])
            return replace(
                self.refuse(SESSION, f"uncommitted or untracked changes: {names}"), dirty=True
            )
        base = self.own_base(wt, branch, SESSION)
        if _out(wt, "rev-parse", "HEAD") == base:
            waiting = self.held_back(order, waits_for(said, order))
            idle = [t for t in order if t not in waiting]
            for t in idle:  # beside a task that waits, "built" says nothing about the others
                refused = (
                    self.idle_refused(t, wt, said or {})
                    if waiting
                    else self.empty_refused(t, wt, said)
                )
                if refused:
                    return refused
            for t in idle:
                self.record_empty(t, said is not None)
            if waiting:
                return Out(False, "no changes (nothing to merge)", "waiting", waiting=waiting)
            self.remove(SESSION, wt)
            return Out(True, "no changes (nothing to merge)", "nochange")
        if refused := self.grant_test_edit(SESSION, wt, base):
            return refused
        changed = _changed(wt, base, "HEAD")
        res = self.check_scope(wt, base, self.scope(SESSION, st, changed))
        if res.owner:
            return Out(
                False, f"integrity: owner decision needed\n{res.text}{owner_note(res)}", "owner"
            )
        if not res.ok:
            return self.refuse(SESSION, res.text)
        changed = _changed(wt, base, "HEAD")  # a dropped app rewrite is no longer in it
        own = own_work(wt, base, "HEAD", order, self.m.get("tasks", []))
        waiting = self.held_back(order, waits_for(said, order))
        idle = [t for t in order if t not in own and t not in waiting and said is not None]
        for t in idle:
            if refused := self.idle_refused(t, wt, said or {}):
                return refused
        built = [t for t in order if t not in waiting and t not in idle]
        if not built:  # only a start on what waits: its commits stay here for the next pass
            for t in idle:
                self.record_empty(t, True)
            return Out(False, "nothing to merge yet", "waiting", waiting=waiting)
        if half := [t for t in order if t in waiting and t in own]:
            return self.refuse(
                SESSION,
                f"{', '.join(half)} cannot be finished yet ({waiting[half[0]]}), and its change "
                "would merge with the finished tasks: take it back in a commit of its own",
            )
        cmds = hand_back_cmds(self.plan.get("tests") or {}, wt, changed, self.planned_files())
        checked = _out(wt, "rev-parse", "HEAD") or ""
        if refused := self.hand_back(SESSION, wt, cmds):
            return refused
        merged = self.merge(SESSION, wt, st, checked, built)
        if not merged.ok:
            return merged
        for t in idle:
            self.record_empty(t, True)
        return replace(merged, ok=False, kind="waiting", waiting=waiting) if waiting else merged

    def held_back(self, order: list[str], waiting: dict[str, str]) -> dict[str, str]:
        """`waiting`, with every task of `order` that needs one of these."""
        out = dict(waiting)
        for t in [x for _ in order for x in self.m.get("tasks", []) if x["id"] in order]:
            if t["id"] not in out:
                if need := next((n for n in t.get("needs") or [] if n in out), None):
                    out[t["id"]] = f"it needs {need}"
        return out

    def idle_refused(self, task: str, wt: Path, said: Mapping[str, Any]) -> Out | None:
        """A session merged work, but not for `task`. It counts as `nochange` only when the builder
        says so by name (`unchanged`), its own check passes and each requirement it covers has a
        PASS row; silence is never taken for done."""
        rows = said.get("unchanged")
        claimed = {r.get("task") for r in rows or [] if isinstance(r, dict)} if rows else set()
        if task not in claimed:
            return self.refuse(
                SESSION,
                f"{task} has no change of its own: no commit carries the trailer `Factory-Task: "
                f"{task}` and no changed file is only its. Build it and commit it with that "
                "trailer; or list it in `waiting` with your question when it waits for a person; "
                "or list it in `unchanged` with PASS evidence when the code already does it",
            )
        if str(said.get("status") or "").strip().lower() not in DONE_STATUS:
            return self.refuse(SESSION, f"{task} is reported unchanged, but the pass is not done")
        if refused := self.empty_refused(task, wt, said):
            return refused
        shown = {str(e.get("req")) for e in said.get("evidence") or []
                 if isinstance(e, dict) and str(e.get("result")).upper() == "PASS"
                 and str(e.get("command") or "").strip()
                 and str(e.get("observed") or "").strip()}  # fmt: skip
        reqs, recs = (self.task_plan(task) or {}).get("covers") or [], self.records()
        if lacks := [r for r in reqs
                     if r not in shown and not already_holds(recs, self.ms, r).proven]:  # fmt: skip
            why = f"{task} is reported unchanged without PASS evidence for {', '.join(lacks)}"
            return self.refuse(SESSION, why)
        return None

    # -- drop
    def drop(self, task: str) -> Out:
        """Revert an accepted task's merge, and every accepted task that needs it, off the
        milestone branch."""
        branch, recs = self.branch, self.records()
        if not branch:
            return Out(False, "run drop from the milestone checkout on its branch")
        if _out(self.repo, "status", "--porcelain", "--untracked-files=no"):
            return Out(False, "the milestone checkout has uncommitted tracked changes")
        if outcome(recs, self.ms, task) not in KEPT:
            return Out(False, f"{task} is not an accepted task of {self.ms}")
        victims, grow = [task], True
        while grow:
            grow = False
            for t in self.m.get("tasks", []):
                if (
                    t["id"] not in victims
                    and any(n in victims for n in t.get("needs", []))
                    and outcome(recs, self.ms, t["id"]) in KEPT
                ):
                    victims.append(t["id"])
                    grow = True
        log = (
            _out(self.repo, "log", "--first-parent", "--format=%H %s", "HEAD") or ""
        ).splitlines()
        order = [
            (ln.split()[0], v)
            for ln in log
            for v in victims
            if ln.partition(" ")[2] in merge_subjects(self.name(v))
        ]
        one = [
            ln.split()[0]
            for ln in log
            if ln.partition(" ")[2] in merge_subjects(self.name(SESSION))
        ]
        if one and not order:  # the light path merged the whole change as one unit: drop is whole
            victims = [
                t["id"] for t in self.m.get("tasks", []) if outcome(recs, self.ms, t["id"]) in KEPT
            ]
            # a task that waited for a person came in with a later merge than the others
            held = {r.get("merged") for r in recs if r.get("t") == "accepted"
                    and r.get("M") == self.ms and r.get("T") in victims}  # fmt: skip
            since = max((i for i, r in enumerate(recs) if r.get("t") == "dropped"
                         and r.get("M") == self.ms), default=-1)  # fmt: skip
            held &= {r.get("merged") for r in recs[since + 1 :]}
            order = [(sha, SESSION) for sha in one if sha in held] or [(one[0], SESSION)]
        elif len(order) != len(victims):
            return Out(False, "a task to drop has no factory-merge commit on the milestone branch")
        ident = ["-c", "user.name=factory", "-c", "user.email=factory@localhost"]
        for sha, v in order:  # newest first
            r = _git(self.repo, *ident, "revert", "-m", "1", "--no-edit", sha)
            if r.returncode:
                _git(self.repo, "revert", "--abort")
                files = (_out(self.repo, "diff", "--name-only", f"{sha}^1", sha) or "").splitlines()
                undone = "nothing to commit" in r.stdout + r.stderr or (
                    files
                    and not _git(
                        self.repo, "diff", "--quiet", f"{sha}^1", "HEAD", "--", *files
                    ).returncode
                )  # reverted by hand already: that is the drop
                if not undone:
                    spent = False
                    while (
                        not spent
                    ):  # a revert that conflicts conflicts again: the whole budget at once
                        spent = self.attempt(
                            "conflict", f"reverting {v}'s merge {sha} conflicts", v
                        ).spent
                    why = (r.stdout + r.stderr).strip()[:150]
                    return Out(False, f"reverting {v}'s merge {sha[:9]} conflicts: {why}")
            if v == SESSION and sha != order[-1][0]:
                continue  # recorded once, when every merge of the session is reverted
            for t in victims if v == SESSION else [v]:
                self.add(
                    {
                        "t": "dropped",
                        "M": self.ms,
                        "T": t,
                        "revert": _out(self.repo, "rev-parse", "HEAD"),
                    }
                )
        with self.lock:
            st = self.state()
            for v in victims:
                self.release_worktree(v)
                st["tasks"].pop(v, None)
            self.save(st)
        return Out(True, f"{', '.join(victims)} reverted on {branch}; verify the new candidate")
