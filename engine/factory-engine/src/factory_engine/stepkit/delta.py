"""delta-apply: the approved delta reaches specs/ once, only on fresh full coverage (A1-6).

Fresh full coverage means a verifier PASS for every requirement of the plan (a requirement whose
work was all dropped is excused) at the current candidate's code SHA and holdout digest. The
entries come from the native parser (`spec_patch.py`), and the result is checked by its `check`,
the same function `integrate` uses, so a patch that goes beyond the delta is undone.
"""

from __future__ import annotations

import re
from typing import Any

from factory_engine import spec_patch
from factory_engine.stepkit import receipts
from factory_engine.stepkit.kit import Kit, inputs, result
from factory_engine.stepkit.simple import status_eval

LINE = r"^\s*-\s*{id}\s*:.*$"


def apply_entries(text: str, entries: list[Any], slug: str) -> tuple[str, list[str]]:
    """The spec text after the entries, and the ids that could not be placed."""
    missing: list[str] = []
    for section, rid, prior, new, _dest in entries:
        rx = re.compile(LINE.format(id=re.escape(rid)), re.M)
        if section == "ADDED":
            if m := rx.search(text):  # an earlier release added it: the same text lands once
                if spec_patch.norm(m.group(0).split(":", 1)[1]) != spec_patch.norm(new):
                    missing.append(rid)
                continue
            text = (
                text.rstrip("\n") + f"\n- {rid}: {new}\n" if text else f"# Spec\n\n- {rid}: {new}\n"
            )
            continue
        m = rx.search(text)
        if not m or (prior is not None and prior not in m.group(0)):
            missing.append(rid)
            continue
        replacement = f"- {rid}: {new}" if section == "MODIFIED" else f"- {rid}: removed by {slug}"
        text = text[: m.start()] + replacement + text[m.end() :]
    return text, missing


def run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    ins = inputs(doc)
    leg = ins["change"]
    milestones = list(ins.get("milestones") or [])
    recs = kit.change.records()
    code = kit.change.code_sha("HEAD", kit.cwd) or ""
    holdout = kit.change.holdout_digest()
    excused = {
        r
        for m in milestones
        for r in m.get("covers", [])
        if r not in receipts.kept_requirements(recs, m)
    }
    gaps = [
        r
        for r in ins.get("requirements") or []
        if r not in excused and not receipts.verified(recs, r, code, holdout)
    ]
    if gaps:
        return result(
            output={"status": "withheld", "undelivered": gaps},
            log=f"no fresh verifier PASS at code {code} for {', '.join(gaps)}",
        )
    message = f"factory: apply the delta of {leg['slug']} to specs/"
    _, done = kit.shell.run(
        ["git", "log", "-1", "--format=%h", "--fixed-strings", f"--grep={message}", "HEAD"], kit.cwd
    )
    if done.strip():  # a base merge sends the candidate round again: the delta lands once
        return result(output={"status": "applied", "files": []}, log=f"already applied in {done}")
    delta_ref = f"{leg['approved']}:changes/{leg['slug']}/delta.md"
    rc, delta = kit.shell.run(["git", "show", delta_ref], kit.cwd)
    if rc != 0:
        return result(output={"status": "conflict", "why": "no delta"}, log=delta[-300:])
    withheld = {*(ins.get("withheld") or []), *receipts.waived(recs)}
    entries = [e for e in spec_patch.entries(delta) if e[1] not in withheld]
    by_file: dict[str, list[Any]] = {}
    for e in entries:
        by_file.setdefault(e[4] or "", []).append(e)
    if "" in by_file:
        return result(output={"status": "conflict", "why": "an entry under no specs/ file"})
    files = []
    for path, ents in by_file.items():
        target = kit.cwd / path
        old = target.read_text() if target.is_file() else ""
        new, missing = apply_entries(old, ents, leg["slug"])
        if missing:
            return result(
                output={
                    "status": "conflict",
                    "why": f"prior text of {', '.join(missing)} differs in {path}",
                }
            )
        if new == old:  # every entry is already there: nothing to write
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(new)
        files.append(path)
    if files:
        kit.shell.run(["git", "add", "--", *files], kit.cwd)
        kit.shell.run(
            [
                "git",
                "-c",
                "user.name=factory",
                "-c",
                "user.email=factory@localhost",
                "commit",
                "-q",
                "-m",
                f"factory: apply the delta of {leg['slug']} to specs/",
            ],
            kit.cwd,
        )
        # check the commit this step just made, not approved...HEAD: spec edits the base made after
        # the approval (another change's delta, a hand fix) are not this delta's patch (r3)
        bad = [p for p in files if not spec_patch.check(str(kit.cwd), "HEAD~1", delta_ref, p)]
        if bad:
            kit.shell.run(["git", "reset", "-q", "--hard", "HEAD~1"], kit.cwd)
            return result(
                output={"status": "conflict", "why": f"the patch goes beyond the delta: {bad}"}
            )
    return result(
        output={"status": "applied", "files": files}, log=f"applied to {', '.join(files)}"
    )


def evaluate(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return status_eval(doc, ("applied", "withheld", "conflict"), "conflict")
