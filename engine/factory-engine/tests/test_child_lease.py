"""A milestone child has one driver: the run waits while a manual resume holds the child."""

import os
import socket
from pathlib import Path
from types import SimpleNamespace

from factory_engine import portset, repos
from factory_engine.cli_owner import _lease_held
from factory_engine.record import RunRecord
from factory_engine.store import MemoryStore

HOST = socket.gethostname()


def stub_sleep(monkeypatch, sleep) -> None:
    """Only the engine's own sleep: `subprocess` polls with the global `time.sleep` too."""
    monkeypatch.setattr(portset, "time", SimpleNamespace(sleep=sleep))


def test_waits_for_a_live_foreign_driver_then_takes_the_lease(monkeypatch):
    store = MemoryStore()
    store.init(
        RunRecord(run_id="r/M4", flow="milestone", lease={"pid": os.getppid(), "host": HOST})
    )
    waits = []

    def release(_: float) -> None:  # the other driver finishes during the first wait
        waits.append(1)
        store.update(lambda r: setattr(r, "status", "park"))

    stub_sleep(monkeypatch, release)
    portset.claim_child(store, Path("no-such-repo"))
    assert waits == [1]
    assert store.load().lease == repos.lease()


def test_takes_a_dead_drivers_lease_without_waiting(monkeypatch):
    store = MemoryStore()
    store.init(RunRecord(run_id="r/M4", flow="milestone", lease={"pid": 2**22 + 1, "host": HOST}))
    stub_sleep(monkeypatch, lambda _: (_ for _ in ()).throw(AssertionError))
    portset.claim_child(store, Path("no-such-repo"))
    assert store.load().lease["pid"] == os.getpid()


def test_no_record_yet_is_nobody_driving():
    portset.claim_child(MemoryStore(), Path("no-such-repo"))


def test_a_new_host_name_does_not_keep_a_dead_run_alive(monkeypatch):
    """24 Dec: the Mac became `Mac.fritz.box` and no stopped run could be resumed."""
    dead = 2**22 + 1
    monkeypatch.setattr(socket, "gethostname", lambda: "Mac.fritz.box")
    for lease in ({**repos.lease(), "host": "old.local"}, {"host": "old.local"}):
        rec = RunRecord(run_id="r", flow="change", status="running", lease={**lease, "pid": dead})
        assert not _lease_held(rec, Path("no-such-repo"))
        rec.lease.pop("started", None)  # another process: not the start time of this one
        rec.lease["pid"] = os.getppid()
        assert _lease_held(rec, Path("no-such-repo"))


def test_a_lease_of_another_machine_is_held():
    lease = {**repos.lease(), "machine": "other", "pid": 2**22 + 1}
    rec = RunRecord(run_id="r", flow="change", status="running", lease=lease)
    assert _lease_held(rec, Path("no-such-repo"))
