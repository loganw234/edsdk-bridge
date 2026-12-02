"""Astro & IR focus scoring, pure-NumPy 16-bit FITS export, flat-exposure finder, and calibration.

All third-party imaging imports (`numpy`, `rawpy`, `Pillow`) are lazy and refuse
loudly with exact install hints when the `[imaging]` extra is not installed.
"""

from __future__ import annotations

import hashlib
import io
import json
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from edsdk_bridge.camera.session import CameraSession
from edsdk_bridge.errors import RefusalError
from edsdk_bridge.imaging._deps import require_module
from edsdk_bridge.models import utc_now_iso


@dataclass(frozen=True)
class FocusScore:
    tenengrad: float
    laplacian_var: float
    peak_luma: float
    median_luma: float
    clipped_pct: float
    star_hfr_px: float | None
    width: int
    height: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class FocusSweepPoint:
    step_index: int
    offset_pulses: int
    score: FocusScore

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_index": self.step_index,
            "offset_pulses": self.offset_pulses,
            "score": self.score.to_dict(),
        }


@dataclass(frozen=True)
class FocusSweepResult:
    direction: str
    speed: int
    pulses_per_step: int
    best_step_index: int
    best_offset_pulses: int
    returned_to_best: bool
    points: tuple[FocusSweepPoint, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "direction": self.direction,
            "speed": self.speed,
            "pulses_per_step": self.pulses_per_step,
            "best_step_index": self.best_step_index,
            "best_offset_pulses": self.best_offset_pulses,
            "returned_to_best": self.returned_to_best,
            "points": [p.to_dict() for p in self.points],
        }


@dataclass(frozen=True)
class FlatExposureResult:
    shutter_speed: str
    median_pct: float
    target_pct: float
    within_tolerance: bool
    iterations: int
    clipped_high_pct: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class FitsExportResult:
    source_path: str
    output_path: str
    frame_type: str
    bayer_pattern: str | None
    width: int
    height: int
    size_bytes: int
    sha256: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AstroCalibrationResult:
    lights_count: int
    darks_count: int
    flats_count: int
    biases_count: int
    output_dir: str
    calibrated_files: tuple[str, ...]
    master_dark_path: str | None
    master_flat_path: str | None
    master_bias_path: str | None
    preview_path: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def score_evf_focus(jpeg_bytes: bytes, *, crop_fraction: float = 0.5) -> FocusScore:
    """Compute Tenengrad/Laplacian focus sharpness and optional star HFR from an EVF JPEG."""
    np = require_module("numpy")
    pil_img_mod = require_module("PIL.Image", display_name="Pillow")

    im = pil_img_mod.open(io.BytesIO(jpeg_bytes)).convert("L")
    gray = np.asarray(im, dtype=np.float32)
    h, w = gray.shape

    frac = max(0.15, min(1.0, float(crop_fraction)))
    ch, cw = max(16, int(h * frac)), max(16, int(w * frac))
    r0, c0 = (h - ch) // 2, (w - cw) // 2
    roi = gray[r0 : r0 + ch, c0 : c0 + cw]

    # Sobel/Tenengrad gradient energy (smooth, noise-resistant focus curve metric)
    gx = (
        -roi[:-2, :-2] + roi[:-2, 2:]
        - 2.0 * roi[1:-1, :-2] + 2.0 * roi[1:-1, 2:]
        - roi[2:, :-2] + roi[2:, 2:]
    )
    gy = (
        -roi[:-2, :-2] - 2.0 * roi[:-2, 1:-1] - roi[:-2, 2:]
        + roi[2:, :-2] + 2.0 * roi[2:, 1:-1] + roi[2:, 2:]
    )
    tenengrad = float(np.mean(gx * gx + gy * gy))

    # 3x3 Laplacian variance
    lap = (
        roi[:-2, 1:-1] + roi[2:, 1:-1] + roi[1:-1, :-2] + roi[1:-1, 2:]
        - 4.0 * roi[1:-1, 1:-1]
    )
    lap_var = float(np.var(lap))

    peak_luma = float(np.max(roi))
    median_luma = float(np.median(roi))
    clipped_pct = round(float(np.mean(roi >= 250.0)) * 100.0, 2)

    # Estimate Half-Flux Radius (HFR) if a bright isolated star-like peak is present
    star_hfr: float | None = None
    mad = float(np.median(np.abs(roi - median_luma)))
    if peak_luma > median_luma + max(25.0, 8.0 * mad):
        py, px = np.unravel_index(int(np.argmax(roi)), roi.shape)
        rad = 12
        y0, y1 = max(0, int(py) - rad), min(roi.shape[0], int(py) + rad + 1)
        x0, x1 = max(0, int(px) - rad), min(roi.shape[1], int(px) + rad + 1)
        patch = np.maximum(roi[y0:y1, x0:x1] - median_luma, 0.0)
        total_flux = float(np.sum(patch))
        if total_flux > 10.0:
            yy, xx = np.mgrid[y0:y1, x0:x1]
            cy = float(np.sum(yy * patch) / total_flux)
            cx = float(np.sum(xx * patch) / total_flux)
            dist = np.sqrt((yy - cy) ** 2 + (xx - cx) ** 2)
            order = np.argsort(dist.ravel())
            cum_flux = np.cumsum(patch.ravel()[order])
            half_idx = int(np.searchsorted(cum_flux, 0.5 * total_flux))
            half_idx = min(half_idx, order.size - 1)
            star_hfr = round(float(dist.ravel()[order[half_idx]]), 2)

    return FocusScore(
        tenengrad=round(tenengrad, 2),
        laplacian_var=round(lap_var, 2),
        peak_luma=round(peak_luma, 1),
        median_luma=round(median_luma, 1),
        clipped_pct=clipped_pct,
        star_hfr_px=star_hfr,
        width=int(w),
        height=int(h),
    )


def run_focus_sweep(
    session: CameraSession,
    *,
    steps: int = 9,
    direction: str = "far",
    speed: int = 2,
    pulses_per_step: int = 2,
    settle_s: float = 0.25,
    on_progress: Callable[[int, int, FocusSweepPoint], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> FocusSweepResult:
    """Sweep focus across `steps` positions, score EVF sharpness, and return to peak focus."""
    if steps < 3:
        raise RefusalError(f"Focus sweep requires steps >= 3, got {steps}.", capability="focus_sweep")
    dir_key = direction.lower().strip()
    if dir_key not in ("near", "far"):
        raise RefusalError(
            f"direction must be 'near' or 'far', got '{direction}'.",
            capability="focus_sweep",
            requested=direction,
            allowed=["near", "far"],
        )
    rev_dir = "near" if dir_key == "far" else "far"

    points: list[FocusSweepPoint] = []
    current_pulses = 0

    for idx in range(steps):
        if cancel_event is not None and cancel_event.is_set():
            break
        if idx > 0:
            session.drive_focus(dir_key, speed=speed, steps=pulses_per_step)
            current_pulses += pulses_per_step
            if settle_s > 0:
                time.sleep(settle_s)
        frame = session.capture_evf_frame()
        score = score_evf_focus(frame.jpeg_bytes)
        pt = FocusSweepPoint(step_index=idx, offset_pulses=current_pulses, score=score)
        points.append(pt)
        if on_progress is not None:
            on_progress(idx + 1, steps, pt)

    if not points:
        raise RefusalError("Focus sweep cancelled before sampling any frame.", capability="focus_sweep")

    best = max(points, key=lambda p: p.score.tenengrad)
    back_pulses = current_pulses - best.offset_pulses
    returned = False
    if back_pulses > 0:
        session.drive_focus(rev_dir, speed=speed, steps=back_pulses)
        returned = True
    elif back_pulses == 0:
        returned = True

    return FocusSweepResult(
        direction=dir_key,
        speed=speed,
        pulses_per_step=pulses_per_step,
        best_step_index=best.step_index,
        best_offset_pulses=best.offset_pulses,
        returned_to_best=returned,
        points=tuple(points),
    )


def find_flat_exposure(
    session: CameraSession,
    *,
    target_median_pct: float = 45.0,
    tolerance_pct: float = 6.0,
    max_iterations: int = 10,
    settle_s: float = 0.4,
) -> FlatExposureResult:
    """Auto-step shutter speed so Live View histogram median lands at `target_median_pct` (Astro Flats)."""
    caps = session.get_exposure_capabilities()
    tv_choices = list(caps["shutter_speed"].allowed_display)
    # Exclude Bulb and non-timed shutter labels from binary search
    timed = [t for t in tv_choices if t.lower() != "bulb" and not t.startswith("0x")]
    if not timed:
        raise RefusalError(
            "Camera shutter speed list is read-only or contains no timed values (switch dial to Manual/Tv).",
            capability="flat_exposure",
        )

    # EDSDK shutter choices are ordered slow (longest exposure) -> fast (shortest exposure).
    lo, hi = 0, len(timed) - 1
    best_tv = timed[(lo + hi) // 2]
    best_median = 0.0
    best_clipped = 0.0
    within = False
    iters = 0

    for i in range(1, max_iterations + 1):
        iters = i
        mid = (lo + hi) // 2
        candidate_tv = timed[mid]
        session.set_exposure(shutter_speed=candidate_tv, verify=False)
        if settle_s > 0:
            time.sleep(settle_s)
        frame = session.capture_evf_frame(include_histogram=True)
        if frame.histogram is not None:
            hdict = frame.histogram.to_dict()
            med_pct = float(hdict["median_pct"])
            clipped = float(hdict["clipped_high_pct"])
        else:
            score = score_evf_focus(frame.jpeg_bytes, crop_fraction=0.8)
            med_pct = round((score.median_luma / 255.0) * 100.0, 1)
            clipped = score.clipped_pct

        best_tv = candidate_tv
        best_median = med_pct
        best_clipped = clipped

        if abs(med_pct - target_median_pct) <= tolerance_pct:
            within = True
            break
        if lo >= hi:
            break
        # Too bright -> faster shutter (higher index); too dark -> slower shutter (lower index)
        if med_pct > target_median_pct:
            lo = min(hi, mid + 1)
        else:
            hi = max(lo, mid - 1)

    return FlatExposureResult(
        shutter_speed=best_tv,
        median_pct=best_median,
        target_pct=target_median_pct,
        within_tolerance=within,
        iterations=iters,
        clipped_high_pct=best_clipped,
    )


def _format_fits_card(key: str, value: Any, comment: str = "") -> bytes:
    k = key.upper()[:8].ljust(8)
    if isinstance(value, bool):
        val_str = ("T" if value else "F").rjust(20)
    elif isinstance(value, int):
        val_str = str(value).rjust(20)
    elif isinstance(value, float):
        val_str = f"{value:.6g}".rjust(20)
    else:
        escaped = str(value).replace("'", "''")
        val_str = f"'{escaped:<8s}'"
    card = f"{k}= {val_str}"
    if comment:
        card = f"{card} / {comment}"
    return card[:80].ljust(80).encode("ascii", errors="replace")


def write_fits_16bit(
    output_path: str | Path,
    array_u16: Any,
    *,
    headers: dict[str, Any] | None = None,
) -> Path:
    """Write a standard uncompressed unsigned 16-bit FITS file (pure NumPy + stdlib).

    Compatible with Siril, PixInsight, DeepSkyStacker, and ASTAP without needing astropy.
    Supports 2D `(H, W)` raw Bayer CFA arrays and 3D `(3, H, W)` or `(H, W, 3)` RGB cubes.
    """
    np = require_module("numpy")
    arr = np.asarray(array_u16, dtype=np.uint16)
    if arr.ndim == 2:
        h, w = arr.shape
        naxis_cards = [
            _format_fits_card("NAXIS", 2, "2D Bayer CFA image"),
            _format_fits_card("NAXIS1", int(w), "Image width"),
            _format_fits_card("NAXIS2", int(h), "Image height"),
        ]
        data_cube = arr
    elif arr.ndim == 3:
        if arr.shape[2] == 3 and arr.shape[0] != 3:
            data_cube = np.transpose(arr, (2, 0, 1))
        else:
            data_cube = arr
        c, h, w = data_cube.shape
        naxis_cards = [
            _format_fits_card("NAXIS", 3, "3D RGB image cube"),
            _format_fits_card("NAXIS1", int(w), "Image width"),
            _format_fits_card("NAXIS2", int(h), "Image height"),
            _format_fits_card("NAXIS3", int(c), "Color planes"),
        ]
    else:
        raise RefusalError(
            f"FITS writer expects 2D or 3D array, got shape {arr.shape}.",
            capability="fits_writer",
        )

    cards: list[bytes] = [
        _format_fits_card("SIMPLE", True, "Standard FITS format"),
        _format_fits_card("BITPIX", 16, "Unsigned 16-bit via BZERO=32768"),
        *naxis_cards,
        _format_fits_card("BZERO", 32768, "Offset for unsigned 16-bit"),
        _format_fits_card("BSCALE", 1, "Default scaling factor"),
        _format_fits_card("CREATOR", "edsdk-bridge", "Unofficial Canon EDSDK bridge"),
        _format_fits_card("DATE-OBS", utc_now_iso(), "UTC timestamp"),
    ]
    if headers:
        for k, v in headers.items():
            if v is not None:
                cards.append(_format_fits_card(str(k), v))
    cards.append(b"END".ljust(80))

    header_bytes = b"".join(cards)
    pad_hdr = (-len(header_bytes)) % 2880
    header_bytes += b" " * pad_hdr

    # FITS stores signed big-endian int16 with BZERO=32768 -> uint16 ^ 0x8000 == val - 32768
    signed_be = (data_cube.astype(np.int32) - 32768).astype(">i2").tobytes()
    pad_data = (-len(signed_be)) % 2880

    dst = Path(output_path).expanduser().resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)
    with dst.open("wb") as f:
        f.write(header_bytes)
        f.write(signed_be)
        if pad_data:
            f.write(b"\x00" * pad_data)
    return dst


def _extract_bayer_pattern(raw: Any) -> str:
    desc = getattr(raw, "color_desc", b"RGBG")
    if isinstance(desc, bytes):
        desc_str = desc.decode("ascii", errors="ignore")
    else:
        desc_str = str(desc)
    pat = raw.raw_pattern
    chars = []
    for r in range(min(2, pat.shape[0])):
        for c in range(min(2, pat.shape[1])):
            idx = int(pat[r, c])
            chars.append(desc_str[idx] if idx < len(desc_str) else "G")
    return "".join(chars) or "RGGB"


def raw_to_fits_16bit(
    raw_path: str | Path,
    output_path: str | Path,
    *,
    frame_type: str = "LIGHT",
    camera_model: str = "",
    iso: int | str | None = None,
    exposure_s: float | None = None,
    demosaic: bool = False,
) -> FitsExportResult:
    """Convert a Canon `.CR3`/`.CR2` file to a linear 16-bit FITS file (raw Bayer CFA by default)."""
    np = require_module("numpy")
    rawpy = require_module("rawpy")

    src = Path(raw_path).expanduser().resolve()
    if not src.is_file():
        raise RefusalError(f"RAW file not found: '{src}'.", capability="fits_raw_file", requested=str(src))

    with rawpy.imread(str(src)) as raw:
        bayer_pat = _extract_bayer_pattern(raw)
        black_lvl = int(raw.black_level_per_channel[0]) if len(raw.black_level_per_channel) else 0
        white_lvl = int(getattr(raw, "white_level", 16383) or 16383)
        if demosaic:
            data = raw.postprocess(
                no_auto_bright=True,
                output_bps=16,
                gamma=(1.0, 1.0),
                use_camera_wb=False,
                user_wb=[1.0, 1.0, 1.0, 1.0],
            )
            h, w = data.shape[:2]
        else:
            data = np.asarray(raw.raw_image_visible, dtype=np.uint16).copy()
            h, w = data.shape

    hdrs: dict[str, Any] = {
        "IMAGETYP": frame_type.upper(),
        "INSTRUME": camera_model or "Canon EOS",
        "BAYERPAT": bayer_pat if not demosaic else None,
        "BLACKLVL": black_lvl,
        "SATURATN": white_lvl,
        "SRCFILE": src.name[:60],
    }
    if iso is not None:
        hdrs["ISOSPEED"] = int(iso) if str(iso).isdigit() else str(iso)
    if exposure_s is not None:
        hdrs["EXPTIME"] = float(exposure_s)

    dst = write_fits_16bit(output_path, data, headers=hdrs)
    return FitsExportResult(
        source_path=str(src),
        output_path=str(dst),
        frame_type=frame_type.upper(),
        bayer_pattern=bayer_pat if not demosaic else None,
        width=int(w),
        height=int(h),
        size_bytes=dst.stat().st_size,
        sha256=_sha256_file(dst),
    )


def _load_raw_cfa_folder(folder: Path, np: Any, rawpy: Any) -> tuple[list[Path], Any, str]:
    files = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in (".cr3", ".cr2", ".dng"))
    if not files:
        return [], None, "RGGB"
    arrays = []
    bayer_pat = "RGGB"
    for idx, p in enumerate(files):
        with rawpy.imread(str(p)) as raw:
            if idx == 0:
                bayer_pat = _extract_bayer_pattern(raw)
            arrays.append(np.asarray(raw.raw_image_visible, dtype=np.float32))
    stack = np.stack(arrays, axis=0)
    return files, stack, bayer_pat


def calibrate_astro_session(
    lights_dir: str | Path,
    output_dir: str | Path,
    *,
    darks_dir: str | Path | None = None,
    flats_dir: str | Path | None = None,
    biases_dir: str | Path | None = None,
    camera_model: str = "Canon EOS",
    write_preview_png: bool = True,
) -> AstroCalibrationResult:
    """Build median master bias/dark/flat from `.CR3` folders and calibrate lights into 16-bit FITS."""
    np = require_module("numpy")
    rawpy = require_module("rawpy")

    l_dir = Path(lights_dir).expanduser().resolve()
    if not l_dir.is_dir():
        raise RefusalError(f"Lights directory not found: '{l_dir}'.", capability="astro_calibrate")

    out = Path(output_dir).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)

    light_files, light_stack, bayer_pat = _load_raw_cfa_folder(l_dir, np, rawpy)
    if not light_files:
        raise RefusalError(f"No .CR3/.CR2/.DNG light frames in '{l_dir}'.", capability="astro_calibrate")

    master_bias = None
    master_bias_path: str | None = None
    biases_count = 0
    if biases_dir is not None and Path(biases_dir).is_dir():
        b_files, b_stack, _ = _load_raw_cfa_folder(Path(biases_dir), np, rawpy)
        biases_count = len(b_files)
        if b_stack is not None:
            master_bias = np.median(b_stack, axis=0).astype(np.float32)
            mb_file = write_fits_16bit(
                out / "master_bias.fits",
                np.clip(master_bias, 0, 65535).astype(np.uint16),
                headers={"IMAGETYP": "BIAS", "INSTRUME": camera_model, "BAYERPAT": bayer_pat, "NCOMBINE": biases_count},
            )
            master_bias_path = str(mb_file)

    master_dark = None
    master_dark_path: str | None = None
    darks_count = 0
    if darks_dir is not None and Path(darks_dir).is_dir():
        d_files, d_stack, _ = _load_raw_cfa_folder(Path(darks_dir), np, rawpy)
        darks_count = len(d_files)
        if d_stack is not None:
            master_dark = np.median(d_stack, axis=0).astype(np.float32)
            md_file = write_fits_16bit(
                out / "master_dark.fits",
                np.clip(master_dark, 0, 65535).astype(np.uint16),
                headers={"IMAGETYP": "DARK", "INSTRUME": camera_model, "BAYERPAT": bayer_pat, "NCOMBINE": darks_count},
            )
            master_dark_path = str(md_file)

    master_flat_norm = None
    master_flat_path: str | None = None
    flats_count = 0
    if flats_dir is not None and Path(flats_dir).is_dir():
        f_files, f_stack, _ = _load_raw_cfa_folder(Path(flats_dir), np, rawpy)
        flats_count = len(f_files)
        if f_stack is not None:
            mf = np.median(f_stack, axis=0).astype(np.float32)
            if master_bias is not None:
                mf = np.maximum(mf - master_bias, 1.0)
            med_flat = float(np.median(mf))
            if med_flat > 1.0:
                master_flat_norm = np.maximum(mf / med_flat, 0.05)
            mf_file = write_fits_16bit(
                out / "master_flat.fits",
                np.clip(mf, 0, 65535).astype(np.uint16),
                headers={"IMAGETYP": "FLAT", "INSTRUME": camera_model, "BAYERPAT": bayer_pat, "NCOMBINE": flats_count},
            )
            master_flat_path = str(mf_file)

    cal_files: list[str] = []
    cal_sum = np.zeros_like(light_stack[0], dtype=np.float64)
    for idx, src_file in enumerate(light_files):
        img = light_stack[idx].copy()
        if master_dark is not None:
            img = img - master_dark
        elif master_bias is not None:
            img = img - master_bias
        if master_flat_norm is not None:
            img = img / master_flat_norm
        img = np.clip(img, 0.0, 65535.0)
        cal_sum += img
        out_fits = write_fits_16bit(
            out / f"cal_{src_file.stem}.fits",
            img.astype(np.uint16),
            headers={"IMAGETYP": "LIGHT", "INSTRUME": camera_model, "BAYERPAT": bayer_pat, "CALIBRTD": True},
        )
        cal_files.append(str(out_fits))

    preview_path: str | None = None
    if write_preview_png:
        pil_img_mod = require_module("PIL.Image", display_name="Pillow")
        avg = (cal_sum / len(light_files)).astype(np.float32)
        # Quick 2x2 superpixel preview for immediate visual inspection
        h2, w2 = (avg.shape[0] // 2) * 2, (avg.shape[1] // 2) * 2
        binned = 0.25 * (avg[0:h2:2, 0:w2:2] + avg[0:h2:2, 1:w2:2] + avg[1:h2:2, 0:w2:2] + avg[1:h2:2, 1:w2:2])
        lo, hi = np.percentile(binned, [5.0, 99.7])
        if hi > lo + 1.0:
            norm = np.clip((binned - lo) / (hi - lo), 0.0, 1.0)
            stretched = (np.arcsinh(norm * 10.0) / np.arcsinh(10.0) * 255.0).astype(np.uint8)
        else:
            stretched = np.zeros_like(binned, dtype=np.uint8)
        pfile = out / "quick_stack_preview.png"
        pil_img_mod.fromarray(stretched, mode="L").save(str(pfile), format="PNG")
        preview_path = str(pfile)

    summary = AstroCalibrationResult(
        lights_count=len(light_files),
        darks_count=darks_count,
        flats_count=flats_count,
        biases_count=biases_count,
        output_dir=str(out),
        calibrated_files=tuple(cal_files),
        master_dark_path=master_dark_path,
        master_flat_path=master_flat_path,
        master_bias_path=master_bias_path,
        preview_path=preview_path,
    )
    (out / "calibration_summary.json").write_text(json.dumps(summary.to_dict(), indent=2), encoding="utf-8")
    return summary
