"""Phase 3 live native-DLL and hardware probe for edsdk-bridge.

Modes:
  Default (read-only): loads Canon's local native EDSDK library, verifies symbol
  binding and SDK init/teardown, discovers attached cameras, and captures a
  read-only capability snapshot (model, firmware, masked body ID, exposure,
  live PropertyDesc counts/ranges, native Focus Shift support, card file count).
  Never fires the shutter or mutates camera settings unless `--mutate` / `--shoot`
  are explicitly supplied.

Exit codes:
  0 = PASS
  1 = FAIL (error or contract violation)
  2 = SKIP (missing local native library, or 0 cameras attached without --allow-zero-cameras)
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import platform
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from edsdk_bridge import (  # noqa: E402
    CameraManager,
    EdSdkError,
    EdSdkLoader,
    EdsErrorCode,
    RefusalError,
)
from edsdk_bridge.abi.loader import ENV_EDSDK_PATH  # noqa: E402
from edsdk_bridge.abi.structs import ALL_STRUCTS  # noqa: E402


def discover_local_library(explicit: str | None = None) -> Path | None:
    if explicit:
        p = Path(explicit).expanduser()
        return p if p.exists() else None
    env_p = os.environ.get(ENV_EDSDK_PATH, "").strip()
    if env_p:
        p = Path(env_p).expanduser()
        return p if p.exists() else None

    edsdk_dir = REPO_ROOT / "EDSDK"
    candidates: list[Path] = []
    if sys.platform == "win32":
        candidates.append(edsdk_dir / "runtime_win64" / "EDSDK.dll")
        candidates.append(edsdk_dir / "EDSDK_64" / "Dll" / "EDSDK.dll")
    elif sys.platform == "darwin":
        candidates.append(edsdk_dir / "runtime_macos" / "EDSDK.framework" / "EDSDK")
        candidates.append(edsdk_dir / "EDSDK.framework" / "EDSDK")
    else:
        arch = platform.machine().lower()
        sub = "ARM64" if arch in ("aarch64", "arm64") else ("ARM32" if arch.startswith("arm") else "x86_64")
        candidates.append(edsdk_dir / f"runtime_linux_{sub}" / "libEDSDK.so")
        candidates.append(edsdk_dir / "Library" / sub / "libEDSDK.so")

    for c in candidates:
        if c.is_file():
            return c
    return None


def collect_struct_sizes() -> dict[str, int]:
    return {cls.__name__: ctypes.sizeof(cls) for cls in ALL_STRUCTS}


def _grab_evf_with_warmup(cam: Any, timeout_s: float = 3.0) -> Any:
    deadline = time.monotonic() + timeout_s
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            return cam.capture_evf_frame()
        except EdSdkError as exc:
            if exc.code in (
                int(EdsErrorCode.EDS_ERR_OBJECT_NOTREADY),
                int(EdsErrorCode.EDS_ERR_DEVICE_BUSY),
            ):
                last_err = exc
                time.sleep(0.15)
                continue
            raise
    if last_err is not None:
        raise last_err
    raise RuntimeError("EVF warmup timed out without frame")


def run_probe(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    lib_path = discover_local_library(args.dll)
    report: dict[str, Any] = {
        "host": {
            "platform": sys.platform,
            "machine": platform.machine(),
            "python": platform.python_version(),
        },
        "struct_sizes": collect_struct_sizes() if args.struct_sizes else None,
        "library": None,
        "cameras": [],
        "mutations": [],
    }

    if lib_path is None:
        report["status"] = "SKIP"
        report["reason"] = (
            f"no local Canon EDSDK library found (set {ENV_EDSDK_PATH}, pass --dll, "
            "or extract into ignored EDSDK/runtime_win64/)"
        )
        return 2, report

    loaded = EdSdkLoader.load(lib_path)
    report["library"] = loaded.provenance()

    with CameraManager(loaded_sdk=loaded, is_fake=False) as mgr:
        descriptors = mgr.list_cameras()
        if not descriptors:
            if args.allow_zero_cameras:
                report["status"] = "PASS"
                report["reason"] = "native EDSDK loaded, initialized, enumerated 0 cameras, and terminated cleanly"
                return 0, report
            report["status"] = "SKIP"
            report["reason"] = (
                "native EDSDK loaded and initialized cleanly, but 0 cameras detected "
                "(power on camera and ensure EOS Utility / EOS Webcam Utility are exited)"
            )
            return 2, report

        for desc in descriptors:
            with mgr.open(desc.index) as cam:
                # Give camera a brief beat after EdsOpenSession before querying descriptors
                mgr.actor.pump_events(0.15)
                snap = cam.snapshot()
                try:
                    card_files = cam.list_card_files()
                    snap["card_file_count"] = len(card_files)
                except EdSdkError as exc:
                    snap["card_file_count"] = None
                    snap["card_file_error"] = exc.to_dict()
                report["cameras"].append(snap)

                if args.mutate:
                    mut_log: dict[str, Any] = {"model": desc.model, "checks": {}}

                    # 1. UI lock + keep-alive
                    with cam.ui_lock():
                        cam.keep_alive()
                    mut_log["checks"]["ui_lock_and_keep_alive"] = "PASS"

                    # 2. Refusal check (never sends bad value to camera)
                    try:
                        cam.set_exposure(iso=137)
                        mut_log["checks"]["iso_refusal"] = "FAIL: accepted invalid ISO 137"
                    except RefusalError as exc:
                        mut_log["checks"]["iso_refusal"] = f"PASS: refused ({exc.capability})"

                    # 3. Live View EVF frame capture
                    with cam.live_view("pc"):
                        frame = _grab_evf_with_warmup(cam, timeout_s=4.0)
                        valid_jpeg = frame.jpeg_bytes.startswith(b"\xff\xd8") and frame.jpeg_bytes.endswith(b"\xff\xd9")
                        mut_log["checks"]["evf_frame"] = {
                            "valid_jpeg": valid_jpeg,
                            "size_bytes": frame.size_bytes,
                            "sha256_prefix": frame.sha256[:16],
                        }
                        if not valid_jpeg:
                            raise RuntimeError("EVF frame did not have valid JPEG SOI/EOI markers")

                    # 4. Exposure round-trip + restore (only if ISO is writable with >= 2 choices)
                    iso_cap = snap["capabilities"]["iso"]
                    orig_iso = iso_cap["current_display"]
                    allowed_isos = [v for v in iso_cap["allowed_display"] if v != "Auto" and not v.startswith("0x")]
                    if orig_iso in allowed_isos and len(allowed_isos) >= 2:
                        alt_iso = next(v for v in allowed_isos if v != orig_iso)
                        try:
                            applied = cam.set_exposure(iso=alt_iso, verify=True)
                            mut_log["checks"]["iso_roundtrip"] = f"PASS: {orig_iso} -> {applied.iso}"
                        finally:
                            cam.set_exposure(iso=orig_iso, verify=True)
                            mut_log["checks"]["iso_restored"] = orig_iso
                    else:
                        mut_log["checks"]["iso_roundtrip"] = (
                            f"SKIP: current ISO={orig_iso}, writable choices={len(allowed_isos)}"
                        )

                    # 5. Optional single host capture (--shoot)
                    if args.shoot:
                        out_dir = REPO_ROOT / ".scratch" / "hw_probe"
                        cap_res = cam.shoot(
                            save_to="host",
                            download_dir=out_dir,
                            mode="press_shutter_no_af",
                            timeout=20.0,
                        )
                        mut_log["checks"]["host_shoot"] = cap_res.to_dict()

                    report["mutations"].append(mut_log)

    report["status"] = "PASS"
    report["reason"] = f"verified {len(report['cameras'])} camera(s)"
    return 0, report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run native EDSDK library and live camera probe.")
    parser.add_argument("--dll", help="Path to local EDSDK.dll / libEDSDK.so / EDSDK.framework/EDSDK.")
    parser.add_argument(
        "--allow-zero-cameras",
        action="store_true",
        help="Pass when native EDSDK loads and initializes cleanly even if 0 cameras are attached.",
    )
    parser.add_argument(
        "--mutate",
        action="store_true",
        help="Opt-in controlled live checks (ui_lock, EVF frame, ISO set+restore). Never runs by default.",
    )
    parser.add_argument(
        "--shoot",
        action="store_true",
        help="Requires --mutate. Fires 1 test shot to .scratch/hw_probe/ via press_shutter_no_af.",
    )
    parser.add_argument("--struct-sizes", action="store_true", help="Include sizeof() for all 25 ABI structs.")
    parser.add_argument("--json", action="store_true", help="Print full JSON report.")
    args = parser.parse_args(argv)

    if args.shoot and not args.mutate:
        print("FAIL: --shoot requires --mutate", file=sys.stderr)
        return 1

    try:
        rc, report = run_probe(args)
    except Exception as exc:
        if args.json:
            print(json.dumps({"status": "FAIL", "error": str(exc)}, indent=2))
        else:
            print(f"hardware: FAIL ({type(exc).__name__}: {exc})", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report, indent=2))
        return rc

    lib = report.get("library")
    if lib:
        print(
            f"library: {lib['binary_format']} {lib['architectures']} "
            f"sha256={lib['library_sha256'][:16]} missing_symbols={len(lib['missing_symbols'])}"
        )
        if lib["missing_symbols"]:
            print(f"  missing: {lib['missing_symbols']}")

    if report.get("struct_sizes"):
        sizes = report["struct_sizes"]
        print(f"struct_sizes ({len(sizes)} structs): " + ", ".join(f"{k}={v}" for k, v in sizes.items()))

    for cam in report["cameras"]:
        info = cam["info"]
        exp = cam["exposure"]
        caps = cam["capabilities"]
        batt_disp = (
            f"{info['battery_level']}%"
            if info["battery_status"] == "battery"
            else info["battery_status"]
        )
        print(
            f"camera: {info['model']} fw={info['firmware']} body={info['body_id_masked']} "
            f"batt={batt_disp} shots={info['available_shots']} mode={info['ae_mode']} "
            f"exp=ISO {exp['iso']} f/{exp['aperture']} {exp['shutter_speed']} "
            f"descs=(iso:{len(caps['iso']['allowed_raw'])}, av:{len(caps['aperture']['allowed_raw'])}, "
            f"tv:{len(caps['shutter_speed']['allowed_raw'])}) "
            f"focus_shift={cam['focus_shift_supported']} card_files={cam.get('card_file_count')}"
        )

    for mut in report["mutations"]:
        print(f"mutations [{mut['model']}]: {json.dumps(mut['checks'])}")

    print(f"hardware: {report['status']} ({report['reason']})")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
