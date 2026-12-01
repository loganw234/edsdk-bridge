"""edsdk-bridge: cross-platform Python bindings and camera control bridge for Canon EDSDK."""

from __future__ import annotations

from edsdk_bridge.abi import EdSdkLoader, EdsErrorCode, LoadedEdSdk, PropertyID, error_name
from edsdk_bridge.backend import CameraBackendProtocol, CameraSessionProtocol
from edsdk_bridge.camera import CameraManager, CameraSession
from edsdk_bridge.errors import (
    ArchitectureMismatchError,
    BridgeError,
    EdSdkError,
    LibraryLoadError,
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
    ExposureSettings,
    FocusShiftConfig,
    LiveViewFrame,
    PropertyCapability,
    VolumeFileEntry,
)
from edsdk_bridge.runtime import EdSdkActor

__version__ = "0.1.0"

__all__ = [
    "ArchitectureMismatchError",
    "BridgeError",
    "CameraBackendProtocol",
    "CameraDescriptor",
    "CameraEvent",
    "CameraInfo",
    "CameraManager",
    "CameraSession",
    "CameraSessionProtocol",
    "CaptureResult",
    "DownloadedFile",
    "EdSdkActor",
    "EdSdkError",
    "EdSdkLoader",
    "EdsErrorCode",
    "ExposureSettings",
    "FocusShiftConfig",
    "LibraryLoadError",
    "LiveViewFrame",
    "LoadedEdSdk",
    "PropertyCapability",
    "PropertyID",
    "RefusalError",
    "SessionStateError",
    "UnsupportedCapabilityError",
    "VolumeFileEntry",
    "__version__",
    "check_eds_error",
    "error_name",
]
