"""High-level capability-driven EDSDK camera session."""

from __future__ import annotations

import ctypes
import hashlib
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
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
    EdsBatteryLevel2,
    EdsEvfAf,
    EdsEvfDriveLens,
    EdsEvfOutputDevice,
    EdsEvfZoom,
    EdsFileCreateDisposition,
    EdsSaveTo,
    EdsShutterButton,
    EdsWhiteBalance,
)
from edsdk_bridge.abi.errors import EdsErrorCode
from edsdk_bridge.abi.structs import (
    EdsCameraRef,
    EdsCapacity,
    EdsDirectoryItemInfo,
    EdsDirectoryItemRef,
    EdsEvfImageRef,
    EdsObjectEventHandler,
    EdsPoint,
    EdsPropertyDesc,
    EdsPropertyDescEx,
    EdsPropertyEventHandler,
    EdsSize,
    EdsStateEventHandler,
    EdsStreamRef,
    EdsUInt32,
    EdsUInt64,
    EdsVolumeInfo,
    EdsVolumeRef,
)
from edsdk_bridge.abi.tables import (
    decode_aperture,
    decode_iso,
    decode_shutter,
    encode_aperture_candidates,
    encode_iso,
    encode_shutter_candidates,
)
from edsdk_bridge.errors import (
    EdSdkError,
    RefusalError,
    SessionStateError,
    UnsupportedCapabilityError,
    check_eds_error,
)
from edsdk_bridge.models import (
    CameraDescriptor,
    CameraEvent,
    CameraInfo,
    CaptureResult,
    DownloadedFile,
    EvfHistogram,
    ExposureSettings,
    FocusShiftConfig,
    LiveViewFrame,
    PropertyCapability,
    VolumeFileEntry,
    WhiteBalanceState,
    mask_identifier,
)
from edsdk_bridge.runtime.actor import EdSdkActor

_AE_MODE_NAMES: dict[int, str] = {
    int(m): m.name.removeprefix("kEdsAEMode_") for m in EdsAEMode
}
_WB_MODE_NAMES: dict[int, str] = {
    int(m): m.name.removeprefix("kEdsWhiteBalance_") for m in EdsWhiteBalance
}
_WB_NAME_TO_CODE: dict[str, int] = {
    name.lower(): code for code, name in _WB_MODE_NAMES.items()
}
_EVF_ZOOM_CODES: dict[int, int] = {
    1: int(EdsEvfZoom.kEdsEvfZoom_Fit),
    5: int(EdsEvfZoom.kEdsEvfZoom_x5),
    6: int(EdsEvfZoom.kEdsEvfZoom_x6),
    10: int(EdsEvfZoom.kEdsEvfZoom_x10),
    15: int(EdsEvfZoom.kEdsEvfZoom_x15),
}
_PROPERTY_EVENT_NAMES: dict[int, str] = {int(m): m.name for m in PropertyEvent}
_OBJECT_EVENT_NAMES: dict[int, str] = {int(m): m.name for m in ObjectEvent}
_STATE_EVENT_NAMES: dict[int, str] = {int(m): m.name for m in StateEvent}

_DRIVE_LENS_CODES: dict[tuple[str, int], int] = {
    ("near", 1): int(EdsEvfDriveLens.kEdsEvfDriveLens_Near1),
    ("near", 2): int(EdsEvfDriveLens.kEdsEvfDriveLens_Near2),
    ("near", 3): int(EdsEvfDriveLens.kEdsEvfDriveLens_Near3),
    ("far", 1): int(EdsEvfDriveLens.kEdsEvfDriveLens_Far1),
    ("far", 2): int(EdsEvfDriveLens.kEdsEvfDriveLens_Far2),
    ("far", 3): int(EdsEvfDriveLens.kEdsEvfDriveLens_Far3),
}

_SAVE_TO_MAP: dict[str, int] = {
    "camera": int(EdsSaveTo.kEdsSaveTo_Camera),
    "host": int(EdsSaveTo.kEdsSaveTo_Host),
    "both": int(EdsSaveTo.kEdsSaveTo_Both),
}

_EVF_OUTPUT_MAP: dict[str, int] = {
    "tft": int(EdsEvfOutputDevice.kEdsEvfOutputDevice_TFT),
    "pc": int(EdsEvfOutputDevice.kEdsEvfOutputDevice_PC),
    "pc_small": int(EdsEvfOutputDevice.kEdsEvfOutputDevice_PC_Small),
    "tft_and_pc": int(EdsEvfOutputDevice.kEdsEvfOutputDevice_TFT)
    | int(EdsEvfOutputDevice.kEdsEvfOutputDevice_PC),
    "tft_and_pc_small": int(EdsEvfOutputDevice.kEdsEvfOutputDevice_TFT)
    | int(EdsEvfOutputDevice.kEdsEvfOutputDevice_PC_Small),
}

_PC_EVF_MASK: int = (
    int(EdsEvfOutputDevice.kEdsEvfOutputDevice_PC)
    | int(EdsEvfOutputDevice.kEdsEvfOutputDevice_PC_Small)
)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class CameraSession:
    """Open, thread-safe Canon EDSDK camera session backed by an EdSdkActor."""

    def __init__(
        self,
        actor: EdSdkActor,
        camera_ref: EdsCameraRef,
        descriptor: CameraDescriptor,
        *,
        on_close: Callable[[CameraSession], None] | None = None,
    ) -> None:
        self._actor = actor
        self._camera_ref: EdsCameraRef | None = camera_ref
        self._descriptor = descriptor
        self._on_close = on_close
        self._open = True
        self._af_active = False
        self._key_prefix = f"cam_{id(self)}"

        self._subscribers_lock = threading.Lock()
        self._subscribers: list[Callable[[CameraEvent], None]] = []

        # Pending host-transfer capture state (protected by _transfer_lock)
        self._transfer_lock = threading.Lock()
        self._pending_download_dir: Path | None = None
        self._pending_filename_prefix: str = ""
        self._pending_files: list[DownloadedFile] = []
        self._pending_error: BaseException | None = None
        self._transfer_done = threading.Event()

        self._register_event_handlers()

    @property
    def is_open(self) -> bool:
        return self._open and self._camera_ref is not None and self._actor.is_running

    @property
    def descriptor(self) -> CameraDescriptor:
        return self._descriptor

    def _require_open(self) -> EdsCameraRef:
        if not self.is_open or self._camera_ref is None:
            raise SessionStateError(
                "CameraSession is closed.",
                capability="camera_session",
            )
        return self._camera_ref

    def _dispatch_event(self, event: CameraEvent) -> None:
        with self._subscribers_lock:
            subs = list(self._subscribers)
        for cb in subs:
            try:
                cb(event)
            except Exception:
                # Subscriber bugs must never break SDK callback return values.
                pass

    def _register_event_handlers(self) -> None:
        cam = self._require_open()

        def _on_prop(event_id: int, prop_id: int, param: int, _ctx: Any) -> int:
            self._dispatch_event(
                CameraEvent(
                    kind="property",
                    name=_PROPERTY_EVENT_NAMES.get(int(event_id), f"0x{int(event_id):08X}"),
                    code=int(event_id),
                    detail_id=int(prop_id),
                    param=int(param),
                )
            )
            return int(EdsErrorCode.EDS_ERR_OK)

        def _on_state(event_id: int, event_data: int, _ctx: Any) -> int:
            self._dispatch_event(
                CameraEvent(
                    kind="state",
                    name=_STATE_EVENT_NAMES.get(int(event_id), f"0x{int(event_id):08X}"),
                    code=int(event_id),
                    param=int(event_data),
                )
            )
            return int(EdsErrorCode.EDS_ERR_OK)

        def _on_object(event_id: int, obj_ref: Any, _ctx: Any) -> int:
            try:
                eid = int(event_id)
                self._dispatch_event(
                    CameraEvent(
                        kind="object",
                        name=_OBJECT_EVENT_NAMES.get(eid, f"0x{eid:08X}"),
                        code=eid,
                    )
                )
                if eid == int(ObjectEvent.DirItemRequestTransfer) and obj_ref:
                    self._handle_transfer_on_actor_thread(obj_ref)
            finally:
                if obj_ref:
                    self._actor.raw.EdsRelease(obj_ref)
            return int(EdsErrorCode.EDS_ERR_OK)

        if self._actor._is_fake:
            prop_cb: Any = _on_prop
            obj_cb: Any = _on_object
            state_cb: Any = _on_state
        else:
            prop_cb = EdsPropertyEventHandler(_on_prop)
            obj_cb = EdsObjectEventHandler(_on_object)
            state_cb = EdsStateEventHandler(_on_state)

        def _install() -> None:
            self._actor.pin_callback(f"{self._key_prefix}_prop", prop_cb)
            self._actor.pin_callback(f"{self._key_prefix}_obj", obj_cb)
            self._actor.pin_callback(f"{self._key_prefix}_state", state_cb)
            check_eds_error(
                self._actor.raw.EdsSetPropertyEventHandler(cam, int(PropertyEvent.All), prop_cb, None),
                "EdsSetPropertyEventHandler",
            )
            check_eds_error(
                self._actor.raw.EdsSetObjectEventHandler(cam, int(ObjectEvent.All), obj_cb, None),
                "EdsSetObjectEventHandler",
            )
            check_eds_error(
                self._actor.raw.EdsSetCameraStateEventHandler(cam, int(StateEvent.All), state_cb, None),
                "EdsSetCameraStateEventHandler",
            )

        self._actor.call(_install)

    def _create_file_stream_on_actor(self, out_path: Path) -> EdsStreamRef:
        raw = self._actor.raw
        stream = EdsStreamRef()
        disp = int(EdsFileCreateDisposition.kEdsFileCreateDisposition_CreateAlways)
        access = int(EdsAccess.kEdsAccess_Write)
        if sys.platform == "win32":
            err = raw.EdsCreateFileStreamEx(str(out_path), disp, access, ctypes.byref(stream))
            check_eds_error(err, "EdsCreateFileStreamEx")
        else:
            # Both macOS and Linux use UTF-8 char* with EdsCreateFileStream (on Linux x86_64
            # libEDSDK.so v13.21.10, EdsCreateFileStreamEx returns EDS_ERR_FILE_NOT_FOUND 0x22).
            err = raw.EdsCreateFileStream(
                str(out_path).encode("utf-8"), disp, access, ctypes.byref(stream)
            )
            check_eds_error(err, "EdsCreateFileStream")
        return stream

    def _unique_dest_path(self, dest_dir: Path, safe_name: str, prefix: str = "") -> Path:
        base_name = f"{prefix}{safe_name}" if prefix else safe_name
        candidate = (dest_dir / base_name).resolve()
        if not candidate.exists():
            return candidate
        stem = Path(base_name).stem
        suffix = Path(base_name).suffix
        n = 1
        while True:
            alt = (dest_dir / f"{stem}_{n:03d}{suffix}").resolve()
            if not alt.exists():
                return alt
            n += 1

    def _download_dir_item_on_actor(
        self,
        item_ref: Any,
        dest_dir: Path,
        *,
        filename_prefix: str = "",
    ) -> DownloadedFile:
        raw = self._actor.raw
        info = EdsDirectoryItemInfo()
        check_eds_error(
            raw.EdsGetDirectoryItemInfo(item_ref, ctypes.byref(info)),
            "EdsGetDirectoryItemInfo",
        )
        raw_name = info.szFileName.decode("utf-8", errors="replace").strip()
        safe_name = Path(raw_name).name
        if not safe_name or safe_name in (".", ".."):
            raise RefusalError(
                f"Camera reported invalid filename '{raw_name}'.",
                capability="download_filename",
                requested=raw_name,
            )

        dest_dir.mkdir(parents=True, exist_ok=True)
        out_path = self._unique_dest_path(dest_dir, safe_name, prefix=filename_prefix)
        stream = self._create_file_stream_on_actor(out_path)
        completed = False
        try:
            err = raw.EdsDownload(item_ref, info.size, stream)
            check_eds_error(err, "EdsDownload")
            check_eds_error(raw.EdsDownloadComplete(item_ref), "EdsDownloadComplete")
            completed = True
        except BaseException:
            if not completed:
                try:
                    raw.EdsDownloadCancel(item_ref)
                except Exception:
                    pass
            raise
        finally:
            raw.EdsRelease(stream)

        return DownloadedFile(
            filename=out_path.name,
            path=str(out_path),
            size_bytes=out_path.stat().st_size,
            sha256=_sha256_file(out_path),
        )

    def _handle_transfer_on_actor_thread(self, item_ref: Any) -> None:
        with self._transfer_lock:
            target_dir = self._pending_download_dir
            prefix = self._pending_filename_prefix
        if target_dir is None:
            # Unexpected transfer with no active shoot() destination: cancel cleanly.
            self._actor.raw.EdsDownloadCancel(item_ref)
            return
        try:
            downloaded = self._download_dir_item_on_actor(
                item_ref, target_dir, filename_prefix=prefix
            )
            with self._transfer_lock:
                self._pending_files.append(downloaded)
                self._transfer_done.set()
        except BaseException as exc:
            with self._transfer_lock:
                self._pending_error = exc
                self._transfer_done.set()

    # --- Low-level property helpers ---

    def get_property_uint32(self, prop_id: int | PropertyID, param: int = 0) -> int:
        cam = self._require_open()

        def _get() -> int:
            val = EdsUInt32()
            check_eds_error(
                self._actor.raw.EdsGetPropertyData(
                    cam, int(prop_id), int(param), ctypes.sizeof(val), ctypes.byref(val)
                ),
                f"EdsGetPropertyData(0x{int(prop_id):08X})",
            )
            return int(val.value)

        return self._actor.call(_get)

    def get_property_string(self, prop_id: int | PropertyID, param: int = 0) -> str:
        cam = self._require_open()

        def _get() -> str:
            dtype = EdsUInt32()
            size = EdsUInt32()
            check_eds_error(
                self._actor.raw.EdsGetPropertySize(
                    cam, int(prop_id), int(param), ctypes.byref(dtype), ctypes.byref(size)
                ),
                f"EdsGetPropertySize(0x{int(prop_id):08X})",
            )
            buf_size = max(int(size.value), 256)
            buf = ctypes.create_string_buffer(buf_size)
            check_eds_error(
                self._actor.raw.EdsGetPropertyData(
                    cam, int(prop_id), int(param), buf_size, buf
                ),
                f"EdsGetPropertyData(0x{int(prop_id):08X})",
            )
            return buf.value.decode("utf-8", errors="replace")

        return self._actor.call(_get)

    def set_property_uint32(self, prop_id: int | PropertyID, value: int, param: int = 0) -> None:
        cam = self._require_open()

        def _set() -> None:
            data = EdsUInt32(int(value))
            check_eds_error(
                self._actor.raw.EdsSetPropertyData(
                    cam, int(prop_id), int(param), ctypes.sizeof(data), ctypes.byref(data)
                ),
                f"EdsSetPropertyData(0x{int(prop_id):08X})",
            )

        self._actor.call(_set)

    def get_property_desc(self, prop_id: int | PropertyID, *, extended: bool = False) -> tuple[int, ...]:
        """Query the camera's live allowed values via EdsGetPropertyDesc(Ex)."""
        cam = self._require_open()

        def _get() -> tuple[int, ...]:
            if extended and getattr(self._actor.raw, "EdsGetPropertyDescEx", None) is not None:
                desc_ex = EdsPropertyDescEx()
                check_eds_error(
                    self._actor.raw.EdsGetPropertyDescEx(cam, int(prop_id), ctypes.byref(desc_ex)),
                    f"EdsGetPropertyDescEx(0x{int(prop_id):08X})",
                )
                return tuple(int(desc_ex.propDesc[i]) for i in range(int(desc_ex.numElements)))

            desc = EdsPropertyDesc()
            check_eds_error(
                self._actor.raw.EdsGetPropertyDesc(cam, int(prop_id), ctypes.byref(desc)),
                f"EdsGetPropertyDesc(0x{int(prop_id):08X})",
            )
            return tuple(int(desc.propDesc[i]) for i in range(int(desc.numElements)))

        return self._actor.call(_get)

    # --- Info & Capabilities ---

    def _try_get_string(self, prop_id: PropertyID) -> str | None:
        try:
            return self.get_property_string(prop_id)
        except EdSdkError:
            return None

    def _try_get_uint32(self, prop_id: PropertyID) -> int | None:
        try:
            return self.get_property_uint32(prop_id)
        except EdSdkError:
            return None

    def get_info(self) -> CameraInfo:
        self._require_open()
        model = self._try_get_string(PropertyID.ProductName) or self._descriptor.model
        firmware = self._try_get_string(PropertyID.FirmwareVersion) or "Unknown"
        raw_battery = self._try_get_uint32(PropertyID.BatteryLevel)
        if raw_battery is None or raw_battery == int(EdsBatteryLevel2.kEdsBatteryLevel2_Unknown):
            battery: int | None = None
            battery_status = "unknown"
        elif raw_battery == int(EdsBatteryLevel2.kEdsBatteryLevel2_AC):
            battery = None
            battery_status = "ac"
        else:
            battery = raw_battery
            battery_status = "battery"
        shots = self._try_get_uint32(PropertyID.AvailableShots)
        ae_raw = self._try_get_uint32(PropertyID.AEMode)
        body_id = self._try_get_string(PropertyID.BodyIDEx)
        return CameraInfo(
            model=model,
            firmware=firmware,
            battery_level=battery,
            battery_status=battery_status,
            available_shots=shots,
            port=self._descriptor.port,
            backend="edsdk",
            body_id_masked=mask_identifier(body_id),
            ae_mode=_AE_MODE_NAMES.get(ae_raw, f"0x{ae_raw:02X}") if ae_raw is not None else None,
            provenance=self._actor.provenance(),
        )

    def get_exposure(self) -> ExposureSettings:
        self._require_open()
        iso_raw = self._try_get_uint32(PropertyID.ISOSpeed)
        av_raw = self._try_get_uint32(PropertyID.Av)
        tv_raw = self._try_get_uint32(PropertyID.Tv)
        ae_raw = self._try_get_uint32(PropertyID.AEMode)
        return ExposureSettings(
            iso=decode_iso(iso_raw) if iso_raw is not None else None,
            aperture=decode_aperture(av_raw) if av_raw is not None else None,
            shutter_speed=decode_shutter(tv_raw) if tv_raw is not None else None,
            ae_mode=_AE_MODE_NAMES.get(ae_raw, f"0x{ae_raw:02X}") if ae_raw is not None else None,
            iso_raw=iso_raw,
            aperture_raw=av_raw,
            shutter_speed_raw=tv_raw,
            ae_mode_raw=ae_raw,
        )

    def get_exposure_capabilities(self) -> dict[str, PropertyCapability]:
        self._require_open()
        specs: list[tuple[str, PropertyID, Callable[[int], str | None]]] = [
            ("iso", PropertyID.ISOSpeed, decode_iso),
            ("aperture", PropertyID.Av, decode_aperture),
            ("shutter_speed", PropertyID.Tv, decode_shutter),
            ("ae_mode", PropertyID.AEMode, lambda c: _AE_MODE_NAMES.get(c, f"0x{c:02X}")),
        ]
        out: dict[str, PropertyCapability] = {}
        for name, pid, decoder in specs:
            cur_raw = self._try_get_uint32(pid)
            try:
                allowed_raw = self.get_property_desc(pid)
            except EdSdkError:
                allowed_raw = ()
            allowed_disp = tuple(decoder(c) or f"0x{c:02X}" for c in allowed_raw)
            cur_disp = (decoder(cur_raw) or f"0x{cur_raw:02X}") if cur_raw is not None else None
            out[name] = PropertyCapability(
                name=name,
                property_id=int(pid),
                readable=cur_raw is not None,
                writable=len(allowed_raw) > 0,
                current_raw=cur_raw,
                current_display=cur_disp,
                allowed_raw=allowed_raw,
                allowed_display=allowed_disp,
            )
        return out

    def _set_checked_exposure_prop(
        self,
        *,
        capability: str,
        prop_id: PropertyID,
        requested: Any,
        candidate_codes: tuple[int, ...],
        decoder: Callable[[int], str | None],
        verify: bool,
    ) -> None:
        allowed_raw = self.get_property_desc(prop_id)
        if allowed_raw:
            matched = next((c for c in candidate_codes if c in allowed_raw), None)
            if matched is None:
                allowed_disp = [decoder(c) or f"0x{c:02X}" for c in allowed_raw]
                raise RefusalError(
                    f"Camera refused {capability}='{requested}': value is not in the camera's live PropertyDesc.",
                    capability=capability,
                    requested=requested,
                    allowed=allowed_disp,
                )
            code = matched
        else:
            code = candidate_codes[0]
        self.set_property_uint32(prop_id, code)
        if verify:
            actual = self.get_property_uint32(prop_id)
            if actual != code:
                raise RefusalError(
                    f"Setting {capability}='{requested}' did not hold on readback "
                    f"(expected {decoder(code) or hex(code)}, camera reports {decoder(actual) or hex(actual)}).",
                    capability=capability,
                    requested=requested,
                    details={"expected_raw": code, "actual_raw": actual},
                )

    def set_exposure(
        self,
        *,
        iso: int | str | None = None,
        aperture: float | int | str | None = None,
        shutter_speed: str | int | float | None = None,
        verify: bool = True,
    ) -> ExposureSettings:
        """Apply one or more exposure parameters with live PropertyDesc validation and readback."""
        self._require_open()
        if iso is not None:
            self._set_checked_exposure_prop(
                capability="iso",
                prop_id=PropertyID.ISOSpeed,
                requested=iso,
                candidate_codes=(encode_iso(iso),),
                decoder=decode_iso,
                verify=verify,
            )
        if aperture is not None:
            self._set_checked_exposure_prop(
                capability="aperture",
                prop_id=PropertyID.Av,
                requested=aperture,
                candidate_codes=encode_aperture_candidates(aperture),
                decoder=decode_aperture,
                verify=verify,
            )
        if shutter_speed is not None:
            self._set_checked_exposure_prop(
                capability="shutter_speed",
                prop_id=PropertyID.Tv,
                requested=shutter_speed,
                candidate_codes=encode_shutter_candidates(shutter_speed),
                decoder=decode_shutter,
                verify=verify,
            )
        return self.get_exposure()

    # --- UI Lock & Keep-Alive ---

    @contextmanager
    def ui_lock(self) -> Iterator[None]:
        cam = self._require_open()
        self._actor.call(
            lambda: check_eds_error(
                self._actor.raw.EdsSendStatusCommand(cam, int(CameraStatusCommand.UILock), 0),
                "EdsSendStatusCommand(UILock)",
            )
        )
        try:
            yield
        finally:
            if self.is_open:
                self._actor.call(
                    lambda: check_eds_error(
                        self._actor.raw.EdsSendStatusCommand(cam, int(CameraStatusCommand.UIUnLock), 0),
                        "EdsSendStatusCommand(UIUnLock)",
                    )
                )

    def keep_alive(self) -> None:
        cam = self._require_open()
        self._actor.call(
            lambda: check_eds_error(
                self._actor.raw.EdsSendCommand(cam, int(CameraCommand.ExtendShutDownTimer), 0),
                "EdsSendCommand(ExtendShutDownTimer)",
            )
        )

    # --- Capture & Bulb ---

    def configure_save_to(self, destination: str) -> None:
        key = destination.lower().strip()
        if key not in _SAVE_TO_MAP:
            raise RefusalError(
                f"Invalid save_to destination '{destination}'.",
                capability="save_to",
                requested=destination,
                allowed=list(_SAVE_TO_MAP.keys()),
            )
        cam = self._require_open()
        dest_val = _SAVE_TO_MAP[key]

        def _cfg() -> None:
            data = EdsUInt32(dest_val)
            check_eds_error(
                self._actor.raw.EdsSetPropertyData(
                    cam, int(PropertyID.SaveTo), 0, ctypes.sizeof(data), ctypes.byref(data)
                ),
                "EdsSetPropertyData(SaveTo)",
            )
            if key in ("host", "both"):
                cap = EdsCapacity(numberOfFreeClusters=0x7FFFFFFF, bytesPerSector=0x1000, reset=1)
                check_eds_error(self._actor.raw.EdsSetCapacity(cam, cap), "EdsSetCapacity")

        self._actor.call(_cfg)

    def _begin_host_wait(
        self,
        save_to: str,
        download_dir: str | Path | None,
        *,
        filename_prefix: str = "",
    ) -> bool:
        needs_host = save_to in ("host", "both")
        if needs_host:
            if download_dir is None:
                raise RefusalError(
                    f"save_to='{save_to}' requires an explicit download_dir.",
                    capability="download_dir",
                    requested=None,
                )
            with self._transfer_lock:
                self._pending_download_dir = Path(download_dir)
                self._pending_filename_prefix = filename_prefix
                self._pending_files = []
                self._pending_error = None
                self._transfer_done.clear()
        return needs_host

    def _finish_host_wait(
        self,
        timeout: float,
        *,
        transfer_settle_s: float | None = None,
    ) -> tuple[DownloadedFile, ...]:
        deadline = time.monotonic() + timeout
        settle = (
            transfer_settle_s
            if transfer_settle_s is not None
            else (0.0 if self._actor._is_fake else 0.25)
        )
        try:
            while not self._transfer_done.is_set():
                if time.monotonic() >= deadline:
                    raise SessionStateError(
                        f"Timed out after {timeout:.1f}s waiting for host image transfer.",
                        capability="host_transfer",
                    )
                self._actor.pump_events(0.01)

            # For RAW+JPEG dual captures on real hardware, a second DirItemRequestTransfer
            # can arrive shortly after the first; drain until the quiet window elapses.
            if settle > 0:
                last_count = len(self._pending_files)
                quiet_until = time.monotonic() + settle
                while time.monotonic() < quiet_until and time.monotonic() < deadline:
                    self._actor.pump_events(0.02)
                    with self._transfer_lock:
                        if self._pending_error is not None:
                            break
                        cur_count = len(self._pending_files)
                    if cur_count != last_count:
                        last_count = cur_count
                        quiet_until = time.monotonic() + settle

            with self._transfer_lock:
                if self._pending_error is not None:
                    raise self._pending_error
                return tuple(self._pending_files)
        finally:
            with self._transfer_lock:
                self._pending_download_dir = None
                self._pending_filename_prefix = ""

    def shoot(
        self,
        *,
        save_to: str = "host",
        download_dir: str | Path | None = None,
        mode: str = "press_shutter",
        timeout: float = 15.0,
        filename_prefix: str = "",
    ) -> CaptureResult:
        """Trigger a single still capture with explicit destination and transfer completion."""
        cam = self._require_open()
        save_key = save_to.lower().strip()
        mode_key = mode.lower().strip()
        if mode_key not in ("press_shutter", "press_shutter_no_af", "take_picture"):
            raise RefusalError(
                f"Unsupported capture mode '{mode}'.",
                capability="capture_mode",
                requested=mode,
                allowed=["press_shutter", "press_shutter_no_af", "take_picture"],
            )

        self.configure_save_to(save_key)
        needs_host = self._begin_host_wait(save_key, download_dir, filename_prefix=filename_prefix)

        def _trigger() -> None:
            if mode_key == "take_picture":
                check_eds_error(
                    self._actor.raw.EdsSendCommand(cam, int(CameraCommand.TakePicture), 0),
                    "EdsSendCommand(TakePicture)",
                )
            else:
                btn = (
                    int(EdsShutterButton.kEdsCameraCommand_ShutterButton_Completely_NonAF)
                    if mode_key == "press_shutter_no_af"
                    else int(EdsShutterButton.kEdsCameraCommand_ShutterButton_Completely)
                )
                try:
                    check_eds_error(
                        self._actor.raw.EdsSendCommand(cam, int(CameraCommand.PressShutterButton), btn),
                        "EdsSendCommand(PressShutterButton)",
                    )
                finally:
                    self._actor.raw.EdsSendCommand(
                        cam,
                        int(CameraCommand.PressShutterButton),
                        int(EdsShutterButton.kEdsCameraCommand_ShutterButton_OFF),
                    )

        self._actor.call(_trigger)
        files = self._finish_host_wait(timeout) if needs_host else ()
        return CaptureResult(
            camera_model=self._descriptor.model,
            backend="edsdk",
            saved_to=save_key,
            files=files,
        )

    def bulb_shoot(
        self,
        duration_seconds: float,
        *,
        save_to: str = "host",
        download_dir: str | Path | None = None,
        timeout: float = 30.0,
    ) -> CaptureResult:
        """Run a timed Bulb exposure, always issuing BulbEnd in finally."""
        if duration_seconds <= 0:
            raise RefusalError(
                f"Bulb duration must be > 0 seconds, got {duration_seconds}.",
                capability="bulb_duration",
                requested=duration_seconds,
            )
        cam = self._require_open()
        save_key = save_to.lower().strip()
        self.configure_save_to(save_key)
        needs_host = self._begin_host_wait(save_key, download_dir)

        self._actor.call(
            lambda: check_eds_error(
                self._actor.raw.EdsSendCommand(cam, int(CameraCommand.BulbStart), 0),
                "EdsSendCommand(BulbStart)",
            )
        )
        try:
            time.sleep(duration_seconds)
        finally:
            self._actor.call(
                lambda: check_eds_error(
                    self._actor.raw.EdsSendCommand(cam, int(CameraCommand.BulbEnd), 0),
                    "EdsSendCommand(BulbEnd)",
                )
            )

        files = self._finish_host_wait(timeout) if needs_host else ()
        return CaptureResult(
            camera_model=self._descriptor.model,
            backend="edsdk",
            saved_to=save_key,
            files=files,
        )

    # --- Live View (EVF) & Focus Control ---

    def start_live_view(self, output: str = "pc") -> None:
        key = output.lower().strip()
        if key not in _EVF_OUTPUT_MAP or key == "tft":
            raise RefusalError(
                f"Invalid live view output '{output}'.",
                capability="evf_output",
                requested=output,
                allowed=["pc", "pc_small", "tft_and_pc", "tft_and_pc_small"],
            )
        self.set_property_uint32(PropertyID.Evf_OutputDevice, _EVF_OUTPUT_MAP[key])

    def stop_live_view(self) -> None:
        self.set_property_uint32(PropertyID.Evf_OutputDevice, _EVF_OUTPUT_MAP["tft"])

    @contextmanager
    def live_view(self, output: str = "pc") -> Iterator[None]:
        self.start_live_view(output=output)
        try:
            yield
        finally:
            if self.is_open:
                try:
                    self.stop_live_view()
                except EdSdkError:
                    pass

    def capture_evf_frame(self, *, include_histogram: bool = False) -> LiveViewFrame:
        self._require_open()

        def _grab() -> tuple[bytes, int, tuple[int, int] | None, EvfHistogram | None]:
            cam = self._require_open()
            raw = self._actor.raw
            stream = EdsStreamRef()
            evf_img = EdsEvfImageRef()
            check_eds_error(raw.EdsCreateMemoryStream(0, ctypes.byref(stream)), "EdsCreateMemoryStream")
            try:
                check_eds_error(
                    raw.EdsCreateEvfImageRef(stream, ctypes.byref(evf_img)),
                    "EdsCreateEvfImageRef",
                )
                try:
                    check_eds_error(raw.EdsDownloadEvfImage(cam, evf_img), "EdsDownloadEvfImage")
                    length = EdsUInt64()
                    ptr = ctypes.c_void_p()
                    check_eds_error(raw.EdsGetLength(stream, ctypes.byref(length)), "EdsGetLength")
                    check_eds_error(raw.EdsGetPointer(stream, ctypes.byref(ptr)), "EdsGetPointer")
                    n = int(length.value)
                    if n <= 0 or not ptr.value:
                        raise SessionStateError("EVF stream returned 0 bytes.", capability="evf_frame")
                    jpeg = bytes((ctypes.c_ubyte * n).from_address(ptr.value))

                    zoom_val = 1
                    z_buf = EdsUInt32()
                    if raw.EdsGetPropertyData(
                        evf_img, int(PropertyID.Evf_Zoom), 0, ctypes.sizeof(z_buf), ctypes.byref(z_buf)
                    ) == int(EdsErrorCode.EDS_ERR_OK):
                        zoom_val = int(z_buf.value) or 1

                    coord_sys: tuple[int, int] | None = None
                    sz_buf = EdsSize()
                    if raw.EdsGetPropertyData(
                        evf_img,
                        int(PropertyID.Evf_CoordinateSystem),
                        0,
                        ctypes.sizeof(sz_buf),
                        ctypes.byref(sz_buf),
                    ) == int(EdsErrorCode.EDS_ERR_OK) and sz_buf.width > 0 and sz_buf.height > 0:
                        coord_sys = (int(sz_buf.width), int(sz_buf.height))

                    hist: EvfHistogram | None = None
                    if include_histogram:
                        st_buf = EdsUInt32()
                        st_err = raw.EdsGetPropertyData(
                            evf_img,
                            int(PropertyID.Evf_HistogramStatus),
                            0,
                            ctypes.sizeof(st_buf),
                            ctypes.byref(st_buf),
                        )
                        y_arr = (EdsUInt32 * 256)()
                        r_arr = (EdsUInt32 * 256)()
                        g_arr = (EdsUInt32 * 256)()
                        b_arr = (EdsUInt32 * 256)()
                        y_err = raw.EdsGetPropertyData(
                            evf_img,
                            int(PropertyID.Evf_HistogramY),
                            0,
                            ctypes.sizeof(y_arr),
                            ctypes.byref(y_arr),
                        )
                        if y_err == int(EdsErrorCode.EDS_ERR_OK):
                            r_ok = raw.EdsGetPropertyData(
                                evf_img, int(PropertyID.Evf_HistogramR), 0, ctypes.sizeof(r_arr), ctypes.byref(r_arr)
                            ) == int(EdsErrorCode.EDS_ERR_OK)
                            g_ok = raw.EdsGetPropertyData(
                                evf_img, int(PropertyID.Evf_HistogramG), 0, ctypes.sizeof(g_arr), ctypes.byref(g_arr)
                            ) == int(EdsErrorCode.EDS_ERR_OK)
                            b_ok = raw.EdsGetPropertyData(
                                evf_img, int(PropertyID.Evf_HistogramB), 0, ctypes.sizeof(b_arr), ctypes.byref(b_arr)
                            ) == int(EdsErrorCode.EDS_ERR_OK)
                            hist = EvfHistogram(
                                status=int(st_buf.value) if st_err == int(EdsErrorCode.EDS_ERR_OK) else 0,
                                y=tuple(int(v) for v in y_arr),
                                r=tuple(int(v) for v in r_arr) if r_ok else (),
                                g=tuple(int(v) for v in g_arr) if g_ok else (),
                                b=tuple(int(v) for v in b_arr) if b_ok else (),
                            )
                    return jpeg, zoom_val, coord_sys, hist
                finally:
                    raw.EdsRelease(evf_img)
            finally:
                raw.EdsRelease(stream)

        jpeg, zoom_val, coord_sys, hist = self._actor.call(_grab)
        return LiveViewFrame(
            jpeg_bytes=jpeg,
            sha256=_sha256_bytes(jpeg),
            size_bytes=len(jpeg),
            zoom=zoom_val,
            coordinate_system=coord_sys,
            histogram=hist,
        )

    def set_evf_zoom(self, zoom: int) -> None:
        """Set Live View magnification (`1`, `5`, or `10`; camera applies on next EVF frame)."""
        z = int(zoom)
        if z not in _EVF_ZOOM_CODES:
            raise RefusalError(
                f"Unsupported EVF zoom '{zoom}'.",
                capability="evf_zoom",
                requested=zoom,
                allowed=sorted(_EVF_ZOOM_CODES.keys()),
            )
        evf_dev = self.get_property_uint32(PropertyID.Evf_OutputDevice)
        if (evf_dev & _PC_EVF_MASK) == 0:
            raise RefusalError(
                "Evf_Zoom requires Live View (Evf_OutputDevice) to include PC output.",
                capability="evf_live_view",
                requested=evf_dev,
            )
        self.set_property_uint32(PropertyID.Evf_Zoom, _EVF_ZOOM_CODES[z])

    def set_evf_zoom_position(self, x: int, y: int) -> None:
        """Move the 5x/10x Live View magnification crop rectangle to `(x, y)` in EVF coordinates."""
        cam = self._require_open()
        pt = EdsPoint(x=int(x), y=int(y))
        self._actor.call(
            lambda: check_eds_error(
                self._actor.raw.EdsSetPropertyData(
                    cam, int(PropertyID.Evf_ZoomPosition), 0, ctypes.sizeof(pt), ctypes.byref(pt)
                ),
                "EdsSetPropertyData(Evf_ZoomPosition)",
            )
        )

    def get_white_balance(self) -> WhiteBalanceState:
        """Read current White Balance mode, Kelvin color temperature, and live allowed choices."""
        raw_wb = self.get_property_uint32(PropertyID.WhiteBalance)
        mode_name = _WB_MODE_NAMES.get(raw_wb, f"0x{raw_wb:X}")
        wb_desc = self.get_property_desc(PropertyID.WhiteBalance)
        allowed_modes = tuple(_WB_MODE_NAMES.get(v, f"0x{v:X}") for v in wb_desc)

        temp_k: int | None = None
        allowed_temps: tuple[int, ...] = ()
        try:
            temp_k = self.get_property_uint32(PropertyID.ColorTemperature)
            allowed_temps = self.get_property_desc(PropertyID.ColorTemperature)
        except EdSdkError:
            pass
        return WhiteBalanceState(
            mode_raw=raw_wb,
            mode=mode_name,
            color_temperature_k=temp_k,
            allowed_modes=allowed_modes,
            allowed_temperatures_k=allowed_temps,
        )

    def set_white_balance(
        self,
        *,
        mode: str | None = None,
        color_temperature_k: int | None = None,
    ) -> WhiteBalanceState:
        """Set White Balance mode and/or Kelvin color temperature (refuses unsupported values)."""
        if mode is not None:
            key = str(mode).strip().lower()
            code = _WB_NAME_TO_CODE.get(key)
            if code is None:
                try:
                    code = int(key, 0)
                except ValueError as exc:
                    raise RefusalError(
                        f"Unknown white balance mode '{mode}'.",
                        capability="white_balance",
                        requested=mode,
                        allowed=sorted(_WB_MODE_NAMES.values()),
                    ) from exc
            desc = self.get_property_desc(PropertyID.WhiteBalance)
            if desc and code not in desc:
                raise RefusalError(
                    f"White balance mode '{mode}' not supported by '{self._descriptor.model}'.",
                    capability="white_balance",
                    requested=mode,
                    allowed=[_WB_MODE_NAMES.get(v, f"0x{v:X}") for v in desc],
                )
            self.set_property_uint32(PropertyID.WhiteBalance, code)

        if color_temperature_k is not None:
            k = int(color_temperature_k)
            t_desc = self.get_property_desc(PropertyID.ColorTemperature)
            if t_desc and k not in t_desc:
                raise RefusalError(
                    f"Color temperature {k}K not supported by '{self._descriptor.model}'.",
                    capability="color_temperature",
                    requested=k,
                    allowed=[int(v) for v in t_desc[:12]],
                )
            self.set_property_uint32(PropertyID.ColorTemperature, k)
        return self.get_white_balance()

    def drive_focus(
        self,
        direction: str,
        *,
        speed: int = 2,
        steps: int = 1,
        settle_s: float = 0.0,
    ) -> None:
        """Issue `steps` distinct DriveLensEvf pulses (refuses if EVF PC output is inactive)."""
        dir_key = direction.lower().strip()
        if (dir_key, speed) not in _DRIVE_LENS_CODES:
            raise RefusalError(
                f"Invalid focus drive parameters: direction='{direction}', speed={speed}.",
                capability="drive_focus",
                requested={"direction": direction, "speed": speed},
                allowed=["direction in ('near', 'far')", "speed in (1, 2, 3)"],
            )
        if steps < 1:
            raise RefusalError(
                f"Focus drive steps must be >= 1, got {steps}.",
                capability="drive_focus",
                requested=steps,
            )

        evf_dev = self.get_property_uint32(PropertyID.Evf_OutputDevice)
        if (evf_dev & _PC_EVF_MASK) == 0:
            raise RefusalError(
                "DriveLensEvf requires Live View (Evf_OutputDevice) to include PC output. "
                "Call start_live_view() or use `with session.live_view():` first.",
                capability="evf_live_view",
                requested=evf_dev,
            )

        cam = self._require_open()
        code = _DRIVE_LENS_CODES[(dir_key, speed)]
        for i in range(steps):
            self._actor.call(
                lambda: check_eds_error(
                    self._actor.raw.EdsSendCommand(cam, int(CameraCommand.DriveLensEvf), code),
                    "EdsSendCommand(DriveLensEvf)",
                )
            )
            if settle_s > 0 and i < steps - 1:
                time.sleep(settle_s)

    def autofocus(self, *, duration_s: float = 0.6) -> None:
        """Pulse Live View AF ON for `duration_s` seconds, then ALWAYS release AF OFF.

        Canon's `DoEvfAf(EvfAf_ON)` is a latched AF-ON hold (especially in Servo AF):
        leaving it ON wedges subsequent Live View / property / shutter commands with
        `EDS_ERR_DEVICE_BUSY` until `DoEvfAf(EvfAf_OFF)` is issued.
        """
        if duration_s < 0:
            raise RefusalError(
                f"Autofocus duration must be >= 0 seconds, got {duration_s}.",
                capability="autofocus",
                requested=duration_s,
            )
        evf_dev = self.get_property_uint32(PropertyID.Evf_OutputDevice)
        if (evf_dev & _PC_EVF_MASK) == 0:
            raise RefusalError(
                "DoEvfAf requires Live View (Evf_OutputDevice) to include PC output. "
                "Call start_live_view() or use `with session.live_view():` first.",
                capability="evf_live_view",
                requested=evf_dev,
            )

        cam = self._require_open()
        self._af_active = True
        self._actor.call(
            lambda: check_eds_error(
                self._actor.raw.EdsSendCommand(
                    cam, int(CameraCommand.DoEvfAf), int(EdsEvfAf.kEdsCameraCommand_EvfAf_ON)
                ),
                "EdsSendCommand(DoEvfAf, ON)",
            )
        )
        try:
            if duration_s > 0:
                self._actor.pump_events(duration_s)
        finally:
            try:
                if self.is_open:
                    self._actor.call(
                        lambda: check_eds_error(
                            self._actor.raw.EdsSendCommand(
                                cam, int(CameraCommand.DoEvfAf), int(EdsEvfAf.kEdsCameraCommand_EvfAf_OFF)
                            ),
                            "EdsSendCommand(DoEvfAf, OFF)",
                        ),
                        timeout=5.0,
                    )
            finally:
                self._af_active = False

    def stop_autofocus(self) -> None:
        """Explicitly release Live View AF (`DoEvfAf(EvfAf_OFF)`)."""
        cam = self._require_open()
        try:
            self._actor.call(
                lambda: check_eds_error(
                    self._actor.raw.EdsSendCommand(
                        cam, int(CameraCommand.DoEvfAf), int(EdsEvfAf.kEdsCameraCommand_EvfAf_OFF)
                    ),
                    "EdsSendCommand(DoEvfAf, OFF)",
                ),
                timeout=5.0,
            )
        finally:
            self._af_active = False

    def set_af_point(self, x: int, y: int, *, lock: bool = False) -> None:
        cam = self._require_open()
        pt = EdsPoint(x=int(x), y=int(y))
        self._actor.call(
            lambda: check_eds_error(
                self._actor.raw.EdsSetFramePoint(cam, pt, bool(lock)),
                "EdsSetFramePoint",
            )
        )

    # --- EDSDK v13.21.10 Native Focus Shift / Stacking ---

    def get_focus_shift_config(self) -> FocusShiftConfig:
        self._require_open()
        try:
            return FocusShiftConfig(
                enabled=bool(self.get_property_uint32(PropertyID.FocusShiftSetting_FocusShiftFunction)),
                shooting_number=self.get_property_uint32(PropertyID.FocusShiftSetting_UiShootingNumber),
                step_width=self.get_property_uint32(PropertyID.FocusShiftSetting_UiStepWidth),
                exposure_smoothing=bool(
                    self.get_property_uint32(PropertyID.FocusShiftSetting_ExposureSmoothing)
                ),
                focus_stacking=bool(
                    self.get_property_uint32(PropertyID.FocusShiftSetting_FocusStackingFunction)
                ),
                focus_stacking_trimming=bool(
                    self.get_property_uint32(PropertyID.FocusShiftSetting_FocusStackingTrimming)
                ),
            )
        except EdSdkError as exc:
            if exc.code in (
                int(EdsErrorCode.EDS_ERR_PROPERTIES_UNAVAILABLE),
                int(EdsErrorCode.EDS_ERR_NOT_SUPPORTED),
            ):
                raise UnsupportedCapabilityError(
                    f"Camera '{self._descriptor.model}' does not expose EDSDK v13.21.10 "
                    f"native Focus Shift properties ({exc.code_name}).",
                    capability="focus_shift",
                    details=exc.details,
                ) from exc
            raise

    def set_focus_shift_config(self, config: FocusShiftConfig) -> FocusShiftConfig:
        self._require_open()
        try:
            self.set_property_uint32(PropertyID.FocusShiftSetting_FocusShiftFunction, int(config.enabled))
            self.set_property_uint32(
                PropertyID.FocusShiftSetting_UiShootingNumber, int(config.shooting_number)
            )
            self.set_property_uint32(PropertyID.FocusShiftSetting_UiStepWidth, int(config.step_width))
            self.set_property_uint32(
                PropertyID.FocusShiftSetting_ExposureSmoothing, int(config.exposure_smoothing)
            )
            self.set_property_uint32(
                PropertyID.FocusShiftSetting_FocusStackingFunction, int(config.focus_stacking)
            )
            self.set_property_uint32(
                PropertyID.FocusShiftSetting_FocusStackingTrimming,
                int(config.focus_stacking_trimming),
            )
        except EdSdkError as exc:
            if exc.code in (
                int(EdsErrorCode.EDS_ERR_PROPERTIES_UNAVAILABLE),
                int(EdsErrorCode.EDS_ERR_NOT_SUPPORTED),
            ):
                raise UnsupportedCapabilityError(
                    f"Camera '{self._descriptor.model}' does not support writing native Focus Shift "
                    f"properties ({exc.code_name}).",
                    capability="focus_shift",
                    details=exc.details,
                ) from exc
            raise
        return self.get_focus_shift_config()

    # --- Multi-Volume Card Browsing & Bulk Downloads ---

    def _walk_card_on_actor(
        self,
        *,
        newest_first: bool,
        on_file: Callable[[int, str, str, EdsDirectoryItemRef, EdsDirectoryItemInfo], bool],
    ) -> None:
        cam = self._require_open()
        raw = self._actor.raw
        vol_count = EdsUInt32()
        check_eds_error(raw.EdsGetChildCount(cam, ctypes.byref(vol_count)), "EdsGetChildCount(volumes)")

        stop = False

        def _recurse(vol_idx: int, vol_label: str, parent_ref: Any, folder_prefix: str) -> None:
            nonlocal stop
            if stop:
                return
            child_count = EdsUInt32()
            check_eds_error(raw.EdsGetChildCount(parent_ref, ctypes.byref(child_count)), "EdsGetChildCount")
            indices = (
                range(int(child_count.value) - 1, -1, -1)
                if newest_first
                else range(int(child_count.value))
            )
            for idx in indices:
                if stop:
                    return
                item_ref = EdsDirectoryItemRef()
                check_eds_error(
                    raw.EdsGetChildAtIndex(parent_ref, idx, ctypes.byref(item_ref)),
                    "EdsGetChildAtIndex",
                )
                try:
                    info = EdsDirectoryItemInfo()
                    check_eds_error(
                        raw.EdsGetDirectoryItemInfo(item_ref, ctypes.byref(info)),
                        "EdsGetDirectoryItemInfo",
                    )
                    name = info.szFileName.decode("utf-8", errors="replace")
                    if info.isFolder:
                        next_folder = f"{folder_prefix}/{name}" if folder_prefix else name
                        _recurse(vol_idx, vol_label, item_ref, next_folder)
                    else:
                        if not on_file(vol_idx, vol_label, folder_prefix, item_ref, info):
                            stop = True
                finally:
                    raw.EdsRelease(item_ref)

        for v_idx in range(int(vol_count.value)):
            if stop:
                break
            vol_ref = EdsVolumeRef()
            check_eds_error(raw.EdsGetChildAtIndex(cam, v_idx, ctypes.byref(vol_ref)), "EdsGetChildAtIndex(vol)")
            try:
                vinfo = EdsVolumeInfo()
                check_eds_error(raw.EdsGetVolumeInfo(vol_ref, ctypes.byref(vinfo)), "EdsGetVolumeInfo")
                label = vinfo.szVolumeLabel.decode("utf-8", errors="replace")
                _recurse(v_idx, label, vol_ref, "")
            finally:
                raw.EdsRelease(vol_ref)

    def list_card_files(self) -> list[VolumeFileEntry]:
        entries: list[VolumeFileEntry] = []

        def _collect(
            vol_idx: int, vol_label: str, folder: str, _ref: Any, info: EdsDirectoryItemInfo
        ) -> bool:
            entries.append(
                VolumeFileEntry(
                    volume_index=vol_idx,
                    volume_label=vol_label,
                    folder=folder,
                    filename=info.szFileName.decode("utf-8", errors="replace"),
                    size_bytes=int(info.size),
                )
            )
            return True

        self._actor.call(lambda: self._walk_card_on_actor(newest_first=False, on_file=_collect))
        return entries

    def download_card_files(
        self,
        dest_dir: str | Path,
        *,
        max_files: int | None = None,
        newest_first: bool = True,
    ) -> list[DownloadedFile]:
        target = Path(dest_dir)
        downloaded: list[DownloadedFile] = []

        def _fetch(
            _vol_idx: int, _vol_label: str, _folder: str, item_ref: Any, _info: EdsDirectoryItemInfo
        ) -> bool:
            if max_files is not None and len(downloaded) >= max_files:
                return False
            downloaded.append(self._download_dir_item_on_actor(item_ref, target))
            return max_files is None or len(downloaded) < max_files

        self._actor.call(lambda: self._walk_card_on_actor(newest_first=newest_first, on_file=_fetch))
        return downloaded

    # --- Events & Structured Snapshot ---

    def subscribe_events(self, callback: Callable[[CameraEvent], None]) -> Callable[[], None]:
        """Subscribe to structured CameraEvent notifications; returns an unsubscribe callable."""
        with self._subscribers_lock:
            self._subscribers.append(callback)

        def _unsubscribe() -> None:
            with self._subscribers_lock:
                if callback in self._subscribers:
                    self._subscribers.remove(callback)

        return _unsubscribe

    def snapshot(self) -> dict[str, Any]:
        """Return a complete JSON-serializable state & live capabilities snapshot."""
        info = self.get_info()
        exposure = self.get_exposure()
        caps = self.get_exposure_capabilities()
        try:
            focus_shift: dict[str, Any] | None = self.get_focus_shift_config().to_dict()
            focus_shift_supported = True
        except UnsupportedCapabilityError:
            focus_shift = None
            focus_shift_supported = False
        try:
            white_balance: dict[str, Any] | None = self.get_white_balance().to_dict()
        except EdSdkError:
            white_balance = None
        return {
            "info": info.to_dict(),
            "exposure": exposure.to_dict(),
            "capabilities": {k: v.to_dict() for k, v in caps.items()},
            "white_balance": white_balance,
            "focus_shift_supported": focus_shift_supported,
            "focus_shift": focus_shift,
        }

    # --- Teardown ---

    def close(self, *, timeout: float = 5.0) -> None:
        if not self._open:
            return
        self._open = False
        cam = self._camera_ref
        self._camera_ref = None

        if cam is not None and self._actor.is_running:
            null_prop: Any = None if self._actor._is_fake else EdsPropertyEventHandler(0)
            null_obj: Any = None if self._actor._is_fake else EdsObjectEventHandler(0)
            null_state: Any = None if self._actor._is_fake else EdsStateEventHandler(0)

            def _teardown() -> None:
                raw = self._actor.raw
                if self._af_active:
                    try:
                        raw.EdsSendCommand(
                            cam, int(CameraCommand.DoEvfAf), int(EdsEvfAf.kEdsCameraCommand_EvfAf_OFF)
                        )
                    except Exception:
                        pass
                    self._af_active = False
                unregistered_all = True
                for fn, event_all, null_cb in (
                    (raw.EdsSetPropertyEventHandler, int(PropertyEvent.All), null_prop),
                    (raw.EdsSetObjectEventHandler, int(ObjectEvent.All), null_obj),
                    (raw.EdsSetCameraStateEventHandler, int(StateEvent.All), null_state),
                ):
                    err = fn(cam, event_all, null_cb, None)
                    if int(err) != int(EdsErrorCode.EDS_ERR_OK):
                        unregistered_all = False
                # Drain any queued SDK messages before releasing the handle or unpinning thunks.
                try:
                    self._actor._pump_events_on_actor_thread()
                except Exception:
                    pass
                try:
                    raw.EdsCloseSession(cam)
                finally:
                    raw.EdsRelease(cam)
                # Only unpin ctypes callback thunks once EDSDK accepted NULL unregistration.
                # Keeping thunks pinned on error prevents dangling-pointer jumps on reconnect.
                if unregistered_all:
                    self._actor.pin_callback(f"{self._key_prefix}_prop", None)
                    self._actor.pin_callback(f"{self._key_prefix}_obj", None)
                    self._actor.pin_callback(f"{self._key_prefix}_state", None)

            self._actor.call(_teardown, timeout=timeout)

        if self._on_close is not None:
            self._on_close(self)

    def __enter__(self) -> CameraSession:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        try:
            self.close()
        except Exception:
            # Never mask the original exception when teardown fails against a wedged camera.
            if exc_type is None:
                raise
        return False
