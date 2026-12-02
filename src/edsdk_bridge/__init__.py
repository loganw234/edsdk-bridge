"""edsdk-bridge: cross-platform Python bindings and camera control bridge for Canon EDSDK."""

from __future__ import annotations

from edsdk_bridge.abi import EdSdkLoader, EdsErrorCode, LoadedEdSdk, PropertyID, error_name
from edsdk_bridge.agent import ToolRegistry, ToolSpec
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
from edsdk_bridge.imaging import imaging_status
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
)
from edsdk_bridge.runtime import EdSdkActor
from edsdk_bridge.workflows import (
    BracketPlan,
    BracketSequenceResult,
    BracketStep,
    FocusStackPlan,
    FocusStackResult,
    IntervalPlan,
    IntervalResult,
    generate_ev_brackets,
    run_bracket_sequence,
    run_focus_stack,
    run_intervalometer,
    validate_bracket_plan,
)

__version__ = "1.0.0"

__all__ = [
    "ArchitectureMismatchError",
    "BracketPlan",
    "BracketSequenceResult",
    "BracketStep",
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
    "EvfHistogram",
    "ExposureSettings",
    "FocusShiftConfig",
    "FocusStackPlan",
    "FocusStackResult",
    "IntervalPlan",
    "IntervalResult",
    "LibraryLoadError",
    "LiveViewFrame",
    "LoadedEdSdk",
    "PropertyCapability",
    "PropertyID",
    "RefusalError",
    "SessionStateError",
    "ToolRegistry",
    "ToolSpec",
    "UnsupportedCapabilityError",
    "VolumeFileEntry",
    "WhiteBalanceState",
    "__version__",
    "check_eds_error",
    "error_name",
    "generate_ev_brackets",
    "imaging_status",
    "run_bracket_sequence",
    "run_focus_stack",
    "run_intervalometer",
    "validate_bracket_plan",
]
