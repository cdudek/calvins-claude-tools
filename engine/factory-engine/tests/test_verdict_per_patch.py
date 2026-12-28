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

LISTED = ["src/a.py", "src/b.py"]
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


def lines(n: int) -> str:
    return "".join(f"line {i}\n" for i in range(n))


def fix(repo: Path, files: dict[str, str]) -> bool:
    old = git(repo, "rev-parse", "HEAD")
    new = commit(repo, files)
    return verify.minor_fix(kit_of(repo), old, new, LISTED)


def test_a_small_fix_in_a_listed_file_carries(repo: Path) -> None:
    assert fix(repo, {"src/a.py": "changed\n" * 10, "tests/test_a.py": lines(200)})


def test_a_new_source_file_is_proven_again(repo: Path) -> None:
    assert not fix(repo, {"src/new.py": "x\n"})


def test_forty_lines_carry_and_forty_one_do_not(repo: Path) -> None:
    assert not fix(repo, {"src/b.py": lines(40)})  # 1 deleted + 40 added = 41
    assert fix(repo, {"src/b.py": lines(39)})  # 1 deleted + 39 added = 40


def test_a_file_outside_the_listed_files_is_proven_again(repo: Path) -> None:
    assert not fix(repo, {"src/c.py": "x\n"}) and not fix(repo, {"src/a.py": "a\n", "lib.py": "y"})


def test_a_stale_row_carries_only_over_a_minor_fix(repo: Path) -> None:
    sha = git(repo, "rev-parse", "HEAD")
    cand = commit(repo, {"src/a.py": "changed\n" * 10})
    kit = kit_of(repo)
    exp = {"candidate": cand, "requirements": [{"id": "req-1"}]}
    ev = [{"req": "req-1", "result": "PASS", "observed": "o", "command": "c", "sha": sha}]
    fresh = lambda s: verify.minor_fix(kit, s, cand, LISTED)  # noqa: E731
    out = verify.light_carry({"carried": []}, exp, ev, fresh=fresh)
    assert [c["id"] for c in out["carried"]] == ["req-1"] and out["recheck"] == []
    out = verify.light_carry({"carried": []}, exp, ev, fresh=lambda s: False)
    assert out["recheck"] == ["req-1"]  # goes to the proof round like any unproven requirement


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
