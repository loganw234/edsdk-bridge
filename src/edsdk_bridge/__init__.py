"""edsdk-bridge: cross-platform Python bindings and camera control bridge for Canon EDSDK."""

from __future__ import annotations

from edsdk_bridge.abi import EdSdkLoader, EdsErrorCode, LoadedEdSdk, PropertyID, error_name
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

__version__ = "0.1.0"

__all__ = [
    "ArchitectureMismatchError",
    "BridgeError",
    "EdSdkError",
    "EdSdkLoader",
    "EdsErrorCode",
    "LibraryLoadError",
    "LoadedEdSdk",
    "PropertyID",
    "RefusalError",
    "SessionStateError",
    "UnsupportedCapabilityError",
    "__version__",
    "check_eds_error",
    "error_name",
]
