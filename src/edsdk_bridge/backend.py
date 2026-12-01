"""Transport-agnostic backend protocols (EDSDK now, CCAPI v1.4.0 in Phase 5)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from edsdk_bridge.models import (
    CameraDescriptor,
    CameraEvent,
    CameraInfo,
    CaptureResult,
    DownloadedFile,
    ExposureSettings,
    FocusShiftConfig,
    LiveViewFrame,
    PropertyCapability,
    VolumeFileEntry,
)


class CameraSessionProtocol(Protocol):
    """High-level transport-agnostic camera session interface."""

    @property
    def is_open(self) -> bool: ...

    def get_info(self) -> CameraInfo: ...

    def get_exposure(self) -> ExposureSettings: ...

    def get_exposure_capabilities(self) -> dict[str, PropertyCapability]: ...

    def set_exposure(
        self,
        *,
        iso: int | str | None = None,
        aperture: float | int | str | None = None,
        shutter_speed: str | int | float | None = None,
        verify: bool = True,
    ) -> ExposureSettings: ...

    def shoot(
        self,
        *,
        save_to: str = "host",
        download_dir: str | Path | None = None,
        mode: str = "press_shutter",
        timeout: float = 15.0,
    ) -> CaptureResult: ...

    def bulb_shoot(
        self,
        duration_seconds: float,
        *,
        save_to: str = "host",
        download_dir: str | Path | None = None,
        timeout: float = 30.0,
    ) -> CaptureResult: ...

    def start_live_view(self, output: str = "pc") -> None: ...

    def stop_live_view(self) -> None: ...

    def capture_evf_frame(self) -> LiveViewFrame: ...

    def drive_focus(self, direction: str, *, speed: int = 2, steps: int = 1, settle_s: float = 0.0) -> None: ...

    def autofocus(self) -> None: ...

    def set_af_point(self, x: int, y: int, *, lock: bool = False) -> None: ...

    def get_focus_shift_config(self) -> FocusShiftConfig: ...

    def set_focus_shift_config(self, config: FocusShiftConfig) -> FocusShiftConfig: ...

    def list_card_files(self) -> list[VolumeFileEntry]: ...

    def download_card_files(
        self,
        dest_dir: str | Path,
        *,
        max_files: int | None = None,
        newest_first: bool = True,
    ) -> list[DownloadedFile]: ...

    def subscribe_events(self, callback: Callable[[CameraEvent], None]) -> Callable[[], None]: ...

    def snapshot(self) -> dict[str, Any]: ...

    def close(self) -> None: ...


class CameraBackendProtocol(Protocol):
    """Transport-agnostic camera discovery and session manager interface."""

    def list_cameras(self) -> list[CameraDescriptor]: ...

    def open(self, index: int = 0) -> CameraSessionProtocol: ...

    def close(self) -> None: ...
