"""Tests for core EVF zoom/histogram/WB primitives and optional [imaging] IR/Astro tools."""

from __future__ import annotations

import importlib
import io
import json
import struct
from pathlib import Path
from typing import Any

import pytest

from edsdk_bridge.camera import CameraManager
from edsdk_bridge.cli import main as cli_main
from edsdk_bridge.errors import RefusalError
from edsdk_bridge.imaging import (
    find_flat_exposure,
    imaging_status,
    prep_ir_raw,
    score_evf_focus,
    transform_evf_ir_jpeg,
    write_fits_16bit,
)
from edsdk_bridge.testing import FakeEdSdkLibrary, make_r100_ir_mod_profile
from edsdk_bridge.workflows import IntervalPlan, run_intervalometer


def test_core_evf_zoom_histogram_wb_and_bulb_intervalometer(tmp_path: Path) -> None:
    sdk = FakeEdSdkLibrary([make_r100_ir_mod_profile()])
    with CameraManager.from_fake(sdk) as mgr, mgr.open(0) as cam:
        wb = cam.get_white_balance()
        assert wb.mode == "Auto"
        assert wb.color_temperature_k == 5200
        wb2 = cam.set_white_balance(mode="ColorTemp", color_temperature_k=3200)
        assert wb2.mode == "ColorTemp"
        assert wb2.color_temperature_k == 3200
        with pytest.raises(RefusalError):
            cam.set_white_balance(mode="NotARealWB")
        with pytest.raises(RefusalError):
            cam.set_white_balance(color_temperature_k=1234)

        with pytest.raises(RefusalError):
            cam.set_evf_zoom(5)  # Must refuse before PC Live View is active

        with cam.live_view("pc"):
            cam.set_evf_zoom(5)
            frame = cam.capture_evf_frame(include_histogram=True)
            assert frame.zoom == 5
            assert frame.coordinate_system == (6000, 4000)
            assert frame.histogram is not None
            h = frame.histogram.to_dict()
            assert 35.0 <= h["median_pct"] <= 55.0

            with pytest.raises(RefusalError):
                cam.set_evf_zoom(99)

            flat_res = find_flat_exposure(cam, target_median_pct=45.0, tolerance_pct=10.0, settle_s=0.0)
            assert flat_res.within_tolerance is True

        # Bulb intervalometer with step hooks and session_manifest.json
        before_calls: list[int] = []
        after_calls: list[int] = []
        out_dir = tmp_path / "astro_lights"
        res = run_intervalometer(
            cam,
            IntervalPlan(
                frames=2,
                interval_s=0.0,
                save_to="host",
                download_dir=out_dir,
                bulb_duration_s=0.01,
                frame_type="lights",
                write_manifest=True,
            ),
            on_before_frame=lambda i, _n: before_calls.append(i),
            on_after_frame=lambda i, _n, _c: after_calls.append(i),
        )
        assert res.completed_frames == 2
        assert before_calls == [1, 2]
        assert after_calls == [1, 2]
        assert res.manifest_path is not None
        manifest = json.loads(Path(res.manifest_path).read_text(encoding="utf-8"))
        assert manifest["frame_type"] == "lights"
        assert manifest["bulb_duration_s"] == 0.01
        assert len(manifest["captures"]) == 2

    assert sdk.leaked_handles() == {}


def test_missing_optional_dependency_refuses_loudly(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    real_import = importlib.import_module

    def _fail_optional(name: str, package: str | None = None) -> Any:
        if name in ("numpy", "rawpy"):
            raise ImportError(f"simulated missing {name}")
        return real_import(name, package)

    monkeypatch.setattr(importlib, "import_module", _fail_optional)
    with pytest.raises(RefusalError) as exc:
        prep_ir_raw(tmp_path / "missing.cr3", tmp_path / "out.tif")
    assert exc.value.capability in ("optional_dependency:numpy", "optional_dependency:rawpy")
    assert "edsdk-bridge[imaging]" in str(exc.value)


def test_cli_imaging_status_json(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli_main(["--json", "imaging-status"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert "720nm_classic" in payload["ir_presets"]
    assert "packages" in payload["imaging"]


@pytest.mark.skipif(not imaging_status()["live_preview_ready"], reason="optional [imaging] not installed")
def test_evf_ir_transform_focus_score_and_fits_writer(tmp_path: Path) -> None:
    import numpy as np
    from PIL import Image

    # 1. Pure red/blue synthetic JPEG -> ir_false_color swaps R<->B cleanly
    arr = np.zeros((64, 64, 3), dtype=np.uint8)
    arr[:, :32, 0] = 220  # bright red left half
    arr[:, 32:, 2] = 220  # bright blue right half
    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="JPEG", quality=98)
    src_jpg = buf.getvalue()

    assert transform_evf_ir_jpeg(src_jpg, mode="none") == src_jpg
    swapped_jpg = transform_evf_ir_jpeg(src_jpg, mode="ir_false_color")
    swapped = np.asarray(Image.open(io.BytesIO(swapped_jpg)).convert("RGB"))
    # Left half was red -> after R<->B swap its blue channel exceeds its red channel
    assert float(np.mean(swapped[:, :30, 2])) > float(np.mean(swapped[:, :30, 0]))

    mono_jpg = transform_evf_ir_jpeg(src_jpg, mode="ir_mono")
    assert mono_jpg.startswith(b"\xff\xd8")
    stretch_jpg = transform_evf_ir_jpeg(src_jpg, mode="astro_stretch")
    assert stretch_jpg.startswith(b"\xff\xd8")

    # 2. Focus scoring: sharp checkerboard >> smooth gradient, plus synthetic star HFR
    checker = (((np.indices((128, 128)).sum(axis=0) // 4) % 2) * 240).astype(np.uint8)
    smooth = np.full((128, 128), 120, dtype=np.uint8)
    b_sharp, b_flat = io.BytesIO(), io.BytesIO()
    Image.fromarray(checker, mode="L").save(b_sharp, format="JPEG", quality=95)
    Image.fromarray(smooth, mode="L").save(b_flat, format="JPEG", quality=95)
    s_sharp = score_evf_focus(b_sharp.getvalue())
    s_flat = score_evf_focus(b_flat.getvalue())
    assert s_sharp.tenengrad > s_flat.tenengrad * 50.0
    assert s_sharp.laplacian_var > s_flat.laplacian_var * 50.0

    yy, xx = np.mgrid[0:128, 0:128]
    star = np.clip(10.0 + 230.0 * np.exp(-((yy - 64) ** 2 + (xx - 64) ** 2) / (2.0 * 2.5**2)), 0, 255).astype(np.uint8)
    b_star = io.BytesIO()
    Image.fromarray(star, mode="L").save(b_star, format="JPEG", quality=98)
    s_star = score_evf_focus(b_star.getvalue())
    assert s_star.star_hfr_px is not None
    assert 1.5 <= s_star.star_hfr_px <= 5.0

    # 3. Pure-NumPy 16-bit FITS writer round-trip verification
    cfa = np.array([[0, 1000, 32768, 65535], [123, 4567, 40000, 60000]], dtype=np.uint16)
    fits_path = write_fits_16bit(
        tmp_path / "test_cfa.fits",
        cfa,
        headers={"IMAGETYP": "LIGHT", "BAYERPAT": "RGGB", "INSTRUME": "Canon EOS R100", "EXPTIME": 30.0},
    )
    raw_bytes = fits_path.read_bytes()
    assert len(raw_bytes) % 2880 == 0
    hdr = raw_bytes[:2880].decode("ascii")
    assert "SIMPLE  =                    T" in hdr
    assert "BITPIX  =                   16" in hdr
    assert "BZERO   =                32768" in hdr
    assert "BAYERPAT= 'RGGB    '" in hdr
    pixels_i16 = struct.unpack(">8h", raw_bytes[2880 : 2880 + 16])
    recovered = [v + 32768 for v in pixels_i16]
    assert recovered == [0, 1000, 32768, 65535, 123, 4567, 40000, 60000]
