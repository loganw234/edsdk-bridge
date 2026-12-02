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
class EvfHistogram:
    """256-bin Live View Y/R/G/B histogram with pure-Python summary metrics."""

    status: int
    y: tuple[int, ...]
    r: tuple[int, ...] = ()
    g: tuple[int, ...] = ()
    b: tuple[int, ...] = ()

    @staticmethod
    def _median_bin(bins: tuple[int, ...]) -> float:
        total = sum(bins)
        if total <= 0:
            return 0.0
        half = total / 2.0
        acc = 0
        for idx, count in enumerate(bins):
            acc += count
            if acc >= half:
                return float(idx)
        return float(len(bins) - 1)

    @staticmethod
    def _clipped_high_pct(bins: tuple[int, ...], threshold: int = 250) -> float:
        total = sum(bins)
        if total <= 0:
            return 0.0
        high = sum(bins[threshold:])
        return round((high / total) * 100.0, 2)

    def to_dict(self, *, include_bins: bool = False) -> dict[str, Any]:
        median_y = self._median_bin(self.y)
        out: dict[str, Any] = {
            "status": self.status,
            "median_y": median_y,
            "median_pct": round((median_y / 255.0) * 100.0, 1),
            "clipped_high_pct": self._clipped_high_pct(self.y),
            "clipped_red_pct": self._clipped_high_pct(self.r) if self.r else 0.0,
        }
        if include_bins:
            out["y"] = list(self.y)
            out["r"] = list(self.r)
            out["g"] = list(self.g)
            out["b"] = list(self.b)
        return out


@dataclass(frozen=True)
class WhiteBalanceState:
    mode_raw: int
    mode: str
    color_temperature_k: int | None
    allowed_modes: tuple[str, ...] = ()
    allowed_temperatures_k: tuple[int, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode_raw": self.mode_raw,
            "mode": self.mode,
            "color_temperature_k": self.color_temperature_k,
            "allowed_modes": list(self.allowed_modes),
            "allowed_temperatures_k": list(self.allowed_temperatures_k),
        }


@dataclass(frozen=True)
class LiveViewFrame:
    jpeg_bytes: bytes
    sha256: str
    size_bytes: int
    timestamp_utc: str = field(default_factory=utc_now_iso)
    zoom: int = 1
    coordinate_system: tuple[int, int] | None = None
    histogram: EvfHistogram | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "timestamp_utc": self.timestamp_utc,
            "zoom": self.zoom,
        }
        if self.coordinate_system is not None:
            out["coordinate_system"] = list(self.coordinate_system)
        if self.histogram is not None:
            out["histogram"] = self.histogram.to_dict()
        return out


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
