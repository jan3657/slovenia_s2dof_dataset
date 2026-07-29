"""Probe check tests. Every check is pure over already-fetched inputs, so the
whole suite runs offline.

    python -m pytest data/aerial/tests/test_probe_checks.py -v
"""
from __future__ import annotations

import math

import numpy as np
import pytest

from data.aerial.probe.checks import (
    FIDELITY_LOSSY_PSNR_DB, FIDELITY_SAFE_PSNR_DB, GATING_CHECKS,
    MAX_DARK_FRACTION, MAX_SATURATED_FRACTION, check_georeferencing,
    check_metadata_completeness, check_native_read, check_overview_fidelity,
    check_pixel_semantics, check_radiometry, check_reproducibility,
    check_throughput, psnr, ssim,
)
from data.aerial.types import NativeRead, Provenance, Radiometry, SourceTile

RNG = np.random.default_rng(7)


def _rad(bands=("R", "G", "B"), dtype="uint8", nodata=None, bit_depth=8):
    return Radiometry(dtype=dtype, bit_depth=bit_depth, nodata=nodata, band_order=bands,
                      colour_space="sRGB", scale=(1.0,) * len(bands),
                      offset=(0.0,) * len(bands), codec="jpeg")


def _prov(transform=(0.5, 0, 500000.0, 0, -0.5, 101024.0), gsd=0.5):
    return Provenance(source_id="s", product_id="p", route_id="r", tile_id="t",
                      native_window=(0, 0, 64, 64), level=None, transform=transform,
                      crs="EPSG:3794", source_file_sha256=None,
                      licence_ref="l@2026-07-29", route_rendered=False,
                      delivered_gsd_m=gsd)


def _read(px=None, rad=None, prov=None, valid=None):
    px = RNG.integers(0, 255, (64, 64, 3), dtype=np.uint8) if px is None else px
    valid = np.ones(px.shape[:2], bool) if valid is None else valid
    return NativeRead(pixels=px, valid=valid, radiometry=rad or _rad(),
                      provenance=prov or _prov())


def test_gating_checks_are_the_five_named_in_the_design():
    assert GATING_CHECKS == ("reachability", "discovery", "native_read",
                             "pixel_semantics", "georeferencing")


# ── native_read ───────────────────────────────────────────────────────────────
def test_native_read_passes_when_declaration_matches():
    r = check_native_read(_read(), expect_bands=3, expect_dtype="uint8", expect_nodata=None)
    assert r.status == "pass"


def test_native_read_fails_on_band_count_mismatch():
    r = check_native_read(_read(), expect_bands=4, expect_dtype="uint8", expect_nodata=None)
    assert r.status == "fail" and "band" in r.detail.lower()


def test_native_read_fails_on_dtype_mismatch():
    r = check_native_read(_read(), expect_bands=3, expect_dtype="uint16", expect_nodata=None)
    assert r.status == "fail" and "dtype" in r.detail.lower()


def test_native_read_fails_on_nodata_mismatch():
    """expect_nodata is a declared value that must match what the read actually
    carries (design §8.1: 'shape/dtype/bands/nodata match declared values')."""
    read = _read(rad=_rad(nodata=0.0))
    r = check_native_read(read, expect_bands=3, expect_dtype="uint8", expect_nodata=255.0)
    assert r.status == "fail" and "nodata" in r.detail.lower()


# ── pixel_semantics ───────────────────────────────────────────────────────────
def test_pixel_semantics_passes_on_declared_rgb():
    r = check_pixel_semantics(_read(), expect_band_order=("R", "G", "B"))
    assert r.status == "pass"


def test_pixel_semantics_fails_when_band_order_differs():
    r = check_pixel_semantics(_read(rad=_rad(bands=("B", "G", "R"))),
                              expect_band_order=("R", "G", "B"))
    assert r.status == "fail"


def test_pixel_semantics_fails_on_a_constant_band():
    px = RNG.integers(0, 255, (64, 64, 3), dtype=np.uint8)
    px[:, :, 1] = 17
    r = check_pixel_semantics(_read(px=px), expect_band_order=("R", "G", "B"))
    assert r.status == "fail" and "constant" in r.detail.lower()


# ── georeferencing ────────────────────────────────────────────────────────────
def test_georeferencing_passes_when_corners_land_where_requested():
    r = check_georeferencing(_read(), (500000.0, 100992.0, 500032.0, 101024.0))
    assert r.status == "pass"


def test_georeferencing_fails_when_the_transform_is_displaced():
    read = _read(prov=_prov(transform=(0.5, 0, 999999.0, 0, -0.5, 101024.0)))
    r = check_georeferencing(read, (500000.0, 100992.0, 500032.0, 101024.0))
    assert r.status == "fail"


# ── radiometry ────────────────────────────────────────────────────────────────
def test_radiometry_fails_on_an_all_zero_image():
    r = check_radiometry(_read(px=np.zeros((64, 64, 3), np.uint8)))
    assert r.status == "fail"


def test_radiometry_reports_saturation_fraction():
    px = RNG.integers(0, 200, (64, 64, 3), dtype=np.uint8)
    px[:32] = 255
    r = check_radiometry(_read(px=px))
    assert r.metrics["saturated_fraction"] > 0.4


def test_radiometry_fails_on_excessive_saturation():
    """~70% of the frame fully saturated - the signature of a blank/error tile
    or a WMS placeholder, not of legitimate terrain content."""
    px = RNG.integers(0, 254, (64, 64, 3), dtype=np.uint8)
    px[:45] = 255
    r = check_radiometry(_read(px=px))
    assert r.status == "fail"
    assert r.metrics["saturated_fraction"] > MAX_SATURATED_FRACTION


def test_radiometry_fails_on_excessive_darkness():
    """~70% of the frame fully crushed to black."""
    px = RNG.integers(1, 255, (64, 64, 3), dtype=np.uint8)
    px[:45] = 0
    r = check_radiometry(_read(px=px))
    assert r.status == "fail"
    assert r.metrics["dark_fraction"] > MAX_DARK_FRACTION


def test_radiometry_passes_on_legitimate_high_contrast_imagery():
    """A frame with real bright (snow) and dark (shadow) regions, each well
    under the threshold, must still pass - the gate targets majority
    saturation/crush, not the mere presence of extremes."""
    px = RNG.integers(50, 205, (64, 64, 3), dtype=np.uint8)
    px[:19] = 255   # ~30% bright/snow
    px[19:38] = 0   # ~30% shadow
    r = check_radiometry(_read(px=px))
    assert r.metrics["saturated_fraction"] < MAX_SATURATED_FRACTION
    assert r.metrics["dark_fraction"] < MAX_DARK_FRACTION
    assert r.status == "pass"


# ── overview fidelity ─────────────────────────────────────────────────────────
def test_psnr_of_identical_arrays_is_infinite():
    a = RNG.integers(0, 255, (32, 32, 3), dtype=np.uint8)
    assert psnr(a, a) == float("inf")


def test_ssim_of_identical_arrays_is_one():
    a = RNG.integers(0, 255, (32, 32, 3), dtype=np.uint8)
    assert ssim(a, a) == pytest.approx(1.0, abs=1e-6)


def test_overview_fidelity_classifies_identical_reads_as_safe():
    px = RNG.integers(0, 255, (64, 64, 3), dtype=np.uint8)
    r = check_overview_fidelity(_read(px=px), _read(px=px), target_gsd_m=1.0)
    assert r.status == "pass"
    assert r.metrics["classification"] == "safe"


def test_overview_fidelity_classifies_heavy_divergence_as_unusable():
    a = RNG.integers(0, 255, (64, 64, 3), dtype=np.uint8)
    b = RNG.integers(0, 255, (64, 64, 3), dtype=np.uint8)
    r = check_overview_fidelity(_read(px=a), _read(px=b), target_gsd_m=1.0)
    assert r.metrics["classification"] == "unusable"
    assert r.status == "fail"


def test_overview_fidelity_classifies_mild_divergence_as_lossy():
    """A lossy-but-recognisable overview - the LINZ WEBP case (design §8.2)."""
    a = RNG.integers(60, 190, (64, 64, 3), dtype=np.uint8)
    noise = RNG.normal(0, 6, a.shape)
    b = np.clip(a.astype(float) + noise, 0, 255).astype(np.uint8)
    r = check_overview_fidelity(_read(px=a), _read(px=b), target_gsd_m=1.0)
    assert r.metrics["classification"] == "lossy"


def test_overview_fidelity_classifies_exact_45db_boundary_as_safe():
    """Pins the >= at the safe/lossy boundary: a refactor to `>` would flip
    this exact-45.0dB case to "lossy" and this test would catch it.

    MSE is solved analytically from the PSNR formula
    (MSE = max_value**2 / 10**(P/10)) rather than approximated by noise, and
    a constant per-pixel offset of sqrt(MSE) reproduces that MSE exactly
    (mean of a constant squared is that constant squared), so the resulting
    PSNR is exactly 45.0 dB to within float64 rounding (verified below at
    the psnr()-output level to be bit-exact for this construction)."""
    mse_target = (255.0 ** 2) / (10 ** (FIDELITY_SAFE_PSNR_DB / 10.0))
    diff = mse_target ** 0.5
    shape = (8, 8, 3)
    a = np.zeros(shape, dtype=np.float64)
    b = np.full(shape, diff, dtype=np.float64)
    r = check_overview_fidelity(_read(px=a), _read(px=b), target_gsd_m=1.0)
    assert r.metrics["psnr_db"] == pytest.approx(45.0, abs=1e-9)
    assert r.metrics["classification"] == "safe"
    assert r.status == "pass"


def test_overview_fidelity_classifies_exact_30db_boundary_as_lossy():
    """Pins the >= at the lossy/unusable boundary. Unlike the 45.0dB case,
    255**2/1000 == 65.025 exactly, and putting the entire diff (255) on a
    single element out of 1000 total gives sum-of-squares == 65025 exactly,
    so MSE == 65.025 and PSNR == 10*log10(1000) == 30.0 exactly (verified
    bit-exact for this construction, unlike the 45.0dB case which requires
    an irrational MSE and is only exact to float64 rounding)."""
    shape = (25, 40, 1)
    a = np.zeros(shape, dtype=np.uint8)
    b = np.zeros(shape, dtype=np.uint8)
    b[0, 0, 0] = 255
    rad1 = _rad(bands=("K",))
    r = check_overview_fidelity(_read(px=a, rad=rad1), _read(px=b, rad=rad1), target_gsd_m=1.0)
    assert r.metrics["psnr_db"] == pytest.approx(30.0, abs=1e-9)
    assert r.metrics["classification"] == "lossy"
    assert r.status == "pass"


def test_overview_fidelity_uses_bit_depth_not_a_hardcoded_255_max():
    """A 16-bit product (e.g. NIR) must be scored against MAX=65535, not the
    8-bit MAX=255 the module used to hardcode. b = a + 1 everywhere gives
    MSE == 1 exactly, so the correct PSNR is 20*log10(65535) =~ 96.33 dB; an
    implementation still assuming 255 would instead compute
    20*log10(255) =~ 48.13 dB, a difference this test would catch."""
    a = RNG.integers(1000, 60000, (64, 64, 3), dtype=np.uint16)
    b = (a + 1).astype(np.uint16)
    rad16 = _rad(dtype="uint16", bit_depth=16)
    r = check_overview_fidelity(_read(px=a, rad=rad16), _read(px=b, rad=rad16),
                                target_gsd_m=1.0)
    expected_psnr = 20.0 * math.log10(65535)
    assert r.metrics["psnr_db"] == pytest.approx(expected_psnr, rel=1e-9)
    assert r.metrics["max_value"] == 65535.0


def test_psnr_respects_an_explicit_max_value():
    a = np.array([[0]], dtype=np.uint16)
    b = np.array([[1]], dtype=np.uint16)
    assert psnr(a, b, max_value=65535.0) == pytest.approx(20 * math.log10(65535), rel=1e-9)


# ── reproducibility ───────────────────────────────────────────────────────────
def test_reproducibility_first_run_records_no_previous():
    r = check_reproducibility("abc", None, None)
    assert r.status == "pass"
    assert r.metrics["changed_since"] is None


def test_reproducibility_passes_when_hash_matches_previous_run():
    r = check_reproducibility("abc", "abc", "run_2026-07-01")
    assert r.status == "pass" and r.metrics["changed_since"] is None


def test_reproducibility_flags_a_changed_hash_against_the_previous_run():
    """No wall-clock wait: comparison is against the previous scheduled run."""
    r = check_reproducibility("abc", "xyz", "run_2026-07-01")
    assert r.status == "fail"
    assert r.metrics["changed_since"] == "run_2026-07-01"


# ── metadata completeness ─────────────────────────────────────────────────────
def _tile(precision, start=None):
    from datetime import date
    return SourceTile(source_id="s", product_id="p", tile_id="t", bbox=(0, 0, 1, 1),
                      tile_crs="EPSG:3794", native_gsd_m=0.5,
                      acquired_start=start or (date(2023, 4, 12) if precision == "day" else None),
                      acquired_end=start or (date(2023, 4, 12) if precision == "day" else None),
                      acquired_precision=precision, href="https://x")


def test_metadata_completeness_passes_on_day_precision():
    assert check_metadata_completeness(_tile("day"), external_date_table=False).status == "pass"


def test_metadata_completeness_fails_on_range_without_an_external_table():
    r = check_metadata_completeness(_tile("range"), external_date_table=False)
    assert r.status == "fail"


def test_metadata_completeness_passes_on_range_with_an_external_table():
    """SI DOF: dates come from the verified TTN5 formula, not the service."""
    r = check_metadata_completeness(_tile("range"), external_date_table=True)
    assert r.status == "pass"


# ── throughput ────────────────────────────────────────────────────────────────
def test_throughput_reports_km2_per_hour():
    r = check_throughput(bytes_moved=6_500_000, seconds=10.0, km2=1.048576)
    assert r.status == "pass"
    assert r.metrics["km2_per_hour"] == pytest.approx(1.048576 * 360.0, rel=1e-6)


def test_throughput_fails_on_zero_elapsed_time():
    r = check_throughput(bytes_moved=1, seconds=0.0, km2=1.0)
    assert r.status == "fail"
