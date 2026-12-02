# edsdk-bridge

Unofficial, cross-platform Python bindings and capability-driven camera control bridge for Canon's EOS Digital SDK (EDSDK v13.21.10).

> **Licensing notice:** Canon EDSDK is proprietary software owned by Canon Inc. This repository contains **zero** Canon binaries, headers, or documentation. To talk to real hardware, register with the Canon Developer Programme, download the official EDSDK for your OS, and point `EDSDK_PATH` (or `EdSdkLoader.load(path=...)`) at your local `EDSDK.dll` / `libEDSDK.so` / `EDSDK.framework/EDSDK`.

## Browser Studio (`edsdk-bridge web`)

![edsdk-bridge Browser Studio connected to a live Canon EOS R10 with MJPEG Live View](docs/studio_screenshot.png)

*Zero-dependency browser studio running live against a Canon EOS R10 over USB: MJPEG Live View, click-to-AF, manual lens-drive focus jog, capability-driven exposure controls, single/bulb capture, EV bracketing, focus stacking, intervalometer, SD card browser, SSE events, and AI-agent `ToolRegistry` explorer.*

## Start here: one command answers "does it still hold?"

```bash
python tools/check.py                         # offline gates: IP hygiene, ruff, header parity (if local SDK present), unit suite
python tools/check.py --control               # permanent negative controls (proves every gate goes red on planted faults)
python tools/check.py --require-all           # fail if any stage (such as header_parity) is skipped
python tools/check.py --hardware --require-all  # include live read-only camera probe
python tools/check.py --list                  # show every stage, with * on what this invocation selects
```

There is no stage cache: every invocation runs fresh. Stages whose local prerequisites are absent (such as Canon's official headers for `header_parity`, or an attached Canon camera for `--hardware`) skip **loudly by name with a reason** and fail under `--require-all`.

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
# Launch the zero-dependency browser studio (Live View MJPEG, exposure, capture, bracketing, focus stack, intervalometer, SD card)
edsdk-bridge web --open                    # uses EDSDK_PATH (or pass --dll path/to/EDSDK.dll)
edsdk-bridge --fake-profile r10 web --open # offline demo mode (no camera or DLL needed)

# Machine-readable CLI (use --fake-profile r10 offline, or --dll / EDSDK_PATH for real hardware)
edsdk-bridge --json list
edsdk-bridge --json inspect
edsdk-bridge --json capabilities
edsdk-bridge --json get
edsdk-bridge --json tools --read-only
```

## Design principles

- **Header-verified ABI:** Constants, error codes, property IDs, structs, and all 58 standard EDSDK v13.21.10 C function signatures are checked mechanically against Canon's local official headers (`tools/gen_abi.py --check`) without committing Canon's files.
- **No import-time DLL loading:** `import edsdk_bridge` works on Windows, macOS, and Linux without `EDSDK.dll` installed. Native libraries load explicitly and refuse architecture mismatches by name.
- **Refusal over approximation:** Unsupported settings or capabilities are refused by name rather than silently falling back.
- **Hardware-free contract testing:** `FakeEdSdkLibrary` implements the EDSDK C ABI in pure Python with strict `EdsRetain`/`EdsRelease` leak detection and EOS R8 / R10 / R100 capability profiles.
- **Agent- and automation-ready by construction:** Structured JSON-serializable state, live capability snapshots, explicit refusal errors, `--json` CLI, declarative `ToolRegistry` (read-only by default, `allow_mutating=True` opt-in), and a transport-agnostic `CameraBackendProtocol` ready for a future CCAPI v1.4.0 backend.

## Status

See [PLAN.md](PLAN.md) for the phased roadmap and [docs/VALIDATION.md](docs/VALIDATION.md) for dated verification runs.

## License

MIT ([LICENSE](LICENSE)) — applies to the bridge code in this repository only, not to Canon's EDSDK.
