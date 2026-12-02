# edsdk-bridge

Unofficial, cross-platform Python bindings, capability-driven camera control bridge, CLI, AI-agent tool seam, zero-dependency browser studio, and optional IR/Astro RAW toolkit for Canon's EOS Digital SDK (EDSDK v13.21.10).

> **Licensing notice:** Canon EDSDK is proprietary software owned by Canon Inc. This repository contains **zero** Canon binaries, headers, or documentation. To talk to real hardware, register with the Canon Developer Programme, download the official EDSDK for your OS, and point `EDSDK_PATH` (or `EdSdkLoader.load(path=...)`) at your local `EDSDK.dll` / `libEDSDK.so` / `EDSDK.framework/EDSDK`.

## Browser Studio (`edsdk-bridge web`)

![edsdk-bridge Browser Studio connected to a live Canon EOS R10 with MJPEG Live View](docs/studio_screenshot.png)

*Zero-dependency browser studio running live over USB: MJPEG Live View with optional real-time IR false-color / astro-stretch filters, 1×/5×/10× zoom, live sharpness/HFR/histogram metrics, relative focus slider with A/B rack-focus markers, capability-driven exposure & white balance controls, single/bulb capture, EV bracketing, focus stacking, intervalometer, IR/Astro RAW prep & calibration, SD card browser, SSE events, and AI-agent `ToolRegistry` explorer.*

## Installation

```bash
# Core camera bridge + CLI + Browser Studio (zero third-party runtime dependencies)
pip install -e .

# With optional IR / full-spectrum RAW prep & 16-bit FITS astro tools
pip install -e ".[imaging]"

# Development & verification tools
pip install -e ".[dev,imaging]"
```

- **Core (`edsdk-bridge`)** has **zero third-party runtime dependencies** (Python 3.10+ stdlib only).
- **Optional `[imaging]`** adds `numpy`, `rawpy` (MIT wrapper / LGPL-2.1 or CDDL-1.0 LibRaw), `Pillow`, and `tifffile`. All imaging imports are lazy and raise a structured `RefusalError` with the exact `pip install` command if absent.

## Start here: one command answers "does it still hold?"

```bash
python tools/check.py                         # offline gates: IP hygiene, ruff, header parity (if local SDK present), unit suite
python tools/check.py --control               # permanent negative controls (proves every gate goes red on planted faults)
python tools/check.py --require-all           # fail if any stage (such as header_parity) is skipped
python tools/check.py --hardware --require-all  # include live read-only camera probe
python tools/check.py --list                  # show every stage, with * on what this invocation selects
```

There is no stage cache: every invocation runs fresh. Stages whose local prerequisites are absent skip **loudly by name with a reason** and fail under `--require-all`.

## Quick usage

```python
from edsdk_bridge import CameraManager, BracketPlan, generate_ev_brackets, run_bracket_sequence

with CameraManager.from_library() as mgr:  # reads EDSDK_PATH, or pass path=...
    with mgr.open(0) as cam:
        print(cam.snapshot())
        steps = generate_ev_brackets(cam, count=3, stops_step=1.0, vary="shutter_speed")
        result = run_bracket_sequence(cam, BracketPlan(steps=steps, download_dir="captures/hdr"))
```

```bash
# Launch the browser studio (Live View MJPEG, focus slider, exposure/WB, bracketing, focus stack, IR & Astro)
edsdk-bridge web --open                    # uses EDSDK_PATH (or pass --dll path/to/EDSDK.dll)
edsdk-bridge --fake-profile r100 web --open  # offline demo mode (no camera or DLL needed)

# Machine-readable CLI (use --fake-profile r10/r100/r8 offline, or --dll / EDSDK_PATH for real hardware)
edsdk-bridge --json list
edsdk-bridge --json inspect
edsdk-bridge --json capabilities
edsdk-bridge --json get
edsdk-bridge --json tools --read-only

# Offline IR / Full-Spectrum RAW prep & 16-bit FITS conversion (requires [imaging], no camera needed)
edsdk-bridge --json imaging-status
edsdk-bridge ir-prep IMG_0001.CR3 --out prepped_720nm.tif --preset 720nm_classic --format tiff16
edsdk-bridge raw-to-fits IMG_0001.CR3 --out light_0001.fits --frame-type LIGHT
```

## Hardware & OS Verification Matrix

| Body / Platform | Windows x64 (`EDSDK.dll`) | Linux x86_64 (`libEDSDK.so`) | macOS Apple Silicon (`EDSDK.framework`) |
| :--- | :--- | :--- | :--- |
| **Canon EOS R10** (`fw 1.4.0`) | Verified (probe, capture, Live View MJPEG, focus stack, reconnect, AF pulse) | Verified (`Ubuntu 24.04`, 25/25 GCC structs, 5-stage gate + controls, EVF + RAW+JPEG Host capture) | Verified (M2 Pro `macOS 26.6.2`, 25/25 ARM64 structs, 5-stage gate, EVF + RAW+JPEG Host capture) |
| **Canon EOS R100 (No-IR)** (`fw 1.1.0`) | Verified (probe, `.CR3` IR prep, 16-bit RGGB FITS, astro calibration, EVF histogram) | Supported (shared `libEDSDK.so` runtime verified on R10) | Supported (shared `EDSDK.framework` runtime verified on R10/R8) |
| **Canon EOS R8** (`fw 1.4.0`) | Verified (probe, `--mutate --shoot`, `f/2.8`–`f/32`, ISO `100`–`102400`, EVF zoom/histogram) | Supported (shared `libEDSDK.so` runtime verified on R10) | Verified discovery & `EdsOpenSession` (`0.2s` discovery; 25/25 ARM64 structs) |
| **Offline `FakeEdSdkLibrary` + CI** | Verified (CI) | Verified (CI + local Ubuntu 24.04) | Verified (CI + local M2 Pro) |

### Practical Hardware Notes (Measured Live)
- **Windows sibling DLL:** Keep `EdsImage.dll` in the same folder as `EDSDK.dll`; `EdSdkLoader` registers that directory automatically via `os.add_dll_directory()`.
- **Linux USB permissions:** Ensure your user has read/write access to the Canon USB device (e.g., `plugdev` group / udev rule for vendor `04a9`) and stop `gvfs-gphoto2-volume-monitor` if your desktop environment auto-mounts the camera. `CameraSession` uses `EdsCreateFileStream` (UTF-8) on both Linux and macOS (`libEDSDK.so` returns `0x22` on `EdsCreateFileStreamEx`).
- **macOS `ImageCaptureCore` / `ptpcamerad`:** Run from a logged-in GUI (`Aqua`) Terminal session rather than a headless SSH `Background` session so macOS `ptpcamerad` exposes USB PTP cameras. `EdSdkActor` automatically pumps `CFRunLoopGetMain()` on the main thread during SDK calls. Note that macOS `ptpcamerad` preflights all files on an inserted SD card during `EdsOpenSession` — using an empty/smaller card (or removing the card for Host-only capture) makes session open instantaneous (`<1s` vs. minutes on a 7,000+ file card).
- **Focus stacking in Continuous Drive Mode:** `FocusStackPlan(force_single_drive=True)` automatically switches `DriveMode` to Single Shooting (`0x0`) during the stack and restores the original mode in `finally`, preventing 2-frame bursts.
- **Live View AF pulse:** `DoEvfAf(ON)` is a latched hold in Canon firmware (especially in Servo AF); `CameraSession.autofocus()` pulses `ON` and always releases `OFF` in `finally`.
- **Relative Focus Slider:** Bodies such as the EOS R10 return `EDS_ERR_PROTECTION_VIOLATION` for `kEdsPropID_FocusPosition`; the studio honestly tracks relative `DriveLensEvf` step units with A/B rack-focus markers and resets to `0` after AF.

## Design principles

- **Header-verified ABI:** Constants, error codes, property IDs, structs, and all 58 standard EDSDK v13.21.10 C function signatures are checked mechanically against Canon's local official headers (`tools/gen_abi.py --check`) without committing Canon's files.
- **No import-time DLL loading:** `import edsdk_bridge` works on Windows, macOS, and Linux without `EDSDK.dll` installed. Native libraries load explicitly and refuse architecture mismatches by name.
- **Refusal over approximation:** Unsupported settings, missing optional extras, or unavailable capabilities are refused by name rather than silently falling back.
- **Hardware-free contract testing:** `FakeEdSdkLibrary` implements the EDSDK C ABI in pure Python with strict `EdsRetain`/`EdsRelease` leak detection and EOS R8 / R10 / R100 capability profiles.
- **Agent- and automation-ready by construction:** Structured JSON-serializable state, live capability snapshots, explicit refusal errors, `--json` CLI, declarative `ToolRegistry` (read-only by default, `allow_mutating=True` opt-in), and a transport-agnostic `CameraBackendProtocol` ready for a future CCAPI v1.4.0 backend.

## Status

See [PLAN.md](PLAN.md), [CHANGELOG.md](CHANGELOG.md), and [docs/VALIDATION.md](docs/VALIDATION.md) for the phased roadmap and dated verification runs.

## License

MIT ([LICENSE](LICENSE)) — applies to the bridge code in this repository only, not to Canon's EDSDK.
