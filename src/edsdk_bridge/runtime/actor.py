"""Dedicated single-owner thread actor for Canon EDSDK calls and event pumping.

Every EDSDK C call executes on one dedicated worker thread that owns:
- OS apartment / run-loop lifecycle (Win32 COM-STA, macOS CFRunLoop, Linux poll)
- EdsInitializeSDK / EdsTerminateSDK
- Periodic EdsGetEvent() pumping while idle or waiting
- Callback reference pinning (preventing premature GC of ctypes callbacks)
- RAII handle tracking and guaranteed EdsRelease on teardown
"""

from __future__ import annotations

import queue
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from edsdk_bridge.errors import SessionStateError, check_eds_error
from edsdk_bridge.runtime.os_pump import MacOsRunLoopPump, OsPump, default_os_pump

T = TypeVar("T")


@dataclass
class _WorkItem:
    fn: Callable[[], Any]
    done: threading.Event
    result: Any = None
    error: BaseException | None = None


class EdSdkActor:
    """Serialized single-thread executor owning the Canon EDSDK runtime."""

    def __init__(
        self,
        raw_sdk: Any,
        *,
        os_pump: OsPump | None = None,
        pump_interval_s: float = 0.01,
        is_fake: bool = False,
        provenance: dict[str, Any] | None = None,
    ) -> None:
        self._raw = raw_sdk
        self._os_pump = os_pump if os_pump is not None else default_os_pump(is_fake=is_fake)
        self._pump_interval_s = pump_interval_s
        self._is_fake = is_fake
        self._provenance = dict(provenance) if provenance else {}

        self._queue: queue.Queue[_WorkItem | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._started = threading.Event()
        self._start_error: BaseException | None = None
        self._closed = False
        self._pinned_callbacks: dict[str, Any] = {}
        self._lock = threading.Lock()
        self._main_runloop_pump: MacOsRunLoopPump | None = None

    def _wait_for_event(self, event: threading.Event, timeout: float) -> bool:
        """Wait for `event`, pumping macOS CFRunLoopGetMain when waiting on the main thread.

        On macOS, Canon EDSDK uses Apple's ImageCaptureCore (ICDeviceBrowser / ptpcamerad),
        which dispatches USB device-discovery and session callbacks onto the main thread's
        RunLoop. Blocking the main thread in Event.wait() starves ImageCaptureCore.
        """
        if (
            sys.platform == "darwin"
            and not self._is_fake
            and threading.current_thread() is threading.main_thread()
        ):
            if self._main_runloop_pump is None:
                pump = MacOsRunLoopPump(slice_seconds=0.01)
                pump.on_thread_start()
                self._main_runloop_pump = pump
            deadline = time.monotonic() + max(0.0, timeout)
            while not event.is_set():
                self._main_runloop_pump.pump_once()
                if event.wait(timeout=0.005):
                    return True
                if time.monotonic() >= deadline:
                    return event.is_set()
            return True
        return event.wait(timeout=timeout)

    @property
    def raw(self) -> Any:
        return self._raw

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._closed

    @property
    def thread_ident(self) -> int | None:
        return self._thread.ident if self._thread is not None else None

    def provenance(self) -> dict[str, Any]:
        return dict(self._provenance)

    def start(self, timeout: float = 10.0) -> None:
        with self._lock:
            if self._thread is not None:
                raise SessionStateError(
                    "EdSdkActor has already been started.",
                    capability="sdk_actor",
                )
            self._started.clear()
            self._start_error = None
            self._thread = threading.Thread(
                target=self._run_loop,
                name="edsdk-bridge-actor",
                daemon=True,
            )
            self._thread.start()

        if not self._wait_for_event(self._started, timeout=timeout):
            raise SessionStateError(
                f"EdSdkActor failed to start within {timeout}s.",
                capability="sdk_actor",
            )
        if self._start_error is not None:
            raise self._start_error

    def _run_loop(self) -> None:
        sdk_initialized = False
        try:
            self._os_pump.on_thread_start()
            err = self._raw.EdsInitializeSDK()
            check_eds_error(err, "EdsInitializeSDK")
            sdk_initialized = True
        except BaseException as exc:
            self._start_error = exc
            self._started.set()
            try:
                self._os_pump.on_thread_exit()
            except Exception:
                pass
            return

        self._started.set()

        try:
            while True:
                try:
                    item = self._queue.get(timeout=self._pump_interval_s)
                except queue.Empty:
                    self._pump_events_on_actor_thread()
                    continue

                if item is None:
                    break

                try:
                    item.result = item.fn()
                except BaseException as exc:
                    item.error = exc
                finally:
                    item.done.set()
        finally:
            self._pinned_callbacks.clear()
            if sdk_initialized:
                try:
                    self._raw.EdsTerminateSDK()
                except Exception:
                    pass
            try:
                self._os_pump.on_thread_exit()
            except Exception:
                pass

    def _pump_events_on_actor_thread(self) -> None:
        self._os_pump.pump_once()
        self._raw.EdsGetEvent()

    def call(self, fn: Callable[[], T], *, timeout: float = 30.0) -> T:
        """Execute `fn` on the SDK actor thread and return its result (or re-raise)."""
        if not self.is_running:
            raise SessionStateError(
                "EdSdkActor is not running; call start() or use a context manager.",
                capability="sdk_actor",
            )
        # Allow re-entrant calls from inside the actor thread itself
        if threading.get_ident() == self._thread.ident:  # type: ignore[union-attr]
            return fn()

        item = _WorkItem(fn=fn, done=threading.Event())
        self._queue.put(item)
        if not self._wait_for_event(item.done, timeout=timeout):
            raise SessionStateError(
                f"Timed out waiting {timeout}s for SDK actor call.",
                capability="sdk_actor",
            )
        if item.error is not None:
            raise item.error
        return item.result  # type: ignore[no-any-return]

    def pump_events(self, duration_s: float = 0.0, *, timeout: float = 30.0) -> None:
        """Pump OS + EDSDK events on the actor thread for `duration_s` seconds (at least once)."""

        def _do_pump() -> None:
            deadline = time.monotonic() + max(0.0, duration_s)
            self._pump_events_on_actor_thread()
            while time.monotonic() < deadline:
                time.sleep(min(0.005, max(0.0, deadline - time.monotonic())))
                self._pump_events_on_actor_thread()

        self.call(_do_pump, timeout=max(timeout, duration_s + 5.0))

    def pin_callback(self, key: str, callback_obj: Any) -> None:
        """Keep a ctypes callback reference alive until unpinned or actor stops."""
        if callback_obj is None:
            self._pinned_callbacks.pop(key, None)
        else:
            self._pinned_callbacks[key] = callback_obj

    def release_handle(self, handle: Any) -> int:
        """Safely invoke EdsRelease on the actor thread."""
        if not handle:
            return 0
        return int(self.call(lambda: self._raw.EdsRelease(handle)))

    def close(self, timeout: float = 10.0) -> None:
        with self._lock:
            if self._closed or self._thread is None:
                self._closed = True
                return
            self._closed = True
            self._queue.put(None)
            thread = self._thread

        if threading.get_ident() != thread.ident:
            thread.join(timeout=timeout)

    def __enter__(self) -> EdSdkActor:
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        self.close()
        return False
