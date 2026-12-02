"""Tests for Phase 4 workflows: bracketing, focus stacking, and intervalometer."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from edsdk_bridge import (
    BracketPlan,
    BracketStep,
    CameraManager,
    FocusStackPlan,
    IntervalPlan,
    RefusalError,
    generate_ev_brackets,
    run_bracket_sequence,
    run_focus_stack,
    run_intervalometer,
    validate_bracket_plan,
)
from edsdk_bridge.testing import FakeEdSdkLibrary, make_r10_profile, make_r100_ir_mod_profile


def test_bracket_preflight_refuses_invalid_step_before_shooting(tmp_path: Path) -> None:
    sdk = FakeEdSdkLibrary([make_r100_ir_mod_profile()])
    plan = BracketPlan(
        steps=(
            BracketStep(name="OK", iso=100, aperture=8.0, shutter_speed="1/125"),
            BracketStep(name="BadISO", iso=102400, aperture=8.0, shutter_speed="1/125"),
        ),
        save_to="host",
        download_dir=tmp_path,
    )
    with CameraManager.from_fake(sdk) as mgr, mgr.open(0) as cam:
        report = validate_bracket_plan(cam, plan)
        assert report[0].valid is True
        assert report[1].valid is False
        assert any("ISO" in issue for issue in report[1].issues)

        with pytest.raises(RefusalError) as exc:
            run_bracket_sequence(cam, plan)
        assert exc.value.capability == "bracket_preflight"
        # Zero frames fired because preflight refused before shooting!
        assert sdk.camera_state(0).shot_counter == 0

    assert sdk.leaked_handles() == {}


def test_bracket_sequence_execution_manifest_and_exposure_restore(tmp_path: Path) -> None:
    sdk = FakeEdSdkLibrary([make_r10_profile()])
    with CameraManager.from_fake(sdk) as mgr, mgr.open(0) as cam:
        cam.set_exposure(iso=400, aperture=8.0, shutter_speed="1/125")
        ev_steps = generate_ev_brackets(cam, count=3, stops_step=1.0, vary="shutter_speed")
        assert len(ev_steps) == 3
        assert [s.shutter_speed for s in ev_steps] == ["1/250", "1/125", "1/60"]

        plan = BracketPlan(
            steps=ev_steps,
            save_to="host",
            download_dir=tmp_path,
            restore_exposure=True,
            write_manifest=True,
        )
        progress_log: list[tuple[int, int, str]] = []
        res = run_bracket_sequence(cam, plan, on_progress=lambda a, b, s: progress_log.append((a, b, s)))

        assert res.completed_steps == 3
        assert res.cancelled is False
        assert len(res.captures) == 3
        assert len(progress_log) == 3
        assert res.manifest_path is not None

        manifest = json.loads(Path(res.manifest_path).read_text(encoding="utf-8"))
        assert manifest["workflow"] == "bracket_sequence"
        assert len(manifest["captures"]) == 3
        assert all(len(c["files"]) == 1 for c in manifest["captures"])

        # Exposure restored to original 1/125
        after = cam.get_exposure()
        assert after.iso == "400"
        assert after.shutter_speed == "1/125"

    assert sdk.leaked_handles() == {}


def test_focus_stack_manages_evf_and_reverses_exact_pulses(tmp_path: Path) -> None:
    sdk = FakeEdSdkLibrary([make_r10_profile()])
    with CameraManager.from_fake(sdk) as mgr, mgr.open(0) as cam:
        assert sdk.camera_state(0).focus_position == 0
        plan = FocusStackPlan(
            steps=5,
            direction="far",
            speed=2,
            pulses_per_step=2,
            reset_focus=True,
            save_to="host",
            download_dir=tmp_path,
        )
        res = run_focus_stack(cam, plan)
        assert res.completed_steps == 5
        assert res.total_pulses_moved == 8  # (5 - 1) * 2 pulses
        assert res.focus_reset is True
        assert len(res.captures) == 5
        # Focus must have returned EXACTLY to 0 (fixing legacy CanonBracketTool's clamped reset bug!)
        assert sdk.camera_state(0).focus_position == 0

    assert sdk.leaked_handles() == {}


def test_intervalometer_and_cooperative_cancellation(tmp_path: Path) -> None:
    sdk = FakeEdSdkLibrary([make_r10_profile()])
    cancel = threading.Event()

    def _on_prog(done: int, _total: int) -> None:
        if done >= 2:
            cancel.set()

    with CameraManager.from_fake(sdk) as mgr, mgr.open(0) as cam:
        plan = IntervalPlan(frames=5, interval_s=0.0, save_to="host", download_dir=tmp_path)
        res = run_intervalometer(cam, plan, on_progress=_on_prog, cancel_event=cancel)
        assert res.completed_frames == 2
        assert res.total_frames == 5
        assert res.cancelled is True

    assert sdk.leaked_handles() == {}
