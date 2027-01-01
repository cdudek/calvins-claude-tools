"""integrate and release-pr: the two steps that publish work.

Both check the mandatory receipts themselves, before anything moves, whatever the flow says
(A1-8). integrate is the compare-and-swap on the local integration ref
(`factory_engine.integrate`): a tip that moved is
the outcome `moved` (A1-4), which the flow answers with refresh-from-tip, not a retry.
release-pr checks `hold` and `spend` before the first push (A1-3), then pushes, opens the PR and
follows the PR's checks itself and records the owner handoff (`handoff`) or the merge (`merged`)
in the ledger. Nothing here calls the 1.x scripts.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import time
from collections.abc import Callable, Collection
from functools import cache
from pathlib import Path
from typing import Any

from factory_engine import ci_bootstrap, ci_paths, integrate, ledger, light, naming, release_type
from factory_engine.basetip import change_doc, ship_branch
from factory_engine.config import TIERS
from factory_engine.plancheck import _delta_entries
from factory_engine.ship import numbers as check_numbers
from factory_engine.stepkit import (
    adr,
    baseline,
    proof,
    receipts,
    report,
    shots,
    standing,
    statechart,
    uimeasure,
    uireplay,
    verify,
)
from factory_engine.stepkit import design as design_step
from factory_engine.stepkit.app import repo_config
from factory_engine.stepkit.findings import advice, findings_of
from factory_engine.stepkit.kit import Kit, cut_off, inputs, milestone_of, result
from factory_engine.stepkit.risk import (
    approved_tier,
    owner_state,
    parent_record,
    pr_base,
    scope_stop,
)
from factory_engine.stepkit.simple import status_eval

# ---- gh: one place that retries a transient failure ----

BACKOFF = (2, 5)  # seconds before the first and the second retry
TRANSIENT = re.compile(
    r"something went wrong while executing your query|HTTP 5\d\d|timed? ?out|connection reset",
    re.I,
)


def gh_run(kit: Kit, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
    """Run a `gh` command; a transient failure (a GraphQL hiccup, HTTP 5xx, a timeout, a reset
    connection) is retried twice after 2 s and 5 s, any other failure is returned at once."""
    rc, out = kit.shell.run(argv, cwd)
    for wait in BACKOFF:
        if rc == 0 or not TRANSIENT.search(out):
            break
        time.sleep(wait)
        rc, out = kit.shell.run(argv, cwd)
    return rc, out


def head_of(kit: Kit) -> str:
    return kit.shell.run(["git", "rev-parse", "HEAD"], kit.cwd)[1].strip()


# ---- integrate ----


def integrate_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    m = milestone_of(doc)
    head = head_of(kit)  # read once: the receipts are checked for this commit, and it is merged
    code = kit.change.code_sha(head, kit.cwd) or ""
    ins = inputs(doc)
    missing = receipts.milestone_missing(
        kit.change.records(), m, code, kit.change.holdout_digest(), receipts.verify_runs(ins)
    )
    if missing:
        return result(output={"status": "refused", "missing": missing}, log="; ".join(missing))
    status, log = integrate.integrate(
        kit, m["id"], dict(ins.get("shipping") or {}), dict(ins["change"])["slug"], head
    )
    return result(output={"status": status}, log=log)


def integrate_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return status_eval(doc, ("merged", "moved", "refused"), "refused")


# ---- release-pr ----

CI_WAIT = 1800.0  # 1.x waits 30 minutes for a pending check, then opens an item
POLL = 240.0

PR_FIELDS = (
    "number,url,state,headRefOid,headRefName,baseRefName,baseRefOid,mergeStateStatus,"
    "mergeCommit,isDraft,autoMergeRequest,statusCheckRollup"
)
MERGEABLE = ("CLEAN", "HAS_HOOKS", "UNSTABLE")  # GitHub's merge states a PR may be handed off in


def has_base(kit: Kit, base: str, oid: Any, head: str) -> bool:
    """The candidate contains the base tip. Only a definite no is False: an unknown base or a
    failed fetch keeps the old answer, so a red check is never retried on a guess."""
    if not oid:
        return True
    kit.shell.run(["git", "fetch", "-q", "origin", base], kit.cwd)
    rc, _ = kit.shell.run(["git", "merge-base", "--is-ancestor", str(oid), head], kit.cwd)
    return rc != 1


def has_workflow(kit: Kit, rev: str) -> bool:
    """The candidate carries a GitHub workflow, so a PR with no check yet is waiting for CI."""
    rc, out = kit.shell.run(["git", "ls-tree", "--name-only", rev, ".github/workflows/"], kit.cwd)
    return rc == 0 and any(ln.strip().endswith((".yml", ".yaml")) for ln in out.splitlines())


def _running(info: dict) -> bool:
    """A check run or status on the PR that has not finished yet."""
    return any(
        c.get("status") not in (None, "COMPLETED") or c.get("state") in ("PENDING", "EXPECTED")
        for c in info.get("statusCheckRollup") or []
    )


def tier_lines(tiers: Any, release: Any) -> list[str]:
    """One line per milestone, then the release candidate: its risk tier and why."""
    rows = {str(k): v for k, v in dict(tiers or {}).items()}
    if isinstance(release, dict) and release.get("tier"):
        rows["release"] = release
    return [
        f"- {k}: {v.get('tier')} ({'; '.join(v.get('why') or [])})"
        for k, v in rows.items()
        if isinstance(v, dict) and v.get("tier")
    ]


def top_release(ins: dict[str, Any]) -> Any:
    """The release candidate's tier raised to the highest of its milestones: a release that ships a
    high milestone is never shown, sampled or skipped as a lighter one."""
    release = ins.get("release")
    ranked = [(TIERS.index(v["tier"]), k) for k, v in dict(ins.get("tiers") or {}).items()
              if isinstance(v, dict) and v.get("tier") in TIERS]  # fmt: skip
    if not isinstance(release, dict) or not ranked:
        return release
    top, key = max(ranked)
    if top <= (TIERS.index(release["tier"]) if release.get("tier") in TIERS else -1):
        return release
    return {**release, "tier": TIERS[top],
            "why": [*(release.get("why") or []), f"milestone {key} is {TIERS[top]}"]}  # fmt: skip


def not_verified(change: Any, ins: dict[str, Any], code: str) -> list[str]:
    """What the release shipped without proof: a final check that stayed unverified, or one that
    ran no test although hidden tests exist."""
    out = [str(u) for u in ins.get("unverified") or []]
    ran = ins.get("hiddenRun") if isinstance(ins.get("hiddenRun"), dict) else {}
    done = len({r.get("check") for r in change.hidden_results() if r.get("codeSha") == code})
    if change.hidden_tests() and ran.get("ran", done) == 0:
        out.append(f"the final check ran 0 tests in {ran.get('seconds', 0)} s")
    return out


NOT_AT_RELEASE = ("security", "verify")  # security: the flow's own predicate; verify: per milestone


def advice_lines(*reviews: Any) -> list[str]:
    """`file:line message (review)` for every blocker or major whose reproduction did not fail."""
    out: list[str] = []
    for review in reviews:
        parts = review.get("reviews") if isinstance(review, dict) else None
        for part in parts if isinstance(parts, list) else [review]:
            for i in advice(findings_of(part) or []):
                f = i["finding"]
                line = f":{f['line']}" if f.get("line") is not None else ""
                out.append(f"- {f['file']}{line} {f['message']}")
    return list(dict.fromkeys(out))


def skipped_line(release: Any) -> str:
    """The stations the release candidate's tier switched off, named once."""
    if not isinstance(release, dict) or not release.get("tier"):
        return ""
    run = release.get("run") or {}
    off = sorted(s for s, on in run.items() if not on and s not in NOT_AT_RELEASE)
    return f"Not run on the {release['tier']} tier: {', '.join(off)}" if off else ""


LEVELS = ("undo", "repair", "migrate", "answer")  # Decision4: how hard a wrong change is to undo
SAMPLE_LABEL = "factory:sample"


def sampled(slug: str, release: Any) -> bool:
    """The owner reads 1 in 5 light PRs: a stable hash of the slug picks them, never chance."""
    light = not isinstance(release, dict) or release.get("tier") != "high"
    return light and int(hashlib.sha256(slug.encode()).hexdigest(), 16) % 5 == 0


def test_edit_granted(recs: list[dict[str, Any]]) -> bool:
    """Code granted a builder one existing test to edit (the issue's own sentence changes it):
    the PR carries the sample label, and merges itself only on green hidden tests."""
    return any(r.get("t") == "grant" and r.get("kind") == "test" for r in recs)


def flagged_lines(recs: list[dict[str, Any]]) -> list[str]:
    """What the builders' captures lack, from the latest `proof` record: advisory, never a block
    (owner call 2026-12-14). The PR names it and carries the sample label."""
    last: dict[str, Any] = next((r for r in reversed(recs) if r.get("t") == "proof"), {})
    sampled_by_code = [str(r["why"]) for r in recs if r.get("t") == "sample" and r.get("why")]
    return [f"{req}: {why}" for req, why in (last.get("flags") or {}).items()] + sampled_by_code


def section(text: str, heading: str) -> str:
    """The body of `## heading` in a markdown file, "" when it has none."""
    found = re.search(rf"^## {heading}[ \t]*\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    return found.group(1).strip() if found else ""


def what_why(
    cwd: Path, slug: str, shipped: list[str] | None = None, approved: Any = ""
) -> tuple[list[str], list[str]]:
    """The change's outcomes and its problem, from changes/<slug>/intent.md (both [] without it).
    With `shipped` (a partial release's requirements), only the outcomes those requirements cite
    in delta.md."""
    text = change_doc(cwd, slug, approved, "intent.md")
    outcomes = re.findall(r"^[-*]\s*(outcome-\d+):\s*(.+)$", section(text, "Outcome"), re.M)
    if shipped is not None:
        lines = _delta_entries(change_doc(cwd, slug, approved, "delta.md"))
        cited = {o for r in shipped for o in re.findall(r"\[(outcome-\d+)\]", lines.get(r, ""))}
        outcomes = [(i, o) for i, o in outcomes if i in cited]
    problem = " ".join(section(text, "Problem").split())
    return [f"- **Outcome:** {o}" for _, o in outcomes], [f"- **Problem:** {problem}"] * bool(
        problem
    )


def withheld_line(
    ins: dict[str, Any], waived: dict[str, str] | None = None, checks: set[str] | None = None,
    followup: str | None = None,
) -> list[str]:  # fmt: skip
    """A partial release says what it leaves out and why (each milestone's own stop), and the
    requirements the owner shipped without for now (they stay open); after "ship what passes"
    also the hidden checks left out (numbers only) and the follow-up change that carries it all."""
    left = ins.get("withheldMilestones") or {}
    gone = waived or {}
    why = {"park": "parked", "blocked": "blocked", "skipped": "skipped"}
    named = ", ".join(f"{m} ({why.get(str(s), str(s))})" for m, s in left.items())
    reqs = [r for r in ins.get("withheld") or [] if r not in gone]
    return [
        *[f"- **Withheld:** {named}: their requirements ({', '.join(reqs)}) "
          "are not in this PR and ship with the run that delivers them"] * bool(left),
        *[f"- **Withheld:** {r} (waived by the owner: {w}): not in this PR; it stays an open item"
          for r, w in gone.items()],
        *[f"- **Withheld:** hidden checks {check_numbers(sorted(checks or []))}: not part of this "
          "release's verdict (numbers only, their text stays hidden)"] * bool(checks),
        *[f"- **Follow-up:** #{followup} carries what is left open"] * bool(followup),
    ]  # fmt: skip


def proof_lines(
    recs: list[dict[str, Any]], reqs: list[str], code: str,
    hidden: list[dict[str, Any]] | None = None, unproven: Collection[str] = (),
) -> list[str]:  # fmt: skip
    """One line per requirement (the builder's evidence, then the final check's row), one per
    hidden check (its id and verdict, never its contents; they come from the verifier's private
    store, `hidden`, not from the ledger), and the repo's own checks."""
    built = {r["req"]: r for r in recs if r.get("t") == "evidence" and r.get("req")}
    final = {r["req"]: r for r in recs
             if r.get("t") == "verify" and r.get("codeSha") == code and r.get("req")}  # fmt: skip
    kind = {
        "hidden": {str(r.get("check")): r for r in hidden or [] if r.get("codeSha") == code},
        "checks": {str(r.get("check")): r for r in recs
                   if r.get("t") == "evidence" and r.get("kind") == "checks"
                   and r.get("codeSha") == code},
    }  # fmt: skip
    out = []
    for req in reqs:
        b, f = built.get(req), final.get(req) if req not in unproven else None
        have = f"`{b.get('command')}` {b.get('result')}" if b else "none"
        label = str(f.get("label") or "") if f else ""
        none = "unproven" if req in unproven else "none"  # not what an earlier check said
        row = none if not f else f"{f.get('result')}" + (f" ({label})" if label else "")
        saw = f" saw `{str(f['observed'])[:120]}`" if f and f.get("observed") else ""
        out.append(f"- **{req}:** builder {have}; final check {row}{saw}")
    out += [f"- **hidden test {i}:** {r.get('result')}" for i, r in sorted(kind["hidden"].items())]
    out += [f"- **Repo checks:** {r.get('result')} ({r.get('command')})"
            + (f"; failing as on the base: {', '.join(r['knownRed'])}" if r.get("knownRed") else "")
            for r in list(kind["checks"].values())[-1:]]  # fmt: skip
    return out


GALLERY_MAX = 12  # images in the PR body; the rest are links


def gallery_items(recs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The screens to show, from the latest `proof` record (`verify.proof_check`): one per design
    board with its app screenshot, then one per other state the builder screenshotted."""
    last: dict[str, Any] = next((r for r in reversed(recs) if r.get("t") == "proof"), {})
    boards = [{"req": b.get("req"), "screen": b.get("screen"), "state": b.get("state"),
               "board": b.get("boardImage"), "app": b.get("appScreenshot")}
              for b in last.get("boards") or []]  # fmt: skip
    seen = {str(b["state"]).lower() for b in boards}
    return boards + [{"screen": "", "state": st, "board": None, "app": path}
                     for st, path in (last.get("shots") or {}).items()
                     if st.lower() not in seen]  # fmt: skip


def gallery_lines(
    items: list[dict[str, Any]], url: Any, failed: dict[str, str],
    deviations: dict[tuple[str, str], list[str]] | None = None,
) -> list[str]:  # fmt: skip
    """The `## Gallery` rows: board and app side by side per screen and state, a deviation flagged
    (the final check failed that board's requirement, or an image is missing). `url(name)` links
    an uploaded image; items carry `board_name` and `app_name` once uploaded. Past GALLERY_MAX
    images the rest are plain links."""
    rows = ["| Screen, state | Board | App |", "|---|---|---|"]
    shown = 0

    def cell(item: dict[str, Any], key: str) -> str:
        nonlocal shown
        name = item.get(f"{key}_name")
        if not name:
            return "none" if not item.get(key) and key == "board" else "missing"
        if shown >= GALLERY_MAX:
            return f"[{key}]({url(name)})"
        shown += 1
        return f"![{key}]({url(name)})"

    for it in items:
        flag = ""
        if it.get("board") and not it.get("app_name"):
            flag = " **deviation:** no app screenshot"
        elif it.get("board") and not it.get("board_name"):
            flag = " **deviation:** board image missing"
        elif it.get("req") in failed:
            flag = f" **deviation:** {failed[it['req']][:120]}"
        if found := (deviations or {}).get((str(it.get("screen")), str(it.get("state")))):
            flag += " **deviations:** " + "; ".join(d[:80] for d in found[:3])
            flag += f" (+{len(found) - 3} more)" * (len(found) > 3)
        label = ", ".join(x for x in (it.get("screen"), it.get("state")) if x) or "screen"
        rows.append(f"| {label}{flag} | {cell(it, 'board')} | {cell(it, 'app')} |")
    return rows


VIDEO_MAX = 20 * 1024 * 1024  # bytes; a bigger capture is not pushed, the Proof row says so
VIDEO_EXT = (".webm", ".mp4")
PR_FILE = "pr.json"  # beside the evidence: the PR it was published for


def video_items(kit: Kit, recs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The latest PASS evidence row per requirement, state and flag that carries a capture file:
    a failed row's recording is never the one the PR shows."""
    latest: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for r in recs:
        if (r.get("t") == "evidence" and r.get("result") == "PASS"
                and str(r.get("capture") or "").lower().endswith(VIDEO_EXT)):  # fmt: skip
            latest[proof.row_key(r)] = r  # the key verification used: `default` is no state
    out = []
    for r in latest.values():
        src = Path(str(r["capture"]))
        src = src if src.is_absolute() else kit.cwd / src
        if src.is_file():
            out.append({"row": r, "src": src, "size": src.stat().st_size})
    return out


def contact_sheet(kit: Kit, video: Path, dest: Path) -> Path | None:
    """One image of key frames: the sheet `agent-browser record --contact-sheet` saved beside the
    video, else a 3x2 tile made with ffmpeg, else None (the Proof row keeps the video link)."""
    beside = sorted(video.parent.glob(f"{video.stem}*.png"))
    if beside:
        return beside[0]
    if shutil.which("ffmpeg"):
        tile = "fps=1,scale=320:-1,tile=3x2"
        rc, _ = kit.shell.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-i",
                str(video),
                "-vf",
                tile,
                "-frames:v",
                "1",
                str(dest),
            ]
        )
        return dest if rc == 0 and dest.is_file() else None
    return None


def video_lines(vids: list[dict[str, Any]], url: Any, inline: int) -> list[str]:
    """One Proof row per requirement, state and flag: the contact sheet (inline up to `inline`
    images), the video link, the end state the check read and the side effect it saw."""
    out = []
    for v in vids:
        r = v["row"]
        label = " / ".join(str(x) for x in (r.get("req"), r.get("state"), r.get("flag")) if x)
        parts = []
        if v.get("sheet_name"):
            parts.append(f"![sheet]({url(v['sheet_name'])})" if inline > 0 else
                         f"[sheet]({url(v['sheet_name'])})")  # fmt: skip
            inline -= 1
        if v.get("name"):
            parts.append(f"[video]({url(v['name'])})")
        else:
            parts.append(f"video not published ({v['size'] // 1048576} MB, cap "
                         f"{VIDEO_MAX // 1048576} MB)")  # fmt: skip
        if r.get("observed"):
            parts.append(f"end state: `{str(r['observed'])[:120]}`")
        if (se := r.get("sideEffect")) and se.get("observed"):
            parts.append(f"side effect: `{str(se['observed'])[:120]}`")
        out.append(f"- **{label}:** " + "; ".join(parts))
    return out


def publish_gallery(
    kit: Kit, slug: str, recs: list[dict[str, Any]], code: str,
    proof_out: list[str] | None = None,
) -> list[str]:  # fmt: skip
    """The PR body's Gallery section, [] when the builders took no screenshots. The images (board
    and app), the captured videos and their contact sheets are committed to the orphan branch
    `factory/evidence/<slug>` and pushed; each row links
    `https://github.com/<owner>/<repo>/blob/<sha>/<file>?raw=true`. The video Proof rows are
    appended to `proof_out` when given."""
    items = gallery_items(recs)
    taken = proof.evidence_dir(kit.cwd, slug) / "shots" / shots.key(code)  # code made (shots.py)
    seen = {str(i["state"]).lower() for i in items}
    items += [{"screen": "", "state": p.stem, "board": None, "app": str(p)}
              for p in sorted(taken.glob("*.png")) if p.stem.lower() not in seen]  # fmt: skip
    states_png = shots.sheet_of(taken)
    files: dict[str, Path] = {"contact-sheet.png": states_png} if states_png.is_file() else {}
    vids = video_items(kit, recs) if proof_out is not None else []
    sheets = Path(tempfile.mkdtemp())
    for n, v in enumerate(vids, 1):
        if v["size"] <= VIDEO_MAX:
            v["name"] = f"video-{n:02d}-{v['src'].name}"
            files[v["name"]] = v["src"]
        if sheet := contact_sheet(kit, v["src"], sheets / f"sheet-{n:02d}.png"):
            v["sheet_name"] = f"video-{n:02d}-sheet.png"
            files[v["sheet_name"]] = sheet
    for n, it in enumerate(items, 1):
        for key in ("board", "app"):
            src = Path(str(it[key])) if it.get(key) else None
            if src and src.is_file():
                it[f"{key}_name"] = name = f"{n:02d}-{key}-{src.name}"
                files[name] = src
    if not files:
        shutil.rmtree(sheets, ignore_errors=True)
        return []
    sha = ""
    branch, tmp = f"factory/evidence/{slug}", Path(tempfile.mkdtemp()) / "w"
    tmp_ref = f"refs/factory/evidence-tmp/{slug}"  # FETCH_HEAD is per worktree: use a named ref

    def git(*argv: str, cwd: Path | None = None) -> tuple[int, str]:
        return kit.shell.run(["git", *argv], cwd or tmp)

    try:
        rc, out = git("worktree", "add", "--detach", str(tmp), cwd=kit.cwd)
        if rc == 0:
            rc, out = (
                git("checkout", "-q", "-B", branch, tmp_ref)
                if (git("fetch", "origin", f"+refs/heads/{branch}:{tmp_ref}", cwd=kit.cwd)[0] == 0)
                else git("checkout", "-q", "--orphan", branch)
            )
        if rc == 0:
            git("rm", "-rfq", "--ignore-unmatch", ".")
            for name, src in files.items():
                shutil.copy(src, tmp / name)
            ident = ["-c", "user.name=factory", "-c", "user.email=factory@localhost"]
            rc, out = git("add", "-A")
            # a branch that already holds identical files (a re-run) has nothing to commit: that
            # is published, not failed
            if rc == 0 and git("status", "--porcelain")[1].strip():
                msg = f"chore(factory): evidence for {slug} at {code[:12]}"
                rc, out = git(*ident, "commit", "-q", "-m", msg)
        if rc == 0:
            sha = git("rev-parse", "HEAD")[1].strip()
            rc, out = kit.outward("push", branch, sha, do=lambda: git("push", "origin", branch))
        sha = sha if rc == 0 else ""
    finally:
        git("worktree", "remove", "--force", str(tmp), cwd=kit.cwd)
        shutil.rmtree(tmp.parent, ignore_errors=True)
        shutil.rmtree(sheets, ignore_errors=True)
        git("update-ref", "-d", f"refs/heads/{branch}", cwd=kit.cwd)
        git("update-ref", "-d", tmp_ref, cwd=kit.cwd)
    if rc != 0 or not sha:
        return [f"- **Gallery:** not published: {out.strip()[-200:]}"]
    repo = gh_run(kit,["gh", "repo", "view", "--json", "nameWithOwner", "-q",
                          ".nameWithOwner"], kit.cwd)[1].strip()  # fmt: skip
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        remote = kit.shell.run(["git", "remote", "get-url", "origin"], kit.cwd)[1]
        found = re.search(r"github\.com[:/](.+?)(?:\.git)?\s*$", remote)
        repo = found.group(1) if found else ""
    if not repo:
        return ["- **Gallery:** not published: the GitHub repository is unknown"]
    last = {str(r["req"]): r for r in recs
            if r.get("t") == "verify" and r.get("codeSha") == code and r.get("req")}  # fmt: skip
    failed = {q: str(r.get("observed") or "differs") for q, r in last.items()
              if r.get("result") == "FAIL"}  # fmt: skip

    def url(n: str) -> str:
        return f"https://github.com/{repo}/blob/{sha}/{n}?raw=true"

    shown = any(it.get("board_name") or it.get("app_name") for it in items)
    rows = gallery_lines(items, url, failed, baseline.gallery_deviations(recs)) if shown else []
    if proof_out is not None:
        proof_out += video_lines(vids, url, GALLERY_MAX - "\n".join(rows).count("!["))
        if "contact-sheet.png" in files:
            proof_out.append(f"- **UI states:** ![contact sheet]({url('contact-sheet.png')})")
    return rows


def ui_lines(
    states: dict[str, dict[str, Any]], mobile: dict[str, dict[str, Any]] | None = None
) -> list[str]:
    """The `## UI states` table: per captured state the axe violations (rules, elements),
    the widths that overflow, the uncaught exceptions and the fresh load of its page path at
    360 and 768 px (`mobile`, by path: one measurement for every state on that path); `?` where a
    measurement was not made."""
    if not states:
        return []
    rows = ["| State | Axe violations | Overflow | Exceptions | 360 / 768 px (fresh load) |",
            "|---|---|---|---|---|"]  # fmt: skip
    for name, d in sorted(states.items()):
        d = uimeasure.sanitize(d)
        name = f"{name} (from {d['carried']})" if d.get("carried") else name
        axe = d.get("axe")
        over = [f"{w} px" for w, bad in (d.get("overflow") or {}).items() if bad]
        raised = d.get("exceptions")
        found = "?" if axe is None else f"{len(axe)} ({sum(v['nodes'] for v in axe)})"
        width = ", ".join(over) or ("none" if d.get("overflow") else "?")
        fresh = uireplay.widths((mobile or {}).get(str(d.get("url") or ""), {}))
        wide = [w for w, bad in fresh.items() if bad]
        unknown = [str(w) for w in uireplay.WIDTHS if fresh.get(str(w)) is None]
        if len(unknown) == len(uireplay.WIDTHS):
            phone = "?"
        else:  # what was found, and every width that was not measured (never read as clean)
            phone = "; ".join(
                ([f"overflow {', '.join(wide)} px"] if wide else [] if unknown else ["none"])
                + ([f"? at {', '.join(unknown)} px"] if unknown else [])
            )
        rows.append(
            f"| {name} | {found} | {width} | {'?' if raised is None else len(raised)} | {phone} |"
        )
    return rows


def undo_lines(milestones: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    """(the undo section, the decision-record lines) from each milestone's `decision4` level, its
    `recovery` steps and its `decision` (what was chosen): only what the plan states."""
    rows = [(str(m.get("id")), str(m.get("decision4") or "").lower(), m) for m in milestones]
    rows = [(i, lv, m) for i, lv, m in rows if lv in LEVELS]
    if not rows:
        return ["- **Level:** the plan does not say"], []
    top = max((lv for _, lv, _ in rows), key=LEVELS.index)
    undo = [f"- **Level:** {top}"]
    for i, lv, m in rows:
        rec = m.get("recovery") or ("revert the PR" if lv == "undo" else "")
        undo += [f"- **{i} recovery:** {rec}"] * bool(rec)
    chosen = [f"- **{i} ({lv}):** {m['decision']}" for i, lv, m in rows if m.get("decision")]
    return undo, chosen


def decided_lines(cwd: Path, slug: str) -> list[str]:
    """The questions the planner left open that code decided (changes/<slug>/decisions.md)."""
    file = cwd / "changes" / slug / "decisions.md"
    text = file.read_text() if file.is_file() else ""
    return [
        f"- **Decided by default:** {ln[2:]}" for ln in text.splitlines() if ln.startswith("- ")
    ]


def adr_lines(cwd: Path, paths: list[str]) -> list[str]:
    out = []
    for rel in paths:
        file = cwd / rel
        status = adr.frontmatter_of(file.read_text()).get("status") if file.is_file() else None
        out.append(f"- **ADR {Path(rel).name[:4]}:** {status or 'unknown'} ({rel})")
    return out


def pr_body(
    slug: str, off: Any = None, tiers: Any = None, release: Any = None,
    cadence: Any = None, items: Any = None, advised: Any = None, *,
    what: Any = None, why: Any = None, proof: Any = None, ci: Any = None,
    undo: Any = None, record: Any = None, sample: bool = False, head: str = "",
    gallery: Any = None, flagged: Any = None, ui: Any = None, closes: Any = None,
    not_verified: Any = None,
) -> str:  # fmt: skip
    """The PR body, the proof surface: What, Why, Proof, Before merge (only when something is
    open), how hard it is to undo, the Decision record. H2 sections, every bullet a bold label."""
    out = ["## What", f"- **Change:** release candidate of {slug}", *(what or [])]
    if why:
        out += ["", "## Why", *why]
    proof_rows = [*(proof or [])]
    if head:
        proof_rows.append(f"- **Verified head:** {head}")
    if ci:
        proof_rows.append(f"- **CI tier:** {ci['tier']} (jobs: {', '.join(ci['jobs']) or 'none'})")
        if ci.get("docsOnly"):
            proof_rows.append(
                "- **Policy skip:** suites skipped (docs-only): ci-paths.json selects no job "
                "and every changed path is documentation"
            )
    if cadence:
        proof_rows.append(f"- **Test cadence:** {cadence}")
    if sample:
        proof_rows.append(f"- **Sampled:** the owner reads this light PR (`{SAMPLE_LABEL}`)")
    proof_rows += [f"- **Flagged for sampling:** {f}" for f in flagged or []]
    if note := skipped_line(release):
        proof_rows.append(f"- **Tier:** {note}")
    proof_rows += [f"- **Risk {r[2:].replace(': ', ':** ', 1)}" for r in tier_lines(tiers, release)]
    if off:
        proof_rows.append(f"- **Stations off for this run:** {', '.join(off)}")
    out += ["", "## Proof", *proof_rows]
    if not_verified:  # a clear heading, so a reader does not take "green" for "proven"
        out += ["", "## Not verified", *[f"- **Not verified:** {n}" for n in not_verified]]
    if gallery:
        out += ["", "## Gallery", *gallery]
    if ui:
        out += ["", "## UI states", *ui]
    if items or advised:
        out += ["", "## Before merge", *[f"- **Open item:** {i}" for i in items or []]]
        out += [f"- **Advice (not blocking):** {a.removeprefix('- ')}" for a in advised or []]
    if closes:  # GitHub closes these when the PR merges into the default branch
        out += ["", "## Closes", *[f"- **Issue:** Closes #{i}" for i in closes]]
    out += ["", "## How hard is it to undo this PR after merging?", *(undo or [])]
    out += [
        "",
        "## Decision record",
        *(record or ["- **None:** no decision beyond what a revert undoes"]),
    ]
    return "\n".join(out)


def final_check_line(kit: Kit, ins: dict[str, Any], code: str) -> str:
    """The final check's scope. By code (the light path): the hidden tests it ran and the seconds.
    With an agent (a high tier, or design boards to compare): the hidden tests, requirements and
    boards it was asked about, and the agent turns it used."""
    recs = kit.change.records()
    boards = next((r.get("boards") or [] for r in reversed(recs) if r.get("t") == "proof"), [])
    hidden = len({r.get("check") for r in kit.change.hidden_results() if r.get("codeSha") == code})
    turns = ins.get("finalTurns")
    if turns is None:
        ran = ins.get("hiddenRun") or {}
        n, secs = ran.get("ran", hidden), ran.get("seconds", 0)
        rounds = "".join(
            f"; fix round {h['round']}: {h['failing']} failing, {h['progress']} newly passing"
            for h in ran.get("history") or []
        )
        return f"- **Final check:** code-run, {n} tests, {secs} s{rounds}"
    return (
        f"- **Final check:** {hidden} hidden tests, {len(ins.get('requirements') or [])} "
        f"requirements, {len(boards)} boards, {turns} turns"
    )


def release_body(
    kit: Kit, ins: dict[str, Any], slug: str, code: str, sample: bool, head: str = "",
    ci: Any = None,
) -> str:  # fmt: skip
    """Everything the PR body needs, read from the plan inputs, the ledger and the checkout."""
    gone = receipts.waived(kit.change.records())
    partial = bool(ins.get("withheld")) or bool(gone)
    shipped = [r for r in ins.get("requirements") or [] if r not in gone]
    approved = (ins.get("change") or {}).get("approved")
    what, why = what_why(kit.cwd, slug, shipped if partial else None, approved)
    withheld = kit.change.withheld_checks()
    what += withheld_line(ins, gone, withheld, receipts.followup(kit.change.records()))
    videos: list[str] = []
    gallery = publish_gallery(kit, slug, kit.change.records(), code, videos)
    stamped = str(code or "")  # only what was measured or judged on this very commit is shown
    folder = proof.evidence_dir(kit.cwd, slug) / "shots" / shots.key(code)
    seen = uimeasure.load(folder)
    now = {n: d for n, d in seen.items() if str(d.get("sha") or "") == stamped}
    ui = ui_lines({**uimeasure.carried(folder.parent, shots.key(code), now), **now},
                  uireplay.load(folder, stamped))  # fmt: skip
    chart, chart_flags = statechart.section(kit.change.hidden_tests())
    given: dict[str, Any] = ins["uiCheck"] if isinstance(ins.get("uiCheck"), dict) else {}
    check = given if str(given.get("sha") or "") == stamped else {}
    stale = ["UI check: its last verdict is for another commit, so none holds for this one"
             ] * bool(given and not check)  # fmt: skip
    ms = list(ins.get("milestones") or [])
    undo, chosen = undo_lines(ms)
    base = pr_base(kit, ins)
    names = kit.shell.run(
        ["git", "diff", "--name-only", f"{base}...HEAD", "--", "docs/adr"], kit.cwd
    )
    adrs = [p for p in names[1].splitlines() if re.fullmatch(r"docs/adr/\d{4}-.+\.md", p)]
    return pr_body(
        slug,
        ins.get("stationsOff"),
        ins.get("tiers"),
        top_release(ins),
        ins.get("cadence"),
        [
            *(ins.get("openItems") or []),
            *(f"UI check still fails: {f}" for f in check.get("failures") or []),
            *(
                ["migration: the owner merges it, never auto-merged"]
                * (bool(ins.get("noAutoMerge")) and not ins.get("armed"))
            ),
            *(
                ["high tier: the owner reviews and merges it, never auto-merged"]
                * (ins.get("plannedTier") == "high" and not ins.get("armed"))
            ),  # fmt: skip
            *(ins.get("unverified") or []),
            *(f"unproven: {u['reason']}" for u in ins.get("unproven") or []),
            *(f"loosens a gate, the owner countersigns: {x}" for x in ins.get("loosened") or []),
            *(f"UI changed without being asked: {x}" for x in ins.get("uiUnasked") or []),
            *(
                f"UI baseline changed, the owner approves it: {x}"
                for x in ins.get("uiBaseline") or []
            ),
            *(i["reason"] for i in ins.get("triageItems") or [] if i.get("reason")),
        ],
        advice_lines(ins.get("securityOut"), ins.get("standardsOut")),
        what=what,
        why=why,
        ci=ci,
        undo=undo,
        sample=sample,
        head=head,
        gallery=gallery,
        closes=ins.get("closes"),
        not_verified=[
            *dict.fromkeys([*(ins.get("notVerified") or []), *(ins.get("unverified") or [])]),
            *(f"unproven: {u['reason']}" for u in ins.get("unproven") or []),
        ],
        ui=[*ui, *(["", *chart] if ui and chart else chart)],
        flagged=[
            *flagged_lines(kit.change.records()),
            *(check.get("flagged") or []),
            *stale,
            *chart_flags,
            *(ins.get("hiddenFlagged") or []),
            *(ins.get("holdoutFlagged") or []),
        ],
        proof=proof_lines(
            kit.change.records(),
            list(ins.get("requirements") or []),
            code,
            [r for r in kit.change.hidden_results() if str(r.get("check")) not in withheld],
            {str(u.get("id")) for u in ins.get("unproven") or []},
        )
        + videos
        + [f"- **Hidden checks:** {n}" for n in [ins.get("holdoutNote")] if n]
        + [final_check_line(kit, ins, code)],
        record=[
            *chosen,
            *design_step.decisions(kit.cwd, slug),
            *decided_lines(kit.cwd, slug),
            *adr_lines(kit.cwd, adrs if base else []),
        ]
        or None,
    )


def ui_baseline(kit: Kit, slug: str, ref: str | None) -> tuple[list[str], list[str]]:
    """req-14b, opt-in per screen (`ui: {baseline: [<screen>, ...]}` in .factory/factory.yaml; no
    key, nothing happens). For the listed screens: (findings for a snapshot that differs from its
    baseline on a screen the change does not name, the baseline files this PR adds or changes vs
    `ref`). The baseline is rewritten from the snapshots and committed onto the candidate (one
    `chore: ui baseline` commit, only when files changed; `.factory` is outside `code_sha`, so no
    receipt moves). A screen is named when its name appears in change.md (a board's screen or
    anywhere in a requirement): shortcut, a substring match; sharpen when screens share a name."""
    ui = repo_config(kit.cwd).get("ui")
    listed = {str(x) for x in (ui.get("baseline") if isinstance(ui, dict) else None) or []}
    snaps = {n: v for n, v in baseline.snapshots(proof.evidence_dir(kit.cwd, slug)).items()
             if n.rsplit("-", 1)[0] in listed}  # fmt: skip

    def changed() -> list[str]:  # a hand edit of a tracked baseline file needs approval too
        rc, out = kit.shell.run(
            ["git", "diff", "--name-only", f"{ref}...HEAD", "--", str(baseline.BASELINE)], kit.cwd
        )
        return out.split() if ref and rc == 0 else []

    if not snaps:
        return [], changed()
    file = kit.cwd / "changes" / slug / "change.md"
    raw = file.read_text() if file.is_file() else ""
    text, boards = raw.lower(), (light.parse(raw).boards.values() if raw else ())
    named = {v.split(",")[0].strip() for v in boards if not v.startswith("dropped:")}
    named |= {n.rsplit("-", 1)[0] for n in snaps if n.rsplit("-", 1)[0].lower() in text}
    findings = baseline.diff(kit.cwd, snaps, named)
    paths = baseline.write_baseline(kit.cwd, snaps)
    git = ["git", "-c", "user.name=factory", "-c", "user.email=factory@localhost"]
    kit.shell.run(["git", "add", "--", *paths], kit.cwd)
    if kit.shell.run(["git", "diff", "--cached", "--quiet", "--", *paths], kit.cwd)[0] != 0:
        kit.shell.run([*git, "commit", "-q", "-m", "chore: ui baseline", "--", *paths], kit.cwd)
    return findings, changed()


UNVERIFIED_RELEASE = "unverified-release"  # the item kind a release with no proof opens


def _shipped_anyway(parent: Any, gone: list[str]) -> bool:
    """The owner answered "go on with the item noted" on an unverified-release item that names all
    of `gone`: what a later check left open was not part of that answer."""
    from factory_engine.questions import accepted_ids

    said = [re.sub(r" in [\d.]+ s$", "", g) for g in gone]
    return parent is not None and any(
        i.get("kind") == UNVERIFIED_RELEASE and i["id"] in accepted_ids(parent)
        and all(g in str(i.get("reason")) for g in said)
        for i in parent.items
    )  # fmt: skip


def unseen(
    kit: Kit, ins: dict[str, Any], rep: Any, code: str, waived: Collection[str],
    withheld: Collection[str],
) -> tuple[list[str], list[str]]:  # fmt: skip
    """(requirements, hidden checks) whose pass is on record for this candidate and that nobody saw
    pass on it: they are looked at once more."""
    c = standing.Candidate(
        kit.change.records(), code, kit.change.holdout_digest(), rep,
        cache(lambda rev: kit.change.code_sha(rev, kit.cwd)),
        cache(lambda rev: verify._diff(kit, "--name-only", rev, "HEAD")), waived,
    )  # fmt: skip
    accepted = {str(u.get("id")) for u in ins.get("unproven") or []}  # the PR names these
    asked = [r for r in ins.get("requirements") or [] if r not in accepted]
    now = {r: standing.requirement(c, r) for r in asked}
    # a pass of the report nobody saw here, also where the ledger's row is about something else
    blind = {r["id"] for r in report.normalized((c.report() or {}).get("requirements"))
             if r.get("result") == "PASS" and r.get("id") not in waived
             and not standing.shown(c, r).proven}  # fmt: skip
    reqs = [r for r, s in now.items() if r in blind or (s.recorded and not s.proven)]
    rows = verify.worst(rep.get("scenarios") or []) if c.report() else []
    hidden = [str(s.get("id")) for s in rows
              if isinstance(s, dict) and s.get("result") == "PASS"
              and report._sid(s.get("id")) not in withheld
              and not standing.shown(c, s).proven]  # fmt: skip
    if (last := c.report()) and last.get("testedRevision") and last.get("evaluated") is not True:
        told = {report._sid(s.get("id")) for s in rows if isinstance(s, dict)}
        hidden += [i for i in kit.change.holdout_ids()  # an older engine's report left these out
                   if report._sid(i) not in told | set(withheld)]  # fmt: skip
    return reqs, list(dict.fromkeys(hidden))


def ask_check(
    kit: Kit, ins: dict[str, Any], code: str, branch: str, base: str
) -> tuple[dict[str, Any] | None, str]:
    """(the step's result, "") that asks for the final check of this candidate again, when its last
    report holds passes nobody saw here (`unseen`: carried by an older engine). (None, "")
    when there is none. Asked once per candidate: passes a check that ran since left unseen stop
    the release, or, with a check that stayed unverified, are (None, why): the owner's to accept."""
    waived, withheld = receipts.waived(kit.change.records()), kit.change.withheld_checks()
    rep, visits = ins.get("verified"), "verifyVisits"
    asked = receipts.latest(kit.change.records(), "recheck", codeSha=code)
    ran = asked and (ins.get(visits) is None or asked.get("visits") != ins[visits])
    if asked and ran and (not isinstance(rep, dict) or rep.get("evaluated") is False):
        return None, str(asked["why"])  # it ran and reached no verdict: still nobody saw them
    reqs, hidden = unseen(kit, ins, rep, code, waived, withheld)
    if not reqs and not hidden:
        return None, ""

    def refused(why: str, **more: Any) -> tuple[dict[str, Any], str]:
        return result(output={"status": "refused", "why": why, **more}, log=why), ""

    names = ", ".join(reqs[:6]) + (f" and {len(reqs) - 6} more" if len(reqs) > 6 else "")
    # builders read the ledger: a hidden check is counted there, never named
    names = " and ".join(x for x in (names, hidden and f"{len(hidden)} hidden check(s)") if x)
    why = f"nobody saw {names} pass on this candidate: an earlier pass was carried to it"
    if ran:
        return (None, why) if ins.get("unverified") else refused(why, reopenAt="reviews")
    # no answer is not "nothing there": a check is paid only for a candidate that is still to ship
    if merged_rows(kit, branch, base) is None:
        return refused(f"GitHub does not say which pull requests from {branch} are merged")
    old = open_pr(kit, branch, base)
    if old is None or (old and (gone := disarm(kit, old))):  # it must not merge meanwhile
        return refused("cannot look up the open release PR" if old is None else gone)
    tip = f"refs/remotes/origin/{base}"
    got, _ = kit.shell.run(["git", "fetch", "-q", "origin", f"+refs/heads/{base}:{tip}"], kit.cwd)
    behind = kit.shell.run(["git", "merge-base", "--is-ancestor", tip, "HEAD"], kit.cwd)[0]
    if got != 0 or behind not in (0, 1):
        return refused(f"cannot read {base} on origin")
    if behind:  # one check, on what will ship
        log = f"{base} moved: it is merged first, then the final check runs on the result ({why})"
        return result(output={"status": "stale", "pr": ""}, log=log), ""
    kit.change.add({"t": "recheck", "codeSha": code, "visits": ins.get(visits), "why": why})
    out = {"status": "recheck", "why": why}
    return result(output=out, log=f"{why}; the final check runs"), ""


def already_merged(
    kit: Kit, ins: dict[str, Any], branch: str, base: str, slug: str, only: dict[str, Any] | None
) -> dict[str, Any] | None:
    """The step's result when the owner merged this candidate already, else None: shipped work is
    never pushed or given a second PR."""
    head = kit.shell.run(["git", "rev-parse", "HEAD"], kit.cwd)[1].strip()
    done, done_head = merged_pr(kit, branch, base, head, pr_base(kit, ins))
    if not done:
        return None
    if not only:
        evi = proof.evidence_dir(kit.cwd, slug)
        evi.mkdir(parents=True, exist_ok=True)
        (evi / PR_FILE).write_text(json.dumps({"number": int(done)}))
    res = release_merge(kit, done, branch, base, done_head, slug, only, ins)
    if res["output"].get("merged") and not tree_empty(kit, head, done_head):
        res["output"]["verifiedHead"] = head  # somebody added a commit before the merge
        res["log"] = f"{res.get('log')}\nit also holds changes the final check never saw"
    return res


def pr_refs(kit: Kit, ins: dict[str, Any]) -> tuple[str, str]:
    """(the branch the PR comes from, its base). 1.x release-merge accepts only the integration
    branch's PR when the plan has one."""
    ship, slug = dict(ins.get("shipping") or {}), dict(ins["change"])["slug"]
    branch = ship.get("integration") or ship.get("releaseBranch") or f"release/{slug}"
    return str(branch), ship_branch(kit.shell, kit.cwd, str(ship.get("base") or "main"))


def armed(rows: list[dict[str, Any]]) -> dict[str, tuple[str, bool]]:
    """The PRs GitHub was asked to merge by itself: the commit it was asked for last, and whether
    that commit was handed off or merged."""
    over = {(r.get("pr"), r.get("headSha")) for r in rows if r.get("t") in ("handoff", "merged")}
    return {r["of"][0]: (r["of"][1], tuple(r["of"]) in over)
            for r in rows if r.get("what") == "arm PR"}  # fmt: skip


def merged_as_checked(kit: Kit, plan: dict[str, Any], rows: list[dict[str, Any]]) -> bool:
    """A person merged the PR with exactly the candidate: a commit the engine pushed, which it only
    does once the receipts are complete, and with the very files of this checkout."""
    pushed = {r["of"][1] for r in rows if r.get("what") == "push" and r.get("rc") == 0}
    if not pushed:
        return False
    head = head_of(kit)
    _, done = merged_pr(kit, *pr_refs(kit, plan), head, pr_base(kit, plan))
    return done in pushed and tree_empty(kit, head, done)


def release_pr_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """The step, and after every answer but a handoff or a wait: no PR of it may merge by itself.
    When that cannot be made sure, the answer is `refused`, whatever it was. GitHub compares the
    commit only when it is asked, so a handoff looks once more; a wait looks at its next visit."""
    res = _release_pr(doc, kit)
    out, asked = res["output"], armed(kit.change.records())
    if out["status"] == "handoff" and not out.get("merged") and out.get("pr") in asked:
        _, text = gh_run(kit, ["gh", "pr", "view", out["pr"], "--json", "headRefOid"], kit.cwd)
        head = str((_json(text) or {}).get("headRefOid") or "an unknown commit")
        if head != out["verifiedHead"]:
            why = f"PR {out['pr']} is at {head[:17]}, not at the checked {out['verifiedHead'][:7]}"
            out = {**out, "status": "refused", "why": why}
            res = {**res, "output": out, "log": why}
    if out["status"] in ("handoff", "waiting"):
        return res
    if out["status"] == "held" and not asked:
        return res  # nothing was ever asked for, and a held plan may have no GitHub yet
    number = out.get("pr") or open_pr(kit, *pr_refs(kit, inputs(doc)))
    why = "cannot look up the open PR" if number is None else disarm(kit, number) if number else ""
    if why:
        why += ": it may still merge by itself"
        said = str(out.get("why") or "; ".join(out.get("missing") or []) or res.get("log"))
        res["output"] = {**out, "status": "refused", "why": f"{said}; {why}"}
        res["log"] = f"{why}\n{res.get('log')}"
    return res


def _release_pr(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    ins = inputs(doc)
    ship = dict(ins.get("shipping") or {})
    leg = dict(ins["change"])
    milestones = list(ins.get("milestones") or [])
    if ship.get("hold"):  # nothing is pushed: the owner restores the hold
        return result(output={"status": "held", "why": "the plan holds the release"}, log="hold")
    if ship.get("spend") == "none":  # absent: no limit, as in 1.x
        return result(
            output={"status": "held", "why": "spend is none: a push would start paid CI"},
            log="spend none",
        )
    parent = parent_record(kit, str(doc.get("run") or ""))
    why, items = scope_stop(kit, ins, parent)
    if why:  # the final candidate left the approved scope: ask the owner
        return result(output={"status": "refused", "why": why}, items=items or None, log=why)
    if tier := approved_tier(parent):  # the owner's recorded tier stands for a plan with none
        ins = {**ins, "plannedTier": ins.get("plannedTier") or tier}
    checked = head_of(kit)  # the receipts below are checked for this commit: no other is pushed
    code = kit.change.code_sha(checked, kit.cwd) or ""
    only = milestone_of(doc) if ins.get("scope") == "milestone" else None
    if (
        only and ins.get("autoMerge") is not False
    ):  # a milestone PR merges itself; a release PR never
        ins = {**ins, "armed": True}
    holdout = kit.change.holdout_digest()
    if only:  # a milestone PR into base: that milestone's receipts
        missing = receipts.milestone_missing(
            kit.change.records(), only, code, holdout, receipts.verify_runs(ins)
        )
    else:
        held, done = owner_state(parent)  # the owner's own findings need a verify PASS by id
        missing = receipts.release_missing(
            kit.change.records(),
            milestones,
            list(ins.get("requirements") or []),
            code,
            holdout,
            bool(ship.get("integration")),
            [str(u.get("id")) for u in ins.get("unproven") or []],
            list(held),
            done,
        )
    if missing:
        out: dict[str, Any] = {"status": "refused", "missing": missing}
        if at := receipts.reopen_at(missing):  # the owner's retry goes where it can be made
            out["reopenAt"] = at
        return result(output=out, log="; ".join(missing))
    branch, base = pr_refs(kit, ins)
    if branch == base:  # never a push to the branch PRs merge into: a protected one refuses it
        why = f"the release branch {branch} is the base: the engine never pushes to {base}"
        return result(output={"status": "refused", "why": why}, log=why)
    # before a question or a commit of this step: neither has a use once the candidate is merged
    if not only and (res := already_merged(kit, ins, branch, base, leg["slug"], only)):
        return res
    back, unseen = (None, "") if only else ask_check(kit, ins, code, branch, base)
    if back:
        return back
    gone = [] if only else [*not_verified(kit.change, ins, code), *([unseen] if unseen else [])]
    if gone:
        if not (ship.get("shipUnverified") or _shipped_anyway(parent, gone)):
            why = f"Not verified: {'; '.join(gone)}. The release PR would claim a proof nobody ran."
            ask = "Accept to ship it anyway, or block to hold the release."
            waive = "A plan may waive it with `shipUnverified`."
            item = {"kind": UNVERIFIED_RELEASE, "reason": f"{why} {ask} {waive}"}
            return result(output={"status": "refused", "why": why}, items=[item], log=why)
        ins = {**ins, "notVerified": gone}
    if not only:  # the snapshots against the approved baseline, then the new baseline joins the PR
        unasked, approve = ui_baseline(kit, leg["slug"], pr_base(kit, ins))
        ins = {**ins, "uiUnasked": unasked, "uiBaseline": approve}
    src = src_head = head_of(kit)
    same = ["git", "diff", "--quiet", checked, src_head, "--", ".", f":!{baseline.BASELINE}"]
    if src_head != checked and kit.shell.run(same, kit.cwd)[0] != 0:  # not the baseline's commit
        why = f"HEAD moved from the checked {checked[:7]} to {src_head[:7]}: it is checked first"
        return result(output={"status": "stale", "pr": ""}, log=why)
    if ship.get("integration"):
        # the receipts bind to HEAD, so HEAD is the candidate: a fix after the last milestone
        # (fix-architecture, a gap round) lives only there. Publish the ref only when it is
        # that candidate, or an ancestor of it that we advance; never a stale or diverged tip.
        src = f"refs/factory/{leg['slug']}/integration"
        _, tip = kit.shell.run(["git", "rev-parse", src], kit.cwd)
        if tip.strip() != src_head and tip.strip():
            up, _ = kit.shell.run(
                ["git", "merge-base", "--is-ancestor", tip.strip(), src_head], kit.cwd
            )
            moved, _ = (
                kit.shell.run(["git", "update-ref", src, src_head, tip.strip()], kit.cwd)
                if up == 0
                else (1, "")
            )
            if up != 0 or moved != 0:
                return result(
                    output={
                        "status": "refused",
                        "why": f"the integration ref {tip.strip()[:7]} is not the verified "
                        f"candidate {src_head[:7]}",
                    },
                    log="integration ref differs from the verified candidate",
                )
        src = src_head  # the verified commit itself: the ref may move before the push
    ref = pr_base(kit, ins)
    if ref:  # a loosened gate opens the PR for the owner: no auto-merge, each one listed
        since = ["git", "diff", "-U0", "--no-renames", f"{ref}...{src_head}"]
        rc, diff = kit.shell.run(since, kit.cwd)
        ins = {**ins, "loosened": loosenings(diff) if rc == 0 else []}
    if test_edit_granted(kit.change.records()):  # the edit merges itself only on green hidden tests
        rows = [r for r in kit.change.hidden_results() if r.get("codeSha") == code]
        unchecked = any(r.get("unchecked") for r in kit.change.records() if r.get("t") == "grant")
        if unchecked or not rows or any(r.get("result") != "PASS" for r in rows):
            ins = {**ins, "noAutoMerge": True}
    if only and (res := already_merged(kit, ins, branch, base, leg["slug"], only)):
        return res
    if vetoed(ins):  # a reused PR may already be armed: an unreadable lookup is not "no PR"
        old = open_pr(kit, branch, base)
        why = (
            "cannot look up the open PR before pushing a vetoed candidate"
            if old is None
            else disarm(kit, old)
            if old
            else ""
        )
        if why:
            return result(output={"status": "refused", "pr": old or "", "why": why}, log=why)

    if (  # every milestone is on the base already (the last may have closed empty), and the
        # release adds no file of its own: nothing to push, no PR, the run is done
        not only
        and not ship.get("integration")
        and milestones
        and all(receipts.merged(kit.change.records(), m["id"]) for m in milestones)
        and tree_empty(kit, ref, src_head)
    ):
        return result(
            output={"status": "handoff", "pr": "", "url": "", "verifiedHead": src_head},
            log=f"{base} already holds every milestone and the release adds nothing: no PR",
        )

    def push(head: str) -> tuple[int, str]:
        argv = ["git", "push", "origin", f"{head}:refs/heads/{branch}"]
        return kit.outward("push", branch, head, do=lambda: kit.shell.run(argv, kit.cwd))

    rc, out = push(src)
    if rc != 0 and re.search(r"non-fast-forward|fetch first", out):
        held = remote_head(kit, branch)
        if held and holds_candidate(kit, held, src):
            # an earlier visit's engine merge (same tree, candidate inside) is the PR head
            src = src_head = held
            rc = 0
    if rc != 0 and re.search(r"non-fast-forward|fetch first", out):
        # an earlier milestone's release PR was squash-merged and left its head on origin
        old, why = shipped_remote(kit, branch, base, ref, src)
        if old:  # same tree as this candidate: the merge changes no file, the push fast-forwards
            _, merge = kit.shell.run(
                ["git", *integrate.IDENT, "commit-tree", f"{src}^{{tree}}", "-p", src, "-p", old,
                 "-m", f"chore(factory): fold shipped {branch} ({old[:7]}) into the release head"],
                kit.cwd,
            )  # fmt: skip
            src = src_head = merge.strip()
            rc, out = push(src)
        elif why:
            return result(output={"status": "refused", "why": why}, log=out[-600:])
    if rc != 0:
        return result(output={"status": "refused", "why": "push failed"}, log=out[-600:])
    number = open_pr(kit, branch, base) or ""
    if not number and (old := _opened(kit, branch, base, src_head)):
        # this run opened one for this very commit: closed by a person since, it is not opened again
        return release_merge(kit, old, branch, base, src_head, leg["slug"], only, ins)
    sample = sampled(leg["slug"], top_release(ins)) or bool(
        flagged_lines(kit.change.records())
        or ins.get("hiddenFlagged")
        or test_edit_granted(kit.change.records())
    )
    ci = ci_paths.current(kit.shell, kit.cwd, ins.get("ci"))
    body = release_body(kit, ins, leg["slug"], code, sample, src_head, ci)
    delta = change_doc(kit.cwd, leg["slug"], leg.get("approved"), "delta.md")
    kind, major = release_type.release_type(
        delta, str(ins.get("workType") or ""), bool((ci or {}).get("docsOnly")),
        str(ins.get("releaseType") or ""), bool(ins.get("breaking")),
    )  # fmt: skip
    if major:  # semantic-release reads the footer of the squash commit, which is the PR body
        body += release_type.footer(delta, leg["slug"])
    if number:  # a reused PR shows this candidate's proof, never the one before a fix
        edit = ["gh", "pr", "edit", number, "--body", body]
        rc, said = kit.outward("edit PR", number, src_head, ledger.digest(body),
                               do=lambda: gh_run(kit, edit, kit.cwd))  # fmt: skip
        if rc != 0:
            return result(output={"status": "refused", "why": "gh pr edit failed"}, log=said[-600:])
    if not number:
        if only:
            # the base as origin has it now: an old copy of it also "adds nothing", and checks
            # run on such a checkout say nothing about a base that has since dropped the work
            tip = f"refs/remotes/origin/{base}"
            rc, said = kit.shell.run(
                ["git", "fetch", "-q", "origin", f"+refs/heads/{base}:{tip}"], kit.cwd
            )
            if rc != 0:
                why = f"git fetch origin {base} failed"
                return result(output={"status": "refused", "why": why}, log=said[-600:])
            if adds_nothing(kit, tip, src_head):
                ancestor = ["git", "merge-base", "--is-ancestor", tip, src_head]
                if kit.shell.run(ancestor, kit.cwd)[0] != 0:
                    return result(
                        output={"status": "stale", "pr": ""},
                        log=f"{base} moved since {branch} took it: merge it, then verify again",
                    )
                if already_met(kit, only):
                    kit.change.add(
                        {"t": "merged", "kind": "empty", "M": only["id"], "codeSha": code,
                         "headSha": src_head, "base": base}  # fmt: skip
                    )
                    return result(
                        output={"status": "handoff", "pr": "", "url": "", "verifiedHead": src_head},
                        log=f"{only['id']}: {base} already holds it and its checks pass: "
                        "closed, no PR",
                    )
        if tree_empty(kit, ref, src_head):  # the same tree as the base: an empty PR helps no one
            why = f"{branch} has no changes against {base}"
            return result(output={"status": "refused", "why": why}, log=why)
        part = f", {only['id']}" if only and only.get("id") else ""
        title = naming.pr_title(leg["slug"], kind, major, ins, part)
        create = ["gh", "pr", "create", "--base", base, "--head", branch, "--title", title,
                  "--body", body]  # fmt: skip
        rc, made = kit.outward("open PR", branch, base, src_head,
                               do=lambda: gh_run(kit, create, kit.cwd))  # fmt: skip
        found = re.search(r"/pull/(\d+)", made)
        if not found or (rc != 0 and "already exists" not in made):  # a race: reuse that PR
            return result(
                output={"status": "refused", "why": "gh pr create failed"}, log=made[-600:]
            )
        number = found.group(1)
    if sample:  # best effort: a repo that cannot label still gets its PR; also one that is there
        gh_run(kit, ["gh", "label", "create", SAMPLE_LABEL, "--force"], kit.cwd)
        gh_run(kit, ["gh", "pr", "edit", number, "--add-label", SAMPLE_LABEL], kit.cwd)
    if number and not only:  # evidence-prune follows this PR, whatever branch it came from
        evi = proof.evidence_dir(kit.cwd, leg["slug"])
        evi.mkdir(parents=True, exist_ok=True)
        (evi / PR_FILE).write_text(json.dumps({"number": int(number)}))
    return release_merge(kit, number, branch, base, src_head, leg["slug"], only, ins)


def already_met(kit: Kit, m: dict[str, Any]) -> bool:
    """A milestone nothing was built for because the base already delivers it: every task ended
    `nochange`, has a check of its own, and that check passes on this checkout now. The receipts
    (gate, verify, proof for each requirement) were asked before this."""
    recs, tasks = kit.change.records(), m.get("tasks") or []
    if not tasks or any(
        receipts.outcome(recs, m["id"], t["id"]) != "nochange" or not t.get("check") for t in tasks
    ):
        return False
    from factory_engine.gate_run import heavy_slot  # lazy: gate_run imports the plan checker

    with heavy_slot(kit.cwd, "the tasks' own checks"):
        return all(kit.shell.run(["bash", "-c", str(t["check"])], kit.cwd)[0] == 0 for t in tasks)


def _json(text: str) -> Any:
    """The JSON value at the start of gh's output (the shell appends stderr after stdout)."""
    try:
        return json.JSONDecoder().raw_decode(text.lstrip())[0]
    except ValueError:
        return None


def release_merge(
    kit: Kit,
    number: str,
    branch: str,
    base: str,
    candidate: str,
    slug: str,
    only: dict[str, Any] | None,
    ins: dict[str, Any],
) -> dict[str, Any]:
    """Follow the PR to its end state and record it; never merge it. The PR must be the open one
    from `branch` into `base` at exactly the local candidate (the head the receipts bind to):
    mergeable, not a draft, every required check green. Then the owner hands off (`handoff`
    record); a PR the owner already merged is a `merged` record. Both end the run as `handoff`."""
    rc, out = gh_run(kit, ["gh", "pr", "view", number, "--json", PR_FIELDS], kit.cwd)
    info = _json(out) if rc == 0 else None
    if not isinstance(info, dict):
        return result(
            output={"status": "refused", "pr": number, "why": "gh pr view failed"}, log=out[-600:]
        )

    def refused(why: str) -> dict[str, Any]:
        return result(output={"status": "refused", "pr": number, "why": why}, log=why)

    head, url = str(info.get("headRefOid", "")), str(info.get("url", ""))
    final = only is None
    code = kit.change.code_sha(head, kit.cwd) or ""
    if info.get("state") == "MERGED":  # the owner was faster: record the merge, that is the end
        sha = (info.get("mergeCommit") or {}).get("oid")
        if info.get("baseRefName") != base or not sha:
            return refused(f"PR {number} merged into {info.get('baseRefName')}, not {base}")
        if head != candidate:
            return refused(f"PR {number} merged head {head[:7]}, not the candidate {candidate[:7]}")
        kit.change.add(
            {
                "t": "merged",
                "kind": "release" if final else "pr",
                "M": (only or {}).get("id"),
                "pr": number,
                "headSha": head,
                "codeSha": code,
                "mergeSha": sha,
                "base": base,
            }
        )
        return result(
            output={
                "status": "handoff",
                "pr": number,
                "url": url,
                "verifiedHead": head,
                "merged": True,
            },
            log=f"PR {number} is already merged as {sha}",
        )
    if info.get("state") != "OPEN":
        return refused(f"PR {number} is {info.get('state')}, not open")
    if info.get("baseRefName") != base or info.get("headRefName") != branch:
        return refused(
            f"PR {number} is {info.get('headRefName')} -> {info.get('baseRefName')}, "
            f"not {branch} -> {base}"
        )
    if head != candidate:  # the handoff is for the candidate this run built and verified
        return refused(f"PR {number}'s head {head[:7]} is not the local candidate {candidate[:7]}")
    if info.get("isDraft"):
        return refused(f"PR {number} is a draft")
    note = ""
    state = info.get("mergeStateStatus")
    waiting = {"id": f"ci-{number}", "deadline": kit.now() + CI_WAIT}
    if state in ("BEHIND", "DIRTY"):  # base moved after the sync: merge it, verify again
        if not has_base(kit, base, info.get("baseRefOid"), candidate):
            return result(
                output={"status": "stale", "pr": number},
                log=f"PR {number} is {state} against {base}",
            )
        # the candidate already holds the base tip: GitHub has not caught up, a merge adds nothing
        return result(
            output={"status": "waiting", "pr": number},
            pending=waiting,
            log=f"PR {number} is {state} though the candidate holds {base}: GitHub is catching up",
        )
    local = ci_bootstrap.local_ci(kit.shell, kit.cwd)
    if local:  # Actions is off: CI runs here; old check rows (a failed billing) mean nothing
        if stop := run_local_ci(kit, number, base, info.get("baseRefOid"), candidate, local):
            return stop
    elif stop := github_checks(kit, number, base, info.get("baseRefOid"), candidate, waiting):
        return stop
    if state == "BLOCKED" and not _running(info):  # green checks, but a required review or rule is
        return refused(f"PR {number} is blocked by a required review or rule")  # the owner's
    note = ""
    ci = ci_paths.current(kit.shell, kit.cwd, ins.get("ci"))  # this base and this candidate's own
    if local:  # nothing on GitHub merges it: a milestone PR is merged here, a release PR never
        if ins.get("armed") and state in MERGEABLE:
            merge = ["gh", "pr", "merge", number, "--squash", "--match-head-commit", candidate]
            rc, said = kit.outward("merge PR", number, candidate,
                                   do=lambda: gh_run(kit, merge, kit.cwd))  # fmt: skip
            if rc == 0:  # now MERGED: the next read records it, and never merges a second time
                again = {**ins, "armed": False}
                return release_merge(kit, number, branch, base, candidate, slug, only, again)
            note = f"; the merge was refused, the owner merges it ({said.strip()[-200:]})"
    elif (
        ((ci or {}).get("tier") in ("ship", "show") or ins.get("armed"))
        and not info.get("autoMergeRequest")
        and not vetoed(ins)
    ):
        # the base's ci-paths.json says CI needs no human for this diff: GitHub merges it when the
        # required checks are green. It arms only for the head verified here; a push that comes
        # after the request is not covered by it. An `ask` tier, or no
        # rules file, is never armed; a refused request leaves the PR to the owner.
        arm = ["gh", "pr", "merge", number, "--squash", "--auto", "--match-head-commit", candidate]
        rc, said = kit.outward("arm PR", number, candidate, do=lambda: gh_run(kit, arm, kit.cwd))
        if rc != 0:
            note = f"; auto-merge was refused, the owner merges it ({said.strip()[-200:]})"
    if state == "BLOCKED":  # a required check not yet reported keeps it BLOCKED
        return result(
            output={"status": "waiting", "pr": number},
            pending=waiting,
            log=f"PR {number} is BLOCKED while its checks still run",
        )
    if state not in MERGEABLE:  # UNKNOWN right after the PR opened: GitHub is still computing
        return result(
            output={"status": "waiting", "pr": number},
            pending=waiting,
            log=f"GitHub reports PR {number} as {state}",
        )
    base_oid = info.get("baseRefOid")
    if not any(
        r.get("t") == "handoff"
        and r.get("pr") == number
        and r.get("headSha") == head
        and r.get("baseOid") == base_oid
        for r in kit.change.records()
    ):
        kit.change.add(
            {
                "t": "handoff",
                "pr": number,
                "url": url,
                "headSha": head,
                "codeSha": code,
                "base": base,
                "baseOid": base_oid,
                "M": (only or {}).get("id"),
                "final": final,
            }
        )
    return result(
        output={"status": "handoff", "pr": number, "url": url, "verifiedHead": head},
        log=f"HANDOFF {url} (the owner merges it; verified head {head}){note}",
    )


LOCAL_TAIL = 40  # lines of the local CI's output in the PR comment and the fix round's log


def run_local_ci(
    kit: Kit, number: str, base: str, base_oid: Any, candidate: str, command: str
) -> dict[str, Any] | None:
    """The repo's own CI on the candidate, in the run's checkout (HEAD is the candidate and its
    dependencies are installed), under the machine-wide heavy lock. None when it passed, now or
    before (a `local-ci` record per head and command); else the step's result. Each run's verdict
    is posted on the PR. Actions tested the PR merged with its base, so a candidate without the
    base tip is `stale` first: the flow merges the base and verifies again."""
    if not has_base(kit, base, base_oid, candidate):
        return result(
            output={"status": "stale", "pr": number},
            log=f"PR {number}: the candidate lacks the {base} tip, local CI runs on it merged",
        )
    if any(
        r.get("t") == "local-ci" and r.get("headSha") == candidate
        and r.get("command") == command and r.get("result") == "PASS"
        for r in kit.change.records()
    ):  # fmt: skip
        return None
    if command == ci_bootstrap.LOCAL_CI and not (kit.cwd / "scripts" / "ci-local").is_file():
        why = (
            "CI runs locally (GitHub Actions is off) but the repo has no scripts/ci-local: add "
            "one, or name the command in .factory/factory.yaml `ci: {local: <command>}`"
        )
        return result(output={"status": "refused", "pr": number, "why": why}, log=why)
    from factory_engine import gate_run  # lazy: gate_run imports the plan checker

    start = kit.now()
    with gate_run.heavy_slot(kit.cwd, "local CI"):
        rc, text = kit.shell.run(argv := ["bash", "-c", command], kit.cwd)
    now = head_of(kit)
    if now != candidate and not tree_empty(kit, candidate, now):  # it tested something else
        why = f"HEAD moved to {now[:7]} while local CI ran on {candidate[:7]}: no verdict"
        return result(output={"status": "stale", "pr": number}, log=why)
    cut = cut_off(argv, rc, text)
    verdict = "PASS" if rc == 0 else "NOT CHECKED, out of time" if cut else f"FAIL (exit {rc})"
    tail = "\n".join(text.strip().splitlines()[-LOCAL_TAIL:])
    body = "\n".join([
        "## Local CI",
        "",
        f"- **Result:** {verdict} on `{candidate[:7]}` in {round(kit.now() - start)} s",
        f"- **Command:** `{command}`, run by the factory on the owner's machine",
        "",
        "```text", tail.replace("```", "'''"), "```",
    ])  # fmt: skip
    if rc == 0:  # first of all: a stop at the comment must not cost the whole CI again
        kit.change.add(
            {"t": "local-ci", "pr": number, "headSha": candidate, "command": command,
             "result": "PASS"}
        )  # fmt: skip
    say = ["gh", "pr", "comment", number, "--body", body]
    kit.outward("comment PR", number, candidate, verdict, do=lambda: gh_run(kit, say, kit.cwd))
    if rc == 0:
        return None
    if cut:  # no repair: no check said that the code is wrong
        why = f"PR {number} could not be checked: local CI `{command}` was stopped at its limit"
        return result(output={"status": "refused", "pr": number, "why": why}, log=why)
    return result(
        output={"status": "ci-red", "pr": number},
        log=f"local CI `{command}` is red on PR {number} (exit {rc}):\n{tail}",
    )


def github_checks(
    kit: Kit, number: str, base: str, base_oid: Any, candidate: str, waiting: dict[str, Any]
) -> dict[str, Any] | None:
    """None when every check on the PR is green; else the step's result (waiting, stale, ci-red).
    Every check the PR shows, not only the required ones: a repo with no ruleset requires none,
    and its red CI must still keep the PR from the owner."""
    rc, text = gh_run(kit, ["gh", "pr", "checks", number, "--json", "name,bucket,link"], kit.cwd)
    rows = _json(text)
    if not isinstance(rows, list):
        if not re.search(r"no (?:required )?checks reported", text, re.I):  # unknown is never green
            return result(
                output={"status": "waiting", "pr": number},
                pending=waiting,
                log=f"the checks of PR {number} cannot be read: {text[-300:]}",
            )
        rows = []
    wait = [x for x in rows if x.get("bucket") not in ("pass", "skipping", "fail", "cancel")]
    live = {x.get("name") for x in rows if x.get("bucket") != "cancel"}
    # a run the next push cancelled is not red: its jobs repeat in the newer run, still to report
    red = [
        x
        for x in rows
        if x.get("bucket") == "fail"
        or (x.get("bucket") == "cancel" and not wait and x.get("name") not in live)
    ]
    if red and not has_base(kit, base, base_oid, candidate):
        # a repo that does not require up-to-date branches shows BLOCKED, not BEHIND, when the base
        # moved: the fix may be there (heapthat #307 after #308), so the flow merges it first
        return result(
            output={"status": "stale", "pr": number},
            log=f"required check {red[0].get('name')} is red on PR {number} and {base} moved",
        )
    if red:  # the fix round reads this log: name every red check and where its run is
        names = ", ".join(f"{x.get('name')} ({x.get('link') or 'no link'})" for x in red)
        return result(
            output={"status": "ci-red", "pr": number},
            log=f"check {names} is red on PR {number}",
        )
    if wait:
        return result(
            output={"status": "waiting", "pr": number},
            pending=waiting,
            log=f"check {wait[0].get('name')} is pending on PR {number}",
        )
    if not rows and has_workflow(kit, candidate):  # CI exists but has not registered a run yet
        return result(
            output={"status": "waiting", "pr": number},
            pending=waiting,
            log=f"PR {number} has a CI workflow and no check has reported yet",
        )
    return None


DOC_EXT = (".md", ".mdx")
CONFIG_EXT = (".json", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf")
ALLOWLIST = re.compile(r"allowlist|allow-list|allow_list|ignore", re.I)
# a source module named allow-list is product code (heapthat's Google-connect list), not a gate
CODE_EXT = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".py", ".rb", ".go", ".rs", ".java")
LIMIT_KEY = re.compile(
    r"""^\s*["']?([\w.-]*(?:budget|threshold|max|limit)[\w.-]*)["']?\s*[:=]\s*["']?(\d+(?:\.\d+)?)""",
    re.I,
)


def diff_lines(diff: str) -> list[tuple[str, int, str, str]]:
    """(path, line, "+" or "-", text) of every added and removed line of a `git diff -U0`."""
    out: list[tuple[str, int, str, str]] = []
    path, new, old, hunk = "", 0, 0, False
    for ln in diff.splitlines():
        if ln.startswith("diff --git"):
            path, hunk = "", False
        elif not hunk and ln.startswith("--- a/"):  # a header, never a removed `-- sql comment`
            path = ln[6:]
        elif not hunk and ln.startswith("+++ b/"):
            path = ln[6:]
        elif m := re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)", ln):
            old, new, hunk = int(m[1]), int(m[2]), True
        elif hunk and ln.startswith("+"):
            out.append((path, new, "+", ln[1:]))
            new += 1
        elif hunk and ln.startswith("-"):
            out.append((path, old, "-", ln[1:]))
            old += 1
    return out


def loosenings(diff: str) -> list[str]:
    """Every way a diff loosens a gate, as `file:line: what`: a skip, an `only`, a lint or type
    suppression (the builder's own refused list, `integrity`), `continue-on-error: true`, a raised
    number on a budget/threshold/max/limit key of a config file, an added allowlist entry, any
    change of `.github/ci-paths.json`. Docs are not scanned. shortcut: a key is matched by name
    on one line, a number split over lines is missed."""
    from factory_engine import integrity  # lazy: integrity imports the plan checker

    rows = [r for r in diff_lines(diff) if not r[0].endswith(DOC_EXT)]
    found: list[str] = []
    removed = {(p, k.group(1).lower()): float(k.group(2))
               for p, _, s, t in rows if s == "-" and (k := LIMIT_KEY.match(t))}  # fmt: skip
    for path, line, sign, text in rows:
        at = f"{path}:{line}:"
        if path == ".github/ci-paths.json":
            found.append(f"{at} ci-paths.json rule {'added' if sign == '+' else 'removed'}")
        if sign != "+":
            continue
        pats = (*integrity.SKIPS, *integrity.SUPPRESSIONS)
        found += [f"{at} added {p}" for p in pats if p in text]
        if integrity.XIT.search(text):
            found.append(f"{at} added xit(")
        if "continue-on-error: true" in text.replace('"', ""):
            found.append(f"{at} continue-on-error: true")
        if path.endswith(CONFIG_EXT) and (k := LIMIT_KEY.match(text)):
            was, now = removed.get((path, k.group(1).lower())), float(k.group(2))
            if was is not None and now > was:
                found.append(f"{at} raised {k.group(1)} from {was:g} to {now:g}")
        stripped = text.strip()
        if (ALLOWLIST.search(path) and not path.endswith((".gitignore", *CODE_EXT)) and stripped
                and not stripped.startswith("#")):  # fmt: skip
            found.append(f"{at} added allowlist entry {stripped[:60]}")
    return found


def vetoed(ins: dict[str, Any]) -> bool:
    """Facts that make the owner merge this candidate: no hidden checks ran, the final check
    stayed inconclusive, a requirement stayed unproven after
    its proof rounds, triage left a blocking finding open, or the diff loosens a gate. None of it
    holds back an `armed` milestone PR: no human review stands between it and its green CI."""
    return not ins.get("armed") and bool(
        ins.get("plannedTier") == "high"  # the owner reviews and merges a high-tier release
        or ins.get("noAutoMerge")
        or ins.get("loosened")
        or ins.get("uiUnasked")
        or ins.get("uiBaseline")
        or ins.get("holdoutNote")
        or ins.get("unverified")
        or ins.get("notVerified")
        or ins.get("unproven")
        or any(i.get("finding") for i in ins.get("triageItems") or [])
    )


def disarm(kit: Kit, number: str, keep: str = "") -> str:
    """Turn off an auto-merge request on a PR; the reason it could not be, else ''. A request on
    a PR that is still at the commit `keep` stays."""
    ask = ["gh", "pr", "view", number, "--json", "autoMergeRequest,headRefOid"]
    rc, text = gh_run(kit, ask, kit.cwd)
    info = _json(text)
    if rc != 0 or not isinstance(info, dict):
        return f"cannot read PR {number}'s auto-merge state"
    if not info.get("autoMergeRequest") or (keep and info.get("headRefOid") == keep):
        return ""
    argv = ["gh", "pr", "merge", number, "--disable-auto"]
    rc, said = kit.outward("disarm PR", number, do=lambda: gh_run(kit, argv, kit.cwd))
    return "" if rc == 0 else f"cannot disarm PR {number}'s auto-merge: {said.strip()[-200:]}"


def _opened(kit: Kit, branch: str, base: str, head: str) -> str:
    """The number of the PR this run opened for this commit, as the ledger has it, else ''."""
    done = [r for r in kit.change.records() if r.get("t") == "out" and r.get("what") == "open PR"
            and r.get("of") == [branch, base, head] and r.get("pr")]  # fmt: skip
    return str(done[-1]["pr"]) if done else ""


def open_pr(kit: Kit, branch: str, base: str) -> str | None:
    """The number of the open PR from `branch` into `base`, "" when there is none (sous merge:
    reuse, never a second create) and None when the lookup itself failed.
    The shell joins stderr after stdout, so gh's hints follow the number."""
    rc, out = gh_run(kit,
        ["gh", "pr", "list", "--head", branch, "--base", base, "--state", "open",
         "--json", "number", "-q", ".[0].number"],
        kit.cwd,
    )  # fmt: skip
    found = re.match(r"\s*(\d+)\s", out + "\n")
    return None if rc != 0 else found.group(1) if found else ""


def merged_rows(kit: Kit, branch: str, base: str) -> list[dict[str, Any]] | None:
    """The merged PRs from `branch` into `base`, None when GitHub gave no answer."""
    rc, out = gh_run(kit,
        ["gh", "pr", "list", "--head", branch, "--base", base, "--state", "merged",
         "--json", "number,headRefOid"],
        kit.cwd,
    )  # fmt: skip
    rows = _json(out) if rc == 0 else None
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else None


def merged_pr(kit: Kit, branch: str, base: str, head: str, ref: str) -> tuple[str, str]:
    """(number, its head) of the merged PR from `branch` into `base` that shipped `head`, else
    ("", ""): its head is `head`, or holds it (somebody pushed more on top, then merged), or is an
    ancestor of it while `head` differs from `ref` (the base) by nothing, i.e. only the base was
    merged back in since."""
    rows = merged_rows(kit, branch, base) or []
    same = tree_empty(kit, ref, head)

    def ships(r: dict[str, Any]) -> bool:
        if r.get("headRefOid") == head:
            return True
        rhead = str(r.get("headRefOid"))
        anc = ["git", "merge-base", "--is-ancestor", rhead, head]
        if same and kit.shell.run(anc, kit.cwd)[0] == 0:
            return True
        # the engine's own merge of the candidate, or a commit somebody added before the merge,
        # maybe from another clone
        kit.shell.run(["git", "fetch", "-q", "origin", rhead], kit.cwd)
        return kit.shell.run(["git", "merge-base", "--is-ancestor", head, rhead], kit.cwd)[0] == 0

    hit = [r for r in rows if ships(r)]
    best = max(hit, key=lambda r: r["number"], default=None)
    return (str(best["number"]), str(best["headRefOid"])) if best else ("", "")


def shipped_remote(
    kit: Kit, branch: str, base: str, ref: str, candidate: str = ""
) -> tuple[str, str]:
    """(remote head, "") when origin's `branch` adds nothing the base lacks: merging it into the
    base changes no file (so a squash-merged head counts, and so does an old copy of the base
    after the base moved on), or a merged PR from `branch` has that head, or it is the engine's own
    fold of an earlier state of `candidate`. ("", why) otherwise."""
    old = remote_head(kit, branch)
    if not old:
        return "", ""

    def shipped(head: str) -> bool:
        return adds_nothing(kit, ref, head) or bool(merged_pr(kit, branch, base, head, ref)[0])

    if shipped(old) or folds_earlier(kit, old, candidate, shipped):
        return old, ""
    return "", f"push failed: origin/{branch} at {old[:7]} holds work that has not shipped"


def remote_head(kit: Kit, branch: str) -> str:
    """origin's `branch` head, fetched, or "" when it cannot be read."""
    rc, _ = kit.shell.run(["git", "fetch", "origin", f"refs/heads/{branch}"], kit.cwd)
    _, sha = kit.shell.run(["git", "rev-parse", "FETCH_HEAD"], kit.cwd)
    return sha.strip() if rc == 0 else ""


def holds_candidate(kit: Kit, head: str, candidate: str) -> bool:
    """True when `head` already holds `candidate`: it descends from it and has its very tree."""
    anc = ["git", "merge-base", "--is-ancestor", candidate, head]
    return kit.shell.run(anc, kit.cwd)[0] == 0 and tree_empty(kit, candidate, head)


def folds_earlier(kit: Kit, head: str, candidate: str, shipped: Callable[[str], bool]) -> bool:
    """True when `head` is a merge that holds nothing `candidate` lacks: it has the very tree of one
    parent, that parent is in `candidate`, and every other parent is in `candidate`, shipped, or
    such a fold itself. That is the fold an earlier visit pushed for a PR that is still open; a
    fix round then moved the candidate on, so the fold is no ancestor of it. A second round
    folds that fold. The recursion only walks to parents, so it ends at a non-merge."""

    def held(sha: str) -> bool:
        anc = ["git", "merge-base", "--is-ancestor", sha, candidate]
        return kit.shell.run(anc, kit.cwd)[0] == 0

    rc, out = kit.shell.run(["git", "rev-list", "--parents", "-n", "1", head], kit.cwd)
    parents = out.split()[1:] if rc == 0 else []
    if not candidate or len(parents) < 2:
        return False
    return any(tree_empty(kit, p, head) and held(p) for p in parents) and all(
        held(p) or folds_earlier(kit, p, candidate, shipped) or shipped(p) for p in parents
    )


def adds_nothing(kit: Kit, ref: str, head: str) -> bool:
    """True when merging `head` into `ref` gives exactly `ref`'s tree. One check covers a head that
    equals the base, an old copy of the base, and real commits the base already took in by squash.
    A conflict, an unrelated history or a git older than 2.38 (no --write-tree) reads as "no"."""
    rc, out = kit.shell.run(["git", "merge-tree", "--write-tree", ref, head], kit.cwd)
    _, tree = kit.shell.run(["git", "rev-parse", f"{ref}^{{tree}}"], kit.cwd)
    return rc == 0 and bool(out.strip()) and out.split()[0] == tree.strip()


def tree_empty(kit: Kit, ref: str, head: str) -> bool:
    """True when `head` has the very tree of `ref`: nothing to put in a PR."""
    return bool(ref) and kit.shell.run(["git", "diff", "--quiet", ref, head], kit.cwd)[0] == 0


def release_pr_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    known = ("handoff", "held", "waiting", "ci-red", "stale", "recheck", "refused")
    return status_eval(doc, known, "refused")
