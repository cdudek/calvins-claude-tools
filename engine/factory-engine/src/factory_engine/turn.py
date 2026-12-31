"""The mark of a turn in the heavy line. A command started while a thread holds the turn gets it in
its environment, so when it (or npm, or a script) asks for the line again it need not wait for its
own parent. Only the holding thread's children get it: another thread of the engine starts builders
at the same time, and they have no turn. `gate_run.inherited` compares it with the living holder."""

from __future__ import annotations

import threading

TURN = "FACTORY_HEAVY_TURN"
held = threading.local()


def env() -> dict[str, str]:
    mark = getattr(held, "mark", "")
    return {TURN: mark} if mark else {}
