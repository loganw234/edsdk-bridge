"""Full-spectrum / No-IR RAW prep and real-time EVF false-color preview.

Designed for full-spectrum / IR-converted Canon bodies (e.g., EOS R100 with the
internal IR-cut filter removed) where in-camera white balance cannot reach the
extreme multipliers needed for 590nm / 665nm / 720nm / 850nm IR filters.
"""

from __future__ import annotations

import hashlib
import io
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from edsdk_bridge.errors import RefusalError
from edsdk_bridge.imaging._deps import require_module


@dataclass(frozen=True)
class IrPreset:
    name: str
    description: str
    channel_swap_rb: bool
    monochrome: bool
    wb_mode: str  # "auto_neutral", "camera", "fixed"
    fixed_wb: tuple[float, float, float, float] | None = None
    mono_weights: tuple[float, float, float] = (0.55, 0.30, 0.15)
    gamma: float = 2.2

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


IR_PRESETS: dict[str, IrPreset] = {
    "590nm_goldie": IrPreset(
        name="590nm_goldie",
        description="590nm Goldie false-color: raw-domain neutral WB + R<->B swap (blue sky, gold foliage).",
        channel_swap_rb=True,
        monochrome=False,
        wb_mode="auto_neutral",
    ),
    "665nm_false_color": IrPreset(
        name="665nm_false_color",
        description="665nm enhanced false-color: raw-domain neutral WB + R<->B swap.",
        channel_swap_rb=True,
        monochrome=False,
        wb_mode="auto_neutral",
    ),
    "720nm_classic": IrPreset(
        name="720nm_classic",
        description="720nm classic IR: raw-domain neutral WB + R<->B swap (crisp white foliage, deep blue sky).",
        channel_swap_rb=True,
        monochrome=False,
        wb_mode="auto_neutral",
    ),
    "850nm_mono": IrPreset(
        name="850nm_mono",
        description="850nm deep-IR monochrome: IR-SNR weighted grayscale (55% R, 30% G, 15% B).",
        channel_swap_rb=False,
        monochrome=True,
        wb_mode="auto_neutral",
        mono_weights=(0.55, 0.30, 0.15),
    ),
    "full_spectrum_neutral": IrPreset(
        name="full_spectrum_neutral",
        description="Full-spectrum neutral linear WB without channel swap.",
        channel_swap_rb=False,
        monochrome=False,
        wb_mode="auto_neutral",
    ),
    "astro_halpha": IrPreset(
        name="astro_halpha",
        description="Full-spectrum H-alpha astro prep: linear 16-bit TIFF with neutral background balance.",
        channel_swap_rb=False,
        monochrome=False,
        wb_mode="auto_neutral",
        gamma=1.0,
    ),
}


@dataclass(frozen=True)
class IrPrepResult:
    source_path: str
    output_path: str
    preset: str
    wb_multipliers: tuple[float, float, float, float]
    channel_swap_rb: bool
    monochrome: bool
    output_format: str
    width: int
    height: int
    size_bytes: int
    sha256: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _estimate_raw_wb(
    raw: Any,
    np: Any,
    wb_patch: tuple[float, float, float, float] | None = None,
) -> tuple[float, float, float, float]:
    """Compute linear Bayer WB multipliers directly from raw sensor data before demosaic.

    This bypasses Canon's in-camera WB ceiling for 590nm/665nm/720nm/850nm IR filters.
    """
    bayer = raw.raw_image_visible.astype(np.float64)
    colors = raw.raw_colors_visible
    h, w = bayer.shape
    blacks = [float(b) for b in raw.black_level_per_channel[:4]]

    if wb_patch is not None:
        x0, y0, x1, y1 = wb_patch
        r0, r1 = max(0, int(min(y0, y1) * h)), min(h, int(max(y0, y1) * h))
        c0, c1 = max(0, int(min(x0, x1) * w)), min(w, int(max(x0, x1) * w))
        if r1 <= r0 + 4 or c1 <= c0 + 4:
            raise RefusalError(
                f"WB patch {wb_patch} is too small on {w}x{h} raw image.",
                capability="ir_wb_patch",
                requested=wb_patch,
            )
        sub_bayer = bayer[r0:r1, c0:c1]
        sub_colors = colors[r0:r1, c0:c1]
    else:
        # Use central 80% region, avoiding saturated highlights and deep black margins
        sub_bayer = bayer[int(h * 0.1) : int(h * 0.9), int(w * 0.1) : int(w * 0.9)]
        sub_colors = colors[int(h * 0.1) : int(h * 0.9), int(w * 0.1) : int(w * 0.9)]

    white_lvl = float(getattr(raw, "white_level", 16383) or 16383)
    medians: list[float] = []
    for ch in range(4):
        vals = sub_bayer[sub_colors == ch] - blacks[ch]
        if vals.size == 0:
            medians.append(1.0)
            continue
        # Exclude saturated pixels (>95% full well) when estimating neutral WB
        valid = vals[(vals > 1.0) & (vals < (white_lvl - blacks[ch]) * 0.95)]
        sample = valid if valid.size >= 16 else vals[vals > 0]
        med = float(np.median(sample)) if sample.size > 0 else 1.0
        medians.append(max(med, 1.0))

    # Normalize relative to green channel average so multipliers stay well-scaled
    g_ref = 0.5 * (medians[1] + medians[3])
    mults = tuple(round(max(0.1, min(12.0, g_ref / m)), 4) for m in medians)
    return (mults[0], mults[1], mults[2], mults[3])


def _apply_gamma_16bit(rgb16: Any, gamma: float, np: Any) -> Any:
    if abs(gamma - 1.0) < 1e-3:
        return rgb16
    norm = rgb16.astype(np.float32) / 65535.0
    corrected = np.power(np.clip(norm, 0.0, 1.0), 1.0 / gamma)
    return np.clip(corrected * 65535.0 + 0.5, 0, 65535).astype(np.uint16)


def prep_ir_raw(
    raw_path: str | Path,
    output_path: str | Path,
    *,
    preset: str = "720nm_classic",
    wb_patch: tuple[float, float, float, float] | None = None,
    channel_swap_rb: bool | None = None,
    monochrome: bool | None = None,
    output_format: str = "tiff16",
    gamma: float | None = None,
    auto_levels: bool = True,
) -> IrPrepResult:
    """Process a Canon `.CR3`/`.CR2` file into IR-prepped 16-bit TIFF or 8-bit JPEG/PNG."""
    np = require_module("numpy")
    rawpy = require_module("rawpy")

    if preset not in IR_PRESETS:
        raise RefusalError(
            f"Unknown IR preset '{preset}'.",
            capability="ir_preset",
            requested=preset,
            allowed=sorted(IR_PRESETS.keys()),
        )
    fmt = output_format.lower().strip()
    if fmt not in ("tiff16", "jpeg", "png"):
        raise RefusalError(
            f"Unsupported output_format '{output_format}'.",
            capability="ir_output_format",
            requested=output_format,
            allowed=["tiff16", "jpeg", "png"],
        )

    src = Path(raw_path).expanduser().resolve()
    if not src.is_file():
        raise RefusalError(f"RAW file not found: '{src}'.", capability="ir_raw_file", requested=str(src))

    spec = IR_PRESETS[preset]
    do_swap = spec.channel_swap_rb if channel_swap_rb is None else bool(channel_swap_rb)
    do_mono = spec.monochrome if monochrome is None else bool(monochrome)
    use_gamma = spec.gamma if gamma is None else float(gamma)

    with rawpy.imread(str(src)) as raw:
        if wb_patch is not None or spec.wb_mode == "auto_neutral":
            wb = _estimate_raw_wb(raw, np, wb_patch=wb_patch)
        elif spec.wb_mode == "fixed" and spec.fixed_wb is not None:
            wb = spec.fixed_wb
        else:
            cw = raw.camera_whitebalance
            wb = (float(cw[0]), float(cw[1]), float(cw[2]), float(cw[3] or cw[1]))

        rgb16 = raw.postprocess(
            user_wb=list(wb),
            no_auto_bright=True,
            output_bps=16,
            gamma=(1.0, 1.0),  # Keep linear 16-bit before channel swap / stretch
            output_color=rawpy.ColorSpace.sRGB,
        )

    if auto_levels:
        # Gentle percentile normalization (0.2% .. 99.8%) to use full 16-bit range cleanly
        lo = float(np.percentile(rgb16, 0.2))
        hi = float(np.percentile(rgb16, 99.8))
        if hi > lo + 10.0:
            scaled = (rgb16.astype(np.float32) - lo) * (65535.0 / (hi - lo))
            rgb16 = np.clip(scaled, 0, 65535).astype(np.uint16)

    if do_mono:
        wr, wg, wb_w = spec.mono_weights
        gray = (
            rgb16[:, :, 0].astype(np.float32) * wr
            + rgb16[:, :, 1].astype(np.float32) * wg
            + rgb16[:, :, 2].astype(np.float32) * wb_w
        )
        out_arr = np.clip(gray, 0, 65535).astype(np.uint16)
        out_arr = _apply_gamma_16bit(out_arr, use_gamma, np)
    else:
        if do_swap:
            rgb16 = rgb16[:, :, [2, 1, 0]].copy()
        out_arr = _apply_gamma_16bit(rgb16, use_gamma, np)

    dst = Path(output_path).expanduser().resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)
    h, w = out_arr.shape[:2]

    if fmt == "tiff16":
        tifffile = require_module("tifffile")
        tifffile.imwrite(str(dst), out_arr, compression="deflate")
    else:
        pil_img_mod = require_module("PIL.Image", display_name="Pillow")
        arr8 = (out_arr >> 8).astype(np.uint8)
        im = pil_img_mod.fromarray(arr8, mode="L" if do_mono else "RGB")
        if fmt == "jpeg":
            im.save(str(dst), format="JPEG", quality=93)
        else:
            im.save(str(dst), format="PNG")

    return IrPrepResult(
        source_path=str(src),
        output_path=str(dst),
        preset=preset,
        wb_multipliers=wb,
        channel_swap_rb=do_swap,
        monochrome=do_mono,
        output_format=fmt,
        width=int(w),
        height=int(h),
        size_bytes=dst.stat().st_size,
        sha256=_sha256_file(dst),
    )


def batch_prep_ir_folder(
    input_dir: str | Path,
    output_dir: str | Path,
    *,
    preset: str = "720nm_classic",
    output_format: str = "tiff16",
    wb_patch: tuple[float, float, float, float] | None = None,
    gamma: float | None = None,
) -> list[IrPrepResult]:
    """Batch-prep every Canon RAW file (`.CR3`, `.CR2`, `.DNG`) in `input_dir`."""
    src_dir = Path(input_dir).expanduser().resolve()
    if not src_dir.is_dir():
        raise RefusalError(
            f"Input directory not found: '{src_dir}'.",
            capability="ir_batch_dir",
            requested=str(src_dir),
        )
    dst_dir = Path(output_dir).expanduser().resolve()
    dst_dir.mkdir(parents=True, exist_ok=True)
    ext_map = {"tiff16": ".tif", "jpeg": ".jpg", "png": ".png"}
    out_ext = ext_map.get(output_format.lower().strip(), ".tif")

    raw_files = sorted(
        p for p in src_dir.iterdir() if p.is_file() and p.suffix.lower() in (".cr3", ".cr2", ".dng")
    )
    if not raw_files:
        raise RefusalError(
            f"No .CR3/.CR2/.DNG RAW files found in '{src_dir}'.",
            capability="ir_batch_files",
            requested=str(src_dir),
        )

    results: list[IrPrepResult] = []
    for raw_file in raw_files:
        out_file = dst_dir / f"{raw_file.stem}_{preset}{out_ext}"
        results.append(
            prep_ir_raw(
                raw_file,
                out_file,
                preset=preset,
                wb_patch=wb_patch,
                output_format=output_format,
                gamma=gamma,
            )
        )
    return results


def transform_evf_ir_jpeg(
    jpeg_bytes: bytes,
    *,
    mode: str = "none",
) -> bytes:
    """Apply real-time IR false-color or astro stretch to a Live View EVF JPEG frame.

    Modes:
    - `none`: passthrough (zero overhead, zero optional imports).
    - `ir_false_color`: gray-world channel balance + R<->B swap (simulates 590nm/720nm output live).
    - `ir_mono`: IR-weighted monochrome contrast preview (850nm composition).
    - `astro_stretch`: percentile midtone stretch + background neutralization for dim star fields.
    """
    key = mode.lower().strip()
    if key == "none" or not key:
        return jpeg_bytes
    if key not in ("ir_false_color", "ir_mono", "astro_stretch"):
        raise RefusalError(
            f"Unsupported Live View preview mode '{mode}'.",
            capability="evf_preview_mode",
            requested=mode,
            allowed=["none", "ir_false_color", "ir_mono", "astro_stretch"],
        )

    np = require_module("numpy")
    pil_img_mod = require_module("PIL.Image", display_name="Pillow")

    im = pil_img_mod.open(io.BytesIO(jpeg_bytes)).convert("RGB")
    arr = np.asarray(im, dtype=np.float32)

    if key == "ir_false_color":
        # Remove heavy magenta/red full-spectrum cast before R<->B channel swap
        means = np.maximum(np.mean(arr, axis=(0, 1)), 1.0)
        scale = float(np.mean(means)) / means
        balanced = np.clip(arr * scale[None, None, :], 0.0, 255.0)
        swapped = balanced[:, :, [2, 1, 0]]
        out_img = pil_img_mod.fromarray(swapped.astype(np.uint8), mode="RGB")
    elif key == "ir_mono":
        gray = arr[:, :, 0] * 0.55 + arr[:, :, 1] * 0.30 + arr[:, :, 2] * 0.15
        lo, hi = np.percentile(gray, [1.0, 99.5])
        if hi > lo + 1.0:
            gray = np.clip((gray - lo) * (255.0 / (hi - lo)), 0.0, 255.0)
        out_img = pil_img_mod.fromarray(gray.astype(np.uint8), mode="L").convert("RGB")
    else:  # astro_stretch
        # Subtract per-channel sky background median and apply arcsinh midtone stretch
        bg = np.percentile(arr, 15.0, axis=(0, 1))
        shifted = np.maximum(arr - bg[None, None, :], 0.0)
        hi = float(np.percentile(shifted, 99.7))
        if hi > 1.0:
            norm = np.clip(shifted / hi, 0.0, 1.0)
            stretched = np.arcsinh(norm * 8.0) / np.arcsinh(8.0)
            arr_out = np.clip(stretched * 255.0, 0.0, 255.0).astype(np.uint8)
        else:
            arr_out = np.clip(arr, 0.0, 255.0).astype(np.uint8)
        out_img = pil_img_mod.fromarray(arr_out, mode="RGB")

    buf = io.BytesIO()
    out_img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()
