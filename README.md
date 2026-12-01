# edsdk-bridge

Unofficial, cross-platform Python bindings and capability-driven camera control bridge for Canon's EOS Digital SDK (EDSDK v13.21.10).

> **Licensing notice:** Canon EDSDK is proprietary software owned by Canon Inc. This repository contains **zero** Canon binaries, headers, or documentation. To talk to real hardware, register with the Canon Developer Programme, download the official EDSDK for your OS, and point `EDSDK_PATH` (or `EdSdkLoader.load(path=...)`) at your local `EDSDK.dll` / `libEDSDK.so` / `EDSDK.framework/EDSDK`.

## Start here: one command answers "does it still hold?"

```bash
python tools/check.py                 # offline gates: IP hygiene, ruff, header parity (if local SDK present), unit suite
python tools/check.py --control       # permanent negative controls (proves every gate goes red on planted faults)
python tools/check.py --require-all   # fail if any stage (such as header_parity) is skipped
python tools/check.py --list          # show every stage, with * on what this invocation selects
```

There is no stage cache: every invocation runs fresh. Stages whose local prerequisites are absent (such as Canon's official headers for `header_parity`, or an attached Canon camera for `--hardware`) skip **loudly by name with a reason** and fail under `--require-all`.

## Design principles

- **Header-verified ABI:** Constants, error codes, property IDs, structs, and all 55 standard EDSDK v13.21.10 C function signatures are checked mechanically against Canon's local official headers (`tools/check_headers.py`) without committing Canon's files.
- **No import-time DLL loading:** `import edsdk_bridge` works on Windows, macOS, and Linux without `EDSDK.dll` installed. Native libraries load explicitly and refuse architecture mismatches by name.
- **Refusal over approximation:** Unsupported settings or capabilities are refused by name rather than silently falling back.
- **Hardware-free contract testing:** `FakeEdSdkLibrary` implements the EDSDK C ABI in pure Python with strict `EdsRetain`/`EdsRelease` leak detection and EOS R8 / R10 / R100 capability profiles.
- **Agent- and automation-ready by construction:** Structured JSON-serializable state, live capability snapshots, explicit refusal errors, and a clean backend seam (`CameraBackend`) ready for a future CCAPI v1.4.0 backend or MCP/CLI adapters.

## Status

See [PLAN.md](PLAN.md) for the phased roadmap and [docs/VALIDATION.md](docs/VALIDATION.md) for dated verification runs.

## License

MIT ([LICENSE](LICENSE)) — applies to the bridge code in this repository only, not to Canon's EDSDK.
