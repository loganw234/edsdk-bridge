"""Explicit, cross-platform native library loader for Canon EDSDK.

Never executes on import. Validates binary architecture before dlopen/LoadLibrary,
computes SHA-256 provenance of the loaded library, and binds all 58 EDSDK v13.21.10
C function signatures.
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import platform
import struct
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from edsdk_bridge.abi.functions import bind_library
from edsdk_bridge.errors import ArchitectureMismatchError, LibraryLoadError

ENV_EDSDK_PATH = "EDSDK_PATH"

_PE_MACHINE_NAMES: dict[int, tuple[str, int]] = {
    0x014C: ("x86", 32),
    0x8664: ("x86_64", 64),
    0xAA64: ("arm64", 64),
}

_ELF_MACHINE_NAMES: dict[int, tuple[str, int]] = {
    3: ("x86", 32),
    40: ("arm32", 32),
    62: ("x86_64", 64),
    183: ("arm64", 64),
}

_MACHO_CPU_NAMES: dict[int, tuple[str, int]] = {
    0x01000007: ("x86_64", 64),
    0x0100000C: ("arm64", 64),
    7: ("x86", 32),
}


def _normalize_host_arch(machine: str | None = None, bits: int | None = None) -> tuple[str, int]:
    b = bits if bits is not None else struct.calcsize("P") * 8
    m = (machine or platform.machine()).lower()
    if m in ("amd64", "x86_64", "x64"):
        return ("x86_64", b)
    if m in ("x86", "i386", "i686"):
        return ("x86", b)
    if m in ("arm64", "aarch64"):
        return ("arm64", b)
    if m.startswith("arm"):
        return ("arm32", b)
    return (m, b)


def inspect_binary_architectures(path: Path) -> tuple[str, tuple[tuple[str, int], ...]]:
    """Inspect PE / ELF / Mach-O headers to identify binary format and architectures.

    Returns (binary_format, ((arch_name, bits), ...)).
    Raises LibraryLoadError if the file cannot be read or is not a recognized native binary.
    """
    try:
        with path.open("rb") as f:
            head = f.read(4096)
    except OSError as exc:
        raise LibraryLoadError(
            f"Cannot read native EDSDK library at '{path}': {exc}",
            capability="native_library",
            requested=str(path),
        ) from exc

    if len(head) < 16:
        raise LibraryLoadError(
            f"File '{path}' is too small ({len(head)} bytes) to be a native library.",
            capability="native_library",
            requested=str(path),
        )

    # PE (Windows DLL)
    if head[:2] == b"MZ" and len(head) >= 0x40:
        pe_offset = struct.unpack_from("<I", head, 0x3C)[0]
        if pe_offset + 6 <= len(head) and head[pe_offset : pe_offset + 4] == b"PE\x00\x00":
            machine = struct.unpack_from("<H", head, pe_offset + 4)[0]
            info = _PE_MACHINE_NAMES.get(machine, (f"pe_0x{machine:04X}", 0))
            return ("PE", (info,))

    # ELF (Linux .so)
    if head[:4] == b"\x7fELF" and len(head) >= 20:
        ei_class = head[4]
        ei_data = head[5]
        endian = "<" if ei_data == 1 else ">"
        e_machine = struct.unpack_from(f"{endian}H", head, 18)[0]
        bits = 64 if ei_class == 2 else (32 if ei_class == 1 else 0)
        arch_name = _ELF_MACHINE_NAMES.get(e_machine, (f"elf_{e_machine}", bits))[0]
        return ("ELF", ((arch_name, bits),))

    # Mach-O (macOS .dylib / .framework binary)
    magic = struct.unpack_from(">I", head, 0)[0]
    if magic in (0xCAFEBABE, 0xCAFEBABF):  # Universal fat Mach-O
        nfat = struct.unpack_from(">I", head, 4)[0]
        arches: list[tuple[str, int]] = []
        stride = 20 if magic == 0xCAFEBABE else 32
        for i in range(min(nfat, 16)):
            off = 8 + i * stride
            if off + 4 <= len(head):
                cputype = struct.unpack_from(">I", head, off)[0]
                arches.append(_MACHO_CPU_NAMES.get(cputype, (f"macho_0x{cputype:08X}", 0)))
        return ("Mach-O-Fat", tuple(arches))
    if magic in (0xFEEDFACE, 0xFEEDFACF, 0xCEFAEDFE, 0xCFFAEDFE):
        endian = ">" if magic in (0xFEEDFACE, 0xFEEDFACF) else "<"
        cputype = struct.unpack_from(f"{endian}I", head, 4)[0]
        info = _MACHO_CPU_NAMES.get(cputype, (f"macho_0x{cputype:08X}", 0))
        return ("Mach-O", (info,))

    raise LibraryLoadError(
        f"File '{path}' is not a recognized PE, ELF, or Mach-O shared library.",
        capability="native_library",
        requested=str(path),
    )


def validate_binary_architecture(
    path: Path,
    *,
    host_machine: str | None = None,
    host_bits: int | None = None,
    platform_name: str | None = None,
) -> tuple[str, tuple[tuple[str, int], ...]]:
    """Verify binary format and CPU architecture match the current Python runtime."""
    plat = platform_name or sys.platform
    expected_fmt = (
        "PE" if plat == "win32" else ("Mach-O" if plat == "darwin" else "ELF")
    )
    fmt, arches = inspect_binary_architectures(path)
    if not fmt.startswith(expected_fmt):
        raise ArchitectureMismatchError(
            f"EDSDK binary '{path}' has format {fmt}, incompatible with platform '{plat}' "
            f"(expected {expected_fmt}).",
            capability="native_library_format",
            requested=fmt,
            allowed=[expected_fmt],
        )

    host_arch, bits = _normalize_host_arch(host_machine, host_bits)
    matched = any(a_name == host_arch and a_bits == bits for a_name, a_bits in arches)
    if not matched:
        raise ArchitectureMismatchError(
            f"EDSDK binary '{path}' targets {arches}, but Python runtime is {host_arch} ({bits}-bit).",
            capability="native_library_arch",
            requested=list(arches),
            allowed=[(host_arch, bits)],
        )
    return fmt, arches


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class LoadedEdSdk:
    """Loaded native Canon EDSDK library with provenance metadata."""

    raw: Any
    path: Path
    sha256: str
    binary_format: str
    architectures: tuple[tuple[str, int], ...]
    platform: str
    missing_symbols: tuple[str, ...]
    _dll_dir_handle: Any = None

    def close_loader_handles(self) -> None:
        if self._dll_dir_handle is not None:
            self._dll_dir_handle.close()
            self._dll_dir_handle = None

    def provenance(self) -> dict[str, Any]:
        return {
            "library_path": str(self.path),
            "library_sha256": self.sha256,
            "binary_format": self.binary_format,
            "architectures": [f"{a}/{b}-bit" for a, b in self.architectures],
            "platform": self.platform,
            "missing_symbols": list(self.missing_symbols),
        }


class EdSdkLoader:
    """Explicit loader for Canon's user-supplied EDSDK binary."""

    @staticmethod
    def resolve_path(path: str | Path | None = None) -> Path:
        raw = str(path) if path is not None else os.environ.get(ENV_EDSDK_PATH, "").strip()
        if not raw:
            raise LibraryLoadError(
                f"No Canon EDSDK library path supplied. Pass path=... or set {ENV_EDSDK_PATH} "
                "to your local EDSDK.dll (Windows), libEDSDK.so (Linux), or "
                "EDSDK.framework/EDSDK (macOS).",
                capability="native_library_path",
                details={"env_var": ENV_EDSDK_PATH},
            )
        p = Path(raw).expanduser()
        # Convenience: if user points at EDSDK.framework bundle directory on macOS
        if p.is_dir() and p.name.endswith(".framework") and (p / "EDSDK").is_file():
            p = p / "EDSDK"
        if not p.is_file():
            raise LibraryLoadError(
                f"Canon EDSDK library not found at '{p}'.",
                capability="native_library_path",
                requested=str(p),
            )
        return p.resolve()

    @classmethod
    def load(cls, path: str | Path | None = None) -> LoadedEdSdk:
        resolved = cls.resolve_path(path)
        fmt, arches = validate_binary_architecture(resolved)
        sha256 = _sha256_file(resolved)
        dll_dir_handle: Any = None

        try:
            if sys.platform == "win32":
                if hasattr(os, "add_dll_directory"):
                    dll_dir_handle = os.add_dll_directory(str(resolved.parent))
                raw_lib = ctypes.WinDLL(str(resolved))
            else:
                raw_lib = ctypes.CDLL(str(resolved))
        except OSError as exc:
            if dll_dir_handle is not None:
                dll_dir_handle.close()
            raise LibraryLoadError(
                f"Failed to load Canon EDSDK library '{resolved}': {exc}",
                capability="native_library_load",
                requested=str(resolved),
                details={"os_error": str(exc)},
            ) from exc

        missing = tuple(bind_library(raw_lib, sys.platform))
        return LoadedEdSdk(
            raw=raw_lib,
            path=resolved,
            sha256=sha256,
            binary_format=fmt,
            architectures=arches,
            platform=sys.platform,
            missing_symbols=missing,
            _dll_dir_handle=dll_dir_handle,
        )
