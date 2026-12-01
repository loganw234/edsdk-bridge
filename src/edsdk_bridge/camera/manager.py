"""Multi-camera EDSDK manager owning an EdSdkActor and active CameraSessions."""

from __future__ import annotations

import ctypes
from pathlib import Path
from typing import Any

from edsdk_bridge.abi.loader import EdSdkLoader, LoadedEdSdk
from edsdk_bridge.abi.structs import (
    EdsCameraListRef,
    EdsCameraRef,
    EdsDeviceInfo,
    EdsUInt32,
)
from edsdk_bridge.camera.session import CameraSession
from edsdk_bridge.errors import RefusalError, SessionStateError, check_eds_error
from edsdk_bridge.models import CameraDescriptor
from edsdk_bridge.runtime.actor import EdSdkActor


class CameraManager:
    """High-level Canon EDSDK discovery and session lifecycle manager."""

    def __init__(
        self,
        *,
        loaded_sdk: LoadedEdSdk | None = None,
        raw_sdk: Any = None,
        is_fake: bool = False,
        pump_interval_s: float = 0.01,
    ) -> None:
        if loaded_sdk is None and raw_sdk is None:
            raise RefusalError(
                "CameraManager requires either loaded_sdk (from EdSdkLoader.load) or raw_sdk.",
                capability="sdk_source",
            )
        self._loaded_sdk = loaded_sdk
        raw = loaded_sdk.raw if loaded_sdk is not None else raw_sdk
        prov = loaded_sdk.provenance() if loaded_sdk is not None else {"backend": "fake_edsdk"}
        self._actor = EdSdkActor(
            raw,
            is_fake=is_fake,
            pump_interval_s=pump_interval_s,
            provenance=prov,
        )
        self._sessions: list[CameraSession] = []
        self._started = False

    @classmethod
    def from_library(cls, path: str | Path | None = None) -> CameraManager:
        """Load Canon's official native EDSDK library explicitly and create a CameraManager."""
        loaded = EdSdkLoader.load(path)
        return cls(loaded_sdk=loaded, is_fake=False)

    @classmethod
    def from_fake(cls, fake_sdk: Any) -> CameraManager:
        """Create a CameraManager backed by FakeEdSdkLibrary for offline testing."""
        return cls(raw_sdk=fake_sdk, is_fake=True)

    @property
    def actor(self) -> EdSdkActor:
        return self._actor

    def start(self) -> CameraManager:
        if not self._started:
            self._actor.start()
            self._started = True
        return self

    def _require_started(self) -> None:
        if not self._started or not self._actor.is_running:
            raise SessionStateError(
                "CameraManager is not started; call start() or use `with CameraManager...:`.",
                capability="camera_manager",
            )

    def list_cameras(self) -> list[CameraDescriptor]:
        self._require_started()

        def _enum() -> list[CameraDescriptor]:
            raw = self._actor.raw
            cam_list = EdsCameraListRef()
            check_eds_error(raw.EdsGetCameraList(ctypes.byref(cam_list)), "EdsGetCameraList")
            try:
                count = EdsUInt32()
                check_eds_error(raw.EdsGetChildCount(cam_list, ctypes.byref(count)), "EdsGetChildCount")
                out: list[CameraDescriptor] = []
                for idx in range(int(count.value)):
                    cam_ref = EdsCameraRef()
                    check_eds_error(
                        raw.EdsGetChildAtIndex(cam_list, idx, ctypes.byref(cam_ref)),
                        "EdsGetChildAtIndex",
                    )
                    try:
                        info = EdsDeviceInfo()
                        check_eds_error(
                            raw.EdsGetDeviceInfo(cam_ref, ctypes.byref(info)),
                            "EdsGetDeviceInfo",
                        )
                        out.append(
                            CameraDescriptor(
                                index=idx,
                                model=info.szDeviceDescription.decode("utf-8", errors="replace"),
                                port=info.szPortName.decode("utf-8", errors="replace"),
                                backend="edsdk",
                            )
                        )
                    finally:
                        raw.EdsRelease(cam_ref)
                return out
            finally:
                raw.EdsRelease(cam_list)

        return self._actor.call(_enum)

    def open(self, index: int = 0) -> CameraSession:
        self._require_started()

        def _open_one() -> tuple[EdsCameraRef, CameraDescriptor]:
            raw = self._actor.raw
            cam_list = EdsCameraListRef()
            check_eds_error(raw.EdsGetCameraList(ctypes.byref(cam_list)), "EdsGetCameraList")
            try:
                count = EdsUInt32()
                check_eds_error(raw.EdsGetChildCount(cam_list, ctypes.byref(count)), "EdsGetChildCount")
                total = int(count.value)
                if total == 0:
                    raise RefusalError(
                        "No Canon cameras detected via EDSDK.",
                        capability="camera_discovery",
                        requested=index,
                        allowed=[],
                    )
                if index < 0 or index >= total:
                    raise RefusalError(
                        f"Camera index {index} out of range (detected {total} camera(s)).",
                        capability="camera_discovery",
                        requested=index,
                        allowed=list(range(total)),
                    )
                cam_ref = EdsCameraRef()
                check_eds_error(
                    raw.EdsGetChildAtIndex(cam_list, index, ctypes.byref(cam_ref)),
                    "EdsGetChildAtIndex",
                )
                try:
                    info = EdsDeviceInfo()
                    check_eds_error(raw.EdsGetDeviceInfo(cam_ref, ctypes.byref(info)), "EdsGetDeviceInfo")
                    check_eds_error(raw.EdsOpenSession(cam_ref), "EdsOpenSession")
                except BaseException:
                    raw.EdsRelease(cam_ref)
                    raise
                desc = CameraDescriptor(
                    index=index,
                    model=info.szDeviceDescription.decode("utf-8", errors="replace"),
                    port=info.szPortName.decode("utf-8", errors="replace"),
                    backend="edsdk",
                )
                return cam_ref, desc
            finally:
                raw.EdsRelease(cam_list)

        cam_ref, desc = self._actor.call(_open_one)
        session = CameraSession(self._actor, cam_ref, desc, on_close=self._remove_session)
        self._sessions.append(session)
        return session

    def open_by_port(self, port: str) -> CameraSession:
        cameras = self.list_cameras()
        for cam in cameras:
            if cam.port == port:
                return self.open(cam.index)
        raise RefusalError(
            f"No Canon camera found on port '{port}'.",
            capability="camera_discovery",
            requested=port,
            allowed=[c.port for c in cameras],
        )

    def _remove_session(self, session: CameraSession) -> None:
        if session in self._sessions:
            self._sessions.remove(session)

    def close(self) -> None:
        for session in list(self._sessions):
            session.close()
        self._sessions.clear()
        if self._started:
            self._actor.close()
            self._started = False
        if self._loaded_sdk is not None:
            self._loaded_sdk.close_loader_handles()

    def __enter__(self) -> CameraManager:
        return self.start()

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        self.close()
        return False
