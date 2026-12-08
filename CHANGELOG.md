# Changelog

All notable changes to `edsdk-bridge` are documented here.

## [Unreleased]

### Added
- **Pi Zero 2 W Thin Camera Node (`edsdk-bridge node`)**:
  - Optional Bearer token protection (`--token` / `EDSDK_NODE_TOKEN`, header or `?token=` query param via `hmac.compare_digest`), node telemetry (`GET /api/node/info` with CPU temperature, microSD free space, arch, uptime, active job), SHA-256 verified file pruning (`POST /api/captures/ack-delete`), `--auto-connect`, and pure-stdlib UDP LAN discovery beacon (`NodeBeaconBroadcaster` on port `48765`).
  - Converted single-camera Browser Studio UI assets and API URLs to relative paths so the full Studio UI works identically standalone and reverse-proxied under `/hub/node/<node_id>/`.
- **Multi-Camera Studio Hub (`edsdk-bridge hub`, `src/edsdk_bridge/remote/`)**:
  - Aggregates multiple remote Pi Zero 2 W nodes (via LAN UDP auto-discovery or explicit URLs/Tailscale) plus an optional embedded local USB camera (`--with-local`), without requiring Canon's EDSDK on the Hub machine.
  - Fleet Live View grid, per-node telemetry cards, transparent GET/POST/MJPEG/SSE reverse proxy to each node's full Studio UI (injecting Bearer tokens server-side), barrier-synchronized multi-camera shutter (`POST /hub/api/fleet/shoot`), SHA-256 verified pull-and-prune to Hub disk, and off-device `[imaging]` IR RAW prep on the Hub.
- **Pi Zero 2 W Turnkey Deployment Pack (`deploy/pi-zero/` & `docs/PI_ZERO_SETUP.md`)**:
  - `99-canon-edsdk.rules`, `edsdk-node.service` (`MemoryMax=256M`), idempotent `setup_pi_zero.sh`, `.gitattributes` enforcing Unix LF endings, and end-to-end headless flashing/OTG/Tailscale guide.
- **Multi-Camera Program Switcher & Cross-OS PC/Pi Streaming (`docs/MULTI_CAM_STREAMING.md`)**:
  - Added `pc_small` / `tft_and_pc_small` (`kEdsEvfOutputDevice_PC_Small = 0x08`) Live View output support, `?fps=` stream pacing (`1..30 fps`), and pure-stdlib JPEG SOF dimension + rolling FPS + OS telemetry in `GET /api/node/info`.
  - Added Hub Live Program Switcher (`POST /hub/api/program/select`, `GET /hub/api/program/status`, `GET /hub/api/program/frame`, and persistent hot-cutting `GET /hub/api/program/stream` for OBS Studio / OBS Virtual Camera) with Smart Bandwidth Mode (demoting standby nodes to `PC_Small` with automatic fallback) and optional Hub-side 1080p 16:9 scaling (`?width=1920&height=1080&fit=cover`).
  - Auto-connects local camera 0 cleanly when running `edsdk-bridge hub --with-local` alongside remote Windows/macOS/Linux PC and Pi Zero 2 W nodes.
- **Tests (`tests/test_remote_hub.py`)**: auth, `ack-delete` SHA-256 integrity refusal, loopback UDP discovery, 2-node Hub proxy + MJPEG stream + barrier sync shoot + SHA-256 pull + microSD prune, and Live Program Switcher + `PC_Small` standby demotion + optional 16:9 scaling.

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
