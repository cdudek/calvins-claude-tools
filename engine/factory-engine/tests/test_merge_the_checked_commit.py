"""Issue 392: the receipts are checked for one commit, and that commit is what is merged or pushed.
A commit that lands in the checkout in between is checked first."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine import integrate, ledger, tasks
from factory_engine.stepkit import publish, receipts
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.kit import RealShell
from tests.test_local_ci import LocalGh, calls
from tests.test_publish import (
    Gh,
    git,
    milestone_repo,
    real_kit,
    run_integrate,
    ship_it,
)
from tests.test_stepkit import SHA, full_ledger, full_release_ledger, release_doc
from tests.test_tasks import World


def late(repo: Path, name: str = "late.txt") -> str:
    """Somebody commits in the checkout."""
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text("nobody checked this\n")
    git(repo, "add", "--", name)
    git(repo, "commit", "-qm", "late")
    return git(repo, "rev-parse", "HEAD")


def after(monkeypatch: pytest.MonkeyPatch, where: Any, name: str, then: Any) -> None:
    """`then` runs each time `where.name` has given its real answer."""
    real = getattr(where, name)

    def wrapped(*a: Any, **k: Any) -> Any:
        out = real(*a, **k)
        then()
        return out

    monkeypatch.setattr(where, name, wrapped)


def test_a_commit_after_the_receipts_is_not_merged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, _ = milestone_repo(tmp_path)
    leg = FakeChange(recs=full_ledger(), holdout="d1")
    after(monkeypatch, receipts, "milestone_missing", lambda: late(repo))
    assert run_integrate(repo, leg) == "moved"  # the flow refreshes and checks again
    assert RealShell().run(["git", "rev-parse", "-q", "--verify", integrate.local_ref("x")], repo)[
        0
    ]
    assert not leg.recs[len(full_ledger()) :]


class Pushes(RealShell):
    """Real git for everything but the network: a push, a fetch and gh are only written down."""

    def __init__(self) -> None:
        self.gh = Gh(listed=(0, ""), create=(1, "stop here"))
        self.pushed: list[str] = []

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        if argv[:2] == ["git", "push"]:
            self.pushed.append(argv[3].split(":")[0])
            return 0, ""
        if argv[0] == "gh" or argv[:2] == ["git", "fetch"]:
            return self.gh.run(argv, cwd)
        return super().run(argv, cwd)


@pytest.mark.parametrize("scope", ["release", "milestone"])
@pytest.mark.parametrize("name", ["late.txt", "specs/late.md", ""])
def test_a_commit_after_the_receipts_is_not_pushed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scope: str, name: str
) -> None:
    repo, _ = milestone_repo(tmp_path)
    checked = git(repo, "rev-parse", "HEAD")
    leg = FakeChange(recs=full_release_ledger(), holdout="d1")
    if name:
        after(monkeypatch, receipts, f"{scope}_missing", lambda: late(repo, name))
    ins = {"shipping": {"spend": "release-pr", "base": "main"}}
    doc = release_doc(**ins, **({"scope": "milestone"} if scope == "milestone" else {}))
    sh = Pushes()
    out = publish.release_pr_run(doc, real_kit(repo, leg, sh))["output"]
    assert sh.pushed == ([] if name else [checked])
    assert (out["status"] == "stale") is bool(name)


def test_the_baseline_the_step_commits_itself_is_still_pushed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, _ = milestone_repo(tmp_path)
    after(monkeypatch, publish, "ui_baseline", lambda: late(repo, ".factory/ui-baseline/a.json"))
    leg, sh = FakeChange(recs=full_release_ledger(), holdout="d1"), Pushes()
    doc = release_doc(shipping={"spend": "release-pr", "base": "main"})
    publish.release_pr_run(doc, real_kit(repo, leg, sh))
    assert sh.pushed == [git(repo, "rev-parse", "HEAD")]


def test_local_ci_on_another_commit_is_no_pass_for_the_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Moves(LocalGh):
        def run(self, argv: list[str], cwd: Any = None) -> tuple[int, str]:
            ran = bool(calls(self, "bash", "-c"))
            rc, out = super().run(argv, cwd)
            return (rc, "f" * len(SHA)) if ran and argv[:3] == ["git", "rev-parse", "HEAD"] else (
                rc, out
            )  # fmt: skip

    file = tmp_path / "factory.yaml"
    file.write_text('ci: {local: "make ci"}\n')
    monkeypatch.setenv("FACTORY_SETTINGS", str(file))
    monkeypatch.setenv("FACTORY_HEAVY_LOCK", str(tmp_path / "heavy.lock"))
    sh = Moves(view={"headRefName": "release/x"})
    out, leg = ship_it(sh, scope="milestone", shipping={"spend": "release-pr", "base": "main"})
    assert out["output"]["status"] == "stale" and not calls(sh, "gh", "pr", "merge")
    assert not [r for r in leg.recs if r["t"] == "local-ci"]


@pytest.mark.parametrize("session", [False, True])
def test_a_commit_made_while_the_hand_back_tests_run_is_not_merged(
    tmp_path: Path, session: bool
) -> None:
    add = "echo x > out.ts; git add out.ts; git -c user.name=t -c user.email=t@t commit -qm late"
    w = World(tmp_path, tests={"related": f"{add} # {{files}}"})
    w.t.target()
    was = git(w.ms, "rev-parse", "HEAD")
    if session:
        wt = w.t.start(tasks.SESSION).path
        assert wt
        (wt / "src/a.ts").write_text("a2\n")
        git(wt, "commit", "-qam", "T1 work")
        out = w.t.finish_session(["T1"], None)
    else:
        w.build("T1", {"src/a.ts": "a2\n"})
        out = w.t.finish("T1")
    assert out.kind == "refused" and "a commit came after the checks" in out.text
    assert git(w.ms, "rev-parse", "HEAD") == was
    assert not [r for r in ledger.read(w.main, w.plan["change"]["slug"]) if r["t"] == "attempt"]
