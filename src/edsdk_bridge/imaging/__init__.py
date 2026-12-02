"""Optional IR / full-spectrum and astrophotography imaging helpers.

Importing this package never imports third-party packages; functions requiring
`numpy`, `rawpy`, `Pillow`, or `tifffile` raise `RefusalError` with the exact
`pip install "edsdk-bridge[imaging]"` command if those extras are absent.
"""

from edsdk_bridge.imaging._deps import imaging_status, require_module
from edsdk_bridge.imaging.astro import (
    AstroCalibrationResult,
    FitsExportResult,
    FlatExposureResult,
    FocusScore,
    FocusSweepPoint,
    FocusSweepResult,
    calibrate_astro_session,
    find_flat_exposure,
    raw_to_fits_16bit,
    run_focus_sweep,
    score_evf_focus,
    write_fits_16bit,
)
from edsdk_bridge.imaging.ir import (
    IR_PRESETS,
    IrPrepResult,
    IrPreset,
    batch_prep_ir_folder,
    prep_ir_raw,
    transform_evf_ir_jpeg,
)

__all__ = [
    "AstroCalibrationResult",
    "FitsExportResult",
    "FlatExposureResult",
    "FocusScore",
    "FocusSweepPoint",
    "FocusSweepResult",
    "IR_PRESETS",
    "IrPrepResult",
    "IrPreset",
    "batch_prep_ir_folder",
    "calibrate_astro_session",
    "find_flat_exposure",
    "imaging_status",
    "prep_ir_raw",
    "raw_to_fits_16bit",
    "require_module",
    "run_focus_sweep",
    "score_evf_focus",
    "transform_evf_ir_jpeg",
    "write_fits_16bit",
]
