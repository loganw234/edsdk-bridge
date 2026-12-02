"""Drift-compensated intervalometer workflow with periodic keep-alive."""

from __future__ import annotations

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


@dataclass(frozen=True)
class IntervalResult:
    camera_model: str
    completed_frames: int
    total_frames: int
    cancelled: bool
    captures: tuple[CaptureResult, ...]
    timestamp_utc: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "camera_model": self.camera_model,
            "completed_frames": self.completed_frames,
            "total_frames": self.total_frames,
            "cancelled": self.cancelled,
            "captures": [c.to_dict() for c in self.captures],
            "timestamp_utc": self.timestamp_utc,
        }


def run_intervalometer(
    session: CameraSessionProtocol,
    plan: IntervalPlan,
    *,
    on_progress: Callable[[int, int], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> IntervalResult:
    """Capture `plan.frames` frames at `plan.interval_s` monotonic intervals."""
    if plan.frames < 1:
        raise RefusalError(f"IntervalPlan.frames must be >= 1, got {plan.frames}.", capability="intervalometer")
    if plan.interval_s < 0:
        raise RefusalError(
            f"IntervalPlan.interval_s must be >= 0, got {plan.interval_s}.",
            capability="intervalometer",
        )
    if plan.save_to in ("host", "both") and plan.download_dir is None:
        raise RefusalError(
            f"IntervalPlan with save_to='{plan.save_to}' requires download_dir.",
            capability="download_dir",
        )

    info = session.get_info()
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

        cap = session.shoot(
            save_to=plan.save_to,
            download_dir=plan.download_dir,
            mode=plan.mode,
        )
        captures.append(cap)
        if on_progress is not None:
            on_progress(idx + 1, plan.frames)

        keep_alive_fn = getattr(session, "keep_alive", None)
        if plan.keep_alive_every > 0 and (idx + 1) % plan.keep_alive_every == 0 and callable(keep_alive_fn):
            keep_alive_fn()

    return IntervalResult(
        camera_model=info.model,
        completed_frames=len(captures),
        total_frames=plan.frames,
        cancelled=cancelled,
        captures=tuple(captures),
    )
