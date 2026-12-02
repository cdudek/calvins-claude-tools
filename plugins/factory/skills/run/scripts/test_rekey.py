"""Evidence stored under the pre-0.20.0 code key (tree kept `.factory`) counts again after `ledger.rekey`."""
import importlib.util
import subprocess
from pathlib import Path

spec = importlib.util.spec_from_file_location("ledger", Path(__file__).parent / "ledger.py")
led = importlib.util.module_from_spec(spec)
spec.loader.exec_module(led)
SLUG = "2026-11-24-x"


def git(repo, *args, input=None):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                          input=input, capture_output=True, text=True, check=True).stdout.strip()


def commit(repo, files):
    for name, text in files.items():
        f = repo / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "c")
    return git(repo, "rev-parse", "HEAD")


def legacy_key(repo, rev):
    """The 0.19.0 key: the tree without changes/, plan.md, specs/ but WITH .factory."""
    lines = git(repo, "ls-tree", rev).splitlines()
    keep = [ln for ln in lines if ln.split("\t", 1)[-1] not in ("changes", "plan.md", "specs")]
    return git(repo, "mktree", input="\n".join(keep) + "\n")


def new_repo(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    return repo


def test_legacy_evidence_counts_after_rekey_and_other_code_stays_unverified(tmp_path):
    repo = new_repo(tmp_path)
    x = commit(repo, {"src/a.ts": "1\n", ".factory/s.py": "a\n", f"changes/{SLUG}/plan.md": "p\n"})
    y = commit(repo, {"src/a.ts": "2\n"})
    old_x = legacy_key(repo, x)
    new_x, new_y = led.code_sha(repo, x), led.code_sha(repo, y)
    assert old_x != new_x and new_x != new_y
    led.add(repo, SLUG, {"t": "verify", "M": "M1", "req": "req-1", "codeSha": old_x, "inputHash": "i", "digest": None, "result": "PASS"})
    led.add(repo, SLUG, {"t": "gate", "M": "M1", "codeSha": old_x})
    assert not led.verified(led.read(repo, SLUG), "req-1", new_x, "i")  # the fault: stranded under the old key
    assert len(led.rekey(repo, SLUG)) == 1  # one legacy key, one record
    recs = led.read(repo, SLUG)
    assert led.verified(recs, "req-1", new_x, "i") and led.latest(recs, "gate", M="M1", codeSha=new_x)
    assert not led.verified(recs, "req-1", new_y, "i")  # different code never inherits it
    assert [r["new"] for r in recs if r["t"] == "rekey"] == [new_x]
    assert led.rekey(repo, SLUG) == [] and len(led.read(repo, SLUG)) == len(recs)  # idempotent


def test_new_keys_and_unknown_keys_are_left_alone(tmp_path):
    repo = new_repo(tmp_path)
    x = commit(repo, {"src/a.ts": "1\n", ".factory/s.py": "a\n"})
    led.add(repo, SLUG, {"t": "accepted", "M": "M1", "T": "T1", "codeSha": led.code_sha(repo, x)})
    led.add(repo, SLUG, {"t": "accepted", "M": "M1", "T": "T2", "codeSha": "f" * 40})
    led.add(repo, SLUG, {"t": "accepted", "M": "M1", "T": "T3", "codeSha": None})
    assert led.rekey(repo, SLUG) == []
