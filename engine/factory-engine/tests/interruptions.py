"""Stops a tiny build after one of its writes, as a power cut would, and drives it on to its end.

The build is the one of `test_dry_walk`: a real git repo through the shipped flows, with scripted
agents. Every write goes through a stand-in that notes it: `git` and `gh` (a run record, a ledger
row, a commit, a push, a pull request), the issue tracker, and an agent's finished answer. While
the one who wrote still waits to hear that it worked, the stand-in copies the build's whole folder.
Such a copy, once its engine is gone, is what a power cut at that moment leaves on the disk. It is
put back in the same place and driven on.

    python -m tests.interruptions [FIRST[-LAST] ...]     # every write, or only these numbers
    python -m tests.interruptions 2/3                    # the second of three equal shares

prints one line per stop. `compare` says what an interrupted build ended differently in.
Not seen: a file the engine wrote itself, or what `git add` and `git fetch` change, is only caught
together with the next write. A stop inside GO is driven on by the command the engine names, not by
GO itself. Steps that run side by side may each have more in a copy than the write it is named for.
"""

from __future__ import annotations

import io
import json
import os
import pickle
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Iterable
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import patch

from factory_engine import ledger
from factory_engine.context import RunContext
from factory_engine.ports import Result, StepCall
from factory_engine.record import RunRecord
from factory_engine.stepkit import receipts
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker, TrackerConfig
from tests.test_dry_walk import ISSUE, NEEDS_LIMIT, PASSING, SLUG, Scripted, answer, make_repo

ENGINE = Path(__file__).parents[1]
RESUMES = 6  # a build that needs more tries to end is stuck
LIMIT = 900.0  # seconds one try may take; an undisturbed build is done in one

# The number of a write is its line in `writes`; `keep` lists the ones to copy, one a line.
NOTE = """
refs() {  # what a git command that runs beside the copy would change in it
  (cd "$R/app/.git" 2>/dev/null && find refs worktrees packed-refs HEAD -type f \\
    -exec cksum {} + 2>/dev/null | sort)
}
copy() {  # `cp -c` is a Mac's; no git command starts meanwhile, and one under way ends first
  was=$(refs)
  cp -cpR "$R" "$c" 2>/dev/null || { rm -rf "$c"; cp -a "$R" "$c" 2>> "$R.cut/why"; } || return 1
  [ "$was" = "$(refs)" ]
}
note() {
  until mkdir "$R.lock" 2>/dev/null; do sleep 0.05; done  # one at a time: a number, then its copy
  echo "$1" >> "$R/writes"
  n=$(wc -l < "$R/writes" | tr -d ' ')
  if grep -qx "$n" "$R/keep"; then
    c="$R.cut/$n" t=0  # a file another part of the build removes meanwhile ends a copy: afresh
    mkdir "$R.still"
    until copy; do
      rm -rf "$c"; t=$((t + 1))
      [ $t -lt 5 ] || { echo "$n" >> "$R.cut/failed"; break; }
      sleep 0.2
    done
    rmdir "$R.still"
  fi
  rmdir "$R.lock"
}
"""
GIT = """#!/bin/sh
R=@ROOT@
@NOTE@
while [ -d "$R.still" ]; do sleep 0.05; done
@GIT@ "$@"; rc=$?
if [ $rc = 0 ]; then
  while [ "$1" = -C ] || [ "$1" = -c ]; do shift 2; done
  case "$1" in
    update-ref) note "git $1 $2" ;;
    commit|merge|push|checkout|switch|reset|clean|restore|rm|apply) note "git $1" ;;
    worktree) case "$2" in add|remove|prune|lock|unlock) note "git worktree $2" ;; esac ;;
    branch)
      case "$*" in *--show-current*|*--list*|*--contains*|*--format*) ;; *) note "git branch" ;;
      esac ;;
  esac
fi
exit $rc
"""
GH = """#!/bin/sh
# one pull request, kept in files: open once it was created
R=@ROOT@
@NOTE@
P="$R/pr"
body() {
  while [ $# -gt 0 ]; do
    case "$1" in
      --body) printf '%s' "$2" > "$P/body" ;;
      --head) printf '%s' "$2" > "$P/head" ;;
    esac
    shift
  done
}
at() { @GIT@ --git-dir="$R/app.git" rev-parse "refs/heads/$1"; }
case "$1 $2" in
  "pr create")
    if [ -d "$P" ]; then
      echo again >> "$P/again"; echo "a pull request already exists" >&2; exit 1
    fi
    mkdir "$P"; echo null > "$P/armed"; body "$@"
    echo "https://github.test/o/r/pull/1"; note "gh pr create" ;;
  "pr edit") body "$@"; note "gh pr edit" ;;
  "pr merge")
    case "$*" in
      *--disable-auto*) echo null > "$P/armed" ;;
      *) echo '{"mergeMethod":"SQUASH"}' > "$P/armed" ;;
    esac
    note "gh pr merge" ;;
  "pr view")
    printf '{"number":1,"url":"https://github.test/o/r/pull/1","state":"OPEN","isDraft":false,'
    printf '"headRefOid":"%s","headRefName":"%s",' "$(at "$(cat "$P/head")")" "$(cat "$P/head")"
    printf '"baseRefName":"main","baseRefOid":"%s","mergeStateStatus":"CLEAN",' "$(at main)"
    printf '"mergeCommit":null,"autoMergeRequest":%s}' "$(cat "$P/armed")" ;;
  "pr list")
    case "$*" in
      *merged*) echo "[]" ;;
      *--jq*|*' -q '*) [ -d "$P" ] && echo 1 ;;
      *) if [ -d "$P" ]; then echo '[{"number":1}]'; else echo "[]"; fi ;;
    esac ;;
  "pr checks"|"issue list"|"run list") echo "[]" ;;
esac
exit 0
"""
NPM = "#!/bin/sh\nmkdir -p node_modules && touch node_modules/.ok\n"


def noted(root: Path, what: str) -> None:
    """`note` for a write of the engine's own process."""
    subprocess.run(["sh", "-c", f'R="$1"; {NOTE}\nnote "$2"', "note", str(root), what], check=True)


WRITES = ("comment", "ask", "create", "create_child", "set_state", "set_status", "set_body",
          "close", "decided", "upsert_status", "unblock", "block", "claim", "add_label",
          "set_title", "reopen")  # fmt: skip


class DiskTracker(FakeTracker):
    """The in-memory tracker, kept in a file: it outlives the engine, as GitHub does."""

    root: Path
    depth = 0

    @classmethod
    def at(cls, root: Path) -> DiskTracker:
        t = cls(author="owner")
        if (f := root / "tracker").exists():
            t.__dict__.update(pickle.loads(f.read_bytes()))
        t.separate_questions, t.root = True, root
        return t

    def __getattribute__(self, name: str) -> Any:
        got = super().__getattribute__(name)
        if name not in WRITES:
            return got

        def write(*a: Any, **k: Any) -> Any:
            self.depth += 1  # a write made of others is one write
            try:
                out = got(*a, **k)
            finally:
                self.depth -= 1
            if not self.depth:
                part = self.root / "tracker.part"
                part.write_bytes(pickle.dumps(self.__dict__))
                part.replace(self.root / "tracker")
                noted(self.root, f"tracker {name}")
            return out

        return write


def write_transcript(log: Path, res: Result) -> None:
    said = {"type": "result", "subtype": "success",
            "result": f"<result>{json.dumps(res.output)}</result>"}  # fmt: skip
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(f"$ claude -p\n{json.dumps(said)}\n")


class Billed(Scripted):
    """The scripted agents, with a bill: one line for each answer an agent finished. As the real
    ones do, they leave their words in the call's log before the engine hears of them."""

    def __init__(self, root: Path, ctx: RunContext) -> None:
        super().__init__(answer(PASSING, NEEDS_LIMIT), buggy=True)
        self.root, self.ctx = root, ctx

    def run(self, call: StepCall) -> Result:
        res = super().run(call)
        write_transcript(self.ctx.log_path(call), res)
        what = f"{call.role or call.name} {call.step} {call.inputs.get('kind') or ''}".strip()
        with (self.root / "bill").open("a") as f:
            f.write(what + "\n")
        noted(self.root, f"answer of {what}")
        return res


def drive(root: Path) -> int:
    """Plan, GO and run; or, on a build that was stopped, what a person would type next."""
    from factory_engine import cli_go, cli_plan
    from factory_engine.cli_owner import cmd_resume, cmd_run_issue
    from factory_engine.loader import SHIPPED, load_stepdefs
    from factory_engine.portset import PortSet

    repo, tracker = root / "app", DiskTracker.at(root)
    defs = load_stepdefs(SHIPPED / "steps")
    cfg = TrackerConfig(type="github", owner="owner")
    real = PortSet.real  # a resume has no parameter for the agents: every port set gets these
    heard = io.StringIO()
    with (
        patch.object(PortSet, "real", lambda ctx, plan, defs, _=None:
                     real(ctx, plan, defs, Billed(root, ctx))),
        patch.object(cli_go, "open_tracker", lambda repo: tracker),
        patch("factory_engine.questions.take_default", lambda r, q: False),
        patch("factory_engine.ready._free", lambda path: 1 << 50),
        redirect_stdout(heard), redirect_stderr(heard),
    ):  # fmt: skip
        rec = GitRefStore(repo, SLUG).load()
        if rec is None or not (ident := str(rec.issue.get("id") or "")):
            code = cli_plan.plan_issue(repo, str(root / "issue.md"), SLUG, defs, out=print)
        else:
            go_on = cmd_resume if rec.status in ("blocked", "park") else cmd_run_issue
            code = go_on(repo, ident, defs=defs, tracker=tracker, cfg=cfg)
        # a command the engine names is what the person runs next
        for line in heard.getvalue().splitlines() if code else ():
            if m := re.fullmatch(r"factory go (\S+) --repo (\S+) --approved (\S+)", line):
                cli_go.go(Path(m[2]), m[1], tracker=tracker, defs=defs, approved=m[3])
            elif line.startswith("git -C "):
                subprocess.run(line.split(), check=True)
    print(heard.getvalue())
    return code


@dataclass
class End:
    """What a build ended in: only what must not depend on a stop."""

    status: str
    reason: str
    code: str | None  # the tree of the release branch on origin, without the factory's own files
    proof: list[str]  # requirement and result, as the ledger holds them for that code
    merged: list[str]
    pulls: tuple[bool, bool, bool]  # opened, armed, and tried a second time
    issues: list[tuple[str, str, bool]]  # title, state, closed
    questions: list[str]
    bill: dict[str, int]
    writes: list[str] = field(default_factory=list)
    said: str = ""


def end_of(root: Path, said: str = "") -> End:
    def read(name: str) -> str:
        return (root / name).read_text().strip() if (root / name).exists() else ""

    repo = root / "app"
    rec = GitRefStore(repo, SLUG).load() or RunRecord(run_id=SLUG, flow="?", status="not started")
    rows, head = ledger.read(repo, SLUG), read("pr/head")
    code = ledger.code_sha(root / "app.git", f"refs/heads/{head}") if head else None
    tracker = DiskTracker.at(root)
    return End(
        status=rec.status, reason=rec.reason, code=code,
        proof=sorted({f"{r['t']} {r.get('req') or r.get('check') or r.get('id')} {r['result']}"
                      for r in rows if r.get("result") and r.get("codeSha") == code
                      and r["t"] in ("verify", "proof", "check")}),
        merged=sorted(m for m in {str(r.get("M")) for r in rows} if receipts.merged(rows, m)),
        pulls=(bool(head), read("pr/armed") not in ("", "null"), bool(read("pr/again"))),
        issues=sorted((i.title, str(i.state), i.closed) for i in map(tracker.get, tracker._rows)),
        questions=[q["id"] for q in rec.questions],
        bill=dict(Counter(read("bill").splitlines())),
        writes=read("writes").splitlines(), said=said,
    )  # fmt: skip


def compare(want: End, got: End) -> list[str]:
    """One line per thing the interrupted build ended differently in."""
    names = ("status", "code", "proof", "merged", "pulls", "issues", "questions", "bill")
    return [f"{n}: {getattr(got, n)!r} instead of {getattr(want, n)!r}"
            for n in names if getattr(got, n) != getattr(want, n)]  # fmt: skip


def env_of(root: Path) -> dict[str, str]:
    """The build sees nothing of the person's git, and all it writes is inside `root`."""
    return {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
            "HOME": str(root / "home"), "TMPDIR": str(root / "tmp"),
            "PATH": f"{root / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "FACTORY_REPOS": str(root / "repos.txt"),
            "FACTORY_HEAVY_LOCK": str(root / "heavy.lock")}  # fmt: skip


def resume(root: Path) -> End:
    """Drives the build in `root` on until it is done."""
    env = env_of(root)
    said = ""
    for _ in range(RESUMES):
        p = subprocess.run([sys.executable, "-m", "tests.interruptions", "drive", str(root)],
                           cwd=ENGINE, env=env, capture_output=True, text=True, timeout=LIMIT)  # fmt: skip
        said += f"--- exit {p.returncode}\n{p.stdout[-1500:]}{p.stderr[-3000:]}"
        rec = GitRefStore(root / "app", SLUG).load()
        if rec is not None and rec.status in ("done", "park", "blocked"):
            break  # it ended, or it asks the owner something the undisturbed build does not
    return end_of(root, said)


def record(root: Path, keep: Iterable[int] = range(1, 1000)) -> End:
    """One undisturbed build in `root`, with a copy of it after each write in `keep`."""
    (root / "bin").mkdir(parents=True)
    (root / "home").mkdir()
    (root / "tmp").mkdir()
    root.with_suffix(".cut").mkdir()
    real = shutil.which("git")
    assert real
    for name, text in {"git": GIT, "gh": GH, "npm": NPM}.items():
        tool = root / "bin" / name
        text = text.replace("@NOTE@", NOTE).replace("@ROOT@", f"'{root}'").replace("@GIT@", real)
        tool.write_text(text)
        tool.chmod(tool.stat().st_mode | stat.S_IEXEC)
    (root / "keep").write_text("")
    with patch.dict(os.environ, env_of(root), clear=True):
        make_repo(root, "app")
    (root / "issue.md").write_text(ISSUE)
    (root / "writes").write_text("")
    (root / "keep").write_text("".join(f"{n}\n" for n in keep))
    end = resume(root)
    cut = root.with_suffix(".cut")
    if (cut / "failed").exists():
        why = (cut / "why").read_text()[-1500:]
        raise RuntimeError(f"no copy after the writes {(cut / 'failed').read_text().split()}: {why}")
    return end


def number(root: Path, writes: list[str], write: str, which: int | str) -> int:
    """The number of a write: the `which`th of its kind (from the end when negative), or the first
    after which the newest ledger row has the state `which`."""
    of_kind = [n for n, w in enumerate(writes, 1) if w == write]
    if isinstance(which, int):
        return of_kind[which - (which > 0)]
    apps = {n: root.with_suffix(".cut") / str(n) / "app" for n in of_kind}
    return next(n for n, app in apps.items()
                if app.exists() and ledger.read(app, SLUG)[-1].get("state") == which)  # fmt: skip


def stopped(root: Path, n: int) -> tuple[str, End]:
    """(the write, the end) of the recorded build when it is stopped after write number `n`."""
    shutil.rmtree(root)
    root.with_suffix(".cut").joinpath(str(n)).rename(root)
    (root / "keep").write_text("")
    return (root / "writes").read_text().splitlines()[n - 1], resume(root)


def main(args: list[str]) -> int:
    if args[:1] == ["drive"]:
        return drive(Path(args[1]))
    with tempfile.TemporaryDirectory(prefix="factory-stop-", ignore_cleanup_errors=True) as d:
        root = Path(d).resolve() / "b"
        want = record(root)
        total = len(want.writes)
        print(f"undisturbed: {want.status}, {total} writes, bill {want.bill}", flush=True)
        if want.status != "done":
            print(want.reason, want.said)
            return 2
        picked: list[int] = []
        for a in args or ["1/1"]:
            if "/" in a:
                part, _, of = a.partition("/")
                picked += range(int(part), total + 1, int(of))
            else:
                first, _, last = a.partition("-")
                picked += range(int(first), int(last or first) + 1)
        bad = 0
        for n in picked:
            after, got = stopped(root, n)
            diff = compare(want, got)
            bad += bool(diff)
            line = {"stop": n, "after": after, "diff": diff}
            if diff:
                line |= {"reason": got.reason, "said": got.said[-1500:]}
            print(json.dumps(line), flush=True)
    print(f"{bad} of {len(picked)} stops ended differently")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
