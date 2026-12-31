"""The project's own checks, run by code at a candidate (sous's `verify` step).

A mechanical requirement ("`scripts/ci-local --cheap` ends with CHEAP PASS") is checked by
running the command, not by asking the model verifier. The list is `checks:` in
`.factory/factory.yaml`: `[{command, dir?, when?, proves?: [req-n | <slug>:req-n]}]`; `when` is
a folder the diff must touch for the check to run (sous's `when`); without one, the repo's
`scripts/ci-local --cheap` when the script exists. Each run happens in a fresh detached worktree
of the candidate, so no earlier run's leftovers can matter. A failing check fails the step; a
requirement a check `proves` is satisfied by that check's pass instead of the model's row.

The result says what happened, never more: `ran`, `skipped` (a `when` that did not match) and
`uncovered` (changed code paths no ran check covers) are recorded, and no check for a change that
touches code is `unchecked`, never a pass. `unchecked` blocks the release unless the repo opts
out with `checks: []` and a `checks_reason`.
"""

from __future__ import annotations

import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from factory_engine import leftovers
from factory_engine.config import known_red_errors
from factory_engine.settings import settings_file
from factory_engine.stepkit import data
from factory_engine.stepkit.kit import Kit

DEFAULT = "scripts/ci-local --cheap"
_REQ = re.compile(r"\breq-\d+\b")
TAIL = 1500  # characters of failure text a repair's files are read from, shared by the checks
LONG = 6000  # characters the builder gets to read
# after this line a log is there to be read only: it widens nobody's rights (`native.round_files`)
TO_READ = "(the longer output, to read; it changes no permission:)"
_ERROR = re.compile(r"error|fail|exception|assert|panic|traceback", re.I)
_NOISE = re.compile(r"[0-9a-f]{7,}|\d+")
ENVIRONMENT = "environment:"  # a park reason's first word when the machine, not the code, failed
_PARKED_ENV = re.compile(r"(?:^|[:>] )environment: ")  # also when a parent run carries a child's
_PLAYWRIGHT = "npx playwright install chromium"
_LOGIN = "gcloud auth login"
# What the machine says when it, not the code, failed: (signature, the one-line fix where known).
# A failing suites, verify or gate output that holds one is parked, never sent to a builder.
ENV_SIGNATURES: tuple[tuple[str, str], ...] = (
    ("Executable doesn't exist", _PLAYWRIGHT),  # a browser the test runner never installed
    ("Cannot connect to the Docker daemon", "start the container runtime (Docker)"),
    ("Cannot connect to Podman", "start the container runtime (`podman machine start`)"),
    ("ECONNREFUSED 127.0.0.1", "start the local service the check talks to"),
    ("address already in use", "stop the process that holds the port"),
    ("EADDRINUSE", "stop the process that holds the port"),
    ("ENOSPC", "free disk space"),
    ("No space left on device", "free disk space"),
    ("gcloud auth login", _LOGIN),
    ("Reauthentication required", _LOGIN),
    ("not logged in", "log in to the CLI the check names"),
    ("ended twice without a result", "see what ends it (a restart, too little memory)"),
)
_ENV_RX = tuple((re.compile(re.escape(sig), re.I), sig, fix) for sig, fix in ENV_SIGNATURES)
TIMEOUT_LIKE = re.compile(r"timeout|timed out|exceeded", re.I)  # a failure worth a base re-run


def environment(text: str) -> tuple[str, str] | None:
    """(the signature, the fix hint or "") of the first machine-state signature in `text`, else
    None: the failure says the environment broke, and no builder can fix that."""
    return next(((sig, fix) for rx, sig, fix in _ENV_RX if rx.search(text)), None)


def park_reason(signature: str, fix: str = "") -> str:
    """The reason an environment failure parks the run with; a plain `factory resume` retries."""
    return f"{ENVIRONMENT} {signature}; fix: {fix or 'fix it'}, then `factory resume`"


def environment_park(reason: str) -> bool:
    """True for a park reason made by `park_reason` (also one a parent run copied from a child):
    the owner needs no question, only the fix and a resume."""
    return bool(_PARKED_ENV.search(reason or ""))


def noise(text: str) -> str:
    """`text` with its numbers and hashes taken out."""
    return _NOISE.sub("#", text)


def cause(text: str) -> str:
    """What a failure is, apart from when it happened: the first failing check's command and its
    first error line (else its first line), with numbers and hashes taken out. "" when the text
    names no check. Two failures with one `cause` are one failure again."""
    head = next((ln for ln in text.splitlines() if ln.startswith("$ ")), "")
    if not head:
        return ""
    body = [ln.strip() for ln in text.split(head, 1)[1].splitlines() if ln.strip()]
    line = next((ln for ln in body if _ERROR.search(ln)), body[0] if body else "")
    return _NOISE.sub("#", f"{re.sub(r' [(]exit .*', '', head)} | {line}".lower())


def spec_ids(root: Path) -> frozenset[str]:
    """The requirement ids of the repo's own specs (`specs/`): the only ones a check may `prove`,
    so a change's requirement that reuses an id never inherits a repo check's pass."""
    return frozenset(
        i
        for f in (root / "specs").rglob("*.md")
        for i in _REQ.findall(f.read_text(errors="replace"))
    )


def credited(c: dict[str, Any], own: frozenset[str], slug: str = "") -> list[str]:
    """The requirement ids check `c` proves: a bare `req-n` of the repo's specs, or the running
    change's own `<slug>:req-n` (its delta's id, named for this change only, so another change
    that reuses the id inherits nothing)."""
    out = []
    for r in c.get("proves") or []:
        name, _, req = str(r).rpartition(":")
        if (not name and req in own) or (slug and name == slug and _REQ.fullmatch(req)):
            out.append(req)
    return out


UNCHECKED = (
    "final verify: unchecked: no check ran for a change that touches code. Put the project's "
    "checks in .factory/factory.yaml, or write `checks: []` and a `checks_reason` to opt out."
)
NO_CHECKS_WARNING = "WARN: no checks configured; put the project's checks in .factory/factory.yaml"
# what 1.x ledger.code_sha leaves out of "the code under test": a change inside these is not code
NOT_CODE = ("changes/", "specs/", ".factory/")


@dataclass
class Outcome:
    ok: bool = True
    proved: list[str] = field(default_factory=list)
    transcript: str = ""
    ran: bool = False
    env: bool = False  # the environment failed (setup, command not found), not the code
    commands: list[str] = field(default_factory=list)  # the checks that ran
    selected: list[str] = field(default_factory=list)  # the same, each with its folder
    skipped: list[str] = field(default_factory=list)  # a `when` that did not match the diff
    uncovered: list[str] = field(default_factory=list)  # changed code no check that ran covers
    unchecked: bool = False  # no check ran for a change that touches code
    opted_out: str = ""  # `checks: []` and a `checks_reason`: unchecked on purpose, with why
    data: list[str] = field(default_factory=list)  # the data rule pack's findings, each one line
    failed: list[tuple[str, int, str]] = field(default_factory=list)  # (command, exit, output)
    known_red: list[str] = field(default_factory=list)  # `knownRed` checks failing as on the base
    verdicts: dict[str, str] = field(default_factory=dict)  # a timeout vs the base, per command

    def tails(self, limit: int = TAIL) -> str:
        """Each failing check's own tail under its command, sharing `limit` characters: one noisy
        check never hides another's error. Without a failing check (an environment or git
        failure), the end of the transcript."""
        if not self.failed:
            return self.transcript[-limit:]
        each = max(limit // len(self.failed), 120)
        out = []
        for cmd, rc, text in self.failed:
            head = f"$ {cmd} (exit {rc})\n"
            out.append(head + text.strip()[-max(each - len(head), 80) :])
        return "\n".join(out)

    def said(self) -> str:
        """`tails` as a repair gets it: what its files are read from, then more to read."""
        short, more = self.tails(), self.tails(LONG)
        return short if more == short else f"{short}\n{TO_READ}\n{more}"

    @property
    def blocks(self) -> bool:
        """An unchecked release candidate is refused, unless the repo opted out in writing."""
        return self.unchecked and not self.opted_out

    @property
    def status(self) -> str:
        return "fail" if not self.ok else "unchecked" if self.unchecked else "pass"

    def header(self) -> str:
        """The receipt's first lines: what ran, what was skipped, what no check covers."""
        out = [
            f"RESULT: {self.status}" + (f" (opted out: {self.opted_out})" if self.opted_out else "")
        ]
        for name, items in (("ran", self.commands), ("skipped", self.skipped),
                            ("uncovered", self.uncovered)):  # fmt: skip
            out.append(f"{name}: {', '.join(items) if items else '-'}")
        if self.known_red:
            out.append(f"known-red: {', '.join(self.known_red)}")
        if self.data:
            out.append(f"data-rules: {len(self.data)} line(s) below")
        return "\n".join(out)


def configured(root: Path) -> list[dict[str, Any]]:
    file = settings_file(root)
    raw = yaml.safe_load(file.read_text()) if file.is_file() else None
    listed = raw.get("checks") if isinstance(raw, dict) else None
    if isinstance(listed, list):
        return [c for c in listed if isinstance(c, dict) and isinstance(c.get("command"), str)]
    return [{"command": DEFAULT}] if (root / "scripts" / "ci-local").is_file() else []


def known_red(root: Path, block: dict[str, Any] | None = None) -> list[dict[str, str]]:
    """The checks listed as known red: `knownRed` in `.factory/factory.yaml` plus the plan's own
    (`block`). A malformed entry is skipped here; `known_red_errors` is what names it."""
    file = settings_file(root)
    raw = yaml.safe_load(file.read_text()) if file.is_file() else None
    listed = [*(raw.get("knownRed") or [] if isinstance(raw, dict) else []),
              *((block or {}).get("knownRed") or [])]  # fmt: skip
    out: dict[str, dict[str, str]] = {}
    for e in listed if isinstance(listed, list) else []:
        if isinstance(e, dict) and not known_red_errors([e]):
            out.setdefault(e["command"], {"command": e["command"], "why": e["why"]})
    return list(out.values())


def opt_out(root: Path) -> str:
    """The reason in `checks_reason` when the repo wrote `checks: []` on purpose, else "" (an
    absent `checks` key is no opt-out, and neither is an empty list without a reason)."""
    file = settings_file(root)
    raw = yaml.safe_load(file.read_text()) if file.is_file() else None
    if not isinstance(raw, dict) or raw.get("checks") != []:
        return ""
    return str(raw.get("checks_reason") or "").strip()


def missing(root: Path) -> str:
    """One line when the repo names no check and did not opt out: the rule `_run_checks` applies
    to a change that touches code (`unchecked`, which blocks the release), said before any build."""
    if configured(root) or opt_out(root):
        return ""
    return (
        f"no checks in {settings_file(root)}: the release would park `unchecked`. Add one, "
        'e.g. `checks: [{command: "npm test"}]`, or write `checks: []` and a `checks_reason` '
        "to opt out."
    )


def is_code(path: str) -> bool:
    return path != "plan.md" and not path.startswith(NOT_CODE)


def _touches(paths: list[str], folder: str) -> bool:
    folder = folder.strip("/")
    return any(p == folder or p.startswith(f"{folder}/") for p in paths)


def named(c: dict[str, Any]) -> str:
    """One configured check: its command and its folder (two folders may share a command)."""
    return f"{c['command']} (in {c['dir']})" if c.get("dir") else str(c["command"])


def red_then(
    row: dict[str, Any], checks: list[dict[str, Any]], known: list[dict[str, str]]
) -> list[str] | None:
    """The checks a passing `kind: checks` record counts as known red: they failed, so they prove
    nothing. None when the record is no pass today: it does not say which failed (an engine before
    2.25.24 filed it), or a check it excused is not listed as known red any more."""
    listed = {e["command"] for e in known}
    red = row.get("knownRed")
    if not isinstance(red, list) or set(red) - {named(c) for c in checks if c["command"] in listed}:
        return None
    return red


def _passed_before(
    kit: Kit, candidate: str, checks: list[dict[str, Any]], setup: str,
    known: list[dict[str, str]], base: str = "",
) -> tuple[str, list[str]] | None:  # fmt: skip
    """The code sha and the known red checks when the ledger's `kind: checks` record says these very
    checks (command and folder, in this order) passed on this very tree after this very setup,
    compared with this very base, else None. Anything else always runs again; so does anything that
    did not pass. Only the newest such record counts."""
    tree, sha = kit.change.tree(candidate, kit.cwd), kit.change.code_sha(candidate, kit.cwd)
    want = [named(c) for c in checks]
    for r in reversed(kit.change.records() if tree else []):
        if (
            r.get("t") == "evidence" and r.get("kind") == "checks" and r.get("result") == "PASS"
            and r.get("tree") == tree and r.get("selected") == want and r.get("base") == base
            and r.get("setup", "") == setup
        ):  # fmt: skip
            red = red_then(r, checks, known)
            return None if red is None else (str(sha), red)
    return None


def run_checks(
    kit: Kit, candidate: str, base: str = "", setup: str = "",
    known: list[dict[str, str]] | None = None,
) -> Outcome:
    """The repo's checks, then the data rule pack: a broken data rule fails the candidate here.
    `known`: the checks red on the base on purpose (`known_red`; default the repo's own list)."""
    out = _run_checks(kit, candidate, base, setup, known_red(kit.cwd) if known is None else known)
    changed = None
    if base:
        rc, names = kit.shell.run(["git", "diff", "--name-only", f"{base}...{candidate}"], kit.cwd)
        changed = [ln.strip() for ln in names.splitlines() if ln.strip()] if rc == 0 else None
    return data.apply(kit, candidate, base, out, changed)


def _red_on_base(kit: Kit, base: str, setup: str, c: dict[str, Any]) -> str | None:
    """The `cause` of check `c` failing on the base, "" when it passes there, None when it cannot
    be run there."""
    wt = Path(tempfile.mkdtemp(prefix="factory-base-checks-"))
    if kit.shell.run(["git", "worktree", "add", "--detach", str(wt), base], kit.cwd)[0] != 0:
        shutil.rmtree(wt, ignore_errors=True)
        return None
    try:
        if setup and kit.shell.run(["bash", "-c", setup], wt)[0] != 0:
            return None
        where = wt / str(c["dir"]) if c.get("dir") else wt
        rc, text = kit.shell.run(["bash", "-c", str(c["command"])], where)
        return "" if rc == 0 else cause(f"$ {c['command']} (exit {rc})\n{text}")
    finally:
        kit.shell.run(["git", "worktree", "remove", "--force", str(wt)], kit.cwd)
        shutil.rmtree(wt, ignore_errors=True)  # git gives up on a big one that takes too long


def _verdict(out: Outcome, cmd: str, on_base: str | None) -> str:
    """A timeout is compared with the base once (not three times: the cost stays one extra run):
    `regression` when it passes there, `pre-existing` when it fails there too. Said to the builder
    in the failure's own text; nothing when the base cannot be run."""
    if on_base is None:
        return ""
    out.verdicts[cmd] = "pre-existing" if on_base else "regression"
    return "\n" + (
        "pre-existing: this check also fails on the base, so a timeout is not this change's doing"
        if on_base
        else "regression: this check passes on the base and times out here, so look for what "
        "this change altered (a renamed element, a slower path), not for load"
    )


def _run_checks(
    kit: Kit, candidate: str, base: str = "", setup: str = "",
    known: list[dict[str, str]] | None = None,
) -> Outcome:
    checks = configured(kit.cwd)
    changed: list[str] | None = None  # None: the diff is unknown, which counts as touching code
    if base:
        rc, names = kit.shell.run(["git", "diff", "--name-only", f"{base}...{candidate}"], kit.cwd)
        if rc == 0:
            changed = [ln.strip() for ln in names.splitlines() if ln.strip()]
        elif any(c.get("when") for c in checks):
            return Outcome(
                False, [], f"$ git diff --name-only {base}...{candidate} (exit {rc})\n{names}", True
            )
    code = [p for p in changed if is_code(p)] if changed is not None else []
    touches_code = changed is None or bool(code)
    out = Outcome(ran=True, opted_out=opt_out(kit.cwd))
    if not checks:  # no check ran: a change that touches code is unchecked, never a pass
        out.transcript, out.unchecked = NO_CHECKS_WARNING, touches_code
        return out
    if changed is not None:
        out.skipped = [
            f"{c['command']} (when {c['when']})"
            for c in checks
            if c.get("when") and not _touches(changed, str(c["when"]))
        ]
        checks = [c for c in checks if not c.get("when") or _touches(changed, str(c["when"]))]
        if not checks:
            out.transcript = "no check applies to the changed paths"
            out.unchecked, out.uncovered = touches_code, code
            return out
    own, slug = spec_ids(kit.cwd), str(getattr(kit.change, "slug", "") or "")
    out.commands = [str(c["command"]) for c in checks]
    out.selected = [named(c) for c in checks]
    if changed is not None and all(c.get("when") for c in checks):  # nothing covers the rest
        out.uncovered = [p for p in code if not any(_touches([p], str(c["when"])) for c in checks)]
    if cached := _passed_before(kit, candidate, checks, setup, known or [], base):
        out.known_red = cached[1]
        out.transcript = f"cached: these checks already passed on this code ({cached[0]})"
        out.proved = [
            r for c in checks if named(c) not in out.known_red for r in credited(c, own, slug)
        ]
        return out
    from factory_engine.gate_run import heavy_slot  # lazy: gate_run imports the plan checker

    with heavy_slot(kit.cwd, "the repo's checks"):
        return _in_fresh_tree(kit, candidate, base, setup, known, checks, out, own, slug)


def _in_fresh_tree(
    kit: Kit, candidate: str, base: str, setup: str, known: list[dict[str, str]] | None,
    checks: list[dict[str, Any]], out: Outcome, own: Any, slug: str,
) -> Outcome:  # fmt: skip
    wt = Path(tempfile.mkdtemp(prefix="factory-checks-"))
    added, why = kit.shell.run(["git", "worktree", "add", "--detach", str(wt), candidate], kit.cwd)
    if added != 0:
        shutil.rmtree(wt, ignore_errors=True)
        return Outcome(
            False, [], f"checks: no fresh worktree of {candidate}: {why.strip()[-300:]}", True
        )
    try:
        if setup:  # the plan's own setup, as 1.x runs it: a fresh tree has no deps
            rc, text = kit.shell.run(["bash", "-c", setup], wt)
            if rc != 0:
                out.ok, out.env = False, True
                out.transcript = f"$ {setup} (exit {rc})\n{text}".rstrip()
                return out
        log, env = [], []
        for c in checks:  # every check runs: the first red one hides nothing behind it
            where = wt / str(c["dir"]) if c.get("dir") else wt
            rc, text = kit.shell.run(["bash", "-c", str(c["command"])], where)
            log.append(f"$ {c['command']} (exit {rc})\n{text}".rstrip())
            if rc == 0:
                out.proved += credited(c, own, slug)
                continue
            cmd = str(c["command"])
            if base and any(e["command"] == cmd for e in known or []) and (
                cause(log[-1]) == _red_on_base(kit, base, setup, c)
            ):  # red on the base the same way: known, not this change's failure
                out.known_red.append(named(c))
                log[-1] = f"known red (as on the base): {log[-1]}"
                continue
            out.ok = False
            is_env = rc == 127 or "command not found" in text or environment(text) is not None
            env.append(is_env)
            if base and not is_env and TIMEOUT_LIKE.search(text):
                text += _verdict(out, cmd, _red_on_base(kit, base, setup, c))
            out.failed.append((cmd, rc, text))
        out.env = bool(env) and all(env)  # a code failure beside it is still the builder's
        out.transcript = "\n".join(log)
        leftovers.note_generated(wt)
    finally:
        kit.shell.run(["git", "worktree", "remove", "--force", str(wt)], kit.cwd)
        shutil.rmtree(wt, ignore_errors=True)  # git gives up on a big one that takes too long
    if not out.ok:
        out.proved = []
    return out
