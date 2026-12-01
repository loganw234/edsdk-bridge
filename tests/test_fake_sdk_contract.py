"""Contract tests against FakeEdSdkLibrary (R8, R10, R100 profiles)."""

from __future__ import annotations

import ctypes
from pathlib import Path

from edsdk_bridge.abi.constants import CameraCommand, ObjectEvent, PropertyID
from edsdk_bridge.abi.enums import (
    EdsEvfOutputDevice,
    EdsFileCreateDisposition,
    EdsSaveTo,
    EdsShutterButton,
)
from edsdk_bridge.abi.errors import EdsErrorCode
from edsdk_bridge.abi.structs import (
    EdsBaseRef,
    EdsCameraListRef,
    EdsCameraRef,
    EdsCapacity,
    EdsDeviceInfo,
    EdsDirectoryItemInfo,
    EdsEvfImageRef,
    EdsPropertyDesc,
    EdsStreamRef,
    EdsUInt32,
    EdsUInt64,
)
from edsdk_bridge.abi.tables import ISO_TO_CODE
from edsdk_bridge.testing import (
    FakeEdSdkLibrary,
    make_r8_profile,
    make_r10_profile,
    make_r100_ir_mod_profile,
)


def _open_camera(sdk: FakeEdSdkLibrary, index: int = 0) -> tuple[EdsCameraListRef, EdsCameraRef]:
    assert sdk.EdsInitializeSDK() == EdsErrorCode.EDS_ERR_OK
    cam_list = EdsCameraListRef()
    assert sdk.EdsGetCameraList(ctypes.byref(cam_list)) == EdsErrorCode.EDS_ERR_OK
    cam = EdsCameraRef()
    assert sdk.EdsGetChildAtIndex(cam_list, index, ctypes.byref(cam)) == EdsErrorCode.EDS_ERR_OK
    assert sdk.EdsOpenSession(cam) == EdsErrorCode.EDS_ERR_OK
    return cam_list, cam


def test_multi_camera_profiles_and_zero_handle_leaks() -> None:
    sdk = FakeEdSdkLibrary([make_r8_profile(), make_r10_profile(), make_r100_ir_mod_profile()])
    assert sdk.EdsInitializeSDK() == EdsErrorCode.EDS_ERR_OK

    cam_list = EdsCameraListRef()
    assert sdk.EdsGetCameraList(ctypes.byref(cam_list)) == EdsErrorCode.EDS_ERR_OK

    count = EdsUInt32()
    assert sdk.EdsGetChildCount(cam_list, ctypes.byref(count)) == EdsErrorCode.EDS_ERR_OK
    assert count.value == 3

    names: list[str] = []
    for idx in range(count.value):
        cam = EdsCameraRef()
        assert sdk.EdsGetChildAtIndex(cam_list, idx, ctypes.byref(cam)) == EdsErrorCode.EDS_ERR_OK
        info = EdsDeviceInfo()
        assert sdk.EdsGetDeviceInfo(cam, ctypes.byref(info)) == EdsErrorCode.EDS_ERR_OK
        names.append(info.szDeviceDescription.decode("utf-8"))
        sdk.EdsRelease(cam)

    sdk.EdsRelease(cam_list)
    assert sdk.EdsTerminateSDK() == EdsErrorCode.EDS_ERR_OK

    assert names == ["Canon EOS R8", "Canon EOS R10", "Canon EOS R100"]
    assert sdk.leaked_handles() == {}
    assert sdk.double_releases == []


def test_r8_has_focus_shift_while_r100_refuses_unavailable() -> None:
    sdk = FakeEdSdkLibrary([make_r8_profile(), make_r100_ir_mod_profile()])
    cam_list, r8 = _open_camera(sdk, 0)
    r100 = EdsCameraRef()
    assert sdk.EdsGetChildAtIndex(cam_list, 1, ctypes.byref(r100)) == EdsErrorCode.EDS_ERR_OK
    assert sdk.EdsOpenSession(r100) == EdsErrorCode.EDS_ERR_OK

    val = EdsUInt32()
    assert (
        sdk.EdsGetPropertyData(
            r8, PropertyID.FocusShiftSetting_FocusShiftFunction, 0, ctypes.sizeof(val), ctypes.byref(val)
        )
        == EdsErrorCode.EDS_ERR_OK
    )
    assert (
        sdk.EdsGetPropertyData(
            r100, PropertyID.FocusShiftSetting_FocusShiftFunction, 0, ctypes.sizeof(val), ctypes.byref(val)
        )
        == EdsErrorCode.EDS_ERR_PROPERTIES_UNAVAILABLE
    )

    sdk.EdsCloseSession(r100)
    sdk.EdsCloseSession(r8)
    sdk.EdsRelease(r100)
    sdk.EdsRelease(r8)
    sdk.EdsRelease(cam_list)
    sdk.EdsTerminateSDK()
    assert sdk.leaked_handles() == {}


def test_property_desc_validation_and_drive_lens_requires_evf() -> None:
    sdk = FakeEdSdkLibrary([make_r100_ir_mod_profile()])
    cam_list, cam = _open_camera(sdk, 0)

    desc = EdsPropertyDesc()
    assert sdk.EdsGetPropertyDesc(cam, PropertyID.ISOSpeed, ctypes.byref(desc)) == EdsErrorCode.EDS_ERR_OK
    allowed = [desc.propDesc[i] for i in range(desc.numElements)]
    assert ISO_TO_CODE["100"] in allowed
    assert ISO_TO_CODE["102400"] not in allowed

    # Rejects ISO outside R100's PropertyDesc
    bad_iso = EdsUInt32(ISO_TO_CODE["102400"])
    assert (
        sdk.EdsSetPropertyData(cam, PropertyID.ISOSpeed, 0, ctypes.sizeof(bad_iso), ctypes.byref(bad_iso))
        == EdsErrorCode.EDS_ERR_INVALID_PARAMETER
    )

    # DriveLensEvf fails until EVF output includes PC
    assert sdk.EdsSendCommand(cam, CameraCommand.DriveLensEvf, 1) == EdsErrorCode.EDS_ERR_DEVICE_INVALID

    evf_pc = EdsUInt32(int(EdsEvfOutputDevice.kEdsEvfOutputDevice_PC))
    assert sdk.EdsSetPropertyData(cam, PropertyID.Evf_OutputDevice, 0, ctypes.sizeof(evf_pc), ctypes.byref(evf_pc)) == EdsErrorCode.EDS_ERR_OK
    assert sdk.EdsSendCommand(cam, CameraCommand.DriveLensEvf, 0x8002) == EdsErrorCode.EDS_ERR_OK
    assert sdk.camera_state(0).focus_position == 2

    # EVF JPEG download works once EVF is active
    stream = EdsStreamRef()
    evf_img = EdsEvfImageRef()
    assert sdk.EdsCreateMemoryStream(0, ctypes.byref(stream)) == EdsErrorCode.EDS_ERR_OK
    assert sdk.EdsCreateEvfImageRef(stream, ctypes.byref(evf_img)) == EdsErrorCode.EDS_ERR_OK
    assert sdk.EdsDownloadEvfImage(cam, evf_img) == EdsErrorCode.EDS_ERR_OK
    length = EdsUInt64()
    ptr = ctypes.c_void_p()
    assert sdk.EdsGetLength(stream, ctypes.byref(length)) == EdsErrorCode.EDS_ERR_OK
    assert sdk.EdsGetPointer(stream, ctypes.byref(ptr)) == EdsErrorCode.EDS_ERR_OK
    jpeg = bytes((ctypes.c_ubyte * length.value).from_address(ptr.value))
    assert jpeg.startswith(b"\xff\xd8") and jpeg.endswith(b"\xff\xd9")

    sdk.EdsRelease(evf_img)
    sdk.EdsRelease(stream)
    sdk.EdsCloseSession(cam)
    sdk.EdsRelease(cam)
    sdk.EdsRelease(cam_list)
    sdk.EdsTerminateSDK()
    assert sdk.leaked_handles() == {}


def test_host_capture_download_and_cancel_on_injected_error(tmp_path: Path) -> None:
    sdk = FakeEdSdkLibrary([make_r8_profile()])
    cam_list, cam = _open_camera(sdk, 0)

    save_host = EdsUInt32(int(EdsSaveTo.kEdsSaveTo_Host))
    assert sdk.EdsSetPropertyData(cam, PropertyID.SaveTo, 0, ctypes.sizeof(save_host), ctypes.byref(save_host)) == EdsErrorCode.EDS_ERR_OK

    # Without SetCapacity, Host capture fails with MEMORY_FULL
    assert (
        sdk.EdsSendCommand(cam, CameraCommand.PressShutterButton, int(EdsShutterButton.kEdsCameraCommand_ShutterButton_Completely))
        == EdsErrorCode.EDS_ERR_DEVICE_MEMORY_FULL
    )

    cap = EdsCapacity(numberOfFreeClusters=0x7FFFFFFF, bytesPerSector=0x1000, reset=1)
    assert sdk.EdsSetCapacity(cam, cap) == EdsErrorCode.EDS_ERR_OK

    downloaded: list[Path] = []
    errors_seen: list[int] = []

    def on_object(event: int, obj_ref: EdsBaseRef, _ctx: object) -> int:
        if event == int(ObjectEvent.DirItemRequestTransfer):
            info = EdsDirectoryItemInfo()
            assert sdk.EdsGetDirectoryItemInfo(obj_ref, ctypes.byref(info)) == EdsErrorCode.EDS_ERR_OK
            out_path = tmp_path / info.szFileName.decode("utf-8")
            stream = EdsStreamRef()
            # CreateAlways (=1) creates the file without pre-creating an empty placeholder!
            assert (
                sdk.EdsCreateFileStreamEx(
                    str(out_path),
                    int(EdsFileCreateDisposition.kEdsFileCreateDisposition_CreateAlways),
                    1,
                    ctypes.byref(stream),
                )
                == EdsErrorCode.EDS_ERR_OK
            )
            dl_err = sdk.EdsDownload(obj_ref, info.size, stream)
            if dl_err == EdsErrorCode.EDS_ERR_OK:
                assert sdk.EdsDownloadComplete(obj_ref) == EdsErrorCode.EDS_ERR_OK
                downloaded.append(out_path)
            else:
                errors_seen.append(dl_err)
                assert sdk.EdsDownloadCancel(obj_ref) == EdsErrorCode.EDS_ERR_OK
            sdk.EdsRelease(stream)
        sdk.EdsRelease(obj_ref)
        return int(EdsErrorCode.EDS_ERR_OK)

    assert sdk.EdsSetObjectEventHandler(cam, int(ObjectEvent.All), on_object, None) == EdsErrorCode.EDS_ERR_OK

    # Shot 1: succeeds
    assert (
        sdk.EdsSendCommand(cam, CameraCommand.PressShutterButton, int(EdsShutterButton.kEdsCameraCommand_ShutterButton_Completely))
        == EdsErrorCode.EDS_ERR_OK
    )
    assert sdk.EdsGetEvent() == EdsErrorCode.EDS_ERR_OK
    assert len(downloaded) == 1
    assert downloaded[0].read_bytes().startswith(b"FAKE-CR3-Canon EOS R8")

    # Shot 2: inject download error and verify EdsDownloadCancel closes it cleanly
    sdk.inject_error("EdsDownload", int(EdsErrorCode.EDS_ERR_COMM_DISCONNECTED), count=1)
    assert sdk.EdsSendCommand(cam, CameraCommand.TakePicture, 0) == EdsErrorCode.EDS_ERR_OK
    assert sdk.EdsGetEvent() == EdsErrorCode.EDS_ERR_OK
    assert errors_seen == [int(EdsErrorCode.EDS_ERR_COMM_DISCONNECTED)]
    assert sdk.completed_downloads == 1
    assert sdk.cancelled_downloads == 1
    assert sdk.in_flight_downloads == set()

    sdk.EdsCloseSession(cam)
    sdk.EdsRelease(cam)
    sdk.EdsRelease(cam_list)
    sdk.EdsTerminateSDK()
    assert sdk.leaked_handles() == {}
