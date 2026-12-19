"""The runtime-verification layer (Lauren Tan's verify skill and feature map), checked by code.

Three jobs, all deciding in code what an agent only claims:

* `factory verify-setup`: an agent writes `.claude/skills/verify/` (launch, doctor, drive,
  evidence, cleanup, isolation) and a feature map, and must prove it once. `setup_eval` is the
  handover gate: the skill has its sections, every feature file its four headings, and the
  agent's own transcript shows launch, doctor, one drive and cleanup in that order, with the
  evidence still on disk after cleanup.
* `factory sweep`: `maintain_run` (native step `maintain-verify`) reads every feature from source
  (one read-only agent each, in parallel), then one agent drives every feature live. Outcome
  `clean`, `changed` (one commit on one branch and one PR that touches only the skill folder) or
  `blocked` (with the reason). `skipped` when the repo has no verify skill yet.
* `factory fuzz`: `fuzz_eval` accepts a regression only when its repro command appears in the
  agent's own transcript with the observed (failing) line, `findings.prove`.
"""

from __future__ import annotations

import os
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory_engine.agents.parse import tool_runs
from factory_engine.ports import Result, StepCall
from factory_engine.profiles import VERIFY_DRAFT, VERIFY_SKILL
from factory_engine.stepkit import review
from factory_engine.stepkit.findings import _compact, prove
from factory_engine.stepkit.kit import Kit, Shell

FEATURES = f"{VERIFY_SKILL}/references/features"
EVIDENCE = (
    ".factory/verify-evidence"  # inside a checkout; never committed (the commit is `add`ed by path)
)
SECTIONS = ("launch", "doctor", "drive", "evidence", "cleanup", "isolation")
FEATURE_H2 = ("sub-features", "how to get to it", "driving it", "gotchas")
PLACEHOLDER = re.compile(r"\b(TODO|TBD|FIXME)\b|<fill|\[placeholder", re.I)
PARALLEL = 3  # read-only readers at a time
STEPS = ("launch", "doctor", "drive", "cleanup")  # the proof, in the order they must appear
IDENTITY = ["-c", "user.name=factory", "-c", "user.email=factory@localhost"]
GIT_READS = ["git log *", "git show *", "git grep *", "git ls-files *", "git rev-parse *"]


def install(root: Path) -> None:
    """The agent's draft folder becomes the skill: code writes `.claude/`, the agent cannot."""
    draft = root / VERIFY_DRAFT
    if draft.is_dir():
        shutil.rmtree(root / VERIFY_SKILL, ignore_errors=True)
        shutil.copytree(draft, root / VERIFY_SKILL)


def stage(root: Path) -> None:
    """The skill as it stands becomes the draft folder the maintenance driver edits."""
    shutil.rmtree(root / VERIFY_DRAFT, ignore_errors=True)
    shutil.copytree(root / VERIFY_SKILL, root / VERIFY_DRAFT)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "x"


# ---- the skill and the feature map on disk ----


def feature_files(root: Path) -> list[Path]:
    folder = root / FEATURES
    return sorted(p for p in folder.glob("*.md") if p.name.lower() != "readme.md")


def _headings(text: str, level: str) -> list[str]:
    return [m.group(1).strip().lower() for m in re.finditer(rf"^{level}\s+(.+?)\s*$", text, re.M)]


def check_skill(root: Path) -> list[str]:
    """What is wrong with the verify skill and feature map under `root`, as one line each."""
    skill = root / VERIFY_SKILL / "SKILL.md"
    if not skill.is_file():
        return [f"{VERIFY_SKILL}/SKILL.md does not exist"]
    text = skill.read_text(errors="replace")
    bad: list[str] = []
    front = re.match(r"---\n(.*?)\n---", text, re.S)
    if not front or not all(k in front.group(1) for k in ("name:", "description:")):
        bad.append("SKILL.md has no frontmatter with `name` and `description`")
    heads = _headings(text, "#{1,3}")
    bad += [
        f"SKILL.md has no `{s}` section"
        for s in SECTIONS
        if not any(h.startswith(s) for h in heads)
    ]
    if "STALE BUILD" not in text:
        bad.append("the doctor must print STALE BUILD when the build is not the checkout's")
    if "DOCTOR OK" not in text:
        bad.append("the doctor must print `DOCTOR OK <short-sha>` (`factory doctor --port <n>`)")
    if PLACEHOLDER.search(text):
        bad.append("SKILL.md still holds a placeholder (TODO, TBD, <fill)")
    readme = root / FEATURES / "README.md"
    feats = feature_files(root)
    if not readme.is_file():
        bad.append(f"{FEATURES}/README.md (the index) does not exist")
    if not feats:
        bad.append(f"{FEATURES}/ holds no feature file")
    index = readme.read_text(errors="replace") if readme.is_file() else ""
    for f in feats:
        body = f.read_text(errors="replace")
        h2 = _headings(body, "##")
        bad += [
            f"{f.name}: no `## {w}` section"
            for w in FEATURE_H2
            if not any(x.startswith(w) for x in h2)
        ]
        if PLACEHOLDER.search(body):
            bad.append(f"{f.name}: still holds a placeholder")
        if f.stem not in index:
            bad.append(f"the index does not list {f.name}")
    return bad


# ---- the handover gate ----


def _ran(step: Any, runs: list[tuple[str, str]], start: int) -> int | None:
    """Index of the first Bash call at or after `start` that ran `step.command` and printed
    (a compacted prefix of) `step.observed`: the agent's own transcript, never its words."""
    if not isinstance(step, dict):
        return None
    cmd = " ".join(str(step.get("command") or "").split())
    seen = _compact(step.get("observed"))[:80]
    if not cmd or not seen:
        return None
    for i in range(start, len(runs)):
        ran, out = runs[i]
        if cmd in " ".join(ran.split()) and seen in _compact(out):
            return i
    return None


def _proof_problems(out: dict[str, Any], runs: list[tuple[str, str]] | None) -> list[str]:
    if runs is None:
        return ["no transcript to check the proof against"]
    raw = out.get("proof")
    proof: dict[str, Any] = raw if isinstance(raw, dict) else {}
    bad: list[str] = []
    at = 0
    for name in STEPS:
        i = _ran(proof.get(name), runs, at)
        if i is None:
            bad.append(
                f"proof.{name}: its command and a line it printed are not in your own run, in order"
            )
        else:
            at = i + 1
    return bad


def _evidence_problems(root: Path, out: dict[str, Any]) -> list[str]:
    files = [str(p) for p in out.get("evidence") or [] if str(p).strip()]
    if not files:
        return ["no evidence is named"]
    skill = (root / VERIFY_SKILL).resolve()
    bad: list[str] = []
    for f in files:
        p = (root / f).resolve()
        if skill in (p, *p.parents):
            bad.append(f"evidence {f} sits inside the skill folder: it would ship in the PR")
        elif not (p.is_file() and p.stat().st_size or p.is_dir() and any(p.iterdir())):
            bad.append(f"evidence {f} is missing or empty after cleanup")
    return bad


def setup_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """The handover gate: refuse (once more, with these lines) unless the skill, the feature map,
    the proof and the evidence all check out."""
    out = doc.get("output") or {}
    install(kit.cwd)
    bad = check_skill(kit.cwd)
    stems = {f.stem for f in feature_files(kit.cwd)}
    if out.get("feature") not in stems:
        bad.append(f"`feature` must be one of the mapped features: {sorted(stems)}")
    bad += _proof_problems(out, review.transcript(doc, kit))
    bad += _evidence_problems(kit.cwd, out)
    if bad:
        return {
            "outcome": "refused",
            "retry": True,
            "log": "the handover gate refused: " + "; ".join(bad),  # one line: the run's reason
        }
    return {
        "outcome": "ready",
        "log": f"proved on `{out['feature']}`, {len(stems)} feature file(s)",
    }


# ---- git around the skill folder ----


def add_worktree(
    shell: Shell, repo: Path, path: Path, branch: str | None, ref: str = "HEAD"
) -> str:
    """'' on success, else git's own words."""
    argv = [
        "git",
        "worktree",
        "add",
        "-q",
        *(["-b", branch] if branch else ["--detach"]),
        str(path),
        ref,
    ]
    code, text = shell.run(argv, repo)
    return "" if code == 0 else text.strip()[-300:]


def drop_worktree(shell: Shell, repo: Path, path: Path) -> None:
    shell.run(["git", "worktree", "remove", "--force", str(path)], repo)


def changed_paths(shell: Shell, wt: Path) -> list[str]:
    _, out = shell.run(
        ["git", "status", "--porcelain", "--untracked-files=all", "--", VERIFY_SKILL], wt
    )
    return [ln[3:].strip().strip('"') for ln in out.splitlines() if len(ln) > 3]


def changed_files(shell: Shell, wt: Path) -> list[str]:
    """The files of the last commit in `wt`."""
    return shell.run(["git", "show", "--name-only", "--format=", "HEAD"], wt)[1].split()


def commit_skill(shell: Shell, wt: Path, message: str) -> str:
    """Commit the skill folder and nothing else; '' on success, else the reason."""
    shell.run(["git", "add", "--", VERIFY_SKILL], wt)
    code, text = shell.run(["git", *IDENTITY, "commit", "-q", "-m", message], wt)
    return "" if code == 0 else text.strip()[-300:]


def open_pr(
    shell: Shell, wt: Path, branch: str, base: str, title: str, body: str
) -> tuple[str, str]:
    """Push the branch and open the PR: (url, '') or ('', the reason)."""
    code, text = shell.run(["git", "push", "-q", "-u", "origin", branch], wt)
    if code != 0:
        return "", f"git push failed: {text.strip()[-300:]}"
    argv = ["gh", "pr", "create", "--head", branch, "--title", title, "--body", body]
    code, text = shell.run([*argv, *(["--base", base] if base else [])], wt)
    return (
        (text.strip().splitlines()[-1], "")
        if code == 0 and text.strip()
        else ("", f"gh pr create failed: {text.strip()[-300:]}")
    )


def current_branch(shell: Shell, repo: Path) -> str:
    code, out = shell.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], repo)
    name = out.strip()
    return name if code == 0 and name != "HEAD" else ""


# ---- maintain-verify (native: the sweep's step) ----

READER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["feature", "summary", "drift", "recipe"],
    "properties": {
        "feature": {"type": "string"},
        "summary": {"type": "string"},
        "entryPoints": {"type": "array", "items": {"type": "string"}},
        "drift": {"type": "array", "items": {"type": "string"}},  # `claim: source citation`
        "recipe": {"type": "string"},  # one live-verification recipe
    },
}
DRIVER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["features"],
    "properties": {
        "features": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["feature", "verdict"],
                "properties": {
                    "feature": {"type": "string"},  # the feature file's name without `.md`
                    "verdict": {"enum": ["verified", "unreachable", "broken"]},
                    "proof": {
                        "type": "object",
                        "properties": {
                            "command": {"type": "string"},
                            "observed": {"type": "string"},
                        },
                    },
                    "prerequisite": {"type": "string"},
                    "route": {"type": "string"},
                    "note": {"type": "string"},
                },
            },
        },
        "fixes": {"type": "array", "items": {"type": "string"}},
        "productGaps": {"type": "array", "items": {"type": "string"}},
        "blocked": {"type": "string"},
    },
}


def _visit(
    call: StepCall, prompt: str, inputs: dict[str, Any], role: str, wt: Path, schema: dict[str, Any]
) -> StepCall:
    return StepCall(
        call.step,
        "run",
        prompt,
        call.visit,
        call.iteration,
        inputs,
        role=role,
        cwd=str(wt),
        schema=schema,
    )


def coverage_problems(
    feats: list[Path], rows: list[Any], runs: list[tuple[str, str]] | None
) -> list[str]:
    """Every feature file needs one row: `verified` with a drive in the driver's own transcript,
    or `unreachable` naming the prerequisite and the route it tried. `broken` is a product gap."""
    by = {str(r.get("feature")): r for r in rows if isinstance(r, dict)}
    bad: list[str] = []
    for f in feats:
        r = by.get(f.stem)
        if r is None:
            bad.append(f"{f.stem}: not driven")
        elif r.get("verdict") == "verified" and (
            runs is None or _ran(r.get("proof"), runs, 0) is None
        ):
            bad.append(f"{f.stem}: `verified` without a drive in the driver's own run")
        elif r.get("verdict") == "unreachable" and not (r.get("prerequisite") and r.get("route")):
            bad.append(f"{f.stem}: `unreachable` needs the prerequisite and the route tried")
    return bad


SCRIPT_LINE = re.compile(r"^script:[ \t]*(\S+)[ \t]*$", re.M)


def feature_script(f: Path) -> Path | None:
    """The executable drive script a feature file names (`script: <file>`, relative to the feature
    file), else `<feature>.drive.sh` beside it; None when there is none or it is not executable."""
    named = SCRIPT_LINE.search(f.read_text(errors="replace"))
    path = f.parent / (named.group(1) if named else f"{f.stem}.drive.sh")
    ok = path.is_file() and os.access(path, os.X_OK) and path.resolve().is_relative_to(f.parent)
    return path if ok else None


def run_scripts(
    shell: Shell, wt: Path, feats: list[Path]
) -> tuple[list[dict[str, Any]], list[Path]]:
    """Run each feature's drive script in `wt`, judged by its exit code and output: a passing one
    is a `verified` row with the output as its proof; a feature with no script, or a failing one,
    is returned for the agent driver (its failure is the agent's starting note)."""
    rows: list[dict[str, Any]] = []
    todo: list[Path] = []
    for f in feats:
        run = feature_script(f)
        if run is None:
            todo.append(f)
            continue
        code, out = shell.run([str(run)], wt)
        if code == 0:
            last = next((ln for ln in reversed(out.splitlines()) if ln.strip()), "")
            rows.append({"feature": f.stem, "verdict": "verified", "script": run.name,
                         "proof": {"command": run.name, "observed": last[:200]}})  # fmt: skip
        else:
            todo.append(f)
    return rows, todo


def _read_log(env: Any, call: StepCall) -> list[tuple[str, str]] | None:
    p = env.ctx.log_path(call)
    return tool_runs(p.read_text(errors="replace")) if p.is_file() else None


def maintain_run(call: StepCall, env: Any) -> Result:
    cwd = Path(call.cwd) if call.cwd else env.ctx.cwd
    feats = feature_files(cwd)
    if not (cwd / VERIFY_SKILL / "SKILL.md").is_file():
        return _out("skipped", "no verify skill here: run `factory verify-setup`")
    if not feats:
        return _out("blocked", f"{FEATURES}/ holds no feature file")
    shell, base = env.shell, current_branch(env.shell, cwd)
    wt = env.ctx.runs / "verify-wt"
    branch = f"factory/verify-{datetime.now(UTC):%Y%m%d-%H%M%S}"
    start = shell.run(["git", "rev-parse", "HEAD"], cwd)[1].strip()
    if why := add_worktree(shell, cwd, wt, branch):
        return _out("blocked", f"could not make a worktree: {why}")
    try:
        return _maintain(call, env, cwd, wt, branch, base)
    finally:
        drop_worktree(shell, cwd, wt)
        if shell.run(["git", "rev-parse", branch], cwd)[1].strip() == start:
            shell.run(["git", "branch", "-D", branch], cwd)  # nothing was committed on it


def _maintain(call: StepCall, env: Any, cwd: Path, wt: Path, branch: str, base: str) -> Result:
    scripted, feats = run_scripts(
        env.shell, wt, feature_files(wt)
    )  # the committed files, a passing script costs no model call
    if not feats:
        return _out(
            "clean", f"{len(scripted)} feature(s) driven by their scripts", {"features": scripted}
        )

    def read(f: Path) -> Result:
        ins = {"reviewer": slug(f.stem), "feature": f"{FEATURES}/{f.name}", "commands": GIT_READS}
        got: Result = env.agent.run(
            _visit(call, "maintain-verify/reader.md", ins, "verify-reader", wt, READER_SCHEMA)
        )
        return got

    with ThreadPoolExecutor(PARALLEL) as ex:
        reads = list(ex.map(read, feats))
    if quota := next((r.unavailable for r in reads if r.unavailable), ""):
        return Result(unavailable=quota, log=quota)
    gone = [f.stem for f, r in zip(feats, reads, strict=True) if not isinstance(r.output, dict)]
    if gone:
        return _out("blocked", f"no source report for: {', '.join(gone)}")
    reports = {f.stem: r.output for f, r in zip(feats, reads, strict=True)}
    ins = {
        "skill": VERIFY_DRAFT,
        "evidenceDir": EVIDENCE,
        "features": [{"name": f.stem, "report": reports[f.stem]} for f in feats],
    }
    stage(wt)
    drive = _visit(call, "maintain-verify/prompt.md", ins, "verify-driver", wt, DRIVER_SCHEMA)
    said = env.agent.run(drive)
    if said.unavailable:
        return Result(unavailable=said.unavailable, log=said.unavailable)
    install(wt)
    shutil.rmtree(wt / VERIFY_DRAFT, ignore_errors=True)
    out = said.output if isinstance(said.output, dict) else {}
    if out.get("blocked"):
        return _out("blocked", str(out["blocked"]), out)
    if bad := coverage_problems(feats, out.get("features") or [], _read_log(env, drive)):
        return _out("blocked", "the live pass did not cover every feature: " + "; ".join(bad), out)
    out = {**out, "features": [*scripted, *(out.get("features") or [])]}
    gaps = [str(g) for g in out.get("productGaps") or []]
    gaps += [
        f"{r['feature']}: {r.get('note', 'broken')}"
        for r in out.get("features") or []
        if r.get("verdict") == "broken"
    ]
    if not changed_paths(env.shell, wt):
        return _out(
            "clean",
            f"{len(feats) + len(scripted)} feature(s) read and driven, nothing to correct",
            out,
            gaps,
        )
    if bad := check_skill(wt):
        return _out(
            "blocked", "the corrected skill fails its own check: " + "; ".join(bad), out, gaps
        )
    fixes = [str(x) for x in out.get("fixes") or []]
    if why := commit_skill(env.shell, wt, "factory: refresh the verify skill and feature map"):
        return _out("blocked", f"could not commit the correction: {why}", out, gaps)
    body = "## Corrections\n\n" + "\n".join(f"- {x}" for x in fixes or ["see the diff"])
    body += "\n\nOnly `.claude/skills/verify/` changes; each correction was re-driven live."
    url, why = open_pr(env.shell, wt, branch, base, "factory: refresh the verify skill", body)
    if why:
        return _out(
            "blocked",
            f"a proven correction could not ship ({why}); it is on branch {branch}",
            out,
            gaps,
        )
    return _out(
        "changed",
        f"one PR, only {VERIFY_SKILL}/: {url}",
        {**out, "branch": branch, "pr": url},
        gaps,
    )


def _out(
    status: str, why: str, extra: dict[str, Any] | None = None, gaps: list[str] | None = None
) -> Result:
    out = {**(extra or {}), "status": status, "why": why, "productGaps": gaps or []}
    return Result(output=out, log=f"{status}: {why}")


def maintain_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    out = doc.get("output") or {}
    status = (
        out.get("status")
        if out.get("status") in ("clean", "changed", "blocked", "skipped")
        else "blocked"
    )
    items = [{"reason": f"verify skill: product gap: {g}"} for g in out.get("productGaps") or []]
    reply: dict[str, Any] = {"outcome": status, "log": str(out.get("why") or "")}
    return {**reply, "items": items} if items else reply


# ---- fuzz ----


_DOCTOR_OK = re.compile(r"^DOCTOR OK ([0-9a-f]{4,40})\s*$", re.M)


_HEX = re.compile(r"\b[0-9a-f]{7,40}\b")


def _identified(build: str, runs: list[tuple[str, str]], skill: str) -> tuple[int, str] | None:
    """(index, line) of the first run that shows the checked-out build: a `DOCTOR OK <sha>` line, or
    the output of a repository-defined identity check (the skill's doctor or a `build-id` command,
    or any command the skill itself spells out; never an echo) that names the sha."""
    known = " ".join(skill.split())
    for i, (cmd, out) in enumerate(runs):
        text = " ".join(cmd.split())
        own = not re.match(r"(echo|printf)\b", text) and (
            re.search(r"\b(doctor|build-id)\b", text) or text in known
        )
        for line in out.splitlines():
            shown = [m.group(1) for m in _DOCTOR_OK.finditer(line)]
            if own:
                shown += _HEX.findall(line.lower())
            if any(m.startswith(build) or build.startswith(m) for m in shown):
                return i, line.strip()
    return None


def drive_coverage(
    out: dict[str, Any], runs: list[tuple[str, str]] | None, kit: Kit
) -> tuple[str, str, dict[str, Any]]:
    """("complete" | "partial" | "unusable", why, record): was the right build driven, and how much
    of the feature map. Unusable: no build named, not the checkout's, no identity check for it in
    the driver's own run, or no feature driven. A feature counts when its row's action and a line it
    printed come after the identity check, in a run no other row and not the identity check uses.
    Partial: a feature undriven or unreachable, or no property checked. Only a complete drive can
    be `clean`. The record (identity, driven rows) is kept in the report."""
    build = str(out.get("build") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{7,40}", build):
        return (
            "unusable",
            "the report names no build (`build`: the commit sha the doctor printed)",
            {},
        )
    head = kit.shell.run(["git", "rev-parse", "HEAD"], kit.cwd)[1].strip().lower()
    if re.fullmatch(r"[0-9a-f]{40}", head) and not head.startswith(build):
        return "unusable", f"it drove {build}, not the checkout {head[:12]}", {}
    skill = kit.cwd / VERIFY_SKILL / "SKILL.md"
    who = _identified(
        build, runs or [], skill.read_text(errors="replace") if skill.is_file() else ""
    )
    if who is None:
        why = f"no `DOCTOR OK {build}` line (or the repo's doctor / `build-id` output naming it)"
        return "unusable", f"{why} in the driver's own run", {}
    at, line = who
    rows = [r for r in out.get("features") or [] if isinstance(r, dict)]
    used, driven = {at}, []
    for r in rows:
        i = _ran(r.get("proof"), runs or [], at + 1) if r.get("verdict") == "verified" else None
        if i is not None and i not in used:
            used.add(i)
            driven.append({"feature": str(r.get("feature")), "command": r["proof"]["command"],
                           "observed": r["proof"]["observed"]})  # fmt: skip
    record = {"identity": {"command": runs[at][0] if runs else "", "observed": line},
              "driven": driven}  # fmt: skip
    if not driven:
        why = "it drove no feature (no `verified` row with its own action after the build check)"
        return "unusable", why, record
    names = {d["feature"] for d in driven}
    bad = coverage_problems(feature_files(kit.cwd), rows, None)
    bad += [
        f"{r.get('feature')}: `verified` without its own drive after the build check"
        for r in rows
        if r.get("verdict") == "verified" and str(r.get("feature")) not in names
    ]
    bad += [f"{r.get('feature')}: unreachable" for r in rows if r.get("verdict") == "unreachable"]
    if not [c for c in out.get("checks") or [] if str(c).strip()]:
        bad.append("no property or check named as exercised")
    return ("partial", "; ".join(bad), record) if bad else ("complete", "", record)


def fuzz_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """A regression counts only when its repro command is in the fuzzer's own run with the
    observed line (code marks `accepted`, whatever the agent wrote); the rest is advice."""
    out = dict(doc.get("output") or {})
    runs = review.transcript(doc, kit)
    rows = [dict(r) for r in out.get("regressions") or [] if isinstance(r, dict)]
    for r in rows:
        r["accepted"], r["why"] = prove(r, runs)
    out["regressions"] = rows
    coverage, gap, record = drive_coverage(out, runs, kit)
    out.update(record)
    # what the drive covered is what code proved was driven, never what the agent claims
    out["covered"] = [d["feature"] for d in record.get("driven", [])]
    out["coverage"] = coverage
    out["unreachable"] = [
        str(r.get("feature")) for r in out.get("features") or []
        if isinstance(r, dict) and r.get("verdict") == "unreachable"
    ]  # fmt: skip
    if coverage == "unusable":  # nothing is filed from it, and a reproduced one is still shown
        for r in rows:
            if r["accepted"]:
                r["accepted"], r["why"] = False, f"unusable drive: {gap}"
    taken = [r for r in rows if r["accepted"]]
    items = [
        {"reason": f"fuzz: not filed ({r['why']}): {r.get('title', '?')}"}
        for r in rows
        if not r["accepted"]
    ]
    outcome = "regressions" if taken else {"complete": "clean"}.get(coverage, coverage)
    log = "\n".join(f"{r.get('feature', '?')}: {r.get('title', '?')}" for r in taken)
    reply: dict[str, Any] = {
        "outcome": outcome,
        "log": log if taken or coverage == "complete" else f"{coverage} drive: {gap}",
        "output": out,
    }
    return {**reply, "items": items} if items else reply
