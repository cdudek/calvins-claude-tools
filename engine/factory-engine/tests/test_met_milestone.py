"""A milestone whose goal the base already meets: the premise check no longer parks on `fixed`,
and a milestone that built nothing is closed without a PR only when every task's own check passes
and every receipt is there."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine.stepkit import publish, receipts
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.kit import Kit, RealShell
from factory_engine.stepkit.premise import premise_eval
from tests.conftest import gate_row
from tests.test_publish import git, real_kit
from tests.test_stepkit import doc


def test_already_delivered_goes_on_to_the_build_and_a_false_premise_still_blocks() -> None:
    proof = [{"command": "git grep -n foo", "result": "src/a.py:3: def foo"}]

    def said(verdict: str) -> dict[str, Any]:
        return premise_eval({"output": {"verdict": verdict, "evidence": proof}}, None)  # type: ignore[arg-type]

    assert said("fixed")["outcome"] == "holds" and "premise fixed" in said("fixed")["log"]
    assert said("false-premise")["outcome"] == "blocked"


class NoPr(RealShell):
    """Real git; `gh` knows no PR and must never be asked to create one."""

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        if argv[0] == "gh":
            assert argv[1:3] != ["pr", "create"]
            return 0, "[]"
        return super().run(argv, cwd)


def released(
    tmp_path: Path, check: str | None, shell: RealShell | None = None
) -> tuple[dict[str, Any], FakeChange]:
    origin, repo = tmp_path / "origin.git", tmp_path / "repo"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(repo))
    git(repo, "checkout", "-q", "-b", "main")
    (repo / "done.txt").write_text("already there\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-qb", "milestone/x-M1")
    task = {"id": "T1", "covers": ["req-1"], **({"check": check} if check else {})}
    ms = {"id": "M1", "tasks": [task]}
    leg = FakeChange(holdout="d1", recs=[
        {"t": "nochange", "M": "M1", "T": "T1", "said": "done"},
        gate_row(),
        {"t": "verify", "req": "req-1", "codeSha": "c0de", "result": "PASS", "digest": "d1",
         "M": "M1"},
    ])  # fmt: skip
    d = doc(shipping={"base": "main"}, milestones=[ms], milestone=ms, requirements=["req-1"],
            scope="milestone")  # fmt: skip
    kit: Kit = real_kit(repo, leg, shell or NoPr())
    return publish.release_pr_run(d, kit)["output"], leg


def test_a_met_milestone_closes_when_its_checks_pass(tmp_path: Path) -> None:
    out, leg = released(tmp_path, "test -f done.txt")
    assert out["status"] == "handoff", out
    assert leg.recs[-1]["t"] == "merged" and leg.recs[-1]["kind"] == "empty"
    assert receipts.merged(leg.recs, "M1")


@pytest.mark.parametrize("check", ["test -f missing.txt", None])
def test_a_failing_or_absent_check_does_not_close_it(tmp_path: Path, check: str | None) -> None:
    out, leg = released(tmp_path, check)
    assert out["status"] == "refused" and not receipts.merged(leg.recs, "M1"), out
