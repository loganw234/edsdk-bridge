"""Testing utilities and in-memory EDSDK contract emulator."""

from __future__ import annotations

from edsdk_bridge.testing.fake_sdk import (
    FakeCameraProfile,
    FakeEdSdkLibrary,
    make_r8_profile,
    make_r10_profile,
    make_r100_ir_mod_profile,
)

__all__ = [
    "FakeCameraProfile",
    "FakeEdSdkLibrary",
    "make_r8_profile",
    "make_r10_profile",
    "make_r100_ir_mod_profile",
]
