"""Structured, JSON-serializable exception hierarchy for edsdk-bridge.

HonestFramework §2: every operation returns either the exact right answer
or a refusal that names what is missing or unsupported.
"""

from __future__ import annotations

from typing import Any

from edsdk_bridge.abi.errors import error_name


class BridgeError(Exception):
    """Base exception for all edsdk-bridge errors with JSON provenance."""

    error_type: str = "bridge_error"

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details: dict[str, Any] = dict(details) if details else {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "error_type": self.error_type,
            "message": self.message,
            "details": self.details,
        }


class RefusalError(BridgeError):
    """Explicit refusal naming what could not be satisfied (never a silent fallback)."""

    error_type: str = "refusal"

    def __init__(
        self,
        reason: str,
        *,
        capability: str | None = None,
        requested: Any = None,
        allowed: list[Any] | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        payload: dict[str, Any] = dict(details) if details else {}
        if capability is not None:
            payload["capability"] = capability
        if requested is not None:
            payload["requested"] = requested
        if allowed is not None:
            payload["allowed"] = allowed
        super().__init__(reason, details=payload)
        self.capability = capability
        self.requested = requested
        self.allowed = allowed


class LibraryLoadError(RefusalError):
    """Refusal when Canon's native EDSDK library cannot be located or loaded."""

    error_type: str = "library_load_error"


class ArchitectureMismatchError(LibraryLoadError):
    """Refusal when the supplied native EDSDK binary does not match Python's architecture."""

    error_type: str = "architecture_mismatch"


class SessionStateError(RefusalError):
    """Refusal when an operation is requested in an invalid SDK or camera session state."""

    error_type: str = "session_state_error"


class UnsupportedCapabilityError(RefusalError):
    """Refusal when the attached camera or loaded SDK does not support a requested feature."""

    error_type: str = "unsupported_capability"


class EdSdkError(BridgeError):
    """Error returned by a Canon EDSDK C API call."""

    error_type: str = "edsdk_error"

    def __init__(
        self,
        code: int,
        operation: str = "",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.code = int(code)
        self.code_name = error_name(self.code)
        self.operation = operation
        prefix = f"{operation} failed: " if operation else "EDSDK error: "
        msg = f"{prefix}{self.code_name} (0x{self.code:08X})"
        payload = dict(details) if details else {}
        payload.update(
            {
                "code": self.code,
                "code_hex": f"0x{self.code:08X}",
                "code_name": self.code_name,
                "operation": operation,
            }
        )
        super().__init__(msg, details=payload)


def check_eds_error(code: int, operation: str = "") -> None:
    """Raise EdSdkError if code != EDS_ERR_OK."""
    if int(code) != 0:
        raise EdSdkError(int(code), operation)
