# edsdk-bridge Plan of Record

## Goal

Build a clean, cross-platform (Windows, macOS Apple Silicon, Linux x86_64/ARM64/ARM32), unofficial Python library and toolkit for Canon cameras using Canon EDSDK v13.21.10 — verified mechanically against Canon's local headers without committing Canon's proprietary files, testable offline via a faithful in-memory fake library, and cleanly structured for both human developers and AI agent/CLI integration.

## Architectural Decision: EDSDK First, CCAPI v1.4.0 as a Later Backend (Not Parallel)

Inspected `EDSDK_v13.21.10_{Windows,Linux}.zip` and Canon CCAPI v1.4.0 specifications (2026-12-01):

- **All three target bodies (EOS R8, EOS R10, EOS R100) support both EDSDK (USB) and CCAPI v1.4.0 (2.4 GHz Wi-Fi).**
- **However, the two transports are NOT 1:1 beneath the high-level camera model:**
  - EDSDK is a USB C ABI with opaque refcounted handles, hex APEX property codes, `EdsGetPropertyDesc`, Windows COM-STA / macOS CFRunLoop / Linux `EdsGetEvent` callbacks, and direct Host RAW transfer (`EdsSaveTo.Host`).
  - CCAPI is an HTTP/HTTPS REST API with JSON string values (`"1/125"`, `"f8.0"`), `/ccapi` version discovery, Digest auth / self-signed TLS, HTTP long-polling (`/event/polling`), and SD-card-first content downloads.
- **Decision:** Build EDSDK end-to-end first while designing the high-level `CameraBackend` protocol and normalized value/capability/event types to be transport-agnostic from day one. Once EDSDK is hardware-verified on R8, R10, and R100, add `edsdk_bridge.ccapi` as an isolated Phase 5 backend with its own fake HTTP test server.

## Phases

- **Phase 0 — Foundation & Gates:** Git repo, `.gitignore`, `pyproject.toml`, `AGENTS.md`, `docs/VALIDATION.md`, and `tools/check.py` front door (`ip_hygiene`, `ruff`, `header_parity`, `unit`, `--control`, `--list`, `--require-all`).
- **Phase 1 — Full EDSDK v13.21.10 ABI, Cross-Platform Loader & Fake Library:**
  - Complete `src/edsdk_bridge/abi/` covering all 55 standard C functions, 150 `kEdsPropID_*` constants, 130 `EDS_ERR_*` codes, 15 camera commands, 4 status commands, 26 structs, and 37 enums.
  - `tools/check_headers.py` verifying 100% parity against local `EDSDK_v13.21.10_Windows.zip` headers (skipping loudly when absent, failing under `--require-all`).
  - `EdSdkLoader` (explicit load, Windows/Linux/macOS calling conventions & library discovery, PE/ELF/Mach-O architecture mismatch refusal by name).
  - `FakeEdSdkLibrary` in-memory C-ABI emulator with balanced `EdsRetain`/`EdsRelease` leak detection and EOS R8 / R10 / R100 profiles + unit suite + permanent negative controls.
- **Phase 2 — Cross-Platform Runtime Actor & High-Level Camera API:**
  - Dedicated SDK actor thread (Windows COM STA + Win32 message pump, macOS CFRunLoop, Linux `EdsGetEvent`), RAII handle guards, callback pinning.
  - Transport-agnostic `CameraBackend` protocol, `CameraManager`, `CameraSession`, `EdsGetPropertyDesc`/`EdsGetPropertyDescEx` capability discovery, refusal-by-name (`RefusalError`), `PressShutterButton`/`TakePicture`/Bulb, EVF live view + zoom + AF point, `DriveLensEvf` + Focus Position Memory, v13.21.10 native Focus Shift/Stacking properties, multi-volume downloads with `EdsDownloadCancel`, and typed events.
- **Phase 3 — Hardware Bring-Up (EOS R8, R10, R100 across Windows, Linux, M2 macOS):**
  - Read-only probe suite first, then controlled capture/EVF/focus tests, plus macOS ARM64 struct-size verification on the M2 MacBook Pro. Record real per-body capability matrices in `docs/VALIDATION.md`.
- **Phase 4 — Workflows, `--json` CLI, Browser Studio & Optional `[imaging]` IR/Astro Suite:**
  - `edsdk-bridge` CLI (`--json` output, provenance fields, offline `ir-prep` / `raw-to-fits`), declarative `ToolRegistry` (`list_tools()` / `dispatch()`), reusable capture workflows (exposure bracketing, focus stacking, Bulb/normal intervalometer with step hooks & manifests), zero-dependency browser studio (`edsdk-bridge web`), and lazy optional `[imaging]` IR/full-spectrum RAW prep + pure-NumPy 16-bit FITS/astro calibration.
- **Phase 5 — Post-`v1.0.0` Extensions:**
  - Canon CCAPI v1.4.0 backend implementing `CameraBackendProtocol`; optional RAW Develop extension; migrating `CanonBracketTool` onto `edsdk-bridge`.
