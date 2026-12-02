"""Transport-agnostic, JSON-serializable camera data models.

Designed so both EDSDK (USB) and a future CCAPI v1.4.0 (Wi-Fi/HTTP) backend
return identical structured records suitable for Python callers, CLI `--json`,
and AI agent tool adapters.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def mask_identifier(value: str | None) -> str | None:
    """Mask hardware serial/body IDs so logs and snapshots never leak full identifiers."""
    if not value:
        return None
    s = value.strip()
    if len(s) <= 4:
        return "****"
    return f"***{s[-4:]}"


@dataclass(frozen=True)
class CameraDescriptor:
    index: int
    model: str
    port: str
    backend: str = "edsdk"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ExposureSettings:
    iso: str | None
    aperture: str | None
    shutter_speed: str | None
    ae_mode: str | None = None
    iso_raw: int | None = None
    aperture_raw: int | None = None
    shutter_speed_raw: int | None = None
    ae_mode_raw: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PropertyCapability:
    name: str
    property_id: int
    readable: bool
    writable: bool
    current_raw: int | str | None
    current_display: str | None
    allowed_raw: tuple[int, ...] = ()
    allowed_display: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "property_id": self.property_id,
            "property_id_hex": f"0x{self.property_id:08X}",
            "readable": self.readable,
            "writable": self.writable,
            "current_raw": self.current_raw,
            "current_display": self.current_display,
            "allowed_raw": list(self.allowed_raw),
            "allowed_display": list(self.allowed_display),
        }


@dataclass(frozen=True)
class FocusShiftConfig:
    enabled: bool
    shooting_number: int
    step_width: int
    exposure_smoothing: bool
    focus_stacking: bool
    focus_stacking_trimming: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CameraInfo:
    model: str
    firmware: str
    battery_level: int | None
    available_shots: int | None
    port: str
    backend: str
    battery_status: str = "unknown"  # "battery", "ac", "unknown"
    body_id_masked: str | None = None
    ae_mode: str | None = None
    provenance: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class DownloadedFile:
    filename: str
    path: str
    size_bytes: int
    sha256: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CaptureResult:
    camera_model: str
    backend: str
    saved_to: str
    files: tuple[DownloadedFile, ...] = ()
    timestamp_utc: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "camera_model": self.camera_model,
            "backend": self.backend,
            "saved_to": self.saved_to,
            "files": [f.to_dict() for f in self.files],
            "timestamp_utc": self.timestamp_utc,
        }


@dataclass(frozen=True)
class LiveViewFrame:
    jpeg_bytes: bytes
    sha256: str
    size_bytes: int
    timestamp_utc: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "timestamp_utc": self.timestamp_utc,
        }


@dataclass(frozen=True)
class VolumeFileEntry:
    volume_index: int
    volume_label: str
    folder: str
    filename: str
    size_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CameraEvent:
    kind: str  # "property", "object", "state"
    name: str
    code: int
    detail_id: int = 0
    param: int = 0
    timestamp_utc: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
