"""Lens-drive focus stacking workflow (manages EVF and exact pulse reversal)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from edsdk_bridge.abi.constants import PropertyID
from edsdk_bridge.backend import CameraSessionProtocol
from edsdk_bridge.errors import EdSdkError, RefusalError
from edsdk_bridge.models import CaptureResult, utc_now_iso


@dataclass(frozen=True)
class FocusStackPlan:
    steps: int
    direction: str = "far"
    speed: int = 2
    pulses_per_step: int = 1
    settle_s: float = 0.0
    evf_warmup_s: float = 0.0
    reset_focus: bool = True
    force_single_drive: bool = True
    save_to: str = "host"
    download_dir: str | Path | None = None
    mode: str = "press_shutter_no_af"


@dataclass(frozen=True)
class FocusStackResult:
    camera_model: str
    completed_steps: int
    total_steps: int
    total_pulses_moved: int
    focus_reset: bool
    cancelled: bool
    captures: tuple[CaptureResult, ...]
    timestamp_utc: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "camera_model": self.camera_model,
            "completed_steps": self.completed_steps,
            "total_steps": self.total_steps,
            "total_pulses_moved": self.total_pulses_moved,
            "focus_reset": self.focus_reset,
            "cancelled": self.cancelled,
            "captures": [c.to_dict() for c in self.captures],
            "timestamp_utc": self.timestamp_utc,
        }


def run_focus_stack(
    session: CameraSessionProtocol,
    plan: FocusStackPlan,
    *,
    on_progress: Callable[[int, int], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> FocusStackResult:
    """Execute a focus stack with EVF lifecycle management and exact pulse reversal."""
    if plan.steps < 1:
        raise RefusalError(f"FocusStackPlan.steps must be >= 1, got {plan.steps}.", capability="focus_stack")
    if plan.pulses_per_step < 1:
        raise RefusalError(
            f"FocusStackPlan.pulses_per_step must be >= 1, got {plan.pulses_per_step}.",
            capability="focus_stack",
        )
    dir_key = plan.direction.lower().strip()
    if dir_key not in ("near", "far"):
        raise RefusalError(
            f"Invalid focus stack direction '{plan.direction}'.",
            capability="focus_stack",
            requested=plan.direction,
            allowed=["near", "far"],
        )
    if plan.speed not in (1, 2, 3):
        raise RefusalError(
            f"Focus stack speed must be 1, 2, or 3 (got {plan.speed}).",
            capability="focus_stack",
            requested=plan.speed,
            allowed=[1, 2, 3],
        )
    if plan.save_to in ("host", "both") and plan.download_dir is None:
        raise RefusalError(
            f"FocusStackPlan with save_to='{plan.save_to}' requires download_dir.",
            capability="download_dir",
        )

    info = session.get_info()
    captures: list[CaptureResult] = []
    pulses_moved = 0
    cancelled = False
    focus_reset = False
    reverse_dir = "near" if dir_key == "far" else "far"

    # If the camera is in a continuous drive mode (e.g., EOS R10 DriveMode=0x4),
    # PressShutterButton can fire a 2-frame burst per step. Temporarily switch to
    # Single Shooting (0x0) when exposed by PropertyDesc and restore in finally.
    orig_drive_mode: int | None = None
    if plan.force_single_drive and hasattr(session, "get_property_uint32"):
        try:
            cur_drive = session.get_property_uint32(PropertyID.DriveMode)  # type: ignore[attr-defined]
            if cur_drive != 0x0:
                allowed_drives = session.get_property_desc(PropertyID.DriveMode)  # type: ignore[attr-defined]
                if 0x0 in allowed_drives:
                    session.set_property_uint32(PropertyID.DriveMode, 0x0)  # type: ignore[attr-defined]
                    orig_drive_mode = cur_drive
        except EdSdkError:
            pass

    session.start_live_view("pc")
    try:
        if plan.evf_warmup_s > 0:
            time.sleep(plan.evf_warmup_s)
        for idx in range(plan.steps):
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break

            cap = session.shoot(
                save_to=plan.save_to,
                download_dir=plan.download_dir,
                mode=plan.mode,
            )
            captures.append(cap)
            if on_progress is not None:
                on_progress(idx + 1, plan.steps)

            if idx < plan.steps - 1:
                if plan.settle_s > 0:
                    time.sleep(plan.settle_s)
                session.drive_focus(
                    dir_key,
                    speed=plan.speed,
                    steps=plan.pulses_per_step,
                    settle_s=plan.settle_s,
                )
                pulses_moved += plan.pulses_per_step
                if plan.settle_s > 0:
                    time.sleep(plan.settle_s)
    finally:
        try:
            if plan.reset_focus and pulses_moved > 0 and session.is_open:
                if plan.settle_s > 0:
                    time.sleep(plan.settle_s)
                session.drive_focus(
                    reverse_dir,
                    speed=plan.speed,
                    steps=pulses_moved,
                    settle_s=plan.settle_s,
                )
                focus_reset = True
        finally:
            if session.is_open:
                try:
                    session.stop_live_view()
                except Exception:
                    pass
                if orig_drive_mode is not None:
                    try:
                        session.set_property_uint32(PropertyID.DriveMode, orig_drive_mode)  # type: ignore[attr-defined]
                    except Exception:
                        pass

    return FocusStackResult(
        camera_model=info.model,
        completed_steps=len(captures),
        total_steps=plan.steps,
        total_pulses_moved=pulses_moved,
        focus_reset=focus_reset,
        cancelled=cancelled,
        captures=tuple(captures),
    )
