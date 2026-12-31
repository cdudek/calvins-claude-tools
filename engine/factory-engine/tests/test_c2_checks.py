"""C2: a check result says what ran, what was skipped and what no check covers; no check for a
change that touches code is `unchecked`, and an unchecked release candidate is refused unless the
repo opted out in writing."""

from __future__ import annotations

from pathlib import Path

from factory_engine.stepkit import checks, verify
from factory_engine.stepkit.fake import FakeChange, FakeShell
from factory_engine.stepkit.kit import Kit

from .test_stepkit import SHA, doc, good_report, kit, request


def _config(tmp: Path, text: str) -> None:
    (tmp / ".factory").mkdir()
    (tmp / ".factory" / "factory.yaml").write_text(text)


def _diff(*paths: str) -> FakeShell:
    return FakeShell({"git diff": (0, "".join(f"{p}\n" for p in paths))})


def test_no_check_for_a_code_change_is_unchecked_never_a_pass(tmp_path: Path) -> None:
    out = checks.run_checks(kit(FakeChange(), _diff("src/a.py"), tmp_path), SHA, "base")
    assert out.unchecked and out.blocks and out.status == "unchecked"
    assert out.header().splitlines()[0] == "RESULT: unchecked"


def test_a_change_with_no_code_in_it_needs_no_check(tmp_path: Path) -> None:
    only = _diff("changes/x/plan.md", "specs/a.md", ".factory/factory.yaml", "plan.md")
    out = checks.run_checks(kit(FakeChange(), only, tmp_path), SHA, "base")
    assert not out.unchecked and out.status == "pass"


def test_an_unknown_diff_counts_as_touching_code(tmp_path: Path) -> None:
    assert checks.run_checks(kit(FakeChange(), tmp=tmp_path), SHA).unchecked  # no base to diff
    bad = FakeShell({"git diff": (128, "bad revision")})
    assert checks.run_checks(kit(FakeChange(), bad, tmp_path), SHA, "base").unchecked


def test_checks_empty_with_a_reason_is_an_opt_out_and_does_not_block(tmp_path: Path) -> None:
    _config(tmp_path, "checks: []\nchecks_reason: a docs repo, nothing to run\n")
    out = checks.run_checks(kit(FakeChange(), _diff("src/a.py"), tmp_path), SHA, "base")
    assert out.unchecked and not out.blocks
    assert out.header().splitlines()[0] == (
        "RESULT: unchecked (opted out: a docs repo, nothing to run)"
    )


def test_an_empty_list_without_a_reason_is_no_opt_out(tmp_path: Path) -> None:
    _config(tmp_path, "checks: []\n")
    assert checks.run_checks(kit(FakeChange(), _diff("src/a.py"), tmp_path), SHA, "base").blocks
    assert not checks.opt_out(tmp_path)


def test_a_when_that_matches_nothing_is_skipped_and_the_code_it_misses_is_uncovered(
    tmp_path: Path,
) -> None:
    _config(tmp_path, "checks:\n  - command: echo web\n    when: web\n")
    out = checks.run_checks(kit(FakeChange(), _diff("api/a.py"), tmp_path), SHA, "base")
    assert out.unchecked and out.skipped == ["echo web (when web)"]
    assert out.uncovered == ["api/a.py"] and out.commands == []
    assert out.header().splitlines()[1:] == ["ran: -", "skipped: echo web (when web)",
                                             "uncovered: api/a.py"]  # fmt: skip


def test_ran_skipped_and_uncovered_are_recorded_when_a_check_runs(tmp_path: Path) -> None:
    from factory_engine.stepkit.kit import RealShell

    from .test_stepkit import _check_repo

    cfg = (
        "checks:\n  - command: echo web-ran\n    when: web\n  - command: echo api\n    when: api\n"
    )
    root, head = _check_repo(tmp_path, "#!/usr/bin/env bash\n", cfg)
    k = Kit(change=FakeChange(), cwd=root, shell=_Diffing(RealShell(), "web/a.ts\nlib/b.py\n"))
    out = checks.run_checks(k, head, head)
    assert out.ok and not out.unchecked and out.commands == ["echo web-ran"]
    assert out.skipped == ["echo api (when api)"] and out.uncovered == ["lib/b.py"]
    assert out.status == "pass"


class _Diffing:
    """A real shell whose `git diff --name-only` answers a fixed list of changed paths."""

    def __init__(self, real: object, names: str) -> None:
        self.real, self.names = real, names

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        if argv[:3] == ["git", "diff", "--name-only"]:
            return 0, self.names
        return self.real.run(argv, cwd)  # type: ignore[attr-defined,no-any-return]


def _verify(
    tmp: Path, scope: str | None, shell: FakeShell, leg: FakeChange | None = None
) -> dict[str, object]:
    exp = request()
    change = {
        "planPath": "changes/x/plan.md",
        "approved": "b" * 40,
        "slug": "x",
    }
    d = doc(good_report(exp), expected=exp)
    d["inputs"]["change"] = change
    if scope:
        d["inputs"]["scope"] = scope
    return verify.evaluate(d, kit(leg or FakeChange(code="c0de"), shell, tmp))


def test_final_verify_is_unproven_when_the_release_ran_no_check(tmp_path: Path) -> None:
    leg = FakeChange(code="c0de")
    out = _verify(tmp_path, "final", _diff("src/a.py"), leg)
    assert out["outcome"] == "unproven" and "unchecked" in str(out["log"])
    assert next(r for r in leg.recs if r.get("kind") == "checks")["result"] == "UNCHECKED"


def test_a_milestone_verify_passes_but_says_unchecked(tmp_path: Path) -> None:
    out = _verify(tmp_path, None, _diff("src/a.py"))
    assert out["outcome"] == "passed" and str(out["log"]).startswith("RESULT: unchecked")


def test_an_opted_out_release_is_verified_and_the_receipt_says_so(tmp_path: Path) -> None:
    _config(tmp_path, "checks: []\nchecks_reason: nothing runs here\n")
    leg = FakeChange(code="c0de")
    out = _verify(tmp_path, "final", _diff("src/a.py"), leg)
    assert out["outcome"] == "passed" and "opted out: nothing runs here" in str(out["log"])
    assert next(r for r in leg.recs if r.get("kind") == "checks")["result"] == "UNCHECKED"


def test_the_same_checks_on_the_same_code_run_once_and_other_code_runs_again(
    tmp_path: Path,
) -> None:
    from .test_stepkit import _check_repo

    count = tmp_path / "count"
    (tmp_path / "r").mkdir()
    script = f"#!/usr/bin/env bash\necho x >> {count}\n"
    root, head = _check_repo(tmp_path / "r", script, "checks:\n  - command: scripts/ci-local\n")
    leg = FakeChange(code="c1")
    k = Kit(change=leg, cwd=root)

    def record(out: checks.Outcome) -> None:  # what verify.evaluate files after every run
        leg.add({"t": "evidence", "kind": "checks", "result": out.status.upper(),
                 "codeSha": leg.code, "command": "; ".join(out.commands),
                 "tree": leg.code, "selected": out.selected, 
                 "base": "", "knownRed": out.known_red})  # fmt: skip

    first = checks.run_checks(k, head)
    record(first)
    assert first.ok and count.read_text() == "x\n"
    again = checks.run_checks(k, head)
    assert again.ok and again.commands == first.commands and "cached" in again.transcript
    assert count.read_text() == "x\n"  # not run a second time
    leg.code = "c2"  # different code
    assert "cached" not in checks.run_checks(k, head).transcript
    assert count.read_text() == "x\nx\n"
    leg.code = "c1"
    leg.recs[:] = [{**r, "result": "FAIL"} for r in leg.recs]  # a failure is never reused
    assert "cached" not in checks.run_checks(k, head).transcript
