# Changelog

All notable changes to `edsdk-bridge` are documented here.

## [1.0.0] - 2026-12-02

First stable cross-platform release, live hardware verified on Windows x64, macOS Apple Silicon (`arm64`), and Linux `x86_64` across Canon EOS R8, EOS R10, and EOS R100 (No-IR).

### Added
- **Header-verified EDSDK v13.21.10 C ABI** (`src/edsdk_bridge/abi/`): 58 standard functions, 136 error/mask constants, 198 property/command/event constants, 37 enums, 25 structs, and mechanical drift check (`tools/gen_abi.py --check`) against local Canon headers without committing proprietary files.
- **Explicit cross-platform loader (`EdSdkLoader`)**: zero import-time DLL loading, PE/ELF/Mach-O architecture mismatch refusal by name, Windows `os.add_dll_directory()` sibling DLL resolution (`EdsImage.dll`), and SHA-256 provenance.
- **Single-owner `EdSdkActor` & `CameraManager` / `CameraSession`**:
  - Win32 COM STA + `PeekMessageW`, macOS `CFRunLoop`, Linux `EdsGetEvent` event pumping.
  - Live `EdsGetPropertyDesc`/`EdsGetPropertyDescEx` capability discovery, refusal-by-name (`RefusalError`), readback verification, 1/3-stop + 1/2-stop APEX shutter decoding, AC power detection (`0xFFFFFFFF`).
  - Single/Bulb capture, Host dual RAW+JPEG transfer with duplicate filename protection, Live View EVF (`1×`/`5×`/`10×` zoom, 256-bin Y/R/G/B histogram, click-to-AF, `DoEvfAf` ON/OFF pulse, `DriveLensEvf`), White Balance / Kelvin control, EDSDK v13.21.10 Focus Shift properties, multi-volume card browser/download, and typed events.
- **Capture workflows** (`src/edsdk_bridge/workflows/`): EV bracketing with generator + preflight validator, lens-drive focus stacking with automatic Single Drive Mode guard (`force_single_drive=True`) and exact pulse reversal, and drift-compensated intervalometer with Bulb mode, step hooks, and `session_manifest.json`.
- **AI-agent seam & CLI** (`src/edsdk_bridge/agent/`, `src/edsdk_bridge/cli.py`): safe-by-default `ToolRegistry` (`allow_mutating=False` by default, 11 tools including WB) and `edsdk-bridge --json` CLI.
- **Zero-dependency Browser Studio (`edsdk-bridge web`)**: stdlib HTTP + MJPEG Live View + SSE event stream, relative focus slider with A/B rack-focus markers, live sharpness/HFR/histogram metrics, exposure/WB controls, capture gallery, bracketing/focus-stack/intervalometer job runner, SD card browser, and `ToolRegistry` inspector.
- **Optional `[imaging]` IR / Full-Spectrum & Astro Suite** (`src/edsdk_bridge/imaging/`):
  - Lazy optional extras (`numpy`, `rawpy`, `Pillow`, `tifffile`) refusing loudly with install hints if absent.
  - 6 IR/full-spectrum RAW presets (`590nm_goldie`, `665nm_false_color`, `720nm_classic`, `850nm_mono`, `full_spectrum_neutral`, `astro_halpha`), raw-domain linear Bayer WB, 16-bit TIFF/JPEG/PNG export, batch prep, and real-time MJPEG IR false-color / mono / astro-stretch Live View filters.
  - Pure-NumPy 16-bit FITS writer (`write_fits_16bit`, `raw_to_fits_16bit`), EVF focus scorer + `run_focus_sweep()`, histogram-guided `find_flat_exposure()`, and median Master Bias/Dark/Flat session calibration (`calibrate_astro_session`).
- **Verification & CI**: `FakeEdSdkLibrary` contract emulator with leak detection, 5-stage `tools/check.py` front door + 5 permanent negative controls, GitHub Actions CI across Windows/Linux/macOS (zero-dep core, `[imaging]` extra, and clean wheel/sdist install), and live hardware verification on **Windows x64** (**EOS R8**, **EOS R10**, **EOS R100 No-IR**), **macOS Apple Silicon (`arm64`, M2 Pro)** (25/25 `clang` ARM64 struct parity, 5-stage gate, EVF + RAW+JPEG Host capture on **EOS R10**, discovery/`EdsOpenSession` on **EOS R8**), and **Linux `x86_64` (`Ubuntu 24.04`)** (25/25 GCC struct parity, 5-stage gate + 5 controls, EVF + RAW+JPEG Host capture on **EOS R10**).

### Fixed
- Linux Host file transfers: use `EdsCreateFileStream` (UTF-8) on all POSIX platforms because Canon's Linux `libEDSDK.so` v13.21.10 returns `EDS_ERR_FILE_NOT_FOUND (0x22)` for `EdsCreateFileStreamEx`.
- macOS `ImageCaptureCore` / `ptpcamerad` USB camera discovery: pump `CFRunLoopGetMain()` when the main thread waits on `EdSdkActor`, poll briefly on `darwin` for async `ptpcamerad` startup, and allow longer `open()` timeouts for large SD card preflights.
- Typed NULL `ctypes` callback pointers (`EdsPropertyEventHandler(0)` / `EdsObjectEventHandler(0)` / `EdsStateEventHandler(0)`) during `CameraSession.close()` to prevent dangling callback thunks (`0xc000001d`) on disconnect/reconnect.
- Always release `DoEvfAf(EvfAf_OFF)` in `finally` after Live View AF pulse so Servo AF bodies do not latch `EDS_ERR_DEVICE_BUSY`.
- Bounded `CameraSession.close()` teardown timeout that never masks outer exceptions.
