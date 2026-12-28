"""req-6 (2026-12-14-factory-lauren-proof): a verdict is per patch. Real temp git repos."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from factory_engine import ledger
from factory_engine.stepkit import hidden, verify
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.kit import Kit, RealShell
from tests.test_hidden_tests import PASSING, store

CMD = "make check"


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def commit(repo: Path, files: dict[str, str]) -> str:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    commit(tmp_path, {"src/a.py": "a\n" * 10, "src/b.py": "b\n", "README.md": "x\n"})
    return tmp_path


class RealChange(FakeChange):
    def code_sha(self, rev: str = "HEAD", cwd: Path | None = None) -> str | None:
        return ledger.code_sha(cwd or Path("."), rev)


def kit_of(repo: Path, **kw: object) -> Kit:
    return Kit(change=RealChange(**kw), cwd=repo, shell=RealShell())  # type: ignore[arg-type]


def proven(repo: Path, files: dict[str, str], **row: str) -> dict[str, str]:
    """What the final check of a light plan says after `files` changed since the builder's proof."""
    e = {"t": "evidence", "M": "M1", "T": "T1", "req": "req-1", "result": "PASS", "observed": "200",
         "command": "curl /a", "sha": git(repo, "rev-parse", "HEAD"), **row}  # fmt: skip
    commit(repo, files)
    m = {"id": "M1", "covers": ["req-1"], "tasks": [{"id": "T1", "covers": ["req-1"]}]}
    recs = [{"t": "accepted", "M": "M1", "T": "T1"}, e]
    ins = {"milestone": m, "milestones": [m], "scope": "final", "tier": "normal",
           "lightPlan": True, "change": {"slug": "x"}}  # fmt: skip
    out = verify.prepare({"inputs": ins}, kit_of(repo, recs=recs))["output"]
    return {r["id"]: r["result"] for r in out["requirements"]}


def test_a_one_line_product_change_needs_the_proof_again(repo: Path) -> None:
    listed = "## Files\n- `src/b.py`\n"  # listed as the change's own: that shows nothing
    commit(repo, {"changes/x/change.md": listed})
    assert proven(repo, {"src/b.py": "c\n"}) == {"req-1": "UNVERIFIED"}


def test_a_change_that_cannot_reach_the_proof_keeps_it(repo: Path) -> None:
    files = {"tests/test_a.py": "x\n" * 200, "docs/a.md": "y\n", "changes/x/log.md": "z\n"}
    assert proven(repo, files) == {"req-1": "PASS"}


def test_a_changed_test_the_proof_names_needs_it_again(repo: Path) -> None:
    row = {"command": "pytest tests/test_a.py"}
    assert proven(repo, {"tests/test_a.py": "x\n"}, **row) == {"req-1": "UNVERIFIED"}


def passed(repo: Path, sha: str) -> dict[str, object]:
    return {"t": "evidence", "kind": "checks", "result": "PASS", "command": CMD, "setup": "",
            "codeSha": ledger.code_sha(repo, sha), "knownRed": []}  # fmt: skip


def checks_repo(repo: Path) -> str:
    return commit(repo, {".factory/factory.yaml": f"checks:\n  - command: {CMD}\n"})


def test_a_docs_only_head_keeps_the_previous_check_results(repo: Path) -> None:
    proven = checks_repo(repo)
    head = commit(repo, {"README.md": "new words\n", "docs/x.mdx": "y\n"})
    out = verify.docs_since_proven(kit_of(repo, recs=[passed(repo, proven)]), head, "")
    assert out is not None and out.ok and out.ran and "not run again" in out.transcript


@pytest.mark.parametrize("name", ["src/a.py", "src/prompts/checkout.md"])
def test_a_code_head_runs_the_checks_again(repo: Path, name: str) -> None:
    proven = checks_repo(repo)
    head = commit(repo, {"README.md": "new words\n", name: "z\n"})
    assert verify.docs_since_proven(kit_of(repo, recs=[passed(repo, proven)]), head, "") is None


def test_hidden_tests_are_kept_on_a_docs_head_and_run_again_on_a_code_head(repo: Path) -> None:
    files = store(repo, PASSING)
    doc = {"inputs": {"milestone": {"id": "M1"}, "change": {"slug": "x"}, "start": "none: no app"}}
    first = commit(repo, {"src/a.py": "1\n"})
    change = RealChange(tests=files)
    kit = Kit(change=change, cwd=repo, shell=RealShell())
    one = hidden.run(doc, kit)["output"]
    assert one["status"] == "passed" and one["sha"] == ledger.code_sha(repo, first)
    commit(repo, {"README.md": "docs\n"})
    doc["inputs"]["previous"] = one  # type: ignore[index]
    two = hidden.run(doc, kit)["output"]
    assert two["status"] == "passed" and two["seconds"] == one["seconds"]  # nothing ran
    assert change.hidden[-1]["codeSha"] == two["sha"]  # the PR counts rows at this head
    commit(repo, {"src/a.py": "2\n"})
    doc["inputs"]["previous"] = two  # type: ignore[index]
    before = len(change.hidden)
    hidden.run(doc, kit)
    assert len(change.hidden) == before + 1  # a code head ran the test again
