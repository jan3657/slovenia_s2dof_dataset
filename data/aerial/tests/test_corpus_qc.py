"""Parent §9 quality rejection checks.

Synthetic images only: every failure mode is constructed, so a threshold
change shows up as a test failure rather than as a silent corpus change.

    python -m pytest data/aerial/tests/test_corpus_qc.py -v
"""
from __future__ import annotations

import numpy as np

from data.aerial.corpus.qc import (
    BORDER_FLAT_ROWS, FALSE_COLOUR_MAX_RG_CORR, MAX_BAND_SATURATED_FRACTION,
    MAX_BORDER_RING_INVALID_FRACTION, MAX_COLOUR_CAST,
    MAX_EDGE_LINE_INVALID_FRACTION, MAX_INVALID_FRACTION, QC_GAPS, QC_REASONS,
    check_colour_failure, check_false_colour, check_missing_pixels,
    check_oblique, check_orthorectification, check_source_border, luma,
)
from data.aerial.grid.resample import MIN_VALID_FRACTION
from data.aerial.types import Provenance

N = 256


def _rng():
    return np.random.default_rng(0)


def _natural(n=N):
    """A plausible aerial frame: correlated channels, real texture."""
    rng = _rng()
    base = rng.integers(60, 190, size=(n, n), dtype=np.int32)
    out = np.stack([np.clip(base + 12, 0, 255), base, np.clip(base - 12, 0, 255)],
                   axis=2)
    return out.astype(np.uint8)


def _all_valid(n=N):
    return np.ones((n, n), bool)


def _prov(transform=(1.0, 0.0, 460_800.0, 0.0, -1.0, 101_376.0),
          window=(0, 0, 1024, 1024)):
    return Provenance(source_id="si_dof", product_id="dof050", route_id="r",
                      tile_id="t", native_window=window, level=None,
                      transform=transform, crs="EPSG:3794",
                      source_file_sha256=None, licence_ref="lic@2026-07-29",
                      route_rendered=False, delivered_gsd_m=1.0)


def test_every_reason_a_check_can_emit_is_declared():
    for name in ("missing_pixels", "source_border", "false_colour", "colour_failure",
                 "oblique_imagery", "orthorectification_error"):
        assert name in QC_REASONS


def test_the_watermark_gap_is_declared_not_silently_skipped():
    """Parent §9 lists watermarks; no detector exists (three failed attempts).
    Recording it as a gap is the honest alternative to a check that pretends."""
    joined = " ".join(QC_GAPS).lower()
    assert "watermark" in joined
    assert "orthorect" in joined


def test_the_watermark_gap_names_where_the_property_is_actually_established():
    """Watermarking is a route-and-level property, measured once per route on
    real pixels, not a per-crop one. The gap text must point there so nobody
    reads the absence of a per-crop check as an oversight."""
    joined = " ".join(QC_GAPS).lower()
    assert "probe" in joined and "route" in joined


def test_the_measured_limits_of_the_colour_checks_are_declared_too():
    """Both colour checks have a documented population overlap. A gap list
    that only names the checks we never wrote would understate what QC misses."""
    joined = " ".join(QC_GAPS).lower()
    assert "false colour" in joined
    assert "colour failure" in joined and "overlap" in joined


def test_luma_is_the_standard_weighting():
    px = np.zeros((1, 1, 3), np.uint8)
    px[0, 0] = (255, 0, 0)
    assert abs(float(luma(px)[0, 0]) - 76.245) < 0.01


# ── missing pixels ────────────────────────────────────────────────────────────
def test_a_fully_valid_crop_passes_the_missing_pixel_check():
    assert check_missing_pixels(_all_valid()).status == "pass"


def test_any_meaningful_invalid_area_is_rejected():
    valid = _all_valid()
    valid[:20, :] = False        # ~7.8% invalid, above the 2% tolerance
    r = check_missing_pixels(valid)
    assert r.status == "fail" and r.name == "missing_pixels"
    assert r.metrics["invalid_fraction"] > MAX_INVALID_FRACTION


def test_a_negligible_speckle_of_invalid_pixels_is_tolerated():
    valid = _all_valid()
    valid[0, :10] = False
    assert check_missing_pixels(valid).status == "pass"


def test_qc_is_strictly_stricter_than_the_resample_valid_fraction_floor():
    """Design §5 invariant 3 rejects below MIN_VALID_FRACTION; parent §9
    rejects missing pixels outright. QC must therefore be the tighter of the
    two, or the resample floor would be doing QC's job."""
    assert MAX_INVALID_FRACTION < 1.0 - MIN_VALID_FRACTION


# ── source borders ────────────────────────────────────────────────────────────
def test_a_clean_frame_has_no_source_border():
    assert check_source_border(_natural(), _all_valid()).status == "pass"


def test_an_invalid_ring_at_the_frame_edge_is_a_source_border():
    valid = _all_valid()
    valid[:3, :] = False
    valid[:, :3] = False
    r = check_source_border(_natural(), valid)
    assert r.status == "fail" and r.name == "source_border"


def test_a_flat_burned_in_edge_band_is_a_source_border():
    """Fully 'valid' pixels that are a constant strip along the frame edge are
    a burned-in border, which the valid mask cannot see."""
    img = _natural()
    img[:6, :, :] = 0
    r = check_source_border(img, _all_valid())
    assert r.status == "fail"
    assert r.metrics["flat_edge_rows"] >= 6


def test_a_thin_collar_on_one_edge_is_still_a_source_border():
    """Two invalid lines on one edge are only 0.2% of a 1024 crop - well
    under what `check_missing_pixels` tolerates - so if the border check does
    not catch them, nothing does."""
    valid = _all_valid(1024)
    valid[:, :2] = False
    r = check_source_border(_natural(1024), valid)
    assert r.status == "fail" and r.name == "source_border"
    assert r.metrics["ring_invalid_fraction"] < MAX_BORDER_RING_INVALID_FRACTION


def test_invalid_speckle_at_the_coverage_limit_is_not_a_source_border():
    """The negative that fixes the threshold: 2% of the frame invalid, spread
    uniformly, is the most speckle QC ever tolerates and must not read as a
    border."""
    rng = np.random.default_rng(5)
    valid = rng.random((N, N)) >= 0.02
    r = check_source_border(_natural(), valid)
    assert r.status == "pass"
    assert r.metrics["edge_line_invalid_fraction"] < MAX_EDGE_LINE_INVALID_FRACTION


def test_a_dark_but_textured_edge_is_not_a_source_border():
    """Deep water or shadow at the frame edge is dark, but it is not
    CONSTANT. Only the absence of variation makes a border."""
    rng = np.random.default_rng(7)
    img = _natural()
    img[:12, :, :] = np.clip(
        rng.normal(18.0, 4.0, size=(12, N, 3)), 0, 255).astype(np.uint8)
    r = check_source_border(img, _all_valid())
    assert r.status == "pass"
    assert r.metrics["flat_edge_rows"] < BORDER_FLAT_ROWS


def test_the_calmest_plausible_real_surface_is_not_a_burned_in_border():
    """The negative that fixes BORDER_FLAT_STD: 1.5 DN of sensor noise over a
    full 1024-px line measures 1.01 DN of line std. A threshold at the plan's
    1.0 would sit 0.7% away from it; 0.5 leaves a 2x margin."""
    rng = np.random.default_rng(9)
    img = _natural(1024)
    img[:12, :, :] = np.clip(
        rng.normal(60.0, 1.5, size=(12, 1024, 3)), 0, 255).astype(np.uint8)
    r = check_source_border(img, _all_valid(1024))
    assert r.status == "pass"
    assert r.metrics["flat_edge_rows"] == 0


# ── false colour ──────────────────────────────────────────────────────────────
def test_natural_rgb_is_not_false_colour():
    assert check_false_colour(_natural(), _all_valid()).status == "pass"


def test_colour_infrared_is_rejected_as_false_colour():
    """NIR in the red channel: red dominates and decorrelates from green."""
    rng = _rng()
    img = np.stack([rng.integers(150, 255, (N, N)),
                    rng.integers(60, 110, (N, N)),
                    rng.integers(50, 100, (N, N))], axis=2).astype(np.uint8)
    r = check_false_colour(img, _all_valid())
    assert r.status == "fail" and r.name == "false_colour"


def test_a_red_dominant_but_correlated_frame_is_not_false_colour():
    """Bare red soil / terracotta roofs: red leads by a lot, but the channels
    still track each other. Both halves of the test must hold, or every warm
    scene in the southern block would be thrown away."""
    rng = np.random.default_rng(11)
    base = rng.integers(60, 190, size=(N, N), dtype=np.int32)
    img = np.stack([np.clip(base + 60, 0, 255), base, np.clip(base - 20, 0, 255)],
                   axis=2).astype(np.uint8)
    r = check_false_colour(img, _all_valid())
    assert r.status == "pass"
    assert r.metrics["corr_rg"] > FALSE_COLOUR_MAX_RG_CORR


# ── colour failures ───────────────────────────────────────────────────────────
def test_a_normal_frame_has_no_colour_failure():
    assert check_colour_failure(_natural(), _all_valid()).status == "pass"


def test_a_dead_channel_is_a_colour_failure():
    img = _natural()
    img[..., 2] = 128
    r = check_colour_failure(img, _all_valid())
    assert r.status == "fail" and r.name == "colour_failure"
    assert "constant" in r.detail


def test_a_clipped_channel_is_a_colour_failure():
    rng = _rng()
    img = _natural()
    mask = rng.random((N, N)) < 0.4
    img[..., 0][mask] = 255
    r = check_colour_failure(img, _all_valid())
    assert r.status == "fail" and "saturat" in r.detail


def test_a_strong_global_cast_is_a_colour_failure():
    rng = _rng()
    img = np.stack([rng.integers(190, 230, (N, N)),
                    rng.integers(80, 120, (N, N)),
                    rng.integers(80, 120, (N, N))], axis=2).astype(np.uint8)
    r = check_colour_failure(img, _all_valid())
    assert r.status == "fail" and "cast" in r.detail


def test_bright_snow_is_not_a_clipped_channel_failure():
    """Parent §8 permits snow. Realistic bright snow saturates 5.6% of each
    band, 6x below the threshold; the clipped-channel fixture above reaches
    39.8%."""
    rng = np.random.default_rng(3)
    img = np.clip(np.stack([rng.normal(235, 12, (N, N))] * 3, axis=2), 0, 255
                  ).astype(np.uint8)
    r = check_colour_failure(img, _all_valid())
    assert r.status == "pass"
    assert max(r.metrics["band_saturated_fraction"]) < MAX_BAND_SATURATED_FRACTION


def test_red_soil_survives_the_colour_cast_test():
    """The negative that fixes MAX_COLOUR_CAST. Terracotta measures a 0.338
    cast against the broken red-cast frame's 0.539 - the two populations have
    no clean gap, so the threshold sits at their geometric midpoint and this
    test pins the legitimate side of it."""
    rng = np.random.default_rng(11)
    base = rng.integers(60, 190, size=(N, N), dtype=np.int32)
    img = np.stack([np.clip(base + 60, 0, 255), base, np.clip(base - 20, 0, 255)],
                   axis=2).astype(np.uint8)
    r = check_colour_failure(img, _all_valid())
    assert r.status == "pass"
    assert 0.30 < r.metrics["colour_cast"] < MAX_COLOUR_CAST


def test_a_leaf_on_green_dominant_frame_is_not_a_colour_failure():
    """Summer vegetation is genuinely green-biased. It must survive the cast
    test, or parent §8's leaf-on season would be unreachable."""
    rng = np.random.default_rng(13)
    img = np.stack([rng.integers(70, 130, (N, N)),
                    rng.integers(95, 165, (N, N)),
                    rng.integers(55, 110, (N, N))], axis=2).astype(np.uint8)
    r = check_colour_failure(img, _all_valid())
    assert r.status == "pass"
    assert r.metrics["colour_cast"] < MAX_COLOUR_CAST
    assert max(r.metrics["band_saturated_fraction"]) < MAX_BAND_SATURATED_FRACTION


# ── metadata-driven checks ────────────────────────────────────────────────────
def test_ortho_geometry_passes_the_oblique_check():
    assert check_oblique("ortho").status == "pass"
    assert check_oblique("true_ortho").status == "pass"


def test_frame_geometry_is_rejected_as_oblique():
    r = check_oblique("frame")
    assert r.status == "fail" and r.name == "oblique_imagery"


def test_an_unknown_geometry_is_rejected_rather_than_assumed_ortho():
    assert check_oblique("").status == "fail"
    assert check_oblique("unknown").status == "fail"


def test_a_correctly_placed_read_passes_the_orthorectification_check():
    bbox = (460_800.0, 100_352.0, 461_824.0, 101_376.0)
    assert check_orthorectification(_prov(), bbox).status == "pass"


def test_a_displaced_read_is_an_orthorectification_error():
    bbox = (460_800.0, 100_352.0, 461_824.0, 101_376.0)
    shifted = _prov(transform=(1.0, 0.0, 460_812.0, 0.0, -1.0, 101_376.0))
    r = check_orthorectification(shifted, bbox)
    assert r.status == "fail" and r.name == "orthorectification_error"
    assert r.metrics["max_corner_delta_m"] >= 12.0


def test_the_orthorectification_check_reads_the_native_window_not_the_crop_size():
    """A 0.5 m source delivers the same ground from a 2048 px window. The
    check must use the native transform with the native window, or every
    finer-than-1 m source would look displaced by half a crop."""
    bbox = (460_800.0, 100_352.0, 461_824.0, 101_376.0)
    half_metre = _prov(transform=(0.5, 0.0, 460_800.0, 0.0, -0.5, 101_376.0),
                       window=(0, 0, 2048, 2048))
    assert check_orthorectification(half_metre, bbox).status == "pass"
