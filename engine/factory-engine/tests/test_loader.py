from __future__ import annotations

import pytest

from factory_engine.loader import SHIPPED, load_flow, load_stepdefs
from factory_engine.schema import SchemaError


def test_bare_on_key_is_rejected(write) -> None:  # type: ignore[no-untyped-def]
    p = write(
        "f.yaml",
        "version: 1\nentry: a\nsteps:\n  - id: a\n    uses: x\n    on: { done: done }\n",
    )
    with pytest.raises(SchemaError, match="boolean key `true`.*use `next`|Routes use `next`"):
        load_flow(p)


@pytest.mark.parametrize("word", ["off", "yes", "no"])
def test_other_yaml_boolean_words_are_rejected_too(write, word: str) -> None:  # type: ignore[no-untyped-def]
    p = write("f.yaml", f"version: 1\nentry: a\nsteps:\n  - id: a\n    uses: x\n    {word}: 1\n")
    with pytest.raises(SchemaError, match="boolean key"):
        load_flow(p)


def test_unknown_key_is_rejected(write) -> None:  # type: ignore[no-untyped-def]
    p = write("f.yaml", "version: 1\nentry: a\nsteps:\n  - id: a\n    uses: x\n    when: y\n")
    with pytest.raises(SchemaError, match="unknown key"):
        load_flow(p)


def test_shipped_steps_load() -> None:
    defs = load_stepdefs(SHIPPED / "steps")
    assert defs["verifier"].mandatory and defs["verifier"].outcomes[0] == "passed"
