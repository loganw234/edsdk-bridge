"""Tests for EdSdkActor thread ownership, concurrency, and cross-platform OS pumps."""

from __future__ import annotations

import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from edsdk_bridge.errors import SessionStateError
from edsdk_bridge.runtime import EdSdkActor, Win32StaPump
from edsdk_bridge.testing import FakeEdSdkLibrary


class _SpyPump:
    def __init__(self) -> None:
        self.started_on: int | None = None
        self.exited_on: int | None = None
        self.pump_count = 0
        self.pump_threads: set[int] = set()

    def on_thread_start(self) -> None:
        self.started_on = threading.get_ident()

    def pump_once(self) -> None:
        self.pump_count += 1
        self.pump_threads.add(threading.get_ident())

    def on_thread_exit(self) -> None:
        self.exited_on = threading.get_ident()


def test_actor_serializes_multithreaded_calls_onto_one_owned_thread() -> None:
    sdk = FakeEdSdkLibrary()
    spy = _SpyPump()

    with EdSdkActor(sdk, os_pump=spy, is_fake=True, pump_interval_s=0.005) as actor:
        owner = actor.thread_ident
        assert owner is not None
        assert owner != threading.get_ident()
        assert spy.started_on == owner

        def _worker(i: int) -> tuple[int, int]:
            return actor.call(lambda: (i, threading.get_ident()))

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(_worker, range(32)))

        assert len(results) == 32
        assert all(tid == owner for _, tid in results)

        actor.pump_events(0.02)
        assert spy.pump_count >= 1
        assert spy.pump_threads == {owner}

    assert spy.exited_on == owner
    assert sdk.leaked_handles() == {}


def test_actor_propagates_exceptions_without_dying() -> None:
    sdk = FakeEdSdkLibrary()
    with EdSdkActor(sdk, is_fake=True) as actor:
        with pytest.raises(ValueError, match="boom"):
            actor.call(lambda: (_ for _ in ()).throw(ValueError("boom")))
        # Actor remains alive and usable after a caller exception
        assert actor.is_running
        assert actor.call(lambda: 42) == 42


def test_actor_refuses_calls_before_start_and_after_close() -> None:
    sdk = FakeEdSdkLibrary()
    actor = EdSdkActor(sdk, is_fake=True)
    with pytest.raises(SessionStateError):
        actor.call(lambda: 1)

    actor.start()
    assert actor.call(lambda: "ok") == "ok"
    actor.close()

    with pytest.raises(SessionStateError):
        actor.call(lambda: 1)


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 COM-STA pump test is Windows-only")
def test_win32_sta_pump_lifecycle_on_actor_thread() -> None:
    sdk = FakeEdSdkLibrary()
    pump = Win32StaPump()
    with EdSdkActor(sdk, os_pump=pump, is_fake=True) as actor:
        assert actor.call(lambda: pump._com_initialized) is True
        actor.pump_events(0.01)
    assert pump._com_initialized is False
