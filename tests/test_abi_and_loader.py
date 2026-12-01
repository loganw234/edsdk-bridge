"""ABI, cross-platform signature, APEX table, and native loader contract tests."""

from __future__ import annotations

import ctypes
import struct
from pathlib import Path

import pytest

from edsdk_bridge.abi import (
    ALL_CONSTANTS,
    ALL_ENUMS,
    ALL_STRUCTS,
    FUNCTION_MAP,
    FUNCTION_SPECS,
    EdSdkLoader,
    EdsErrorCode,
    PropertyID,
    error_name,
)
from edsdk_bridge.abi.enums import EdsAEMode, EdsFileCreateDisposition
from edsdk_bridge.abi.loader import inspect_binary_architectures, validate_binary_architecture
from edsdk_bridge.abi.structs import EdsDirectoryItemInfo, EdsFocusShiftSet, EdsPropertyDescEx
from edsdk_bridge.abi.tables import (
    decode_aperture,
    decode_iso,
    decode_shutter,
    encode_aperture,
    encode_iso,
    encode_shutter,
)
from edsdk_bridge.errors import ArchitectureMismatchError, LibraryLoadError, RefusalError


def test_edsdk_v13_21_10_abi_inventory_counts() -> None:
    assert len(FUNCTION_SPECS) == 58
    assert len(ALL_ENUMS) == 37
    assert len(ALL_STRUCTS) == 25
    assert len(ALL_CONSTANTS) == 198
    assert int(EdsErrorCode.EDS_ERR_OK) == 0
    assert error_name(0x00000081) == "EDS_ERR_DEVICE_BUSY"
    assert error_name(0xDEADBEEF) == "UNKNOWN_0xDEADBEEF"


def test_file_create_disposition_is_zero_based() -> None:
    # Guards against the off-by-one enum bug in legacy CanonBracketTool.
    assert int(EdsFileCreateDisposition.kEdsFileCreateDisposition_CreateNew) == 0
    assert int(EdsFileCreateDisposition.kEdsFileCreateDisposition_CreateAlways) == 1
    assert int(EdsFileCreateDisposition.kEdsFileCreateDisposition_OpenExisting) == 2
    assert int(EdsFileCreateDisposition.kEdsFileCreateDisposition_OpenAlways) == 3
    # Note: Canon's official header spells this "TruncateExsisting"
    assert int(EdsFileCreateDisposition.kEdsFileCreateDisposition_TruncateExsisting) == 4


def test_ae_mode_manual_is_3_and_program_is_0() -> None:
    assert int(EdsAEMode.kEdsAEMode_Program) == 0
    assert int(EdsAEMode.kEdsAEMode_Manual) == 3


def test_create_file_stream_ex_platform_argtypes() -> None:
    spec = FUNCTION_MAP["EdsCreateFileStreamEx"]
    assert spec.argtypes_for("win32")[0] is ctypes.c_wchar_p
    assert spec.argtypes_for("linux")[0] is ctypes.c_char_p
    assert spec.argtypes_for("darwin")[0] is ctypes.c_void_p


def test_set_frame_point_uses_c_bool_not_eds_bool() -> None:
    spec = FUNCTION_MAP["EdsSetFramePoint"]
    assert spec.argtypes[2] is ctypes.c_bool


def test_new_v13_21_10_focus_shift_properties_and_structs_present() -> None:
    assert hasattr(PropertyID, "FocusShiftSetting_FocusShiftFunction")
    assert hasattr(PropertyID, "FocusShiftSetting_FocusStackingFunction")
    assert ctypes.sizeof(EdsFocusShiftSet) == 32
    assert ctypes.sizeof(EdsPropertyDescEx) >= 2048 * 8
    assert ctypes.sizeof(EdsDirectoryItemInfo) >= 256


def test_apex_tables_roundtrip_and_refuse_unknown_values() -> None:
    assert encode_iso(100) == 0x48
    assert decode_iso(0x48) == "100"
    assert encode_iso("Auto") == 0x00
    assert encode_aperture(8) == 0x38
    assert encode_aperture("f/2.8") == 0x20
    assert decode_aperture(0x38) == "8.0"
    assert encode_shutter("1/125") == 0x70
    assert encode_shutter("bulb") == 0x0C
    assert decode_shutter(0x70) == "1/125"

    with pytest.raises(RefusalError) as exc_iso:
        encode_iso(137)
    assert exc_iso.value.capability == "iso"
    assert exc_iso.value.to_dict()["error_type"] == "refusal"

    with pytest.raises(RefusalError) as exc_av:
        encode_aperture(3.7)
    assert exc_av.value.capability == "aperture"

    with pytest.raises(RefusalError) as exc_tv:
        encode_shutter("1/137")
    assert exc_tv.value.capability == "shutter_speed"


def test_loader_refuses_missing_path_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EDSDK_PATH", raising=False)
    with pytest.raises(LibraryLoadError) as exc:
        EdSdkLoader.resolve_path(None)
    assert "EDSDK_PATH" in exc.value.message


def _make_synthetic_pe(path: Path, machine: int) -> None:
    buf = bytearray(0x100)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, 0x80)
    buf[0x80:0x84] = b"PE\x00\x00"
    struct.pack_into("<H", buf, 0x84, machine)
    path.write_bytes(bytes(buf))


def _make_synthetic_elf(path: Path, ei_class: int, e_machine: int) -> None:
    buf = bytearray(64)
    buf[0:4] = b"\x7fELF"
    buf[4] = ei_class  # 1=32-bit, 2=64-bit
    buf[5] = 1  # little-endian
    struct.pack_into("<H", buf, 18, e_machine)
    path.write_bytes(bytes(buf))


def _make_synthetic_macho_fat(path: Path, cpu_types: list[int]) -> None:
    buf = bytearray(8 + 20 * len(cpu_types))
    struct.pack_into(">II", buf, 0, 0xCAFEBABE, len(cpu_types))
    for i, ct in enumerate(cpu_types):
        struct.pack_into(">I", buf, 8 + i * 20, ct)
    path.write_bytes(bytes(buf))


def test_binary_architecture_inspection_and_mismatch_refusal(tmp_path: Path) -> None:
    pe_x64 = tmp_path / "EDSDK_x64.dll"
    pe_x86 = tmp_path / "EDSDK_x86.dll"
    elf_arm64 = tmp_path / "libEDSDK_arm64.so"
    macho_uni = tmp_path / "EDSDK_mac"

    _make_synthetic_pe(pe_x64, 0x8664)
    _make_synthetic_pe(pe_x86, 0x014C)
    _make_synthetic_elf(elf_arm64, ei_class=2, e_machine=183)
    _make_synthetic_macho_fat(macho_uni, [0x01000007, 0x0100000C])

    assert inspect_binary_architectures(pe_x64) == ("PE", (("x86_64", 64),))
    assert inspect_binary_architectures(pe_x86) == ("PE", (("x86", 32),))
    assert inspect_binary_architectures(elf_arm64) == ("ELF", (("arm64", 64),))
    assert inspect_binary_architectures(macho_uni) == ("Mach-O-Fat", (("x86_64", 64), ("arm64", 64)))

    # Matching combinations pass
    validate_binary_architecture(pe_x64, host_machine="AMD64", host_bits=64, platform_name="win32")
    validate_binary_architecture(elf_arm64, host_machine="aarch64", host_bits=64, platform_name="linux")
    validate_binary_architecture(macho_uni, host_machine="arm64", host_bits=64, platform_name="darwin")

    # 32-bit DLL in 64-bit Windows Python is refused by name
    with pytest.raises(ArchitectureMismatchError):
        validate_binary_architecture(pe_x86, host_machine="AMD64", host_bits=64, platform_name="win32")

    # Linux ELF on Windows is refused by name
    with pytest.raises(ArchitectureMismatchError):
        validate_binary_architecture(elf_arm64, host_machine="AMD64", host_bits=64, platform_name="win32")
