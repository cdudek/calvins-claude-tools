from __future__ import annotations

import pytest

from factory_engine.cli import main

WALK = """
plan: { securityRounds: 2, securityVisits: 3, gapRounds: 1, milestone: { risky: true, ui: false } }
outcomes:
  build: [done]
  risk: [tiered]
  checks: [clear, clear]
  suites: [failed, passed, passed]
  fix-suites: [done]
  gate: [passed]
  verify:
    - outcome: passed
      output: { verdict: PASS, testedRevision: abc1234, holdoutDigest: none, requirements: [] }
  ship: [local]
"""


def test_validate_shipped_flow(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["validate", "milestone"]) == 0
    assert "ok" in capsys.readouterr().out


def test_validate_exits_2_and_prints_the_problem(
    write,
    capsys: pytest.CaptureFixture[str],  # type: ignore[no-untyped-def]
) -> None:
    bad = write("bad.yaml", "version: 1\nentry: a\nsteps:\n  - { id: a, uses: ghost, next: {} }\n")
    assert main(["validate", "milestone", str(bad)]) == 2
    assert f"{bad} [a]: unknown-step-def:" in capsys.readouterr().out


def test_validate_reports_a_bare_on_key(
    write,
    capsys: pytest.CaptureFixture[str],  # type: ignore[no-untyped-def]
) -> None:
    bad = write("on.yaml", "version: 1\nentry: a\nsteps:\n  - { id: a, uses: integrate, on: {} }\n")
    assert main(["validate", str(bad)]) == 2
    assert "schema" in capsys.readouterr().out


def test_graph_prints_mermaid(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["graph", "milestone"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("flowchart TD")
    assert "suites -->|failed| fix_suites" in out
    assert "fix_gap -.->|exhausted| drop_failed" in out


def test_walk_prints_the_visited_path(
    write,
    capsys: pytest.CaptureFixture[str],  # type: ignore[no-untyped-def]
) -> None:
    script = write("walk.yaml", WALK)
    assert main(["walk", "milestone", "--script", str(script)]) == 0
    out = capsys.readouterr().out
    assert out.strip() == (
        "premise(skipped) > build > risk > checks > suites > fix-suites > checks > suites > gate "
        "> verify > ux(skipped) > visual(skipped) > ship -> done"
    )


def test_walk_off_script_is_an_error(
    write,
    capsys: pytest.CaptureFixture[str],  # type: ignore[no-untyped-def]
) -> None:
    script = write("walk.yaml", "plan: {}\noutcomes: {build: [done]}\n")
    assert main(["walk", "milestone", "--script", str(script)]) == 2
    assert "no more outcomes" in capsys.readouterr().err
