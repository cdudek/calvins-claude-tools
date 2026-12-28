"""The native ledger, holdout digest and spec patch.

The expected values are the ones the 1.x scripts produced (checked against them in port batch P1):
the same `code_sha`, `digest` and ledger bytes, so an adopted run's evidence stays valid.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from factory_engine import holdouts, ledger, spec_patch
from factory_engine.change import Change
from factory_engine.record import RunRecord
from factory_engine.store import GitRefStore, StoreError


def git(cwd: Path, *args: str) -> str:
    p = subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return p.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q", "-b", "main")
    for name, text in {
        "src/a.py": "a\n", "plan.md": "p\n", "specs/s.md": "s\n", ".factory/x": "x\n",
        "changes/c/delta.md": "- req-1: one\n- req-2: two\n",
    }.items():  # fmt: skip
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "base")
    return tmp_path


def test_code_sha_leaves_out_the_run_owned_paths(repo: Path) -> None:
    before = ledger.code_sha(repo, "HEAD")
    (repo / "plan.md").write_text("log line\n")
    (repo / "changes/c/delta.md").write_text("changed\n")
    git(repo, "commit", "-qam", "log only")
    assert ledger.code_sha(repo, "HEAD") == before
    (repo / "src/a.py").write_text("b\n")
    git(repo, "commit", "-qam", "code")
    assert ledger.code_sha(repo, "HEAD") != before
    assert ledger.code_sha(repo, "no-such-rev") is None


def test_a_base_with_no_code_has_the_empty_tree_as_its_code_sha(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    git(tmp_path, "commit", "-q", "--allow-empty", "-m", "Initial commit")
    assert ledger.code_sha(tmp_path, "HEAD") == "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def test_append_read_and_the_unknown_type_refused(repo: Path) -> None:
    assert ledger.read(repo, "c") == []
    ledger.add(repo, "c", {"t": "accepted", "M": "M1", "T": "T1"})
    ledger.append(repo, "c", lambda recs: [{"t": "attempt", "kind": "gap", "seen": len(recs)}])
    recs = ledger.read(repo, "c")
    assert [r["n"] for r in recs] == [1, 2] and recs[1]["seen"] == 1
    assert ledger.append(repo, "c", lambda _: None) == []
    with pytest.raises(ValueError):
        ledger.add(repo, "c", {"t": "lease"})
    assert ledger.latest(recs, "attempt", kind="gap") == recs[1]
    assert ledger.latest(recs, "attempt", kind="other") is None


def test_rekey_aliases_evidence_to_its_new_code_sha(repo: Path) -> None:
    ledger.add(repo, "c", {"t": "verify", "req": "req-1", "codeSha": "old"})
    ledger.add(repo, "c", {"t": "rekey", "old": "old", "new": "new"})
    assert ledger.read(repo, "c")[0]["codeSha"] == "new"


def test_code_sha_and_digest_keep_their_committed_values(repo: Path) -> None:
    assert ledger.code_sha(repo, "HEAD") == "194ac97c157d85215498f105fcbc5ba88d2f864f"
    assert (
        ledger.digest("a", json.dumps(["M1", "M2"]), 3)
        == "95f7c0f85c645c2885c0215a05cc703fcc86f0b9"
    )


def test_the_ledger_ref_and_bytes_are_those_of_an_earlier_run(repo: Path) -> None:
    ledger.add(repo, "c", {"t": "accepted", "M": "M1", "T": "T1"})
    assert ledger.ref("c") == "refs/factory/c/ledger"
    blob = git(repo, "cat-file", "blob", "refs/factory/c/ledger:ledger.jsonl")
    row = json.loads(blob)
    assert list(row) == sorted(row) and row["t"] == "accepted" and row["n"] == 1


def hidden_store(home: Path, repo: Path, slug: str) -> Path:
    d = home / ".factory" / holdouts.STORE / repo.name / slug
    (d / "sub").mkdir(parents=True)
    (d / "a.txt").write_text("alpha")
    (d / "sub/b.txt").write_text("beta")
    return d


def test_holdout_digest_is_none_without_holdouts_and_follows_content(
    repo: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    leg = Change(repo=repo, plan_path="changes/c/plan.md", approved="0" * 40, slug="c")
    assert leg.holdout_digest() is None
    d = hidden_store(home, repo, "c")
    first = leg.holdout_digest()
    assert first and first == holdouts.digest(d)
    (d / "sub/b.txt").write_text("gamma")
    assert leg.holdout_digest() != first


def test_holdout_digest_and_req_hash_keep_their_committed_values(
    repo: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    d = hidden_store(home, repo, "c")
    files = sorted(p for p in d.rglob("*") if p.is_file())
    want = ledger.digest(
        *[f"{p.relative_to(d)}:{hashlib.sha1(p.read_bytes()).hexdigest()}" for p in files]
    )
    assert holdouts.digest(d) == want == "c9d46545fcdebb289de287d990bd5e0352b5a3d2"
    approved = git(repo, "rev-parse", "HEAD")
    leg = Change(repo=repo, plan_path="changes/c/plan.md", approved=approved, slug="c")
    # the delta line plus the covering milestones
    assert leg.req_hash("req-1", ["M2", "M1"]) == "9693ab70cd68e1d7af22d92d14a10d8b57a26571"


DELTA = (
    "## specs/a.md\n### ADDED Requirements\n- req-1: When a, the system shall b\n"
    "### MODIFIED Requirements\n- req-9: (was) old text (now) new text\n"
    "### REMOVED Requirements\n- req-5: gone\n"
)


def test_spec_patch_entries_carry_the_file_of_each_section() -> None:
    assert spec_patch.entries(DELTA) == [
        ("ADDED", "req-1", None, "When a, the system shall b", "specs/a.md"),
        ("MODIFIED", "req-9", "old text", "new text", "specs/a.md"),
        ("REMOVED", "req-5", None, "gone", "specs/a.md"),
    ]


def patch_repo(tmp_path: Path, new_text: str) -> Path:
    git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "specs").mkdir()
    (tmp_path / "specs/a.md").write_text("- req-9: old text\n- req-5: five\n")
    (tmp_path / "changes").mkdir()
    (tmp_path / "changes/delta.md").write_text(DELTA)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "base")
    git(tmp_path, "checkout", "-qb", "work")
    (tmp_path / "specs/a.md").write_text(new_text)
    git(tmp_path, "commit", "-qam", "patch")
    return tmp_path


PATCHES = {
    "exact": "- req-9: new text\n- req-5: removed by x\n- req-1: When a, the system shall b\n",
    "goes beyond": "- req-9: new text\n- req-5: removed by x\n- req-7: extra\n",
    "wrong text": "- req-9: other text\n- req-5: removed by x\n",
}


@pytest.mark.parametrize("case", PATCHES)
def test_spec_patch_check_accepts_only_what_the_delta_says(tmp_path: Path, case: str) -> None:
    r = patch_repo(tmp_path, PATCHES[case])
    got = spec_patch.check(str(r), "main", "main:changes/delta.md", "specs/a.md", "work")
    assert got is (case == "exact")


def _failing(monkeypatch: pytest.MonkeyPatch, command: str, times: int) -> None:
    """git's first `times` calls of `command` fail, as under memory pressure or a full disk."""
    real, left = ledger._git, [times]

    def flaky(repo: Path, *args: str, **kw: Any) -> subprocess.CompletedProcess[str]:
        if args[0] == command and left[0]:
            left[0] -= 1
            return subprocess.CompletedProcess(args, 128, "", "fatal: cannot read the object")
        return real(repo, *args, **kw)

    monkeypatch.setattr(ledger, "_git", flaky)


@pytest.mark.parametrize("command", ["cat-file", "rev-parse"])
def test_a_failed_read_never_empties_the_ledger(
    repo: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    ledger.add(repo, "x", {"t": "accepted", "M": "M1", "T": "T1"})
    with monkeypatch.context() as m:
        _failing(m, command, 99)
        with pytest.raises(OSError, match="ledger"):
            ledger.read(repo, "x")
        with pytest.raises(OSError, match="ledger"):
            ledger.add(repo, "x", {"t": "retry", "M": "M1"})
    assert [r["t"] for r in ledger.read(repo, "x")] == ["accepted"]
    _failing(monkeypatch, "cat-file", 2)  # a read that works again goes on
    ledger.add(repo, "x", {"t": "retry", "M": "M1"})
    assert [r["t"] for r in ledger.read(repo, "x")] == ["accepted", "retry"]


def test_an_append_leaves_every_earlier_line_as_it_is(repo: Path) -> None:
    ledger.add(repo, "x", {"t": "evidence", "codeSha": "old"})
    ledger.add(repo, "x", {"t": "rekey", "old": "old", "new": "new"})
    before = git(repo, "cat-file", "blob", "refs/factory/x/ledger:ledger.jsonl")
    ledger.add(repo, "x", {"t": "retry", "M": "M1"})
    after = git(repo, "cat-file", "blob", "refs/factory/x/ledger:ledger.jsonl")
    assert after.startswith(before) and ledger.read(repo, "x")[0]["codeSha"] == "new"


def test_two_rekeys_in_a_row_lead_to_the_last_key(repo: Path) -> None:
    ledger.add(repo, "x", {"t": "evidence", "codeSha": "a"})
    ledger.add(repo, "x", {"t": "rekey", "old": "a", "new": "b"})
    ledger.add(repo, "x", {"t": "rekey", "old": "b", "new": "c"})
    assert ledger.read(repo, "x")[0]["codeSha"] == "c"


def test_a_ledger_ref_that_names_no_commit_is_not_an_empty_ledger(repo: Path) -> None:
    git(repo, "update-ref", "refs/factory/x/ledger", git(repo, "rev-parse", "HEAD^{tree}"))
    with pytest.raises(OSError, match="ledger"):
        ledger.read(repo, "x")


def test_a_lookup_that_fails_twice_in_a_row_is_no_answer(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger.add(repo, "x", {"t": "retry", "M": "M1"})
    codes = {"rev-parse": 1, "show-ref": 128}
    monkeypatch.setattr(ledger, "_git", lambda repo, *a, **k: subprocess.CompletedProcess(
        a, codes[a[0]], "", "fatal: out of memory"))  # fmt: skip
    with pytest.raises(OSError, match="ledger"):
        ledger.read(repo, "x")


def test_a_run_record_that_cannot_be_read_is_not_a_missing_run(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = GitRefStore(repo, "x")
    assert store.load() is None
    store.init(RunRecord(run_id="x", flow="change"))
    real = GitRefStore._git

    def flaky(self: GitRefStore, *args: str, **kw: Any) -> subprocess.CompletedProcess[str]:
        if args[0] == "cat-file":
            return subprocess.CompletedProcess(args, 128, "", "fatal: cannot read the object")
        return real(self, *args, **kw)

    monkeypatch.setattr(GitRefStore, "_git", flaky)
    with pytest.raises(StoreError, match="cannot read the run record"):
        store.load()
    broken = subprocess.CompletedProcess([], 128, "", "fatal: out of memory")
    monkeypatch.setattr(GitRefStore, "_git", lambda self, *a, **k: broken)
    with pytest.raises(StoreError, match="cannot look up"):
        store.load()


def test_a_folder_that_is_no_repository_has_no_ledger(tmp_path: Path) -> None:
    assert ledger.read(tmp_path, "x") == []
