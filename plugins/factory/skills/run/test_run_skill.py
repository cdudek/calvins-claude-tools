"""The run skill's wiring: every file it names exists, and the plan keys it documents are the ones
the engine's plan check accepts and plan-standard.md lists."""

import re
from pathlib import Path

HERE = Path(__file__).parent
SKILL = (HERE / "SKILL.md").read_text()
RUN = HERE
ENGINE = HERE.parents[3] / "engine" / "factory-engine" / "src" / "factory_engine"


def test_every_references_path_the_skill_names_exists():
    paths = set(re.findall(r"`(references/[\w./-]+\.md)`", SKILL))
    assert paths, "the skill names no reference"
    for p in sorted(paths):
        assert (HERE / p).is_file(), f"SKILL.md names {p}, which does not exist"


def test_the_body_stays_small_and_the_frontmatter_is_complete():
    front, body = SKILL.split("\n---\n", 1)
    assert "name: run" in front and "user_invocable: true" in front
    assert len(front.split("description:", 1)[1]) < 1024
    assert len(body.split()) < 2500  # about 5,000 tokens at the outside


def test_go_reference_is_pointed_at():
    assert "references/go.md" in SKILL


def test_new_plan_keys_are_documented_in_the_skill_and_in_plan_standard():
    standard = (RUN / "references" / "plan-standard.md").read_text()
    checker = (ENGINE / "plancheck.py").read_text()
    for key in ("uxCommands", "hardenerCommands", "releaseBranch", "adrs"):
        assert f"`{key}`" in SKILL and f"`{key}`" in standard and key in checker
    assert "A milestone's `ui`" in SKILL and "A milestone's `ui`" in standard


def test_the_skill_does_not_start_a_goal():
    assert "never write `/goal`" in SKILL
    assert "kickoff" not in SKILL.replace("never write `/goal` or a kickoff", "")
