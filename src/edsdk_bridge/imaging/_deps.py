"""Lazy optional dependency loader for edsdk_bridge.imaging.

Core edsdk-bridge has zero third-party runtime dependencies. Imaging features
(IR RAW prep, false-color Live View, FITS export, astro calibration, focus scoring)
require the optional `[imaging]` extra and refuse loudly by name if missing.
"""

from __future__ import annotations

import importlib
import importlib.util
from typing import Any

from edsdk_bridge.errors import RefusalError

_EXTRA_HINT: dict[str, str] = {
    "numpy": 'pip install "edsdk-bridge[imaging]"',
    "rawpy": 'pip install "edsdk-bridge[imaging]"',
    "PIL": 'pip install "edsdk-bridge[imaging]"',
    "tifffile": 'pip install "edsdk-bridge[imaging]"',
    "scipy": 'pip install "edsdk-bridge[astro]"',
}


def imaging_status() -> dict[str, Any]:
    """Report installed status of every optional imaging/astro package without importing them."""
    pkgs = {
        "numpy": importlib.util.find_spec("numpy") is not None,
        "rawpy": importlib.util.find_spec("rawpy") is not None,
        "Pillow": importlib.util.find_spec("PIL") is not None,
        "tifffile": importlib.util.find_spec("tifffile") is not None,
        "scipy": importlib.util.find_spec("scipy") is not None,
    }
    imaging_ready = pkgs["numpy"] and pkgs["rawpy"] and pkgs["Pillow"] and pkgs["tifffile"]
    live_preview_ready = pkgs["numpy"] and pkgs["Pillow"]
    return {
        "packages": pkgs,
        "imaging_ready": imaging_ready,
        "live_preview_ready": live_preview_ready,
        "install_hint": 'pip install "edsdk-bridge[imaging]"',
    }


def require_module(module_name: str, *, display_name: str | None = None) -> Any:
    """Import an optional dependency lazily, or raise RefusalError with install instructions."""
    try:
        return importlib.import_module(module_name)
    except ImportError as exc:
        label = display_name or module_name
        hint = _EXTRA_HINT.get(module_name, 'pip install "edsdk-bridge[imaging]"')
        raise RefusalError(
            f"Optional dependency '{label}' is required for this imaging feature. "
            f"Install it with: {hint}",
            capability=f"optional_dependency:{label}",
            requested=label,
            details={"module": module_name, "install_hint": hint},
        ) from exc
