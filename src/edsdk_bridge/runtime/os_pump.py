"""Platform-specific OS thread initialization and event-loop pumping for Canon EDSDK.

Canon EDSDK requires:
- Windows: COM Single-Threaded Apartment (STA) initialized on the thread that calls
  EdsInitializeSDK, plus Win32 message dispatch alongside EdsGetEvent().
- macOS: CoreFoundation RunLoop pumping alongside EdsGetEvent().
- Linux: EdsGetEvent() polling on the owning thread (no COM/CFRunLoop needed).
"""

from __future__ import annotations

import ctypes
import sys
from typing import Protocol


class OsPump(Protocol):
    """Lifecycle hooks invoked strictly on the dedicated SDK actor thread."""

    def on_thread_start(self) -> None: ...
    def pump_once(self) -> None: ...
    def on_thread_exit(self) -> None: ...


class NullOsPump:
    """No-op OS pump for Linux and offline FakeEdSdkLibrary testing."""

    def on_thread_start(self) -> None:
        return None

    def pump_once(self) -> None:
        return None

    def on_thread_exit(self) -> None:
        return None


class Win32StaPump:
    """Windows COM-STA initialization + non-blocking Win32 message pump."""

    COINIT_APARTMENTTHREADED = 0x2
    PM_REMOVE = 0x0001
    S_OK = 0
    S_FALSE = 1

    def __init__(self) -> None:
        self._com_initialized = False
        self._ole32: ctypes.WinDLL | None = None
        self._user32: ctypes.WinDLL | None = None
        self._msg_struct: ctypes.Structure | None = None

    def on_thread_start(self) -> None:
        if sys.platform != "win32":
            return
        from ctypes import wintypes

        class _MSG(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND),
                ("message", wintypes.UINT),
                ("wParam", wintypes.WPARAM),
                ("lParam", wintypes.LPARAM),
                ("time", wintypes.DWORD),
                ("pt", wintypes.POINT),
            ]

        self._ole32 = ctypes.WinDLL("ole32", use_last_error=True)
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._msg_struct = _MSG()

        co_init = self._ole32.CoInitializeEx
        co_init.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        co_init.restype = ctypes.c_long
        hr = co_init(None, self.COINIT_APARTMENTTHREADED)
        # S_OK (0) or S_FALSE (1, already initialized on this thread) both require matching CoUninitialize.
        if hr in (self.S_OK, self.S_FALSE):
            self._com_initialized = True

    def pump_once(self) -> None:
        if self._user32 is None or self._msg_struct is None:
            return
        msg_ptr = ctypes.byref(self._msg_struct)
        # Drain up to 64 queued Win32 messages without blocking
        for _ in range(64):
            has_msg = self._user32.PeekMessageW(msg_ptr, None, 0, 0, self.PM_REMOVE)
            if not has_msg:
                break
            self._user32.TranslateMessage(msg_ptr)
            self._user32.DispatchMessageW(msg_ptr)

    def on_thread_exit(self) -> None:
        if self._com_initialized and self._ole32 is not None:
            self._ole32.CoUninitialize()
            self._com_initialized = False


class MacOsRunLoopPump:
    """macOS CoreFoundation RunLoop pump (non-blocking slice per tick)."""

    def __init__(self, slice_seconds: float = 0.005) -> None:
        self._slice_seconds = slice_seconds
        self._cf: ctypes.CDLL | None = None
        self._default_mode: ctypes.c_void_p | None = None

    def on_thread_start(self) -> None:
        if sys.platform != "darwin":
            return
        try:
            cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
            cf.CFRunLoopRunInMode.argtypes = [ctypes.c_void_p, ctypes.c_double, ctypes.c_bool]
            cf.CFRunLoopRunInMode.restype = ctypes.c_int32
            mode_sym = ctypes.c_void_p.in_dll(cf, "kCFRunLoopDefaultMode")
            self._cf = cf
            self._default_mode = mode_sym
        except (OSError, ValueError):
            self._cf = None
            self._default_mode = None

    def pump_once(self) -> None:
        if self._cf is not None and self._default_mode is not None:
            self._cf.CFRunLoopRunInMode(self._default_mode, self._slice_seconds, True)

    def on_thread_exit(self) -> None:
        return None


def default_os_pump(platform_name: str | None = None, *, is_fake: bool = False) -> OsPump:
    """Select the appropriate OS pump for the active platform and backend."""
    if is_fake:
        return NullOsPump()
    plat = platform_name or sys.platform
    if plat == "win32":
        return Win32StaPump()
    if plat == "darwin":
        return MacOsRunLoopPump()
    return NullOsPump()
