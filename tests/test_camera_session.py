"""End-to-end Phase 2 contract tests for CameraManager and CameraSession."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from edsdk_bridge import (
    CameraEvent,
    CameraManager,
    EdSdkError,
    EdsErrorCode,
    FocusShiftConfig,
    PropertyID,
    RefusalError,
    SessionStateError,
    UnsupportedCapabilityError,
)
from edsdk_bridge.abi.constants import StateEvent
from edsdk_bridge.testing import (
    FakeEdSdkLibrary,
    make_r8_profile,
    make_r10_profile,
    make_r100_ir_mod_profile,
)


def test_discovery_multi_camera_and_zero_handle_leaks() -> None:
    sdk = FakeEdSdkLibrary([make_r8_profile(), make_r10_profile(), make_r100_ir_mod_profile()])
    with CameraManager.from_fake(sdk) as mgr:
        cams = mgr.list_cameras()
        assert [c.model for c in cams] == ["Canon EOS R8", "Canon EOS R10", "Canon EOS R100"]

        with mgr.open(0) as r8, mgr.open_by_port("USB\\EOS_R100_0") as r100:
            r8_info = r8.get_info()
            r100_info = r100.get_info()
            assert r8_info.model == "Canon EOS R8"
            assert r8_info.body_id_masked == "***0001"
            assert "FAKE-R8" not in (r8_info.body_id_masked or "")
            assert r100_info.model == "Canon EOS R100"
            assert r100_info.body_id_masked == "***0003"

        with pytest.raises(RefusalError):
            mgr.open(99)
        with pytest.raises(RefusalError):
            mgr.open_by_port("USB\\DOES_NOT_EXIST")

    assert sdk.leaked_handles() == {}
    assert sdk.double_releases == []


def test_empty_camera_list_refuses_open_by_name() -> None:
    sdk = FakeEdSdkLibrary([])
    with CameraManager.from_fake(sdk) as mgr:
        assert mgr.list_cameras() == []
        with pytest.raises(RefusalError) as exc:
            mgr.open(0)
        assert exc.value.capability == "camera_discovery"
    assert sdk.leaked_handles() == {}


def test_exposure_capabilities_set_verify_and_refusal_by_name() -> None:
    sdk = FakeEdSdkLibrary([make_r8_profile(), make_r100_ir_mod_profile()])
    with CameraManager.from_fake(sdk) as mgr:
        with mgr.open(0) as r8, mgr.open(1) as r100:
            r8_caps = r8.get_exposure_capabilities()
            r100_caps = r100.get_exposure_capabilities()
            assert "102400" in r8_caps["iso"].allowed_display
            assert "102400" not in r100_caps["iso"].allowed_display

            # R8 accepts ISO 102400 and 1/16000
            applied = r8.set_exposure(iso=102400, aperture=2.8, shutter_speed="1/16000")
            assert applied.iso == "102400"
            assert applied.aperture == "2.8"
            assert applied.shutter_speed == "1/16000"

            # R100 refuses ISO 102400 with its live allowed list
            with pytest.raises(RefusalError) as exc:
                r100.set_exposure(iso=102400)
            assert exc.value.capability == "iso"
            assert "12800" in (exc.value.allowed or [])
            assert "102400" not in (exc.value.allowed or [])

            # Extended PropertyDescEx works identically
            assert len(r8.get_property_desc(PropertyID.ISOSpeed, extended=True)) > 0

            # Negative control for verify=True: if camera silently ignores set, RefusalError MUST fire
            orig_set = sdk.EdsSetPropertyData

            def _silent_noop(*_args: object, **_kwargs: object) -> int:
                return int(EdsErrorCode.EDS_ERR_OK)

            sdk.EdsSetPropertyData = _silent_noop  # type: ignore[method-assign]
            try:
                with pytest.raises(RefusalError) as exc_verify:
                    r8.set_exposure(iso=400, verify=True)
                assert "did not hold on readback" in exc_verify.value.message
            finally:
                sdk.EdsSetPropertyData = orig_set  # type: ignore[method-assign]

    assert sdk.leaked_handles() == {}


def test_host_capture_card_capture_bulb_and_download_cancel(tmp_path: Path) -> None:
    sdk = FakeEdSdkLibrary([make_r8_profile()])
    with CameraManager.from_fake(sdk) as mgr, mgr.open(0) as cam:
        # Refuses host capture with no download_dir
        with pytest.raises(RefusalError) as exc_dir:
            cam.shoot(save_to="host", download_dir=None)
        assert exc_dir.value.capability == "download_dir"

        # Host capture downloads and hashes file
        res = cam.shoot(save_to="host", download_dir=tmp_path, mode="press_shutter")
        assert res.saved_to == "host"
        assert len(res.files) == 1
        saved = Path(res.files[0].path)
        assert saved.is_file()
        assert res.files[0].sha256 == hashlib.sha256(saved.read_bytes()).hexdigest()

        # Bulb capture succeeds and refuses non-positive duration
        with pytest.raises(RefusalError):
            cam.bulb_shoot(0.0, save_to="camera")
        bulb_res = cam.bulb_shoot(0.01, save_to="host", download_dir=tmp_path)
        assert len(bulb_res.files) == 1
        assert sdk.camera_state(0).bulb_active is False

        # Camera-card capture + multi-volume list & bulk download
        card_res = cam.shoot(save_to="camera", mode="take_picture")
        assert card_res.files == ()
        listed = cam.list_card_files()
        assert len(listed) == 1
        assert listed[0].folder == "DCIM/100CANON"

        bulk_dir = tmp_path / "bulk"
        bulk_files = cam.download_card_files(bulk_dir, max_files=1)
        assert len(bulk_files) == 1
        assert Path(bulk_files[0].path).is_file()

        # Injected download error MUST call EdsDownloadCancel and leave 0 in-flight downloads
        sdk.inject_error("EdsDownload", int(EdsErrorCode.EDS_ERR_COMM_DISCONNECTED), count=1)
        with pytest.raises(EdSdkError) as exc_dl:
            cam.shoot(save_to="host", download_dir=tmp_path)
        assert exc_dl.value.code == int(EdsErrorCode.EDS_ERR_COMM_DISCONNECTED)
        assert sdk.cancelled_downloads == 1
        assert sdk.in_flight_downloads == set()

    assert sdk.leaked_handles() == {}
    assert sdk.double_releases == []


def test_live_view_drive_focus_and_af_point() -> None:
    sdk = FakeEdSdkLibrary([make_r10_profile()])
    with CameraManager.from_fake(sdk) as mgr, mgr.open(0) as cam:
        # Refuses DriveLensEvf when Live View is not active on PC
        with pytest.raises(RefusalError) as exc_evf:
            cam.drive_focus("far", speed=2, steps=3)
        assert exc_evf.value.capability == "evf_live_view"

        with cam.live_view("pc"):
            frame = cam.capture_evf_frame()
            assert frame.jpeg_bytes.startswith(b"\xff\xd8")
            assert frame.size_bytes == len(frame.jpeg_bytes)

            # 3 steps far at speed 2 (+6), then 3 steps near at speed 2 (-6) -> exact return to 0!
            cam.drive_focus("far", speed=2, steps=3)
            assert sdk.camera_state(0).focus_position == 6
            cam.drive_focus("near", speed=2, steps=3)
            assert sdk.camera_state(0).focus_position == 0

            cam.autofocus(duration_s=0.02)
            assert sdk.camera_state(0).evf_af_history == [1, 0]
            assert sdk.camera_state(0).evf_af_active is False
            cam.set_af_point(640, 480, lock=True)
            assert sdk.camera_state(0).last_frame_point == (640, 480, True)

        # After exiting live_view(), EVF is back to TFT and drive_focus / autofocus refuse again
        with pytest.raises(RefusalError):
            cam.drive_focus("near", speed=1, steps=1)
        with pytest.raises(RefusalError):
            cam.autofocus(duration_s=0.01)

    assert sdk.leaked_handles() == {}


def test_focus_shift_r8_supported_vs_r100_refused_and_json_snapshot() -> None:
    sdk = FakeEdSdkLibrary([make_r8_profile(), make_r100_ir_mod_profile()])
    with CameraManager.from_fake(sdk) as mgr:
        with mgr.open(0) as r8, mgr.open(1) as r100:
            cfg = FocusShiftConfig(
                enabled=True,
                shooting_number=25,
                step_width=3,
                exposure_smoothing=True,
                focus_stacking=True,
                focus_stacking_trimming=False,
            )
            updated = r8.set_focus_shift_config(cfg)
            assert updated == cfg

            with pytest.raises(UnsupportedCapabilityError) as exc:
                r100.get_focus_shift_config()
            assert exc.value.capability == "focus_shift"

            snap_r8 = r8.snapshot()
            snap_r100 = r100.snapshot()
            assert snap_r8["focus_shift_supported"] is True
            assert snap_r8["focus_shift"]["shooting_number"] == 25
            assert snap_r100["focus_shift_supported"] is False
            assert snap_r100["focus_shift"] is None

            # Both snapshots must serialize cleanly to JSON for CLI/agent use
            assert json.loads(json.dumps(snap_r8))["info"]["model"] == "Canon EOS R8"
            assert json.loads(json.dumps(snap_r100))["info"]["model"] == "Canon EOS R100"

    assert sdk.leaked_handles() == {}


def test_events_ui_lock_and_closed_session_refusal() -> None:
    sdk = FakeEdSdkLibrary([make_r8_profile()])
    events: list[CameraEvent] = []

    with CameraManager.from_fake(sdk) as mgr:
        cam = mgr.open(0)
        unsub = cam.subscribe_events(events.append)

        # UI lock releases cleanly even when an exception occurs inside the block
        with pytest.raises(RuntimeError, match="inner"):
            with cam.ui_lock():
                assert sdk.camera_state(0).ui_locked is True
                raise RuntimeError("inner")
        assert sdk.camera_state(0).ui_locked is False

        cam.keep_alive()
        cam.set_exposure(iso=400)
        sdk.push_state_event(0, StateEvent.WillSoonShutDown, 30)
        mgr.actor.pump_events(0.01)

        assert any(e.kind == "property" and e.detail_id == int(PropertyID.ISOSpeed) for e in events)
        assert any(e.kind == "state" and e.name == "WillSoonShutDown" and e.param == 30 for e in events)

        unsub()
        before = len(events)
        cam.set_exposure(iso=800)
        mgr.actor.pump_events(0.01)
        assert len(events) == before

        cam.close()
        cam.close()  # idempotent close must not double-release
        with pytest.raises(SessionStateError):
            cam.get_info()

    assert sdk.leaked_handles() == {}
    assert sdk.double_releases == []


def test_third_stop_vs_half_stop_shutter_and_ac_battery_decoding() -> None:
    # R10 uses 1/3-stop shutter 0x4D ("1/6") and AC battery sentinel 0xFFFFFFFF
    r10_ac = make_r10_profile()
    r10_ac.battery_level = 0xFFFFFFFF

    # Half-stop camera profile using 0x4C for "1/6"
    half_stop = make_r8_profile()
    half_stop.tv_choices = (0x4C, 0x70)

    sdk = FakeEdSdkLibrary([r10_ac, half_stop])
    with CameraManager.from_fake(sdk) as mgr:
        with mgr.open(0) as cam_third, mgr.open(1) as cam_half:
            info = cam_third.get_info()
            assert info.battery_status == "ac"
            assert info.battery_level is None

            exp_third = cam_third.set_exposure(shutter_speed="1/6")
            assert exp_third.shutter_speed == "1/6"
            assert exp_third.shutter_speed_raw == 0x4D

            exp_half = cam_half.set_exposure(shutter_speed="1/6")
            assert exp_half.shutter_speed == "1/6"
            assert exp_half.shutter_speed_raw == 0x4C

    assert sdk.leaked_handles() == {}


def test_host_capture_never_overwrites_duplicate_camera_filenames(tmp_path: Path) -> None:
    # Real Canon cameras in SaveTo=Host mode reuse IMG_0001.JPG/IMG_0001.CR3 on every shot.
    sdk = FakeEdSdkLibrary([make_r10_profile()])
    orig_trigger = sdk._trigger_capture

    def _same_name_trigger(cam_state: object) -> int:
        # Reset shot_counter before each shot so FakeEdSdkLibrary always emits IMG_0001.CR3
        sdk.camera_state(0).shot_counter = 0
        return orig_trigger(cam_state)  # type: ignore[arg-type]

    sdk._trigger_capture = _same_name_trigger  # type: ignore[method-assign]

    with CameraManager.from_fake(sdk) as mgr, mgr.open(0) as cam:
        paths = [
            Path(cam.shoot(save_to="host", download_dir=tmp_path).files[0].path)
            for _ in range(3)
        ]

    assert len({p.name for p in paths}) == 3
    assert [p.name for p in paths] == ["IMG_0001.CR3", "IMG_0001_001.CR3", "IMG_0001_002.CR3"]
    assert all(p.is_file() for p in paths)
    assert sdk.leaked_handles() == {}


def test_null_event_handler_ctypes_abi_and_reconnect_cycles() -> None:
    import ctypes

    from edsdk_bridge.abi.functions import FUNCTION_MAP
    from edsdk_bridge.abi.structs import (
        EdsObjectEventHandler,
        EdsPropertyEventHandler,
        EdsStateEventHandler,
    )

    # Verify NULL ctypes callbacks match the real C ABI argtypes (raw None raises TypeError
    # on WINFUNCTYPE/CFUNCTYPE and would leave dangling pointers inside EDSDK.dll).
    for fn_name, cb_cls in (
        ("EdsSetPropertyEventHandler", EdsPropertyEventHandler),
        ("EdsSetObjectEventHandler", EdsObjectEventHandler),
        ("EdsSetCameraStateEventHandler", EdsStateEventHandler),
    ):
        argtype = FUNCTION_MAP[fn_name].argtypes[2]
        null_cb = cb_cls(0)
        assert argtype.from_param(null_cb) is not None
        assert ctypes.cast(null_cb, ctypes.c_void_p).value is None

    # Verify repeated open -> live_view -> close -> list_cameras -> open cycles stay clean.
    sdk = FakeEdSdkLibrary([make_r10_profile()])
    with CameraManager.from_fake(sdk) as mgr:
        for _ in range(3):
            cams = mgr.list_cameras()
            assert len(cams) == 1
            cam = mgr.open(0)
            cam.start_live_view("pc")
            frame = cam.capture_evf_frame()
            assert frame.size_bytes > 0
            cam.close()
            assert sdk.camera_state(0).property_handler is None
            assert sdk.camera_state(0).object_handler is None
            assert sdk.camera_state(0).state_handler is None
            assert mgr.actor._pinned_callbacks == {}

    assert sdk.leaked_handles() == {}
    assert sdk.double_releases == []
