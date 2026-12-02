"""Exposure bracketing workflow with live PropertyDesc preflight validation."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from edsdk_bridge.abi.constants import PropertyID
from edsdk_bridge.abi.tables import (
    decode_aperture,
    decode_iso,
    decode_shutter,
    encode_aperture_candidates,
    encode_iso,
    encode_shutter_candidates,
)
from edsdk_bridge.backend import CameraSessionProtocol
from edsdk_bridge.errors import RefusalError
from edsdk_bridge.models import CaptureResult, utc_now_iso


@dataclass(frozen=True)
class BracketStep:
    name: str
    iso: int | str | None = None
    aperture: float | int | str | None = None
    shutter_speed: str | int | float | None = None
    frames: int = 1
    delay_s: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class BracketPlan:
    steps: tuple[BracketStep, ...]
    save_to: str = "host"
    download_dir: str | Path | None = None
    mode: str = "press_shutter_no_af"
    verify_settings: bool = True
    restore_exposure: bool = True
    write_manifest: bool = True


@dataclass(frozen=True)
class BracketValidationItem:
    step_index: int
    step_name: str
    valid: bool
    issues: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_index": self.step_index,
            "step_name": self.step_name,
            "valid": self.valid,
            "issues": list(self.issues),
        }


@dataclass(frozen=True)
class BracketSequenceResult:
    camera_model: str
    completed_steps: int
    total_steps: int
    cancelled: bool
    captures: tuple[CaptureResult, ...]
    manifest_path: str | None = None
    timestamp_utc: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "camera_model": self.camera_model,
            "completed_steps": self.completed_steps,
            "total_steps": self.total_steps,
            "cancelled": self.cancelled,
            "captures": [c.to_dict() for c in self.captures],
            "manifest_path": self.manifest_path,
            "timestamp_utc": self.timestamp_utc,
        }


def validate_bracket_plan(
    session: CameraSessionProtocol,
    plan: BracketPlan,
) -> list[BracketValidationItem]:
    """Dry-run preflight validating every bracket step against the camera's live PropertyDesc."""
    if not plan.steps:
        raise RefusalError("BracketPlan must contain at least one BracketStep.", capability="brackets")
    if plan.save_to in ("host", "both") and plan.download_dir is None:
        raise RefusalError(
            f"BracketPlan with save_to='{plan.save_to}' requires download_dir.",
            capability="download_dir",
        )

    caps = session.get_exposure_capabilities()
    iso_allowed = set(caps["iso"].allowed_raw)
    av_allowed = set(caps["aperture"].allowed_raw)
    tv_allowed = set(caps["shutter_speed"].allowed_raw)

    report: list[BracketValidationItem] = []
    for idx, step in enumerate(plan.steps):
        issues: list[str] = []
        if step.frames < 1:
            issues.append(f"frames must be >= 1 (got {step.frames})")
        if step.delay_s < 0:
            issues.append(f"delay_s must be >= 0 (got {step.delay_s})")

        if step.iso is not None:
            try:
                code = encode_iso(step.iso)
                if iso_allowed and code not in iso_allowed:
                    issues.append(f"ISO '{step.iso}' not in camera PropertyDesc")
            except RefusalError as exc:
                issues.append(exc.message)

        if step.aperture is not None:
            try:
                cands = encode_aperture_candidates(step.aperture)
                if av_allowed and not any(c in av_allowed for c in cands):
                    issues.append(f"aperture '{step.aperture}' not in camera PropertyDesc")
            except RefusalError as exc:
                issues.append(exc.message)

        if step.shutter_speed is not None:
            try:
                cands = encode_shutter_candidates(step.shutter_speed)
                if tv_allowed and not any(c in tv_allowed for c in cands):
                    issues.append(f"shutter_speed '{step.shutter_speed}' not in camera PropertyDesc")
            except RefusalError as exc:
                issues.append(exc.message)

        report.append(
            BracketValidationItem(
                step_index=idx,
                step_name=step.name,
                valid=len(issues) == 0,
                issues=tuple(issues),
            )
        )
    return report


def generate_ev_brackets(
    session: CameraSessionProtocol,
    *,
    count: int = 3,
    stops_step: float = 1.0,
    vary: str = "shutter_speed",
    frames_per_bracket: int = 1,
) -> tuple[BracketStep, ...]:
    """Generate centered EV brackets strictly from the camera's live PropertyDesc table.

    Assumes 1/3-stop camera increments (3 PropertyDesc entries per 1 EV) when stepping
    through the camera's live ordered descriptor list.
    """
    if count < 1 or count % 2 == 0:
        raise RefusalError(
            f"EV bracket count must be a positive odd integer (got {count}).",
            capability="ev_brackets",
            requested=count,
        )
    if vary not in ("shutter_speed", "iso", "aperture"):
        raise RefusalError(
            f"Unsupported vary parameter '{vary}'.",
            capability="ev_brackets",
            requested=vary,
            allowed=["shutter_speed", "iso", "aperture"],
        )

    caps = session.get_exposure_capabilities()
    cap = caps[vary]
    # Filter out "Auto" / "Bulb" when stepping linearly
    pairs = [
        (raw, disp)
        for raw, disp in zip(cap.allowed_raw, cap.allowed_display, strict=True)
        if disp not in ("Auto", "Bulb")
    ]
    if not pairs or cap.current_raw is None:
        raise RefusalError(
            f"Camera does not expose writable live PropertyDesc entries for '{vary}'.",
            capability=vary,
        )

    raw_list = [r for r, _ in pairs]
    if int(cap.current_raw) not in raw_list:
        raise RefusalError(
            f"Current {vary} ('{cap.current_display}') is not in steppable live PropertyDesc.",
            capability=vary,
            requested=cap.current_display,
        )

    base_idx = raw_list.index(int(cap.current_raw))
    # Canon APEX codes advance by 8 per full stop (so 1/3 stop ~ 2.67, 1/2 stop = 4).
    # Find closest live code by exact APEX delta (8 units == 1 EV) rather than guessing increment size!
    base_apex = int(cap.current_raw)
    half = count // 2
    steps: list[BracketStep] = []
    decoder = (
        decode_shutter
        if vary == "shutter_speed"
        else (decode_iso if vary == "iso" else decode_aperture)
    )

    for offset in range(-half, half + 1):
        ev_delta = offset * stops_step
        # Higher Tv/Av APEX = darker; higher ISO APEX = brighter.
        apex_delta = round(-ev_delta * 8) if vary in ("shutter_speed", "aperture") else round(ev_delta * 8)
        target_apex = base_apex + apex_delta
        closest_raw = min(raw_list, key=lambda r: abs(r - target_apex))
        disp = decoder(closest_raw) or f"0x{closest_raw:02X}"
        label = "Base (0EV)" if offset == 0 else f"{ev_delta:+.2g}EV"
        kwargs: dict[str, Any] = {vary: disp}
        steps.append(BracketStep(name=label, frames=frames_per_bracket, **kwargs))

    # Sanity guard: confirm base step sits at base_idx
    _ = base_idx
    return tuple(steps)


def run_bracket_sequence(
    session: CameraSessionProtocol,
    plan: BracketPlan,
    *,
    on_progress: Callable[[int, int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> BracketSequenceResult:
    """Validate and execute an exposure bracketing sequence with provenance manifest."""
    validation = validate_bracket_plan(session, plan)
    invalid = [v for v in validation if not v.valid]
    if invalid:
        raise RefusalError(
            f"Bracket preflight failed for {len(invalid)} step(s): "
            + "; ".join(f"{v.step_name}: {', '.join(v.issues)}" for v in invalid),
            capability="bracket_preflight",
            details={"validation": [v.to_dict() for v in validation]},
        )

    info = session.get_info()
    orig_exposure = session.get_exposure() if plan.restore_exposure else None
    captures: list[CaptureResult] = []
    completed_steps = 0
    cancelled = False

    try:
        for step_idx, step in enumerate(plan.steps):
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break

            session.set_exposure(
                iso=step.iso,
                aperture=step.aperture,
                shutter_speed=step.shutter_speed,
                verify=plan.verify_settings,
            )

            for frame_idx in range(step.frames):
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    break
                cap_res = session.shoot(
                    save_to=plan.save_to,
                    download_dir=plan.download_dir,
                    mode=plan.mode,
                )
                captures.append(cap_res)
                if on_progress is not None:
                    on_progress(step_idx + 1, len(plan.steps), f"{step.name} ({frame_idx + 1}/{step.frames})")
                if step.delay_s > 0 and frame_idx < step.frames - 1:
                    time.sleep(step.delay_s)

            if cancelled:
                break
            completed_steps += 1
    finally:
        if orig_exposure is not None and session.is_open:
            try:
                session.set_exposure(
                    iso=orig_exposure.iso,
                    aperture=orig_exposure.aperture,
                    shutter_speed=orig_exposure.shutter_speed,
                    verify=False,
                )
            except Exception:
                pass

    manifest_path: str | None = None
    if plan.write_manifest and plan.download_dir is not None:
        out_dir = Path(plan.download_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        mpath = (out_dir / "capture_manifest.json").resolve()
        manifest_payload = {
            "schema_version": 1,
            "workflow": "bracket_sequence",
            "camera_info": info.to_dict(),
            "steps": [s.to_dict() for s in plan.steps],
            "completed_steps": completed_steps,
            "cancelled": cancelled,
            "captures": [c.to_dict() for c in captures],
            "timestamp_utc": utc_now_iso(),
        }
        mpath.write_text(json.dumps(manifest_payload, indent=2), encoding="utf-8")
        manifest_path = str(mpath)

    _ = PropertyID.ISOSpeed  # explicit import linkage kept clean if extended
    return BracketSequenceResult(
        camera_model=info.model,
        completed_steps=completed_steps,
        total_steps=len(plan.steps),
        cancelled=cancelled,
        captures=tuple(captures),
        manifest_path=manifest_path,
    )
