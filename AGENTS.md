# Working on edsdk-bridge

Short, and only things that are non-obvious AND have already cost time (or guard hard invariants).
The README says what this project is; this says what will bite you.

## Start here: one command answers "does it still hold?"

```bash
python tools/check.py                       # offline gates (~2-5s)
python tools/check.py --control             # permanent negative controls (~2-5s)
python tools/check.py --require-all         # fails if any stage skips (e.g., missing local Canon headers)
python tools/check.py --hardware --require-all  # includes live read-only camera probe
python tools/check.py --list                # prints every stage, with * on what this invocation runs
```

There is no stage cache; every invocation runs fresh. Any stage whose prerequisites are absent skips **loudly by name with a reason**; `--require-all` turns every skip into a failure.

## The authority

- **For the C ABI (`src/edsdk_bridge/abi/`):** Canon's official EDSDK v13.21.10 headers (`EDSDK.h`, `EDSDKTypes.h`, `EDSDKErrors.h`) inside the local, `.gitignore`d `EDSDK/` directory. `tools/gen_abi.py --check` parses those headers directly and refuses any numeric, enum, struct-field, or function-list drift.
- **Refusal is the only alternative to correctness:** Unsupported properties, out-of-range settings, architecture mismatches, and unsupported camera features must be refused **by name** with structured diagnostics — never approximated or silently fallen back.
- **IP boundary:** Canon's binaries, headers, PDFs, and archives (`EDSDK/`) must **never** be staged or committed. `ip_hygiene` in `tools/check.py` gates `git ls-files` and fails on any violation.

## Traps

1. **Cross-platform ABI differences in EDSDK v13.21.10 (`EDSDK.h` / `EDSDKTypes.h`, measured 2026-12-01):**
   - Windows uses `__stdcall` (`WinDLL` / `WINFUNCTYPE`); Linux and macOS use C calling convention (`CDLL` / `CFUNCTYPE`).
   - `EdsCreateFileStreamEx` takes `const WCHAR*` on Windows, `CFURLRef` on macOS, and `const EdsChar*` on Linux. Never bind it as `c_wchar_p` unconditionally.
   - Windows and Linux use `#pragma pack(push, 8)`. macOS has a `#if PRAGMA_STRUCT_ALIGN` `mac68k` guard in `EDSDKTypes.h` — struct sizes on macOS ARM64 remain **UNVERIFIED** until measured on the M2 MacBook Pro.
2. **Never pipe long builds or tests through `| grep | head` on this Windows desktop:** MSYS pipes can deadlock at zero CPU. Redirect to a file and read/grep the file instead.
3. **Never load `EDSDK.dll` / `libEDSDK.so` / `EDSDK.framework` at module import time:** It breaks cross-platform imports and offline testing. Always load explicitly through `EdSdkLoader`.
4. **Windows DLL resolution:** `EDSDK.dll` depends on sibling `EdsImage.dll` in the same directory; register its directory with `os.add_dll_directory()` before calling `ctypes.WinDLL`.
5. **EOS Utility / EOS Webcam Utility lock the camera:** If a live Windows camera probe returns `EDS_ERR_DEVICE_BUSY` or finds 0 cameras, exit Canon EOS Utility and EOS Webcam Utility completely before blaming the code.
6. **Hardware serials / personal info:** Mask camera serial numbers and owner/author strings in any saved logs or validation ledger entries.
7. **1/3-stop vs 1/2-stop APEX codes (measured on EOS R10 fw 1.4.0, 2026-12-01):** Canon uses different hex codes for `20"`, `10"`, `0.3"`, `1/6`, etc. depending on increment mode (`0x15`, `0x1D`, `0x45`, `0x4D` in 1/3-stop vs `0x14`, `0x1C`, `0x44`, `0x4C` in 1/2-stop). Always resolve candidates against live `EdsGetPropertyDesc` (`encode_shutter_candidates` / `encode_aperture_candidates`).
8. **RAW+JPEG dual transfer:** A single shutter actuation on a camera set to RAW+JPEG emits **two** `DirItemRequestTransfer` events (`.JPG` + `.CR3`). `CameraSession._finish_host_wait()` uses a 0.25s quiet settle window on real hardware so the second transfer is never cancelled prematurely.
9. **Continuous `DriveMode` + `PressShutterButton`, and `TakePicture` in Servo AF (measured on EOS R10, 2026-12-01):** In High-Speed Continuous (`DriveMode = 0x4`), `PressShutterButton` can fire a 2-frame burst per step; `run_focus_stack()` now switches `DriveMode -> 0x0` (Single Shooting) and restores the original mode in `finally`. Avoid `mode="take_picture"` on EOS R bodies in Live View + Servo AF (`AFMode = 0x1`) — it can stall waiting for AF and wedge USB PTP if force-killed; use `mode="press_shutter_no_af"` for focus stacks and brackets.
