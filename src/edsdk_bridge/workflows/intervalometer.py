"""Drift-compensated intervalometer workflow with periodic keep-alive."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from edsdk_bridge.backend import CameraSessionProtocol
from edsdk_bridge.errors import RefusalError
from edsdk_bridge.models import CaptureResult, utc_now_iso


@dataclass(frozen=True)
class IntervalPlan:
    frames: int
    interval_s: float
    save_to: str = "host"
    download_dir: str | Path | None = None
    mode: str = "press_shutter_no_af"
    keep_alive_every: int = 5
    bulb_duration_s: float | None = None
    frame_type: str = "light"
    filename_prefix: str = ""
    write_manifest: bool = False


@dataclass(frozen=True)
class IntervalResult:
    camera_model: str
    completed_frames: int
    total_frames: int
    cancelled: bool
    captures: tuple[CaptureResult, ...]
    frame_type: str = "light"
    manifest_path: str | None = None
    timestamp_utc: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "camera_model": self.camera_model,
            "frame_type": self.frame_type,
            "completed_frames": self.completed_frames,
            "total_frames": self.total_frames,
            "cancelled": self.cancelled,
            "manifest_path": self.manifest_path,
            "captures": [c.to_dict() for c in self.captures],
            "timestamp_utc": self.timestamp_utc,
        }


def run_intervalometer(
    session: CameraSessionProtocol,
    plan: IntervalPlan,
    *,
    on_progress: Callable[[int, int], None] | None = None,
    on_before_frame: Callable[[int, int], None] | None = None,
    on_after_frame: Callable[[int, int, CaptureResult], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> IntervalResult:
    """Capture `plan.frames` frames at `plan.interval_s` monotonic intervals.

    Supports both normal shutter (`bulb_duration_s=None`) and Bulb astro sequences
    (`bulb_duration_s > 0`), optional before/after step hooks (for mount dithering or
    filter wheel pauses), and optional `session_manifest.json` provenance logging.
    """
    if plan.frames < 1:
        raise RefusalError(f"IntervalPlan.frames must be >= 1, got {plan.frames}.", capability="intervalometer")
    if plan.interval_s < 0:
        raise RefusalError(
            f"IntervalPlan.interval_s must be >= 0, got {plan.interval_s}.",
            capability="intervalometer",
        )
    if plan.bulb_duration_s is not None and plan.bulb_duration_s <= 0:
        raise RefusalError(
            f"IntervalPlan.bulb_duration_s must be > 0 when set, got {plan.bulb_duration_s}.",
            capability="bulb_duration",
        )
    if plan.save_to in ("host", "both") and plan.download_dir is None:
        raise RefusalError(
            f"IntervalPlan with save_to='{plan.save_to}' requires download_dir.",
            capability="download_dir",
        )

    info = session.get_info()
    exposure = session.get_exposure()
    captures: list[CaptureResult] = []
    cancelled = False
    next_tick = time.monotonic()

    for idx in range(plan.frames):
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break

        if idx > 0 and plan.interval_s > 0:
            next_tick += plan.interval_s
            remaining = next_tick - time.monotonic()
            if remaining > 0:
                if cancel_event is not None:
                    if cancel_event.wait(timeout=remaining):
                        cancelled = True
                        break
                else:
                    time.sleep(remaining)

        if on_before_frame is not None:
            on_before_frame(idx + 1, plan.frames)

        prefix = f"{plan.filename_prefix}{idx + 1:04d}_" if plan.filename_prefix else ""
        if plan.bulb_duration_s is not None:
            bulb_fn = getattr(session, "bulb_shoot", None)
            if not callable(bulb_fn):
                raise RefusalError(
                    "Session does not support bulb_shoot() for Bulb intervalometer.",
                    capability="bulb_shoot",
                )
            cap = bulb_fn(
                plan.bulb_duration_s,
                save_to=plan.save_to,
                download_dir=plan.download_dir,
            )
        else:
            cap = session.shoot(
                save_to=plan.save_to,
                download_dir=plan.download_dir,
                mode=plan.mode,
                filename_prefix=prefix,
            )
        captures.append(cap)
        if on_after_frame is not None:
            on_after_frame(idx + 1, plan.frames, cap)
        if on_progress is not None:
            on_progress(idx + 1, plan.frames)

        keep_alive_fn = getattr(session, "keep_alive", None)
        if plan.keep_alive_every > 0 and (idx + 1) % plan.keep_alive_every == 0 and callable(keep_alive_fn):
            keep_alive_fn()

    manifest_path: str | None = None
    if plan.write_manifest and plan.download_dir is not None:
        out_dir = Path(plan.download_dir).expanduser().resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        mpath = out_dir / "session_manifest.json"
        payload = {
            "frame_type": plan.frame_type,
            "camera": info.to_dict(),
            "exposure": exposure.to_dict(),
            "bulb_duration_s": plan.bulb_duration_s,
            "interval_s": plan.interval_s,
            "completed_frames": len(captures),
            "total_frames": plan.frames,
            "cancelled": cancelled,
            "captures": [c.to_dict() for c in captures],
            "timestamp_utc": utc_now_iso(),
        }
        mpath.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        manifest_path = str(mpath)

    return IntervalResult(
        camera_model=info.model,
        completed_frames=len(captures),
        total_frames=plan.frames,
        cancelled=cancelled,
        captures=tuple(captures),
        frame_type=plan.frame_type,
        manifest_path=manifest_path,
    )
