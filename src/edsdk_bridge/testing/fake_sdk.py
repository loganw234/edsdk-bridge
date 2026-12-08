"""Contract-faithful in-memory EDSDK C ABI emulator for offline testing.

Implements the ctypes-compatible EDSDK call surface with:
- strict handle reference counting (EdsRetain/EdsRelease leak & double-free detection),
- realistic EOS R8 / R10 / R100 capability profiles & PropertyDesc validation,
- EVF prerequisite enforcement for DriveLensEvf,
- real EdsFileCreateDisposition semantics (CreateNew=0, CreateAlways=1, OpenExisting=2...),
- event queue delivery via EdsGetEvent(),
- deterministic fault injection for testing retry/refusal/cancel paths.
"""

from __future__ import annotations

import base64
import ctypes
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from edsdk_bridge.abi.constants import (
    CameraCommand,
    CameraStatusCommand,
    ObjectEvent,
    PropertyEvent,
    PropertyID,
    StateEvent,
)
from edsdk_bridge.abi.enums import (
    EdsAccess,
    EdsAEMode,
    EdsDataType,
    EdsEvfOutputDevice,
    EdsFileCreateDisposition,
    EdsSaveTo,
    EdsShutterButton,
    EdsStorageType,
)
from edsdk_bridge.abi.errors import EdsErrorCode
from edsdk_bridge.abi.tables import AV_TO_CODE, ISO_TO_CODE, TV_TO_CODE


@dataclass
class FakeFileItem:
    name: str
    data: bytes
    is_folder: bool = False
    children: list[FakeFileItem] = field(default_factory=list)


@dataclass
class FakeCameraProfile:
    product_name: str
    firmware_version: str
    port_name: str
    body_id: str
    iso_choices: tuple[int, ...]
    av_choices: tuple[int, ...]
    tv_choices: tuple[int, ...]
    supports_focus_shift: bool = True
    supports_focus_position_memory: bool = True
    battery_level: int = 85
    available_shots: int = 1200
    initial_ae_mode: int = int(EdsAEMode.kEdsAEMode_Manual)
    initial_iso: int = ISO_TO_CODE["100"]
    initial_av: int = AV_TO_CODE["8.0"]
    initial_tv: int = TV_TO_CODE["1/125"]


def make_r8_profile(port_name: str = "USB\\EOS_R8_0") -> FakeCameraProfile:
    return FakeCameraProfile(
        product_name="Canon EOS R8",
        firmware_version="1.4.0",
        port_name=port_name,
        body_id="FAKE-R8-0001",
        iso_choices=tuple(
            ISO_TO_CODE[k]
            for k in ("Auto", "100", "200", "400", "800", "1600", "3200", "6400", "12800", "25600", "51200", "102400")
        ),
        av_choices=tuple(AV_TO_CODE[k] for k in ("1.8", "2.0", "2.8", "4.0", "5.6", "8.0", "11", "16", "22")),
        tv_choices=tuple(
            TV_TO_CODE[k]
            for k in ("Bulb", "30", "15", "8", "4", "2", "1", "1/4", "1/15", "1/60", "1/125", "1/250", "1/500", "1/1000", "1/4000", "1/8000", "1/16000")
        ),
        supports_focus_shift=True,
        supports_focus_position_memory=True,
    )


def make_r10_profile(port_name: str = "USB\\EOS_R10_0") -> FakeCameraProfile:
    # Calibrated against live Canon EOS R10 (fw 1.4.0) measurements (2026-12-01).
    return FakeCameraProfile(
        product_name="Canon EOS R10",
        firmware_version="1.4.0",
        port_name=port_name,
        body_id="FAKE-R10-0002",
        iso_choices=tuple(
            ISO_TO_CODE[k]
            for k in ("Auto", "100", "200", "400", "800", "1600", "3200", "6400", "12800", "25600", "32000")
        ),
        av_choices=tuple(AV_TO_CODE[k] for k in ("4.5", "5.0", "5.6", "8.0", "11", "16", "22")),
        tv_choices=tuple(
            TV_TO_CODE[k]
            for k in ("30", "20", "15", "10", "4", "1", "0.3", "1/6", "1/15", "1/60", "1/100", "1/125", "1/250", "1/500", "1/1000", "1/4000", "1/8000", "1/16000")
        ),
        supports_focus_shift=False,
        supports_focus_position_memory=False,
    )


def make_r100_ir_mod_profile(port_name: str = "USB\\EOS_R100_0") -> FakeCameraProfile:
    return FakeCameraProfile(
        product_name="Canon EOS R100",
        firmware_version="1.2.0",
        port_name=port_name,
        body_id="FAKE-R100-0003",
        iso_choices=tuple(
            ISO_TO_CODE[k] for k in ("Auto", "100", "200", "400", "800", "1600", "3200", "6400", "12800")
        ),
        av_choices=tuple(AV_TO_CODE[k] for k in ("4.0", "5.6", "8.0", "11", "16", "22")),
        tv_choices=tuple(
            TV_TO_CODE[k] for k in ("Bulb", "30", "15", "4", "1", "1/15", "1/60", "1/125", "1/250", "1/500", "1/1000", "1/4000")
        ),
        supports_focus_shift=False,
        supports_focus_position_memory=True,
    )


@dataclass
class _HandleRecord:
    kind: str
    payload: Any
    refcount: int = 1


@dataclass
class _CameraState:
    profile: FakeCameraProfile
    session_open: bool = False
    ui_locked: bool = False
    bulb_active: bool = False
    evf_af_active: bool = False
    evf_af_history: list[int] = field(default_factory=list)
    capacity_set: bool = False
    focus_position: int = 0
    shot_counter: int = 0
    properties: dict[int, Any] = field(default_factory=dict)
    property_descs: dict[int, tuple[int, ...]] = field(default_factory=dict)
    volume_root: FakeFileItem = field(default_factory=lambda: FakeFileItem("SD_CARD", b"", is_folder=True))
    property_handler: tuple[Any, Any] | None = None
    object_handler: tuple[Any, Any] | None = None
    state_handler: tuple[Any, Any] | None = None
    last_frame_point: tuple[int, int, bool] | None = None

    def __post_init__(self) -> None:
        dcim = FakeFileItem("DCIM", b"", is_folder=True, children=[FakeFileItem("100CANON", b"", is_folder=True)])
        self.volume_root.children = [dcim]
        self.properties = {
            int(PropertyID.ProductName): self.profile.product_name,
            int(PropertyID.FirmwareVersion): self.profile.firmware_version,
            int(PropertyID.BodyIDEx): self.profile.body_id,
            int(PropertyID.BatteryLevel): self.profile.battery_level,
            int(PropertyID.AvailableShots): self.profile.available_shots,
            int(PropertyID.AEMode): self.profile.initial_ae_mode,
            int(PropertyID.ISOSpeed): self.profile.initial_iso,
            int(PropertyID.Av): self.profile.initial_av,
            int(PropertyID.Tv): self.profile.initial_tv,
            int(PropertyID.SaveTo): int(EdsSaveTo.kEdsSaveTo_Camera),
            int(PropertyID.Evf_OutputDevice): int(EdsEvfOutputDevice.kEdsEvfOutputDevice_TFT),
            int(PropertyID.Evf_Mode): 1,
            int(PropertyID.Evf_Zoom): 1,
            int(PropertyID.WhiteBalance): 0,
            int(PropertyID.ColorTemperature): 5200,
        }
        if self.profile.supports_focus_shift:
            self.properties[int(PropertyID.FocusShiftSetting_FocusShiftFunction)] = 0
            self.properties[int(PropertyID.FocusShiftSetting_UiShootingNumber)] = 10
            self.properties[int(PropertyID.FocusShiftSetting_UiStepWidth)] = 4
            self.properties[int(PropertyID.FocusShiftSetting_ExposureSmoothing)] = 1
            self.properties[int(PropertyID.FocusShiftSetting_FocusStackingFunction)] = 0
            self.properties[int(PropertyID.FocusShiftSetting_FocusStackingTrimming)] = 0

        self.property_descs = {
            int(PropertyID.ISOSpeed): self.profile.iso_choices,
            int(PropertyID.Av): self.profile.av_choices,
            int(PropertyID.Tv): self.profile.tv_choices,
            int(PropertyID.WhiteBalance): (0, 1, 2, 3, 4, 6, 8, 9),
            int(PropertyID.ColorTemperature): tuple(range(2500, 10100, 100)),
            int(PropertyID.AEMode): (
                int(EdsAEMode.kEdsAEMode_Program),
                int(EdsAEMode.kEdsAEMode_Tv),
                int(EdsAEMode.kEdsAEMode_Av),
                int(EdsAEMode.kEdsAEMode_Manual),
                int(EdsAEMode.kEdsAEMode_Bulb),
            ),
        }


@dataclass
class _StreamState:
    kind: str  # "file" or "memory"
    path: Path | None = None
    buffer: bytearray = field(default_factory=bytearray)
    pos: int = 0
    _c_buf: Any = None


def _deref(ptr: Any) -> Any:
    """Extract the underlying ctypes instance from a pointer/byref argument."""
    if hasattr(ptr, "_obj"):
        return ptr._obj
    if hasattr(ptr, "contents"):
        return ptr.contents
    return ptr


def _handle_id(ref: Any) -> int:
    if isinstance(ref, ctypes.c_void_p):
        return int(ref.value or 0)
    if ref is None:
        return 0
    return int(ref)


class FakeEdSdkLibrary:
    """In-memory EDSDK C ABI implementation with refcount and protocol assertions."""

    def __init__(self, profiles: list[FakeCameraProfile] | None = None) -> None:
        self._profiles = list(profiles) if profiles is not None else [make_r8_profile()]
        self._initialized = False
        self._next_handle = 0x1000
        self._handles: dict[int, _HandleRecord] = {}
        self._cameras: list[_CameraState] = [_CameraState(p) for p in self._profiles]
        self._events: deque[tuple[str, _CameraState, tuple[Any, ...]]] = deque()
        self._injected_errors: dict[str, deque[int]] = {}
        self.double_releases: list[int] = []
        self.in_flight_downloads: set[int] = set()
        self.completed_downloads: int = 0
        self.cancelled_downloads: int = 0

    def inject_error(self, func_name: str, error_code: int, count: int = 1) -> None:
        q = self._injected_errors.setdefault(func_name, deque())
        for _ in range(count):
            q.append(int(error_code))

    def _pop_injected_error(self, func_name: str) -> int | None:
        q = self._injected_errors.get(func_name)
        if q:
            return q.popleft()
        return None

    def _alloc_handle(self, kind: str, payload: Any) -> int:
        hid = self._next_handle
        self._next_handle += 1
        self._handles[hid] = _HandleRecord(kind=kind, payload=payload, refcount=1)
        return hid

    def _get_handle(self, ref: Any, expected_kind: str | None = None) -> _HandleRecord | None:
        hid = _handle_id(ref)
        rec = self._handles.get(hid)
        if rec is None:
            return None
        if expected_kind is not None and rec.kind != expected_kind:
            return None
        return rec

    def leaked_handles(self) -> dict[int, tuple[str, int]]:
        return {hid: (rec.kind, rec.refcount) for hid, rec in self._handles.items()}

    def camera_state(self, index: int = 0) -> _CameraState:
        return self._cameras[index]

    # --- Lifecycle & Refcounting ---

    def EdsInitializeSDK(self) -> int:
        err = self._pop_injected_error("EdsInitializeSDK")
        if err is not None:
            return err
        self._initialized = True
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsTerminateSDK(self) -> int:
        err = self._pop_injected_error("EdsTerminateSDK")
        if err is not None:
            return err
        if not self._initialized:
            return int(EdsErrorCode.EDS_ERR_INTERNAL_ERROR)
        self._initialized = False
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsRetain(self, inRef: Any) -> int:
        rec = self._get_handle(inRef)
        if rec is None:
            return 0
        rec.refcount += 1
        return rec.refcount

    def EdsRelease(self, inRef: Any) -> int:
        hid = _handle_id(inRef)
        rec = self._handles.get(hid)
        if rec is None:
            self.double_releases.append(hid)
            return 0
        rec.refcount -= 1
        if rec.refcount <= 0:
            del self._handles[hid]
            return 0
        return rec.refcount

    # --- Camera Enumeration & Sessions ---

    def EdsGetCameraList(self, outCameraListRef: Any) -> int:
        if not self._initialized:
            return int(EdsErrorCode.EDS_ERR_INTERNAL_ERROR)
        err = self._pop_injected_error("EdsGetCameraList")
        if err is not None:
            return err
        hid = self._alloc_handle("camera_list", list(self._cameras))
        _deref(outCameraListRef).value = hid
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsGetChildCount(self, inRef: Any, outCount: Any) -> int:
        if not self._initialized:
            return int(EdsErrorCode.EDS_ERR_INTERNAL_ERROR)
        rec = self._get_handle(inRef)
        if rec is None:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        if rec.kind == "camera_list":
            _deref(outCount).value = len(rec.payload)
        elif rec.kind == "camera":
            _deref(outCount).value = 1  # one SD volume
        elif rec.kind == "volume":
            _deref(outCount).value = len(rec.payload.volume_root.children)
        elif rec.kind == "dir_item":
            item: FakeFileItem = rec.payload[1]
            _deref(outCount).value = len(item.children) if item.is_folder else 0
        else:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsGetChildAtIndex(self, inRef: Any, inIndex: int, outRef: Any) -> int:
        if not self._initialized:
            return int(EdsErrorCode.EDS_ERR_INTERNAL_ERROR)
        rec = self._get_handle(inRef)
        if rec is None:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        idx = int(inIndex)
        if rec.kind == "camera_list":
            if idx < 0 or idx >= len(rec.payload):
                return int(EdsErrorCode.EDS_ERR_INVALID_INDEX)
            child = self._alloc_handle("camera", rec.payload[idx])
        elif rec.kind == "camera":
            if idx != 0:
                return int(EdsErrorCode.EDS_ERR_INVALID_INDEX)
            child = self._alloc_handle("volume", rec.payload)
        elif rec.kind == "volume":
            children = rec.payload.volume_root.children
            if idx < 0 or idx >= len(children):
                return int(EdsErrorCode.EDS_ERR_INVALID_INDEX)
            child = self._alloc_handle("dir_item", (rec.payload, children[idx]))
        elif rec.kind == "dir_item":
            cam, item = rec.payload
            if not item.is_folder or idx < 0 or idx >= len(item.children):
                return int(EdsErrorCode.EDS_ERR_INVALID_INDEX)
            child = self._alloc_handle("dir_item", (cam, item.children[idx]))
        else:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        _deref(outRef).value = child
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsGetDeviceInfo(self, inCameraRef: Any, outDeviceInfo: Any) -> int:
        rec = self._get_handle(inCameraRef, "camera")
        if rec is None:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        cam: _CameraState = rec.payload
        info = _deref(outDeviceInfo)
        info.szPortName = cam.profile.port_name.encode("utf-8")
        info.szDeviceDescription = cam.profile.product_name.encode("utf-8")
        info.deviceSubType = 1
        info.reserved = 0
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsOpenSession(self, inCameraRef: Any) -> int:
        err = self._pop_injected_error("EdsOpenSession")
        if err is not None:
            return err
        rec = self._get_handle(inCameraRef, "camera")
        if rec is None:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        rec.payload.session_open = True
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsCloseSession(self, inCameraRef: Any) -> int:
        rec = self._get_handle(inCameraRef, "camera")
        if rec is None:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        rec.payload.session_open = False
        return int(EdsErrorCode.EDS_ERR_OK)

    # --- Properties & Property Descriptors ---

    def EdsGetPropertySize(
        self,
        inRef: Any,
        inPropertyID: int,
        inParam: int,
        outDataType: Any,
        outSize: Any,
    ) -> int:
        rec = self._get_handle(inRef, "camera")
        if rec is None:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        cam: _CameraState = rec.payload
        pid = int(inPropertyID)
        if pid not in cam.properties:
            return int(EdsErrorCode.EDS_ERR_PROPERTIES_UNAVAILABLE)
        val = cam.properties[pid]
        if isinstance(val, str):
            _deref(outDataType).value = int(EdsDataType.kEdsDataType_String)
            _deref(outSize).value = len(val.encode("utf-8")) + 1
        else:
            _deref(outDataType).value = int(EdsDataType.kEdsDataType_UInt32)
            _deref(outSize).value = 4
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsGetPropertyData(
        self,
        inRef: Any,
        inPropertyID: int,
        inParam: int,
        inPropertySize: int,
        outPropertyData: Any,
    ) -> int:
        err = self._pop_injected_error("EdsGetPropertyData")
        if err is not None:
            return err
        rec = self._get_handle(inRef, "camera")
        if rec is None:
            evf_rec = self._get_handle(inRef, "evf_image")
            if evf_rec is None:
                return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
            evf_meta: dict[str, Any] = evf_rec.payload[1]
            pid = int(inPropertyID)
            target = _deref(outPropertyData)
            if pid == int(PropertyID.Evf_Zoom):
                target.value = int(evf_meta.get("zoom", 1))
                return int(EdsErrorCode.EDS_ERR_OK)
            if pid == int(PropertyID.Evf_CoordinateSystem):
                target.width = 6000
                target.height = 4000
                return int(EdsErrorCode.EDS_ERR_OK)
            if pid == int(PropertyID.Evf_HistogramStatus):
                target.value = 1
                return int(EdsErrorCode.EDS_ERR_OK)
            if pid in (
                int(PropertyID.Evf_HistogramY),
                int(PropertyID.Evf_HistogramR),
                int(PropertyID.Evf_HistogramG),
                int(PropertyID.Evf_HistogramB),
            ):
                for idx in range(256):
                    target[idx] = 100 if 100 <= idx <= 120 else 1
                return int(EdsErrorCode.EDS_ERR_OK)
            return int(EdsErrorCode.EDS_ERR_PROPERTIES_UNAVAILABLE)
        cam: _CameraState = rec.payload
        pid = int(inPropertyID)
        if pid not in cam.properties:
            return int(EdsErrorCode.EDS_ERR_PROPERTIES_UNAVAILABLE)
        val = cam.properties[pid]
        target = _deref(outPropertyData)
        if isinstance(val, str):
            encoded = val.encode("utf-8") + b"\x00"
            if int(inPropertySize) < len(encoded):
                return int(EdsErrorCode.EDS_ERR_INVALID_LENGTH)
            ctypes.memmove(target, encoded, len(encoded))
        else:
            target.value = int(val)
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsSetPropertyData(
        self,
        inRef: Any,
        inPropertyID: int,
        inParam: int,
        inPropertySize: int,
        inPropertyData: Any,
    ) -> int:
        err = self._pop_injected_error("EdsSetPropertyData")
        if err is not None:
            return err
        rec = self._get_handle(inRef, "camera")
        if rec is None:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        cam: _CameraState = rec.payload
        if not cam.session_open:
            return int(EdsErrorCode.EDS_ERR_SESSION_NOT_OPEN)
        pid = int(inPropertyID)
        if pid == int(PropertyID.Evf_OutputDevice) and cam.evf_af_active:
            return int(EdsErrorCode.EDS_ERR_DEVICE_BUSY)
        if pid not in cam.properties:
            return int(EdsErrorCode.EDS_ERR_PROPERTIES_UNAVAILABLE)
        src = _deref(inPropertyData)
        new_val = src.value.decode("utf-8") if isinstance(src.value, bytes) else int(src.value)
        if pid in cam.property_descs and new_val not in cam.property_descs[pid]:
            return int(EdsErrorCode.EDS_ERR_INVALID_PARAMETER)
        cam.properties[pid] = new_val
        self._events.append(("property", cam, (int(PropertyEvent.PropertyChanged), pid, int(inParam))))
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsGetPropertyDesc(self, inRef: Any, inPropertyID: int, outPropertyDesc: Any) -> int:
        rec = self._get_handle(inRef, "camera")
        if rec is None:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        cam: _CameraState = rec.payload
        pid = int(inPropertyID)
        desc = _deref(outPropertyDesc)
        choices = cam.property_descs.get(pid, ())
        desc.form = 2 if choices else 0
        desc.access = int(EdsAccess.kEdsAccess_ReadWrite) if choices else int(EdsAccess.kEdsAccess_Read)
        desc.numElements = len(choices)
        for i, val in enumerate(choices[:128]):
            desc.propDesc[i] = int(val)
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsGetPropertyDescEx(self, inRef: Any, inPropertyID: int, outPropertyDesc: Any) -> int:
        rec = self._get_handle(inRef, "camera")
        if rec is None:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        cam: _CameraState = rec.payload
        pid = int(inPropertyID)
        desc = _deref(outPropertyDesc)
        choices = cam.property_descs.get(pid, ())
        desc.form = 2 if choices else 0
        desc.access = int(EdsAccess.kEdsAccess_ReadWrite) if choices else int(EdsAccess.kEdsAccess_Read)
        desc.numElements = len(choices)
        for i, val in enumerate(choices[:2048]):
            desc.propDesc[i] = int(val)
        return int(EdsErrorCode.EDS_ERR_OK)

    # --- Commands & Status Commands ---

    def _trigger_capture(self, cam: _CameraState) -> int:
        save_to = cam.properties[int(PropertyID.SaveTo)]
        if save_to in (int(EdsSaveTo.kEdsSaveTo_Host), int(EdsSaveTo.kEdsSaveTo_Both)) and not cam.capacity_set:
            return int(EdsErrorCode.EDS_ERR_DEVICE_MEMORY_FULL)
        cam.shot_counter += 1
        fname = f"IMG_{cam.shot_counter:04d}.CR3"
        payload = f"FAKE-CR3-{cam.profile.product_name}-SHOT-{cam.shot_counter}".encode()
        item = FakeFileItem(name=fname, data=payload, is_folder=False)
        if save_to in (int(EdsSaveTo.kEdsSaveTo_Camera), int(EdsSaveTo.kEdsSaveTo_Both)):
            cam.volume_root.children[0].children[0].children.append(item)
        if save_to in (int(EdsSaveTo.kEdsSaveTo_Host), int(EdsSaveTo.kEdsSaveTo_Both)):
            item_ref = self._alloc_handle("dir_item", (cam, item))
            self._events.append(
                ("object", cam, (int(ObjectEvent.DirItemRequestTransfer), item_ref))
            )
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsSendCommand(self, inCameraRef: Any, inCommand: int, inParam: int) -> int:
        err = self._pop_injected_error("EdsSendCommand")
        if err is not None:
            return err
        rec = self._get_handle(inCameraRef, "camera")
        if rec is None:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        cam: _CameraState = rec.payload
        if not cam.session_open:
            return int(EdsErrorCode.EDS_ERR_SESSION_NOT_OPEN)
        cmd = int(inCommand)
        if cmd == int(CameraCommand.TakePicture):
            return self._trigger_capture(cam)
        if cmd == int(CameraCommand.PressShutterButton):
            if int(inParam) in (
                int(EdsShutterButton.kEdsCameraCommand_ShutterButton_Completely),
                int(EdsShutterButton.kEdsCameraCommand_ShutterButton_Completely_NonAF),
            ):
                return self._trigger_capture(cam)
            return int(EdsErrorCode.EDS_ERR_OK)
        if cmd == int(CameraCommand.DriveLensEvf):
            evf = cam.properties.get(int(PropertyID.Evf_OutputDevice), 0)
            pc_mask = int(EdsEvfOutputDevice.kEdsEvfOutputDevice_PC) | int(
                EdsEvfOutputDevice.kEdsEvfOutputDevice_PC_Small
            )
            if (evf & pc_mask) == 0:
                return int(EdsErrorCode.EDS_ERR_DEVICE_INVALID)
            p = int(inParam)
            if p >= 0x8000:
                cam.focus_position += p - 0x8000
            else:
                cam.focus_position -= p
            return int(EdsErrorCode.EDS_ERR_OK)
        if cmd == int(CameraCommand.BulbStart):
            cam.bulb_active = True
            return int(EdsErrorCode.EDS_ERR_OK)
        if cmd == int(CameraCommand.BulbEnd):
            if not cam.bulb_active:
                return int(EdsErrorCode.EDS_ERR_INVALID_PARAMETER)
            cam.bulb_active = False
            return self._trigger_capture(cam)
        if cmd == int(CameraCommand.DoEvfAf):
            param = int(inParam)
            cam.evf_af_history.append(param)
            cam.evf_af_active = param != 0
            return int(EdsErrorCode.EDS_ERR_OK)
        if cmd == int(CameraCommand.ExtendShutDownTimer):
            return int(EdsErrorCode.EDS_ERR_OK)
        return int(EdsErrorCode.EDS_ERR_NOT_SUPPORTED)

    def EdsSendStatusCommand(self, inCameraRef: Any, inStatusCommand: int, inParam: int) -> int:
        rec = self._get_handle(inCameraRef, "camera")
        if rec is None:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        cam: _CameraState = rec.payload
        if int(inStatusCommand) == int(CameraStatusCommand.UILock):
            cam.ui_locked = True
        elif int(inStatusCommand) == int(CameraStatusCommand.UIUnLock):
            cam.ui_locked = False
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsSetCapacity(self, inCameraRef: Any, inCapacity: Any) -> int:
        rec = self._get_handle(inCameraRef, "camera")
        if rec is None:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        rec.payload.capacity_set = True
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsSetFramePoint(self, inCameraRef: Any, inFramepoint: Any, inLockAfFrame: bool) -> int:
        rec = self._get_handle(inCameraRef, "camera")
        if rec is None:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        rec.payload.last_frame_point = (int(inFramepoint.x), int(inFramepoint.y), bool(inLockAfFrame))
        return int(EdsErrorCode.EDS_ERR_OK)

    # --- Volumes, Directory Items, Streams, Downloads, EVF ---

    def EdsGetVolumeInfo(self, inVolumeRef: Any, outVolumeInfo: Any) -> int:
        rec = self._get_handle(inVolumeRef, "volume")
        if rec is None:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        info = _deref(outVolumeInfo)
        info.storageType = int(EdsStorageType.kEdsStorageType_SD)
        info.access = int(EdsAccess.kEdsAccess_ReadWrite)
        info.maxCapacity = 64 * 1024 * 1024 * 1024
        info.freeSpaceInBytes = 32 * 1024 * 1024 * 1024
        info.szVolumeLabel = b"EOS_DIGITAL"
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsGetDirectoryItemInfo(self, inDirItemRef: Any, outDirItemInfo: Any) -> int:
        rec = self._get_handle(inDirItemRef, "dir_item")
        if rec is None:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        item: FakeFileItem = rec.payload[1]
        info = _deref(outDirItemInfo)
        info.size = len(item.data)
        info.isFolder = 1 if item.is_folder else 0
        info.groupID = 0
        info.option = 0
        info.szFileName = item.name.encode("utf-8")
        info.format = 0
        info.dateTime = 0
        return int(EdsErrorCode.EDS_ERR_OK)

    def _create_file_stream_common(self, path_str: str, disp: int, outStream: Any) -> int:
        p = Path(path_str)
        if disp == int(EdsFileCreateDisposition.kEdsFileCreateDisposition_CreateNew):
            if p.exists():
                return int(EdsErrorCode.EDS_ERR_FILE_ALREADY_EXISTS)
            p.write_bytes(b"")
        elif disp == int(EdsFileCreateDisposition.kEdsFileCreateDisposition_CreateAlways):
            p.write_bytes(b"")
        elif disp == int(EdsFileCreateDisposition.kEdsFileCreateDisposition_OpenExisting):
            if not p.exists():
                return int(EdsErrorCode.EDS_ERR_FILE_NOT_FOUND)
        elif disp == int(EdsFileCreateDisposition.kEdsFileCreateDisposition_OpenAlways):
            if not p.exists():
                p.write_bytes(b"")
        elif disp == int(EdsFileCreateDisposition.kEdsFileCreateDisposition_TruncateExsisting):
            if not p.exists():
                return int(EdsErrorCode.EDS_ERR_FILE_NOT_FOUND)
            p.write_bytes(b"")
        else:
            return int(EdsErrorCode.EDS_ERR_INVALID_PARAMETER)
        hid = self._alloc_handle("stream", _StreamState(kind="file", path=p))
        _deref(outStream).value = hid
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsCreateFileStream(
        self,
        inFileName: bytes,
        inCreateDisposition: int,
        inDesiredAccess: int,
        outStream: Any,
    ) -> int:
        path_str = inFileName.decode("utf-8") if isinstance(inFileName, bytes) else str(inFileName)
        return self._create_file_stream_common(path_str, int(inCreateDisposition), outStream)

    def EdsCreateFileStreamEx(
        self,
        inFileName: Any,
        inCreateDisposition: int,
        inDesiredAccess: int,
        outStream: Any,
    ) -> int:
        path_str = inFileName.decode("utf-8") if isinstance(inFileName, bytes) else str(inFileName)
        return self._create_file_stream_common(path_str, int(inCreateDisposition), outStream)

    def EdsCreateMemoryStream(self, inBufferSize: int, outStream: Any) -> int:
        hid = self._alloc_handle("stream", _StreamState(kind="memory"))
        _deref(outStream).value = hid
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsGetLength(self, inStreamRef: Any, outLength: Any) -> int:
        rec = self._get_handle(inStreamRef, "stream")
        if rec is None:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        st: _StreamState = rec.payload
        _deref(outLength).value = len(st.buffer)
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsGetPointer(self, inStream: Any, outPointer: Any) -> int:
        rec = self._get_handle(inStream, "stream")
        if rec is None:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        st: _StreamState = rec.payload
        st._c_buf = (ctypes.c_ubyte * len(st.buffer)).from_buffer(st.buffer)
        _deref(outPointer).value = ctypes.addressof(st._c_buf)
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsDownload(self, inDirItemRef: Any, inReadSize: int, outStream: Any) -> int:
        hid = _handle_id(inDirItemRef)
        self.in_flight_downloads.add(hid)
        err = self._pop_injected_error("EdsDownload")
        if err is not None:
            return err
        drec = self._get_handle(inDirItemRef, "dir_item")
        srec = self._get_handle(outStream, "stream")
        if drec is None or srec is None:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        item: FakeFileItem = drec.payload[1]
        st: _StreamState = srec.payload
        chunk = item.data[: int(inReadSize)]
        if st.kind == "file" and st.path is not None:
            st.path.write_bytes(chunk)
        else:
            st.buffer[:] = chunk
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsDownloadComplete(self, inDirItemRef: Any) -> int:
        hid = _handle_id(inDirItemRef)
        self.in_flight_downloads.discard(hid)
        self.completed_downloads += 1
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsDownloadCancel(self, inDirItemRef: Any) -> int:
        hid = _handle_id(inDirItemRef)
        self.in_flight_downloads.discard(hid)
        self.cancelled_downloads += 1
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsCreateEvfImageRef(self, inStreamRef: Any, outEvfImageRef: Any) -> int:
        rec = self._get_handle(inStreamRef, "stream")
        if rec is None:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        hid = self._alloc_handle("evf_image", (rec.payload, {"zoom": 1}))
        _deref(outEvfImageRef).value = hid
        return int(EdsErrorCode.EDS_ERR_OK)

    # Minimal valid baseline JPEGs (96x64 for PC, 48x32 for PC_Small) — zero runtime deps.
    _FAKE_EVF_PC_JPEG = base64.b64decode(
        "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABALDA4MChAODQ4SERATGCgaGBYWGDEjJR0oOjM9PDkzODdASFxOQERXRTc4UG1RV19iZ2hnPk1xeXBkeFxlZ2P/"
        "2wBDARESEhgVGC8aGi9jQjhCY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2P/wAARCABAAGADASIAAhEBAxEB/"
        "8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/"
        "8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/"
        "9oADAMBAAIRAxEAPwDlaKKK6jAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigD//2Q=="
    )
    _FAKE_EVF_PC_SMALL_JPEG = base64.b64decode(
        "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABALDA4MChAODQ4SERATGCgaGBYWGDEjJR0oOjM9PDkzODdASFxOQERXRTc4UG1RV19iZ2hnPk1xeXBkeFxlZ2P/"
        "2wBDARESEhgVGC8aGi9jQjhCY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2P/wAARCAAgADADASIAAhEBAxEB/"
        "8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/"
        "8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/"
        "9oADAMBAAIRAxEAPwDlaKKK6BhRRRQAUUUUAFFFFABRRRQAUUUUAf/Z"
    )

    def EdsDownloadEvfImage(self, inCameraRef: Any, inEvfImageRef: Any) -> int:
        crec = self._get_handle(inCameraRef, "camera")
        erec = self._get_handle(inEvfImageRef, "evf_image")
        if crec is None or erec is None:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        cam: _CameraState = crec.payload
        evf = cam.properties.get(int(PropertyID.Evf_OutputDevice), 0)
        pc_full = int(EdsEvfOutputDevice.kEdsEvfOutputDevice_PC)
        pc_small = int(EdsEvfOutputDevice.kEdsEvfOutputDevice_PC_Small)
        if (evf & (pc_full | pc_small)) == 0:
            return int(EdsErrorCode.EDS_ERR_OBJECT_NOTREADY)
        st, evf_meta = erec.payload
        evf_meta["zoom"] = int(cam.properties.get(int(PropertyID.Evf_Zoom), 1))
        st.buffer[:] = self._FAKE_EVF_PC_JPEG if (evf & pc_full) else self._FAKE_EVF_PC_SMALL_JPEG
        return int(EdsErrorCode.EDS_ERR_OK)

    # --- Event Handlers & Pump ---

    def EdsSetPropertyEventHandler(
        self, inCameraRef: Any, inEvent: int, inHandler: Any, inContext: Any
    ) -> int:
        rec = self._get_handle(inCameraRef, "camera")
        if rec is None:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        rec.payload.property_handler = (inHandler, inContext) if inHandler else None
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsSetObjectEventHandler(
        self, inCameraRef: Any, inEvent: int, inHandler: Any, inContext: Any
    ) -> int:
        rec = self._get_handle(inCameraRef, "camera")
        if rec is None:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        rec.payload.object_handler = (inHandler, inContext) if inHandler else None
        return int(EdsErrorCode.EDS_ERR_OK)

    def EdsSetCameraStateEventHandler(
        self, inCameraRef: Any, inEvent: int, inHandler: Any, inContext: Any
    ) -> int:
        rec = self._get_handle(inCameraRef, "camera")
        if rec is None:
            return int(EdsErrorCode.EDS_ERR_INVALID_HANDLE)
        rec.payload.state_handler = (inHandler, inContext) if inHandler else None
        return int(EdsErrorCode.EDS_ERR_OK)

    def push_state_event(self, cam_index: int, event_id: StateEvent, data: int = 0) -> None:
        self._events.append(("state", self._cameras[cam_index], (int(event_id), int(data))))

    def EdsGetEvent(self) -> int:
        if not self._initialized:
            return int(EdsErrorCode.EDS_ERR_INTERNAL_ERROR)
        while self._events:
            kind, cam, args = self._events.popleft()
            if kind == "property" and cam.property_handler:
                fn, ctx = cam.property_handler
                fn(args[0], args[1], args[2], ctx)
            elif kind == "object" and cam.object_handler:
                fn, ctx = cam.object_handler
                fn(args[0], ctypes.c_void_p(args[1]), ctx)
            elif kind == "state" and cam.state_handler:
                fn, ctx = cam.state_handler
                fn(args[0], args[1], ctx)
        return int(EdsErrorCode.EDS_ERR_OK)
