"""The native ledger, holdout digest and spec patch (port batch P1).

The golden tests load the 1.x scripts beside the plugin and hold the native code to them: the same
`code_sha`, `digest`, ledger bytes and spec-patch verdicts, so a migrated run's evidence stays
valid. They are deleted with the scripts in P7 and replaced by committed expected values.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path
from types import ModuleType

import pytest

from factory_engine import holdouts, ledger, spec_patch
from factory_engine.legacy import Legacy

SCRIPTS = Path(__file__).resolve().parents[3] / "plugins/factory/skills/run/scripts"
needs_1x = pytest.mark.skipif(not (SCRIPTS / "ledger.py").is_file(), reason="1.x scripts absent")


def load_1x(name: str, file: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / file)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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


@needs_1x
def test_golden_code_sha_and_digest_equal_1x(repo: Path) -> None:
    old = load_1x("one_x_ledger", "ledger.py")
    assert ledger.code_sha(repo, "HEAD") == old.code_sha(repo, "HEAD")
    assert ledger.digest("a", json.dumps(["M1", "M2"]), 3) == old.digest(
        "a", json.dumps(["M1", "M2"]), 3
    )


@needs_1x
def test_golden_the_two_ledgers_read_each_others_writes(repo: Path) -> None:
    old = load_1x("one_x_ledger", "ledger.py")
    old.add(repo, "c", {"t": "accepted", "M": "M1", "T": "T1"})
    ledger.add(repo, "c", {"t": "verify", "req": "req-1", "result": "PASS"})
    old.add(repo, "c", {"t": "merged", "M": "M1"})
    native = ledger.read(repo, "c")
    assert [r["t"] for r in native] == ["accepted", "verify", "merged"]
    assert native == old.read(repo, "c")
    assert ledger.ref("c") == old.ref("c") == "refs/factory/c/ledger"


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
    leg = Legacy(
        repo=repo, plan_path="changes/c/plan.md", approved="0" * 40, scripts=Path("/none"), slug="c"
    )
    assert leg.holdout_digest() is None
    d = hidden_store(home, repo, "c")
    first = leg.holdout_digest()
    assert first and first == holdouts.digest(d)
    (d / "sub/b.txt").write_text("gamma")
    assert leg.holdout_digest() != first


@needs_1x
def test_golden_holdout_digest_and_req_hash_equal_1x(
    repo: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    old = load_1x("one_x_ledger", "ledger.py")
    d = hidden_store(home, repo, "c")
    import hashlib

    files = sorted(p for p in d.rglob("*") if p.is_file())  # the 1.x formula, task-step.py
    want = old.digest(
        *[f"{p.relative_to(d)}:{hashlib.sha1(p.read_bytes()).hexdigest()}" for p in files]
    )
    assert holdouts.digest(d) == want
    approved = git(repo, "rev-parse", "HEAD")
    leg = Legacy(
        repo=repo, plan_path="changes/c/plan.md", approved=approved, scripts=SCRIPTS, slug="c"
    )
    line = "- req-1: one"  # the 1.x req_inputs: the delta line plus the covering milestones
    assert leg.req_hash("req-1", ["M2", "M1"]) == old.digest(line, json.dumps(["M1", "M2"]))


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
    if (SCRIPTS / "spec-patch.py").is_file():  # golden: 1.x gives the same verdict
        old = load_1x("one_x_spec_patch", "spec-patch.py")
        assert old.check(str(r), "main", "main:changes/delta.md", "specs/a.md", "work") is got
