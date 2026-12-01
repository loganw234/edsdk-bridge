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
