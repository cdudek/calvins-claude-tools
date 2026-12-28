"""The base moves while a milestone is open: another milestone merges on origin, and this one (or
its builder) takes it by a fast-forward, which leaves no merge commit. Those files are not its
work, also for a milestone that already parked on them. Anything it did not get from origin's base
stays charged."""

from __future__ import annotations

from pathlib import Path

from tests.test_tasks import World, git

OTHER = {"lib/other.ts": "from another milestone\n", "lib/other.test.ts": "it('o', () => {})\n"}


def land(tmp: Path, files: dict[str, str]) -> str:
    """Another milestone merges: a commit on origin's main that nobody pulled here."""
    peer = tmp / "peer"
    git(tmp, "clone", "-q", str(tmp / "origin.git"), str(peer))
    for name, text in files.items():
        (peer / name).parent.mkdir(parents=True, exist_ok=True)
        (peer / name).write_text(text)
    git(peer, "add", "-A")
    git(peer, "commit", "-qm", "feat: another milestone (#1)")
    git(peer, "push", "-q", "origin", "main")
    return git(peer, "rev-parse", "HEAD")


def take(wt: Path, ref: str = "origin/main") -> None:
    git(wt, "fetch", "-q", "origin")
    git(wt, "merge", "-q", "--ff-only", ref)


def commit(wt: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (wt / name).parent.mkdir(parents=True, exist_ok=True)
        (wt / name).write_text(text)
    git(wt, "add", "-A")
    git(wt, "commit", "-qm", "work")


def started(tmp: Path) -> tuple[World, Path]:
    w = World(tmp)
    assert w.t.target().ok
    out = w.t.start("T1")
    assert out.ok and out.path, out.text
    return w, out.path


def test_a_parked_milestone_that_took_a_newer_base_is_not_charged_for_it(tmp_path: Path) -> None:
    w = World(tmp_path)
    assert w.t.target().ok
    tip = land(tmp_path, OTHER)
    take(w.ms)  # the milestone's branch moves on; the recorded target stays at its first commit
    w.build("T1", {"src/a.ts": "mine\n"})
    assert w.t.finish("T1").ok
    assert w.t.state()["target"] != tip
    assert w.t.target_moved()
    assert w.t.integrity_now().violations == []


def test_a_builder_that_took_a_newer_base_is_not_charged_for_it(tmp_path: Path) -> None:
    w, wt = started(tmp_path)
    land(tmp_path, OTHER)
    take(wt)
    commit(wt, {"src/a.ts": "mine\n"})
    out = w.t.finish("T1")
    assert out.ok, out.text
    assert w.t.integrity_now().violations == []  # and the gate after it agrees


def test_a_file_of_the_newer_base_that_the_builder_edits_is_still_refused(tmp_path: Path) -> None:
    w, wt = started(tmp_path)
    land(tmp_path, OTHER)
    take(wt)
    commit(wt, {"src/a.ts": "mine\n", "lib/other.ts": "changed by T1\n",
                "lib/other.test.ts": "it.skip('o', () => {})\n"})  # fmt: skip
    text = w.t.finish("T1").text
    assert "outside task T1: lib/other.ts" in text
    assert "existing test changed or deleted: lib/other.test.ts" in text


def test_commits_origin_does_not_have_are_the_builders(tmp_path: Path) -> None:
    w, wt = started(tmp_path)
    commit(w.main, {"lib/sneaked.ts": "never reviewed\n"})  # the local main, not pushed
    git(wt, "merge", "-q", "--ff-only", "main")
    git(wt, "update-ref", "refs/remotes/origin/main", "HEAD")  # and a tracking ref forged to it
    commit(wt, {"src/a.ts": "mine\n"})
    assert "outside task T1: lib/sneaked.ts" in w.t.finish("T1").text


def test_taking_the_base_alone_is_not_work(tmp_path: Path) -> None:
    w, wt = started(tmp_path)
    land(tmp_path, OTHER)
    take(wt)
    out = w.t.finish("T1", {"status": "done"})
    assert out.kind == "nochange", out.text


def test_a_milestone_merged_into_the_base_keeps_its_target(tmp_path: Path) -> None:
    w = World(tmp_path)
    assert w.t.target().ok
    target = w.t.state()["target"]
    w.build("T1", {"src/a.ts": "mine\n"})
    assert w.t.finish("T1").ok
    git(w.ms, "push", "-q", "origin", "HEAD:main")  # base fast-forwarded to the milestone
    w.t.target_moved()
    assert w.t.state()["target"] == target
    assert not w.t.target_moved()
