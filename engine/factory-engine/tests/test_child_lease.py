"""A milestone child has one driver: the run waits while a manual resume holds the child."""

import os
import socket

from factory_engine import portset
from factory_engine.record import RunRecord
from factory_engine.store import MemoryStore

HOST = socket.gethostname()


def test_waits_for_a_live_foreign_driver_then_takes_the_lease(monkeypatch):
    store = MemoryStore()
    store.init(
        RunRecord(run_id="r/M4", flow="milestone", lease={"pid": os.getppid(), "host": HOST})
    )
    waits = []

    def release(_: float) -> None:  # the other driver finishes during the first wait
        waits.append(1)
        store.update(lambda r: setattr(r, "status", "park"))

    monkeypatch.setattr(portset.time, "sleep", release)
    portset.claim_child(store)
    assert waits == [1]
    assert store.load().lease == {"pid": os.getpid(), "host": HOST}


def test_takes_a_dead_drivers_lease_without_waiting(monkeypatch):
    store = MemoryStore()
    store.init(RunRecord(run_id="r/M4", flow="milestone", lease={"pid": 2**22 + 1, "host": HOST}))
    monkeypatch.setattr(portset.time, "sleep", lambda _: (_ for _ in ()).throw(AssertionError))
    portset.claim_child(store)
    assert store.load().lease["pid"] == os.getpid()


def test_no_record_yet_is_nobody_driving():
    portset.claim_child(MemoryStore())
