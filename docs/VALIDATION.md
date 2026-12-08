# Validation Ledger

Append-only, dated record of verification runs, measurements, and failures.
Never edit historical entries to agree with a later belief; append a new dated entry instead.
Keep camera serial numbers and owner/author metadata masked.

---

## 2026-12-01 — Phase 0 + Phase 1 Bring-Up (Offline ABI, Loader, FakeEdSdkLibrary, Gates)

- **Host:** Windows x64 (`Python 3.12.15`, `pytest 9.1.1`, `ruff 0.11.9`)
- **Local header authority:** `zip:EDSDK_v13.21.10_Windows.zip` (`.gitignore`d under `EDSDK/`; verified byte-identical after line-ending normalization to `EDSDK_v13.21.10_Linux.zip` for `EDSDK.h`, `EDSDKTypes.h`, `EDSDKErrors.h`)

### Commands and Measured Output

```bash
python -u tools/check.py --require-all
```
- `[PASS] ip_hygiene`: 29 candidate files checked, 0 violations (`EDSDK/` confirmed ignored via `git status --ignored -s`).
- `[PASS] ruff`: All checks passed.
- `[PASS] header_parity`: `zip:EDSDK_v13.21.10_Windows.zip -> 58 funcs, 136 errors, 198 constants, 37 enums, 25 structs` (exact byte-for-byte match against `src/edsdk_bridge/abi/`).
- `[PASS] unit`: `18 passed in 1.51s`.
- `VERDICT: PASS (4 passed, 0 skipped, 0 failed)`, `rc=0`.

```bash
python -u tools/check.py --control
```
- `control [ip_hygiene]`: PASS (planted `EDSDK.dll` + `EDSDK/Header/EDSDK.h` -> 4 violations).
- `control [ruff]`: PASS (planted unused import -> exit non-zero).
- `control [unit_count_guard]`: PASS (0-test output yields count=0 and is refused).
- `control [unit_pytest]`: PASS (planted `assert 1 == 2` -> exit non-zero).
- `control [header_parity]`: PASS (planted 1-bit `EDS_ERR_DEVICE_BUSY` drift detected).
- `CONTROLS VERDICT: PASS (5 negative controls verified red on planted faults)`, `rc=0`.

### Defects Caught by the Gates During Bring-Up (Fixed)

1. **Header parity caught a human spelling assumption (`EdsFileCreateDisposition`):** Canon's official `EDSDKTypes.h` spells value `4` as `kEdsFileCreateDisposition_TruncateExsisting` (and starts `CreateNew` at `0`, unlike legacy `CanonBracketTool`'s off-by-one `1`-based enum). Fixed test and `FakeEdSdkLibrary` to match the header-generated enum.
2. **Vacuous-pass count guard caught pytest `-qq` suppression:** Passing `-q` in both `pyproject.toml` (`addopts = "-q"`) and `tools/check.py` combined into `-qq`, hiding pytest's `18 passed` summary line. Our 0-test guard refused the run immediately. Fixed by invoking `pytest -o addopts= -q` in `tools/check.py`.
3. **Vacuous `ip_hygiene` on 0 tracked files:** Initial run before `git add` checked 0 files and passed; updated `tools/ip_hygiene.py` to include `git ls-files --others --exclude-standard` and refuse `checked == 0`.

### Stated Limits / Not Yet Verified

- No live camera hardware (`EOS R8`, `EOS R10`, `EOS R100`) tested yet (scheduled for Phase 3).
- Real `EDSDK.dll` / `libEDSDK.so` / `EDSDK.framework/EDSDK` dynamic loading not yet executed (Phase 2/3).
- macOS ARM64 struct packing (`#if PRAGMA_STRUCT_ALIGN` in `EDSDKTypes.h`) is **UNVERIFIED** until measured on the M2 MacBook Pro.

---

## 2026-12-01 — Phase 2: Cross-Platform Runtime Actor, Backend Protocol, CameraManager & CameraSession

- **Host:** Windows x64 (`Python 3.12.15`, `pytest 9.1.1`, `ruff 0.11.9`)
- **Added:**
  - `src/edsdk_bridge/runtime/` (`os_pump.py`, `actor.py`): dedicated single-owner SDK worker thread with Win32 COM-STA (`CoInitializeEx`/`PeekMessageW`/`CoUninitialize`), macOS `CFRunLoopRunInMode`, Linux `EdsGetEvent` polling, callback pinning, and serialized multi-threaded dispatch.
  - `src/edsdk_bridge/models.py` & `src/edsdk_bridge/backend.py`: transport-agnostic JSON-serializable models (with default hardware serial/body-ID masking) and `CameraBackendProtocol` / `CameraSessionProtocol` (ready for Phase 5 CCAPI v1.4.0).
  - `src/edsdk_bridge/camera/` (`manager.py`, `session.py`): multi-camera discovery & sessions, live `PropertyDesc`/`PropertyDescEx` capability validation & readback verification (refusal-by-name on mismatch), `ui_lock()`, `keep_alive()`, `PressShutterButton`/`TakePicture`/Bulb capture with `EdsDownloadCancel` on failure and SHA-256 provenance, Live View EVF frame capture, multi-step `DriveLensEvf` with EVF prerequisite refusal, `EdsSetFramePoint`, EDSDK v13.21.10 native Focus Shift/Stacking config with `UnsupportedCapabilityError` on unsupported bodies (R100), multi-volume card browsing/downloading, typed event subscriptions, and full JSON `snapshot()`.

### Commands and Measured Output

```bash
python -u tools/check.py --require-all
```
- `[PASS] ip_hygiene`: 39 candidate files checked, 0 violations.
- `[PASS] ruff`: All checks passed.
- `[PASS] header_parity`: `zip:EDSDK_v13.21.10_Windows.zip -> 58 funcs, 136 errors, 198 constants, 37 enums, 25 structs`.
- `[PASS] unit`: `29 passed in 1.81s` (includes 8-thread concurrency test, Win32 COM-STA lifecycle test on Windows, balanced `EdsRetain`/`EdsRelease` zero-leak assertions across all camera tests, readback mismatch negative control, download-cancel fault injection, and R8 vs R100 Focus Shift refusal).
- `VERDICT: PASS (4 passed, 0 skipped, 0 failed)`, `rc=0`.

```bash
python -u tools/check.py --control
```
- `CONTROLS VERDICT: PASS (5 negative controls verified red on planted faults)`, `rc=0`.

### Stated Limits / Not Yet Verified

- Real `EDSDK.dll` / `libEDSDK.so` / `EDSDK.framework/EDSDK` loading and live EOS R8 / R10 / R100 hardware bring-up are scheduled for Phase 3.
- `MacOsRunLoopPump` and macOS ARM64 struct packing remain **UNVERIFIED** until tested on the M2 MacBook Pro.

---

## 2026-12-01 — Phase 3: Live Windows x64 Bring-Up on Canon EOS R10 (fw 1.4.0)

- **Host:** Windows x64 (`Python 3.12.15`, `pytest 9.1.1`, `ruff 0.11.9`)
- **Native library:** Local ignored `EDSDK/runtime_win64/EDSDK.dll` (v13.21.10, `PE x86_64/64-bit`, `sha256=2504ecdad15dbd4c...`, **58/58 symbols bound, 0 missing**) + sibling `EdsImage.dll` (`sha256=714a226306bdcda3...`).
- **Camera:** `Canon EOS R10`, firmware `1.4.0`, masked body ID `***1731`, power `ac` (`0xFFFFFFFF`), mode `Manual` (physical dial — `AEMode` read-only).

### Commands and Measured Output

1. **Real-DLL offline load + Windows x64 struct sizes (camera powered off):**
   ```bash
   python -u tools/hardware_probe.py --allow-zero-cameras --struct-sizes
   ```
   - `library: PE ['x86_64/64-bit'] sha256=2504ecdad15dbd4c missing_symbols=0`
   - 25 struct sizes on Windows x64 (`_pack_=8`): `EdsPoint=8, EdsSize=8, EdsRect=16, EdsRational=8, EdsTime=28, EdsGpsMetaData=88, EdsDeviceInfo=520, EdsVolumeInfo=280, EdsDirectoryItemInfo=288, EdsImageInfo=40, EdsSaveImageSetting=24, EdsPropertyDesc=524, EdsPropertyDescEx=16400, EdsPictureStyleDesc=32, EdsFocusPoint=32, EdsFocusInfo=33720, EdsUsersetData=44, EdsCapacity=12, EdsFramePoint=8, EdsCameraPos=16, EdsFocusShiftSet=32, EdsManualWBData=48, EdsApertureLockSetting=8, EdsMovieFileNoSet=4, EdsIStream=48`.
   - `hardware: PASS (native EDSDK loaded, initialized, enumerated 0 cameras, and terminated cleanly)`, `rc=0`.

2. **Live controlled mutating + capture probe on Canon EOS R10:**
   ```bash
   python -u tools/hardware_probe.py --mutate --shoot
   ```
   - `ui_lock_and_keep_alive`: `PASS`
   - `iso_refusal`: `PASS: refused (iso)` (invalid ISO 137 refused before hitting camera)
   - `evf_frame`: `valid_jpeg=true`, `120,098 bytes`, `sha256=0cf70daedae2fc92...`
   - `iso_roundtrip`: `PASS: 1600 -> 100` (with `verify=True` readback), restored to `1600`
   - `host_shoot` (`press_shutter_no_af`, `save_to="host"`): downloaded RAW+JPEG pair cleanly to `.scratch/hw_probe/`:
     - `IMG_0001.JPG` (`4,658,385 bytes`, `sha256=48a4c9ed5c87710e...`)
     - `IMG_0001.CR3` (`13,486,938 bytes`, `sha256=ebf26c5a6e00a475...`)
   - `mutate_rc=0`.

3. **Full 5-stage gate (`--hardware --require-all`) + shutter decoding verification:**
   ```bash
   python -u tools/check.py --hardware --require-all
   ```
   - `[PASS] ip_hygiene`: 40 candidate files checked, 0 violations
   - `[PASS] ruff`: All checks passed
   - `[PASS] header_parity`: 58 funcs, 136 errors, 198 constants, 37 enums, 25 structs
   - `[PASS] unit`: `30 passed in 0.69s`
   - `[PASS] hardware`: `Canon EOS R10 fw=1.4.0 body=***1731 batt=ac ... descs=(iso:27, av:15, tv:56) focus_shift=False card_files=1380`
   - `VERDICT: PASS (5 passed, 0 skipped, 0 failed)`, `rc=0`.
   - All 56 R10 shutter speed codes decoded with `0` unmapped `0x..` codes (`tv_count: 56 unmapped: []`).

### Real Hardware Findings Fixed in This Pass

1. **1/3-stop vs 1/2-stop APEX shutter codes:** Live EOS R10 returned `0x15` (`20"`), `0x1D` (`10"`), `0x45` (`0.3"`), `0x4D` (`1/6`). Added candidate-tuple encoding (`encode_shutter_candidates` / `encode_aperture_candidates`) resolved against live `PropertyDesc`.
2. **AC battery sentinel (`0xFFFFFFFF`):** Decoded `EdsBatteryLevel2.kEdsBatteryLevel2_AC` and `Unknown` cleanly into `battery_status="ac"|"unknown"|"battery"` with `battery_level=None` on AC/Unknown.
3. **RAW+JPEG dual transfer:** Added quiet settle window (`transfer_settle_s=0.25` on real hardware) to `CameraSession._finish_host_wait()` so both `.JPG` and `.CR3` transfers complete cleanly on a single shutter press.
4. **R10 capability truth:** Updated `FakeEdSdkLibrary`'s `make_r10_profile()` to match measured R10 fw `1.4.0` (`focus_shift=False`, max shutter `1/16000`).

### Stated Limits / Remaining Hardware Matrix

- **EOS R8** and **EOS R100 (No IR)** live probes not yet run.
- **Linux (`libEDSDK.so`)** and **macOS Apple Silicon (`EDSDK.framework/EDSDK` + `MacOsRunLoopPump` + ARM64 struct sizes)** remain **UNVERIFIED** until run on those hosts.

---

## 2026-12-01 — Phase 4: Workflows, AI-Agent ToolRegistry Seam & `--json` CLI

- **Host:** Windows x64 (`Python 3.12.15`, `pytest 9.1.1`, `ruff 0.11.9`) + live `Canon EOS R10` (fw `1.4.0`)
- **Added:**
  - `src/edsdk_bridge/workflows/` (`bracketing.py`, `focus_stack.py`, `intervalometer.py`): live `PropertyDesc` bracket preflight validation, APEX-exact EV bracket generator, provenance manifest (`capture_manifest.json`), EVF-managed focus stack with exact pulse reversal, and drift-compensated intervalometer with keep-alive and cooperative cancellation.
  - `src/edsdk_bridge/agent/` (`registry.py`): declarative `ToolSpec` + `ToolRegistry` (`list_tools()`, `dispatch(..., allow_mutating=False)` safe-by-default hardware mutation guard).
  - `src/edsdk_bridge/cli.py`: `edsdk-bridge` CLI (`list`, `inspect`, `capabilities`, `get`, `set`, `shoot`, `evf-frame`, `card-list`, `tools`) with `--json` and `--fake-profile`.
  - Tests: `tests/test_workflows.py`, `tests/test_agent_and_cli.py`.

### Commands and Measured Output

```bash
python -u tools/check.py --hardware --require-all
```
- `[PASS] ip_hygiene`: 49 candidate files checked, 0 violations
- `[PASS] ruff`: All checks passed
- `[PASS] header_parity`: 58 funcs, 136 errors, 198 constants, 37 enums, 25 structs
- `[PASS] unit`: `36 passed in 1.61s`
- `[PASS] hardware`: `Canon EOS R10 fw=1.4.0 body=***1731 batt=ac ... descs=(iso:27, av:15, tv:56) focus_shift=False card_files=1380`
- `VERDICT: PASS (5 passed, 0 skipped, 0 failed)`, `rc=0`.

```bash
python -u tools/check.py --control
```
- `CONTROLS VERDICT: PASS (5 negative controls verified red on planted faults)`, `rc=0`.

```bash
python -m edsdk_bridge.cli --dll EDSDK/runtime_win64/EDSDK.dll --json get
```
- Returned `{"ok": true, "exposure": {"iso": "1600", "aperture": "4.5", "shutter_speed": "1/100", "ae_mode": "Manual", ...}}`, `rc=0`.

---

## 2026-12-01 — Live EOS R10 Focus Stack Verification (Angled Blue Ruler)

- **Camera / Lens:** `Canon EOS R10` (fw `1.4.0`, `***1731`) + `RF-S18-45mm F4.5-6.3 IS STM`, `ISO 1600`, `f/4.5`, `1/100`, `Manual`, initial `DriveMode=0x4` (High-Speed Continuous), `AFMode=0x1` (Servo AF).
- **Capabilities measured:** `DriveMode` `PropertyDesc = [0x0, 0x12, 0x4, 0x5, 0x10, 0x11, 0x7]`; `FocusPosition` (`0x0100046E`) returned `EDS_ERR_PROTECTION_VIOLATION (0x00000009)` (unsupported on R10).

### Findings & Fixes Verified Live

1. **Run 1 (`direction="far"`, 5 steps × 3 pulses speed 2, `DriveMode=0x4`):**
   - Completed 5/5 steps + 12-pulse reverse reset + `post_reset/IMG_0007.JPG`, but Step 2 fired a 2-frame burst (`IMG_0002` + `IMG_0003`) due to Continuous Drive Mode (`0x4`).
   - Visual inspection of `IMG_0001.JPG` / `IMG_0004.JPG` / `IMG_0006.JPG` vs `post_reset/IMG_0007.JPG` showed Run 1 started focused past the ruler (`far` moved toward infinity), while the 12-pulse `near` reset pulled focus onto the ruler.
2. **Stalled `TakePicture` in Live View + Servo AF:**
   - Switching to `mode="take_picture"` stalled waiting for AF in Servo AF; cancelling mid-command wedged USB PTP (`EDS_ERR_DEVICE_BUSY`) until power-cycle.
   - Fixed `CameraSession.close()` / `__exit__` to use a bounded 5.0s teardown timeout and never mask an outer exception.
3. **Run 2 after power-cycle (`direction="near"`, 5 steps × 4 pulses speed 2, `DriveMode 0x4 -> 0x0 -> 0x4`, `mode="press_shutter_no_af"`):**
   - Captured exactly **1 RAW+JPEG pair per step** (`IMG_0001`..`IMG_0005`, 10 files) + exact 16-pulse reverse reset + `post_reset/IMG_0006.{JPG,CR3}` + clean `DriveMode -> 0x4` restore.
   - Visual inspection confirmed the sharp plane of focus stepped progressively closer across the angled blue ruler (`IMG_0001.JPG` -> `IMG_0003.JPG` -> `IMG_0005.JPG`) and returned to the starting focus plane in `post_reset/IMG_0006.JPG`.
   - Folded automatic `DriveMode -> 0x0` (with `finally` restore) into `FocusStackPlan(force_single_drive=True)` and added duplicate Host filename protection (`_unique_dest_path`) in `CameraSession`.


---

## 2026-12-01 — Zero-Dependency Browser Studio (`edsdk-bridge web`)

- **Scope added:**
  - `src/edsdk_bridge/web/` (`server.py`, `static/{index.html,styles.css,app.js}`): zero-dependency stdlib `ThreadingHTTPServer` studio exposing JSON REST `/api/*`, MJPEG Live View (`/api/liveview/stream`), single-frame EVF (`/api/liveview/frame`), SSE camera event stream (`/api/events`), click-to-AF, manual focus jog, capability-driven exposure controls, single/bulb capture with gallery preview + path-traversal guards, background job runner for EV bracketing / focus stacking / intervalometer with cancel, SD card browser + download, and `ToolRegistry` explorer.
  - `src/edsdk_bridge/cli.py`: added `web` subcommand (`--host`, `--port`, `--capture-dir`, `--open`).
  - `tests/test_web_server.py`: end-to-end HTTP, MJPEG, workflow job, path-traversal refusal, and zero-handle-leak verification against `FakeEdSdkLibrary`.

### Commands and Measured Output

```bash
python -u tools/check.py --hardware --require-all
```
- `[PASS] ip_hygiene`: 55 candidate files checked, 0 violations
- `[PASS] ruff`: All checks passed
- `[PASS] header_parity`: `zip:EDSDK_v13.21.10_Windows.zip -> 58 funcs, 136 errors, 198 constants, 37 enums, 25 structs`
- `[PASS] unit`: `38 passed in 2.66s`
- `[PASS] hardware`: `Canon EOS R10 fw=1.4.0 body=***1731 batt=ac shots=151762 mode=Manual exp=ISO 1600 f/4.5 1/100 descs=(iso:27, av:15, tv:56) focus_shift=False card_files=1380`
- `VERDICT: PASS (5 passed, 0 skipped, 0 failed)`, `rc=0`.

```bash
node --check src/edsdk_bridge/web/static/app.js
```
- `node_check_rc=0`.

```bash
python -u tools/check.py --control
```
- `CONTROLS VERDICT: PASS (5 negative controls verified red on planted faults)`, `rc=0`.

### Live EOS R10 HTTP + MJPEG Smoke Test
- Started `create_web_server(manager, host="127.0.0.1", port=0)` backed by `EDSDK/runtime_win64/EDSDK.dll` on live `Canon EOS R10 fw=1.4.0 body=***1731`:
  - `GET /` -> `200`, `12041` bytes
  - `GET /api/cameras` -> `discovered_cameras=1 model=Canon EOS R10`
  - `POST /api/cameras/connect` -> `connected=True`
  - `POST /api/liveview/start` (`{"output": "pc"}`) + `GET /api/liveview/frame` -> `125041` bytes (`valid_jpeg=True`, SOI `0xFFD8` .. EOI `0xFFD9`)
  - `GET /api/liveview/stream` -> `multipart/x-mixed-replace; boundary=edsdkframe`, `markers=2`, `soi=2`, `126976` bytes
  - `POST /api/liveview/stop` -> `200`
  - `GET /api/card/files` -> `card_files_count=1380`
  - `GET /api/tools` -> `agent_tools=9`
  - `POST /api/cameras/disconnect` -> `connected=False`, clean shutdown (`WEB_R10_SMOKE: PASS`, `rc=0`).


---

## 2026-12-01 — Disconnect / Reconnect Dangling Callback Fix (`0xc000001d`)

- **Symptom reported on live EOS R10:** After connecting and disconnecting in the browser studio, subsequent reconnect attempts failed with `OSError: [WinError -1073741795] Windows Error 0xc000001d` in `EdsOpenSession`, followed by `access violation reading 0xFFFFFFFFFFFFFFFF` in `EdsRelease` / `EdsGetChildAtIndex` and actor timeouts.
- **Root causes identified:**
  1. `CameraSession.close()` passed raw `None` for the callback argument to `EdsSetPropertyEventHandler` / `EdsSetObjectEventHandler` / `EdsSetCameraStateEventHandler`. Python `ctypes` `WINFUNCTYPE` rejects `None` (`TypeError: expected WinFunctionType instance instead of NoneType`), which was swallowed by `except Exception: pass`; `close()` then unpinned and GC'd the Python callback thunks while `EDSDK.dll` still held live pointers to them, causing a jump into freed memory on reconnect.
  2. `CameraSession.capture_evf_frame()` checked `self._require_open()` before queuing onto the actor thread rather than inside the actor closure, allowing an active MJPEG stream thread to race with `disconnect()`.
- **Fix applied:**
  - `src/edsdk_bridge/camera/session.py`: pass typed NULL callbacks (`EdsPropertyEventHandler(0)`, `EdsObjectEventHandler(0)`, `EdsStateEventHandler(0)`) on native SDKs, drain `EdsGetEvent()` before `EdsCloseSession`/`EdsRelease`, only unpin callbacks once unregistration succeeds, and re-verify `self._require_open()` inside `_grab()` on the actor thread.
  - `src/edsdk_bridge/web/server.py`: clear `_live_view_active = False` before calling `stop_live_view()` / `close()` and on `StateEvent.Shutdown`; cleanly ignore aborted client socket writes.
  - `tests/test_camera_session.py`: added `test_null_event_handler_ctypes_abi_and_reconnect_cycles`.
- **Live EOS R10 verification:** 3 consecutive `scan -> connect -> start_live_view -> evf_frame -> disconnect` cycles (cycle 1 disconnecting while Live View was still active): `cycle=1..3 PASS` (`121432` B, `121856` B, `121522` B), `post_3_cycles_scan_cameras=1`, `RECONNECT_STRESS: PASS`.


---

## 2026-12-01 — Live View AF Latch Fix (`DoEvfAf` ON/OFF Pulse)

- **Symptom reported on live EOS R10:** Clicking `AF` in Live View caused subsequent camera commands (Live View stop/start, property writes, shutter) to hang or return `EDS_ERR_DEVICE_BUSY (0x00000081)` — even across a fresh session until `DoEvfAf(OFF)` was sent.
- **Root cause:** Canon's `EdsSendCommand(cam, kEdsCameraCommand_DoEvfAf, kEdsCameraCommand_EvfAf_ON)` (`1`) is a latched AF-ON hold (especially in Servo AF, `AFMode = 0x1`). `CameraSession.autofocus()` previously sent `DoEvfAf(1)` and never sent `DoEvfAf(0)` (`kEdsCameraCommand_EvfAf_OFF`).
- **Fix applied:**
  - `src/edsdk_bridge/camera/session.py`: `autofocus(duration_s=0.6)` now validates PC Live View is active, sends `DoEvfAf(EvfAf_ON)`, pumps events for `duration_s`, and **always** sends `DoEvfAf(EvfAf_OFF)` in `finally` (plus a best-effort `DoEvfAf(EvfAf_OFF)` in `close()` if `_af_active` is still set, and an explicit `stop_autofocus()` helper).
  - `src/edsdk_bridge/testing/fake_sdk.py`: tracks `evf_af_active` + `evf_af_history` and mirrors real EOS R10 firmware by returning `EDS_ERR_DEVICE_BUSY` on `Evf_OutputDevice` writes while AF is latched ON.
  - `tests/test_camera_session.py`: asserts `evf_af_history == [1, 0]`, `evf_af_active is False`, and refusal when Live View PC output is inactive.
- **Live EOS R10 verification:**
  - Confirmed `DoEvfAf(OFF)` immediately cleared the latched `EDS_ERR_DEVICE_BUSY` state without power-cycling (`recovery DoEvfAf(OFF) err=0x00000000`).
  - HTTP end-to-end test: 2× `POST /api/focus/af` (`0.64s`, `0.62s`), `POST /api/focus/point`, `POST /api/focus/drive`, `GET /api/liveview/frame` (`123197` B -> `123594` B), direct `POST /api/cameras/disconnect` + reconnect -> `WEB_AF_AND_RECONNECT: PASS`.


---

## 2026-12-01 — Full-Spectrum EOS R100 Bring-Up + Optional `[imaging]` IR & Astro Suite

- **Camera / Lens:** `Canon EOS R100` (No IR filter / full-spectrum modded, fw `1.1.0`, `***1414`) + `RF-S18-45mm F4.5-6.3 IS STM`, `AC` power, `ISO 100`, `f/4.5`, `1/40`, `Manual`, `WB = ColorTemp (9500K)`, `DriveMode = 0x1`, `AFMode = 0x1`, `card_files = 2978`.
- **R100 Exposure & EVF capabilities measured:**
  - `iso`: 23 choices (0 unmapped), `aperture`: 15 choices (0 unmapped), `shutter_speed`: 53 choices (0 unmapped), `focus_shift = False`.
  - `WhiteBalance`: 10 choices; `ColorTemperature`: 76 choices (`2500K`..`10000K`).
  - `evf_img` properties verified: `Evf_Zoom` (`uint32`), `Evf_ZoomPosition` (`EdsPoint`), `Evf_CoordinateSystem` (`6000x3988`), `Evf_HistogramStatus`, `Evf_HistogramY/R/G/B` (256 × `uint32` each). Note: `Evf_Zoom` stays `1` on R100 when `Evf_AFMode` is in Servo/Live tracking (body-specific firmware constraint).
- **Scope added:**
  - Zero-dep core: `EvfHistogram`, `WhiteBalanceState`, `capture_evf_frame(include_histogram=True)`, `set_evf_zoom()`, `set_evf_zoom_position()`, `get_white_balance()` / `set_white_balance()`, Bulb `IntervalPlan` + step hooks + `session_manifest.json`.
  - Optional `[imaging]` (`pyproject.toml` extras `numpy`, `rawpy`, `Pillow`, `tifffile`, lazy imports refusing loudly via `RefusalError` if absent):
    - `src/edsdk_bridge/imaging/ir.py`: 6 IR/full-spectrum presets (`590nm_goldie`, `665nm_false_color`, `720nm_classic`, `850nm_mono`, `full_spectrum_neutral`, `astro_halpha`), raw-domain linear Bayer WB, 16-bit TIFF / JPEG / PNG export, batch folder prep, and live EVF MJPEG false-color / mono / astro-stretch transforms.
    - `src/edsdk_bridge/imaging/astro.py`: EVF Tenengrad/Laplacian + star HFR focus scorer, automated `run_focus_sweep()`, histogram-guided `find_flat_exposure()`, pure-NumPy standard 16-bit FITS writer (`write_fits_16bit`), `.CR3 -> 16-bit CFA FITS` (`raw_to_fits_16bit`), and median Master Bias/Dark/Flat session calibration (`calibrate_astro_session`).
  - Browser studio `IR & Astro` tab + Live View preview filter / zoom / metrics toolbar (`server.py`, `index.html`, `app.js`) and offline CLI subcommands (`imaging-status`, `ir-prep`, `raw-to-fits`).
  - Tests: `tests/test_imaging.py`.

### Live EOS R100 End-to-End Verification (`rawpy 0.28.0`, `numpy 2.2.6`, `Pillow 13.0.0`, `tifffile 2026.11.26`)
- Live EVF frame + histogram + focus score + false-color swap: `evf_orig=112503B`, `evf_ir_swap=27969B`, `coord=(6000, 3988)`, `hist={'status': 1, 'median_y': 1.0, 'median_pct': 0.4, 'clipped_high_pct': 0.0, 'clipped_red_pct': 0.0}`, `sharpness=120.53`, `hfr=6.41`.
- Captured `IMG_0001.JPG` + `IMG_0001.CR3` to Host:
  - `prep_ir_raw(..., preset="720nm_classic", output_format="tiff16")` -> `6024x4020`, `91,610,010` B, `wb=(1.1, 1.0, 1.375, 1.0)`.
  - `prep_ir_raw(..., output_format="jpeg")` -> `12,695,718` B; `850nm_mono` -> `9,052,083` B.
  - `raw_to_fits_16bit(...)` -> `6024x4020`, `bayer=RGGB`, `48,435,840` B (`block_aligned=True`, exact multiple of 2880 B).
  - `R100_IR_ASTRO_LIVE: PASS`.


---

## 2026-12-01 — Release Engineering, CI, Packaging Audit & Live R100 Astro Calibration

- **Scope added:**
  - `.github/workflows/ci.yml`: GitHub Actions CI across Windows/Ubuntu/macOS (Python 3.10 & 3.12 zero-dep core + `--control`, optional `[imaging]` matrix, and wheel/sdist packaging + clean-venv smoke test).
  - `CHANGELOG.md`, updated `README.md` (hardware/OS verification matrix, `[imaging]` install & CLI docs, live hardware notes), updated `PLAN.md`, SPDX `license = "MIT"` + `license-files = ["LICENSE"]` in `pyproject.toml`.
  - White Balance (`get_white_balance` / `set_white_balance`) wired into `CameraSession.snapshot()`, `ToolRegistry` (11 tools), and the Browser Studio Exposure tab (`POST /api/white-balance`); top-level exports updated (`EvfHistogram`, `WhiteBalanceState`, `imaging_status`).
- **Packaging & clean zero-dep venv audit:**
  - `python -m build`: zero warnings, `edsdk_bridge-0.1.0-py3-none-any.whl` (42 files, static web assets present, 0 forbidden files), `edsdk_bridge-0.1.0.tar.gz` (70 files, 0 forbidden files).
  - Clean venv `--no-deps` install: `edsdk-bridge --fake-profile r100 --json inspect` & `imaging-status` -> `CLEAN_VENV_ZERO_DEP: PASS (model=Canon EOS R100, wb=Auto, imaging_ready=False)`.
- **Live EOS R100 end-to-end Astro calibration (`lights=2`, `darks=2`):**
  - `run_intervalometer(..., write_manifest=True)` + `calibrate_astro_session()` -> `R100_ASTRO_CAL: PASS lights=2 darks=2 master_dark=48435840B preview=5980281B manifests=(session_manifest.json, session_manifest.json)`.
- **Gates:** `VERDICT: PASS (5 passed, 0 skipped, 0 failed)` (`63` files IP-clean, `43 passed in 2.81s`), `CONTROLS VERDICT: PASS (5 negative controls verified red on planted faults)`, `node_check_rc=0`.


---

## 2026-12-02 — Live Canon EOS R8 + RF 100mm f/2.8L MACRO IS USM Bring-Up (Windows x64)

- **Camera / Lens:** `Canon EOS R8` (fw `1.4.0`, `***2146`) + `RF100mm F2.8 L MACRO IS USM`, `AC` power, `ISO 4000`, `f/2.8`, `1/160`, `Manual`, `WB = ColorTemp (5200K)`, `DriveMode = 0x4` (7 choices), `AFMode = 0x2` (3 choices), `card_files = 7207`.
- **Capabilities measured (0 unmapped codes across all exposure tables):**
  - `iso`: 32 choices (`Auto`, `100`..`102400`, `unmapped=[]`)
  - `aperture`: 22 choices (`f/2.8`..`f/32`, `unmapped=[]`)
  - `shutter_speed`: 56 choices (`30"`..`1/16000` electronic shutter, `unmapped=[]`)
  - `FocusShiftSetting_*` / `FocusShiftSetting (0x01000457)` / `FocusPosition (0x0100046E)` / `RegisterFocusEdge` / `DriveFocusToEdge`: return `EDS_ERR_PROPERTIES_UNAVAILABLE` / `EDS_ERR_PROTECTION_VIOLATION (0x00000009)` -> cleanly reported as `focus_shift_supported=False`.
  - EVF metadata: `Evf_CoordinateSystem = 6000x4000`, `Evf_Histogram` active (`status=1`), `Evf_Zoom` 5× verified asynchronously across EVF frames (`133,927` B valid JPEG).
- **Controlled `--mutate --shoot --struct-sizes` probe:**
  - `ui_lock_and_keep_alive`: `PASS`
  - `iso_refusal`: `PASS: refused (iso)`
  - `evf_frame`: `valid_jpeg=True`, `133,804` B
  - `iso_roundtrip`: `PASS: 4000 -> 100`, `iso_restored: 4000`
  - `host_shoot`: transferred RAW+JPEG (`CR3` `13.6 MB` + `JPG` `5.7 MB`) with SHA-256 provenance and duplicate-filename protection (`IMG_0001_001.*`).
- **Full 5-stage gate (`python -u tools/check.py --hardware --require-all`):** `VERDICT: PASS (5 passed, 0 skipped, 0 failed)` (`63` files IP-clean, `43 passed in 3.39s`, `hardware: PASS (verified 1 camera(s))`).


---

## 2026-12-02 — Live macOS Apple Silicon (`arm64`) Verification (M2 MacBook Pro, macOS 26.6.2)

- **Host / SDK:** `Darwin 25.6.0` (`macOS 26.6.2`, `arm64` Apple Silicon M2 Pro), Python `3.11.16`, `EDSDK.framework/EDSDK` (`Mach-O-Fat ['x86_64/64-bit', 'arm64/64-bit']`, `sha256=d52b2f6e501bbeb5`, `missing_symbols=0`).
- **ARM64 C ABI struct parity:** Compiled all 25 structs with Apple `clang -D__MACOS__ -framework CoreFoundation` against Canon's official macOS `EDSDKTypes.h` (`#define PRAGMA_STRUCT_ALIGN 0`) and verified 100% match with Python `ctypes.sizeof()`:
  `ARM64 C vs Python struct comparison: checked=25 mismatches=[]`.
- **macOS `ImageCaptureCore` / `ptpcamerad` discovery fix (`d3f1eb4`):**
  - Verified live on both **Canon EOS R8** (`Sub1 t=0.2s -> FOUND count=1 model=Canon EOS R8 open_err=0x00000000`) and **Canon EOS R10** (`fw=1.4.0`, `***1731`).
  - Added main-thread `CFRunLoopGetMain()` pumping inside `EdSdkActor._wait_for_event()` on `darwin`, asynchronous `ptpcamerad` discovery polling in `CameraManager.list_cameras()`, and a `240s` macOS `open()` timeout to tolerate Apple `ptpcamerad` preflighting large SD cards (7,207 photos on R8 card took ~3 min; 1,382 photos on R10 card opened much faster).
- **Full 5-stage gate in macOS Aqua session (`tools/check.py --hardware --require-all`):**
  - `[PASS] ip_hygiene`: 63 candidate files checked, 0 violations
  - `[PASS] ruff`: All checks passed
  - `[PASS] header_parity`: macOS `Header/` -> 58 funcs, 136 errors, 198 constants, 37 enums, 25 structs
  - `[PASS] unit`: `42 passed, 1 skipped in 1.18s` (Windows-only `Win32StaPump` skipped cleanly)
  - `[PASS] hardware`: `Canon EOS R10 fw=1.4.0 body=***1731 batt=80% shots=3499 mode=Manual exp=ISO Auto f/6.3 1/100 descs=(iso:27, av:15, tv:56) focus_shift=False card_files=1382`
  - **`VERDICT: PASS (5 passed, 0 skipped, 0 failed)`**, `gate_rc=0`.
- **Controlled `--mutate --shoot --struct-sizes` on macOS ARM64 (`Canon EOS R10`):**
  - `ui_lock_and_keep_alive`: `PASS`
  - `iso_refusal`: `PASS: refused (iso)`
  - `evf_frame`: `valid_jpeg=True`, `151,915` B
  - `host_shoot` (`EdsCreateFileStream` UTF-8 path on `darwin`): transferred `IMG_0001.JPG` (`7,083,743` B) + `IMG_0001.CR3` (`18,031,450` B) with SHA-256 provenance, `probe_rc=0`.
- **Negative controls on macOS ARM64 (`tools/check.py --control`):** `CONTROLS VERDICT: PASS (4 negative controls verified red on planted faults)`.


---

## 2026-12-02 — Live Linux `x86_64` Verification (`nvidia-box`, Ubuntu 24.04.4 LTS)

- **Host / SDK:** `Linux 7.0.0-42-generic x86_64` (`Ubuntu 24.04.4 LTS`), Python `3.12.3`, `libEDSDK.so` (`ELF ['x86_64/64-bit']`, `sha256=bb8c6e0523330f18`, `missing_symbols=0`, `libusb-1.0.so.0` linked, user in `plugdev` group, no `gvfs-gphoto2` conflict).
- **GCC `x86_64` C ABI struct parity:** Compiled all 25 structs with `gcc -DTARGET_OS_LINUX=1` against Canon's official Linux `EDSDKTypes.h` and verified 100% match with Python `ctypes.sizeof()`:
  `Linux x86_64 C vs Python struct comparison: checked=25 mismatches=[]`.
- **Linux `EdsCreateFileStream` fix (`83e18e6`):**
  - Measured live on `libEDSDK.so` v13.21.10: `EdsCreateFileStreamEx(utf8)` returns `EDS_ERR_FILE_NOT_FOUND (0x00000022)` even though `EDSDK.h` declares it for `TARGET_OS_LINUX`, whereas `EdsCreateFileStream(utf8)` returns `0x00000000` and creates the file cleanly. Updated `CameraSession._create_file_stream_on_actor()` to use `EdsCreateFileStream` on all POSIX platforms (`darwin` and `linux`).
- **Full 5-stage gate (`tools/check.py --hardware --require-all`):**
  - `[PASS] ip_hygiene`: 63 candidate files checked, 0 violations
  - `[PASS] ruff`: All checks passed
  - `[PASS] header_parity`: Linux `Header/` -> 58 funcs, 136 errors, 198 constants, 37 enums, 25 structs
  - `[PASS] unit`: `42 passed, 1 skipped in 1.81s`
  - `[PASS] hardware`: `Canon EOS R10 fw=1.4.0 body=***1731 batt=80% shots=135626 mode=Manual exp=ISO Auto f/6.3 1/100 descs=(iso:27, av:15, tv:56) focus_shift=False card_files=1382`
  - **`VERDICT: PASS (5 passed, 0 skipped, 0 failed)`**.
- **Negative controls (`tools/check.py --control`):** `CONTROLS VERDICT: PASS (5 negative controls verified red on planted faults)`.
- **Controlled `--mutate --shoot --struct-sizes` on Linux `x86_64` (`Canon EOS R10`):**
  - `ui_lock_and_keep_alive`: `PASS`
  - `iso_refusal`: `PASS: refused (iso)`
  - `evf_frame`: `valid_jpeg=True`, `182,799` B
  - `host_shoot` (`EdsCreateFileStream` UTF-8 path on `linux`): transferred `IMG_0001.JPG` (`7,160,600` B) + `IMG_0001.CR3` (`18,274,650` B) with SHA-256 provenance, `hardware: PASS`.


---

## 2026-12-07 — Pi Zero 2 W Thin Camera Node & Multi-Camera Studio Hub Foundation

- **Scope added:**
  - `src/edsdk_bridge/web/server.py` + `static/{index.html,app.js}`: optional Bearer token auth (`Authorization: Bearer` / `?token=`, `hmac.compare_digest`), `GET /api/node/info` (CPU temp, free microSD, arch, uptime, active job), SHA-256-verified `POST /api/captures/ack-delete`, and relative URL routing so the full Studio UI works transparently behind the Hub reverse proxy (`/hub/node/<node_id>/`).
  - `src/edsdk_bridge/remote/{__init__.py,discovery.py,hub.py}` + `static/{index.html,styles.css,app.js}`: pure-stdlib UDP LAN discovery (`NodeBeaconBroadcaster` / `discover_lan_nodes`), `HubController` + `HubHttpServer`, barrier-synchronized multi-camera capture (`POST /hub/api/fleet/shoot`), SHA-256 verified pull & Pi microSD prune, off-device Hub IR RAW prep, and transparent GET/POST/MJPEG/SSE reverse proxy.
  - `src/edsdk_bridge/cli.py`: added `edsdk-bridge node` and `edsdk-bridge hub` (`--with-local`, `--node`, `--token`).
  - `deploy/pi-zero/{99-canon-edsdk.rules,edsdk-node.service,setup_pi_zero.sh}`, `.gitattributes` (LF enforcement), and `docs/PI_ZERO_SETUP.md`.
  - `tests/test_remote_hub.py`: 4 end-to-end tests covering auth, `ack-delete` mismatch refusal & verified delete, loopback UDP beacon discovery, and 2-node Hub + MJPEG proxy + barrier sync shoot + SHA-256 pull + microSD prune (zero leaked handles).
- **Verification gates:**
  - `node --check src/edsdk_bridge/web/static/app.js` & `src/edsdk_bridge/remote/static/app.js`: PASS (`rc=0`).
  - `python -u tools/check.py --require-all`: `VERDICT: PASS (4 passed, 0 skipped, 0 failed)` (`ip_hygiene`: 74 candidate files, 0 violations; `ruff`: PASS; `header_parity`: PASS; `unit`: `47 passed`).
  - `python -u tools/check.py --control`: `CONTROLS VERDICT: PASS (5 negative controls verified red on planted faults)`.
  - `pytest -vv --durations=5 tests/test_remote_hub.py`: `4 passed in 9.24s`.


---

## 2026-12-07 — Live Raspberry Pi Zero 2 W (`aarch64`) Node Bring-Up & Multi-Cam Program Switcher

- **Hardware verified (`pi-cam1`):** Raspberry Pi Zero 2 W (`Linux 6.18.65+rpt-rpi-v8 aarch64`, Debian GNU/Linux 13 Trixie Lite 64-bit, Python `3.13.5`, 64 GB microSD, 415 MiB RAM + 414 MiB zram swap).
- **Canon official `ARM64/libEDSDK.so` (`2,977,184` B, `ELF arm64/64-bit`, `sha256=2b590d42cb5bc452`):**
  - `ldd` resolved every shared library dependency (`libusb-1.0.so.0`, `libudev.so.1`, `libstdc++.so.6`, `libcap.so.2`).
  - `EdSdkLoader.load()` succeeded with `missing_symbols=()`.
  - `edsdk-bridge --json list` executed cleanly (`{"ok": true, "cameras": []}` — USB OTG cable pending delivery).
- **`edsdk-node.service` live measurements on Pi Zero 2 W:**
  - `active (running)` under `systemd` (`MemoryMax=256M`), measured RSS **`35,612 KB` (`34.8 MiB`)**, leaving `262 MiB` free RAM, CPU temp `42.9–45.1 °C`, `53.2 GB` free microSD.
  - Live cross-LAN verification from Windows workstation across a hands-free reboot (persistent NetworkManager WPA3 `sae` profile on `SighNetwork`, `avahi-daemon` active, USB Host mode restored):
    - `GET http://pi-cam1.local:8765/api/node/info` -> `200 OK` (`uptime_s=13.0`).
    - `discover_lan_nodes()` on Windows -> auto-discovered `http://192.168.0.26:8765` over UDP port `48765`.
- **Multi-Camera Program Switcher & Cross-OS PC/Pi Nodes added (`docs/MULTI_CAM_STREAMING.md`):**
  - Audited EDSDK v13.21.10 headers (`EDSDK.h`, `EDSDKTypes.h`): confirmed `EdsDownloadEvfImage` (`Evf_OutputDevice_PC = 0x02` and `PC_Small = 0x08`) is the sole live video path in EDSDK.
  - Added `pc_small` / `tft_and_pc_small` EVF support, `?fps=` stream pacing, pure-stdlib JPEG SOF dimension + rolling FPS telemetry, Hub Program Switcher (`/hub/api/program/{select,status,frame,stream}`), Smart Bandwidth standby demotion, and optional Hub-side 1080p 16:9 scaling.
