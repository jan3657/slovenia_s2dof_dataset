"""Parent §9 quality rejection checks.

Synthetic images only: every failure mode is constructed, so a threshold
change shows up as a test failure rather than as a silent corpus change.

    python -m pytest data/aerial/tests/test_corpus_qc.py -v
"""
from __future__ import annotations

import numpy as np
import pytest

from data.aerial.corpus.qc import (
    BORDER_FLAT_ROWS, FALSE_COLOUR_MAX_RG_CORR, MAX_BAND_SATURATED_FRACTION,
    MAX_BORDER_RING_INVALID_FRACTION, MAX_COLOUR_CAST,
    MAX_EDGE_LINE_INVALID_FRACTION, MAX_INVALID_FRACTION, ORTHO_TOL_M,
    QC_GAPS, QC_REASONS,
    check_colour_failure, check_false_colour, check_missing_pixels,
    check_oblique, check_orthorectification, check_source_border, luma,
    uncovered_gap_m,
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


def test_a_south_up_read_covers_its_ground_like_any_other():
    """A south-up raster is not a defective one.

    AT BEV's national DOP BigTIFFs store row 0 at the SOUTHERN edge: `e` is
    positive and `f` is the south edge, not the north. `affine_window` and
    `probe/checks` were both taught to sort the corners rather than name them
    positionally; `delivered_bbox` was not, and returned an inverted box whose
    `uncovered_gap_m` came back as the full crop height.

    That fabricates an `orthorectification_error` on every crop from a source
    whose georeferencing is perfectly correct - which reads as "this publisher
    is broken" and invites dropping a good source.
    """
    bbox = (460_800.0, 100_352.0, 461_824.0, 101_376.0)
    south_up = _prov(transform=(1.0, 0.0, 460_800.0, 0.0, 1.0, 100_352.0))
    r = check_orthorectification(south_up, bbox)
    assert r.status == "pass", r.detail
    assert r.metrics["uncovered_gap_m"] == 0.0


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


def test_a_tile_grid_mosaic_that_contains_the_crop_is_not_an_ortho_error():
    """The negative measured on real crops. On the first live run this check
    rejected ALL 16 nl_pdok crops, with corner displacements of 34.2 to 105.9
    m - a source rejected wholesale, which is nearly always the check being
    wrong rather than the source being wholly defective.

    It was. The PDOK route is WMTS (`drivers/raster/wmts_tile.py`), which can
    only fetch WHOLE TILES, so its native window is the tile MOSAIC that
    covers the request and its transform is that mosaic's origin. The crop is
    then cut out of the mosaic by ground coordinates. Measured on
    ortho25__epsg28992__182_447: 2816 px at 0.42 m = 1182.72 m of mosaic
    delivered for a 1024 m crop, the crop sitting 79.68 m inside it. The
    requested ground arrived in full every time; what the check measured was
    tile-grid padding.

    The auditable question is not "is the delivered extent equal to the
    request" - only a route that happens to read native pixel windows can
    satisfy that - but "did the source deliver all the ground the crop asked
    for". Measured shortfall on all 162 real crops: 0.10 m worst case
    (us_naip, a 0.6 m window snapped to whole native pixels), against a 1.0 m
    tolerance - a 10x margin. The nl_pdok mosaics have a shortfall of -1.6 to
    -68.2 m, i.e. that much ground to spare on their tightest side.
    """
    bbox = (121_856.0, 486_400.0, 122_880.0, 487_424.0)
    pdok = _prov(transform=(0.42, 0.0, 121_776.32, 0.0, -0.42, 487_514.56),
                 window=(0, 0, 2816, 2816))
    r = check_orthorectification(pdok, bbox)
    assert r.status == "pass"
    assert r.metrics["max_corner_delta_m"] > 34.0     # still reported, honestly
    assert r.metrics["ground_shortfall_m"] < 0.0      # and it is padding, not loss


def test_a_native_window_snapped_to_whole_pixels_is_not_an_ortho_error():
    """us_naip reads a 0.6 m COG window snapped to whole native pixels, so the
    delivered extent misses the requested one by up to 0.10 m - measured on all
    74 real NAIP crops, max 0.10 m. That is a sixth of a native pixel and must
    stay well inside tolerance."""
    bbox = (460_800.0, 100_352.0, 461_824.0, 101_376.0)
    snapped = _prov(transform=(0.6, 0.0, 460_800.1, 0.0, -0.6, 101_375.9),
                    window=(0, 0, 1707, 1707))
    r = check_orthorectification(snapped, bbox)
    assert r.status == "pass"
    assert 0.0 < r.metrics["ground_shortfall_m"] <= 0.2


def test_a_read_that_misses_the_requested_ground_is_still_an_ortho_error():
    """The positive that keeps the check discriminating: a mosaic that is
    displaced far enough to leave part of the crop uncovered fails, however
    large the mosaic is."""
    bbox = (121_856.0, 486_400.0, 122_880.0, 487_424.0)
    displaced = _prov(transform=(0.42, 0.0, 121_776.32 + 200.0, 0.0, -0.42,
                                 487_514.56),
                      window=(0, 0, 2816, 2816))
    r = check_orthorectification(displaced, bbox)
    assert r.status == "fail" and r.name == "orthorectification_error"
    assert r.metrics["ground_shortfall_m"] > 100.0


# ── mosaicked crops: the negatives measured on the first complete live run ────
# A crop assembled from several source tiles carries one Provenance PER
# CONTRIBUTING READ, and each read is clipped to the ground ITS OWN TILE
# declares (`fetch._read_crop`), never to the whole crop. The check therefore
# has to measure the ground the reads deliver TOGETHER. Measured on the 242
# real crops of the first complete run: every one of the 48 crops the check
# rejected was a mosaic, and no single-tile crop failed at all (48/48).
#
# The fixtures below are the real transforms and native windows of three of
# those rejected crops, copied from their ingest sidecars.


def _prov_from(transform, window):
    return _prov(transform=tuple(transform), window=tuple(window))


# swissimage_dop10__epsg2056__2539_1182: 4 x 1 km swisstopo tiles under a
# 1024 m crop, delivered_gsd 0.1 m, valid_fraction 1.0. The PRIMARY read
# covers the crop's south-east 960 x 632 m; the live check read that alone and
# called the other 392 m of ground - which arrived, from the other three tiles
# - a shortfall.
_SWISSTOPO_BBOX = (2_599_936.0, 1_210_368.0, 2_600_960.0, 1_211_392.0)
_SWISSTOPO_READS = (
    ((0.1, 0.0, 2_599_999.991149559, 0.0, -0.1, 1_211_000.0781182845),
     (0, 0, 9600, 6321)),
    ((0.1, 0.0, 2_599_999.9881213317, 0.0, -0.1, 1_211_392.0),
     (0, 6080, 9600, 3921)),
    ((0.1, 0.0, 2_599_936.0, 0.0, -0.1, 1_211_000.102459672),
     (9360, -1, 640, 6321)),
    ((0.1, 0.0, 2_599_936.0, 0.0, -0.1, 1_211_392.0),
     (9360, 6080, 640, 3921)),
)

# dof050__epsg3794__451_100: two SI DOF sheets meeting east-west across the
# crop, cut out of whole-sheet reads at 0.5 m. Primary shortfall 424.0 m -
# exactly the northern half the second sheet supplies.
_SI_DOF_BBOX = (461_824.0, 102_400.0, 462_848.0, 103_424.0)
_SI_DOF_READS = (
    ((0.5, 0.0, 461_824.0, 0.0, -0.5, 103_000.0), (148, 0, 2048, 1200)),
    ((0.5, 0.0, 461_824.0, 0.0, -0.5, 103_424.0), (148, 5152, 2048, 848)),
)

# nz_imagery__epsg2193__1173_4925: the WORST real gap in the whole population.
# Two LINZ tiles at 0.25 m; the eastern read's COG window is snapped to whole
# native pixels, so the mosaic stops 0.1021 m short of the crop's east edge -
# under half a native pixel, and 10x inside the 1.0 m tolerance.
_NZ_BBOX = (1_201_152.0, 5_043_200.0, 1_202_176.0, 5_044_224.0)
_NZ_READS = (
    ((0.25, 0.0, 1_201_378.3978830334, 0.0, -0.25, 5_044_224.0),
     (-886, 7104, 3190, 4096)),
    ((0.25, 0.0, 1_201_152.0, 0.0, -0.25, 5_044_224.0), (7808, 7104, 2678, 4096)),
)


def test_a_crop_mosaicked_from_four_tiles_is_not_an_ortho_error():
    """The negative that cancelled a whole source. ch_swisstopo publishes 1 km
    tiles against a 1024 m crop cell, so EVERY swisstopo crop is a mosaic, and
    the live run rejected all 14 of them here - 0/14 passed overall. The four
    reads tile the crop between them and the assembled crop is 100% valid;
    the check was reading the primary read's extent as if it were the whole
    delivery."""
    reads = tuple(_prov_from(t, w) for t, w in _SWISSTOPO_READS)
    r = check_orthorectification(reads, _SWISSTOPO_BBOX)
    assert r.status == "pass", r.detail
    assert r.metrics["uncovered_gap_m"] < 0.05


def test_a_two_tile_mosaic_split_north_south_is_not_an_ortho_error():
    """si_dof, 15 of 51 crops rejected on the live run. Two sheets meet inside
    the crop; the primary one owes it only the southern 600 m."""
    reads = tuple(_prov_from(t, w) for t, w in _SI_DOF_READS)
    r = check_orthorectification(reads, _SI_DOF_BBOX)
    assert r.status == "pass", r.detail
    assert r.metrics["uncovered_gap_m"] == 0.0
    # the primary read alone really is 424 m short - that stays reported
    assert r.metrics["ground_shortfall_m"] == pytest.approx(424.0)


def test_the_worst_real_mosaic_gap_measured_stays_inside_tolerance():
    """The tightest real margin in the population: 0.1021 m of ground missing
    on nz_imagery__epsg2193__1173_4925, from a COG window snapped to whole
    native pixels. The tolerance is unchanged at 1.0 m, so the worst thing
    real mosaicking did sits 10x inside it."""
    reads = tuple(_prov_from(t, w) for t, w in _NZ_READS)
    r = check_orthorectification(reads, _NZ_BBOX)
    assert r.status == "pass", r.detail
    assert r.metrics["uncovered_gap_m"] == pytest.approx(0.1021, abs=1e-3)
    assert r.metrics["uncovered_gap_m"] < ORTHO_TOL_M


def test_a_mosaic_with_a_tile_missing_is_an_ortho_error():
    """The check must still be discriminating over mosaics. Drop the sheet
    that supplies the northern 424 m of the si_dof crop and the crop is short
    by the whole of it."""
    reads = (_prov_from(*_SI_DOF_READS[0]),)
    r = check_orthorectification(reads, _SI_DOF_BBOX)
    assert r.status == "fail" and r.name == "orthorectification_error"
    assert r.metrics["uncovered_gap_m"] == pytest.approx(424.0)


def test_a_displaced_tile_inside_a_mosaic_is_an_ortho_error():
    """One read of four shifted 12 m north leaves a band of the crop that no
    read covers, even though the other three are exactly placed and the
    mosaic's outer hull still contains the crop. The band is 11.82 m, not
    12.00 m, because these two real reads already overlap by 0.178 m - which
    is the point of measuring the union rather than assuming the tiles abut."""
    t, w = _SWISSTOPO_READS[1]
    shifted = (t[0], t[1], t[2], t[3], t[4], t[5] + 12.0)
    reads = (_prov_from(*_SWISSTOPO_READS[0]), _prov_from(shifted, w),
             _prov_from(*_SWISSTOPO_READS[2]), _prov_from(*_SWISSTOPO_READS[3]))
    r = check_orthorectification(reads, _SWISSTOPO_BBOX)
    assert r.status == "fail" and r.name == "orthorectification_error"
    assert r.metrics["uncovered_gap_m"] == pytest.approx(11.822, abs=0.01)


def test_a_hole_in_the_middle_of_a_mosaic_is_an_ortho_error():
    """Four reads meeting at the crop's centre, each 8 m short of it: the
    mosaic's outer hull contains the crop exactly, so only the true UNION of
    the reads can see the 16 m hole."""
    x0, y0, x1, y1 = _SI_DOF_BBOX
    xm, ym = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
    reads = []
    for cx, cy, wx, hy in ((x0, y1, xm - 8.0 - x0, y1 - (ym + 8.0)),
                           (xm + 8.0, y1, x1 - (xm + 8.0), y1 - (ym + 8.0)),
                           (x0, ym - 8.0, xm - 8.0 - x0, (ym - 8.0) - y0),
                           (xm + 8.0, ym - 8.0, x1 - (xm + 8.0), (ym - 8.0) - y0)):
        reads.append(_prov_from((0.5, 0.0, cx, 0.0, -0.5, cy),
                                (0, 0, int(round(wx / 0.5)), int(round(hy / 0.5)))))
    r = check_orthorectification(tuple(reads), _SI_DOF_BBOX)
    assert r.status == "fail" and r.name == "orthorectification_error"
    assert r.metrics["uncovered_gap_m"] == pytest.approx(16.0)


def test_a_sliver_left_by_pixel_snapping_is_measured_by_its_width():
    """The trap this statistic exists to avoid. Four reads that each stop
    0.05 m short of their two shared internal edges leave an uncovered CROSS
    that runs the full width and the full height of the crop. Measuring the
    extent of the uncovered region would call that a 1024 m failure; it is
    0.05 m of ground, half a native pixel, and both the real ch_swisstopo
    cross and the real us_naip L are exactly this shape."""
    x0, y0, x1, y1 = 0.0, 0.0, 1024.0, 1024.0
    lo, hi = 512.0 - 0.025, 512.0 + 0.025
    quads = ((x0, y0, lo, lo), (hi, y0, x1, lo), (x0, hi, lo, y1), (hi, hi, x1, y1))
    assert uncovered_gap_m((x0, y0, x1, y1), quads) == pytest.approx(0.05)


def test_a_hole_is_measured_whole_however_neighbouring_reads_cut_it():
    """The opposite trap: a covered read's edge running into an uncovered
    region must not be allowed to divide the hole and shrink the number. The
    western read covers only the crop's southern strip, so the uncovered
    region is an L whose long arm is 424 x 400 m - it must measure 400 m, not
    the 300 m the piece east of that read's edge would give."""
    bbox = (0.0, 0.0, 1024.0, 1024.0)
    delivered = ((0.0, 0.0, 600.0, 300.0), (0.0, 400.0, 1024.0, 1024.0))
    assert uncovered_gap_m(bbox, delivered) == pytest.approx(400.0)


def test_run_qc_measures_every_contributing_read_not_just_the_primary():
    """The wiring: a mosaicked crop reaches run_qc as a sequence of reads, and
    the ortho verdict must be taken over all of them. Without this the fix is
    inert - qc_candidates handed the check one Provenance out of four."""
    reads = tuple(_prov_from(t, w) for t, w in _SWISSTOPO_READS)
    res = run_qc(_photo(), _all_valid(), geometry="ortho", provenance=reads[0],
                 provenances=reads, bbox=_SWISSTOPO_BBOX)
    assert "orthorectification_error" not in res.reasons


def test_a_single_provenance_is_still_accepted_by_the_ortho_check():
    """Every non-mosaicked crop - 108 of the 242 real ones - passes exactly
    one read, and callers written before crops could span tiles pass a bare
    Provenance. Both must keep working."""
    bbox = (460_800.0, 100_352.0, 461_824.0, 101_376.0)
    assert check_orthorectification(_prov(), bbox).status == "pass"
    assert check_orthorectification((_prov(),), bbox).status == "pass"


# ── pixel-artefact checks ─────────────────────────────────────────────────────
import io  # noqa: E402

from PIL import Image  # noqa: E402

from data.aerial.corpus.qc import (  # noqa: E402
    MAX_BLOCKINESS, MAX_CLOUD_FRACTION, QcResult, check_cloud, check_haze,
    check_mosaic_seam, check_severe_compression, check_shadow,
    measure_sharpening_halo, quality_score, run_qc,
)


def _photo(n=N):
    """Smooth, textured, plausible aerial content: low-frequency structure
    plus mild sensor noise, unlike the uniform noise of `_natural`."""
    y, x = np.mgrid[0:n, 0:n].astype(np.float64)
    base = (100.0 + 30.0 * np.sin(x / 23.0) + 25.0 * np.cos(y / 17.0)
            + 8.0 * np.sin((x + y) / 7.0))
    base = base + np.random.default_rng(1).normal(0.0, 2.0, size=(n, n))
    img = np.stack([base + 8.0, base, base - 8.0], axis=2)
    return np.clip(img, 0, 255).astype(np.uint8)


def test_a_clear_frame_passes_cloud_shadow_and_haze():
    img, valid = _photo(), _all_valid()
    assert check_cloud(img, valid).status == "pass"
    assert check_shadow(img, valid).status == "pass"
    assert check_haze(img, valid).status == "pass"


def test_a_flat_white_patch_is_a_cloud():
    img = _photo()
    img[:100, :, :] = (240, 242, 238)      # ~39% of the frame, textureless
    r = check_cloud(img, _all_valid())
    assert r.status == "fail" and r.name == "cloud"
    assert r.metrics["cloud_fraction"] > MAX_CLOUD_FRACTION


def test_textured_snow_is_not_counted_as_cloud():
    """Parent §8 permits limited snow imagery, labelled. Snow keeps terrain
    texture; cloud does not."""
    rng = np.random.default_rng(3)
    img = np.clip(np.stack([rng.normal(215, 10, (N, N))] * 3, axis=2), 0, 255
                  ).astype(np.uint8)
    assert check_cloud(img, _all_valid()).status == "pass"


def test_a_deeply_shadowed_frame_is_rejected():
    img = _photo()
    img[:120, :, :] = 15
    r = check_shadow(img, _all_valid())
    assert r.status == "fail" and r.name == "shadow"


def test_a_hazy_frame_is_rejected():
    """Haze lifts the black point and crushes contrast at medium luma."""
    img = np.clip(_photo().astype(np.float64) * 0.4 + 130.0, 0, 255).astype(np.uint8)
    r = check_haze(img, _all_valid())
    assert r.status == "fail" and r.name == "haze"


def test_a_bright_snowfield_is_not_rejected_as_haze():
    rng = np.random.default_rng(4)
    img = np.clip(np.stack([rng.normal(215, 8, (N, N))] * 3, axis=2), 0, 255
                  ).astype(np.uint8)
    assert check_haze(img, _all_valid()).status == "pass"


def test_a_clean_frame_has_no_mosaic_seam():
    assert check_mosaic_seam(_photo(), _all_valid()).status == "pass"


def test_a_tonal_step_across_the_whole_frame_is_a_mosaic_seam():
    img = _photo().astype(np.int32)
    img[:, N // 2:, :] += 25
    r = check_mosaic_seam(np.clip(img, 0, 255).astype(np.uint8), _all_valid())
    assert r.status == "fail" and r.name == "mosaic_seam"
    assert r.metrics["seam_count"] >= 1


def test_a_clean_frame_is_not_flagged_as_severely_compressed():
    r = check_severe_compression(_photo(), _all_valid())
    assert r.status == "pass"
    assert r.metrics["blockiness"] < MAX_BLOCKINESS


def test_heavy_jpeg_blocking_is_rejected():
    buf = io.BytesIO()
    Image.fromarray(_photo(), mode="RGB").save(buf, format="JPEG", quality=8)
    buf.seek(0)
    img = np.asarray(Image.open(buf).convert("RGB"))
    r = check_severe_compression(img, _all_valid())
    assert r.status == "fail" and r.name == "severe_compression"


def test_the_halo_statistic_is_reported_but_never_rejects():
    """Demoted on real-crop evidence, see the QC_GAPS entry and the two tests
    below. It is a measurement, so it returns metrics rather than a verdict,
    and `sharpening_halo` is not a reason any check can emit."""
    m = measure_sharpening_halo(_photo(), _all_valid())
    assert set(m) == {"halo_ratio", "mean_gradient"}
    assert 0.0 <= m["halo_ratio"] <= 1.0
    assert "sharpening_halo" not in QC_REASONS


# ── the whole suite ───────────────────────────────────────────────────────────
def _bbox():
    return (460_800.0, 100_352.0, 461_824.0, 101_376.0)


def test_run_qc_passes_a_clean_crop():
    res = run_qc(_photo(), _all_valid(), geometry="ortho", provenance=_prov(),
                 bbox=_bbox())
    assert isinstance(res, QcResult)
    assert res.status == "pass" and res.reasons == ()
    assert 0.0 < res.score <= 1.0


def test_run_qc_runs_every_check_even_after_one_fails():
    """A rejection report that stops at the first failure cannot say WHY a
    crop was bad, only that it was."""
    img = _photo()
    img[:100, :, :] = (240, 242, 238)
    res = run_qc(img, _all_valid(), geometry="ortho", provenance=_prov(),
                 bbox=_bbox())
    assert len(res.checks) == len(QC_REASONS)
    assert {c.name for c in res.checks} == set(QC_REASONS)


def test_run_qc_records_every_reason_and_scores_a_rejection_zero():
    img = _photo()
    img[:100, :, :] = (240, 242, 238)
    res = run_qc(img, _all_valid(), geometry="frame", provenance=_prov(),
                 bbox=_bbox())
    assert res.status == "reject"
    assert "cloud" in res.reasons and "oblique_imagery" in res.reasons
    assert set(res.reasons) <= set(QC_REASONS)
    assert res.score == 0.0


def test_run_qc_reasons_are_exactly_the_failing_check_names():
    img = _photo()
    img[:120, :, :] = 15
    res = run_qc(img, _all_valid(), geometry="ortho", provenance=_prov(),
                 bbox=_bbox())
    assert set(res.reasons) == {c.name for c in res.checks if c.status == "fail"}


def test_quality_score_rewards_valid_coverage_and_detail():
    low = quality_score({"cloud_fraction": 0.0, "black_point_dn": 20.0,
                         "blockiness": 1.0, "halo_ratio": 0.0,
                         "mean_gradient": 2.0}, valid_fraction=0.6)
    high = quality_score({"cloud_fraction": 0.0, "black_point_dn": 20.0,
                          "blockiness": 1.0, "halo_ratio": 0.0,
                          "mean_gradient": 24.0}, valid_fraction=1.0)
    assert 0.0 <= low < high <= 1.0


def test_quality_score_is_penalised_by_every_artefact_metric():
    clean = {"cloud_fraction": 0.0, "black_point_dn": 20.0, "blockiness": 1.0,
             "halo_ratio": 0.0, "mean_gradient": 24.0}
    for key, worse in (("cloud_fraction", 0.05), ("black_point_dn", 140.0),
                       ("blockiness", MAX_BLOCKINESS)):
        assert quality_score({**clean, key: worse}, valid_fraction=1.0) < \
            quality_score(clean, valid_fraction=1.0)


def test_quality_score_no_longer_penalises_the_halo_statistic():
    """halo_ratio measures scene detail (+0.665 against mean_gradient on real
    crops), so a `1 - halo` term ranked woodland above town centres - the
    exact inverse of what the detail term is there to do, and of what the
    corpus is for. The term is gone; the metric is still recorded."""
    clean = {"cloud_fraction": 0.0, "black_point_dn": 20.0, "blockiness": 1.0,
             "mean_gradient": 24.0}
    assert quality_score({**clean, "halo_ratio": 0.66}, 1.0) == \
        quality_score({**clean, "halo_ratio": 0.0}, 1.0)


# ── the negatives that fix the artefact thresholds ────────────────────────────
from data.aerial.corpus.qc import (  # noqa: E402
    MAX_SHADOW_FRACTION, QC_GAPS as _QC_GAPS,
)


def _jpeg(img, quality):
    buf = io.BytesIO()
    Image.fromarray(img, mode="RGB").save(buf, format="JPEG", quality=quality)
    buf.seek(0)
    return np.asarray(Image.open(buf).convert("RGB"))


def test_a_uniformly_dim_frame_is_not_rejected_as_shadow():
    """A deep alpine valley or a dusk acquisition is dark everywhere but still
    carries detail. Measured 0.296 against the threshold's 0.35."""
    img = np.clip(_photo().astype(np.float64) * 0.40, 0, 255).astype(np.uint8)
    r = check_shadow(img, _all_valid())
    assert r.status == "pass"
    assert 0.25 < r.metrics["shadow_fraction"] < MAX_SHADOW_FRACTION


def test_flat_overcast_light_is_not_rejected_as_haze():
    """The negative that fixes MIN_CONTRAST_DN. Flat light lifts the black
    point exactly as haze does (measured 94 DN), so contrast is the only thing
    separating them: 64 DN here against 42 DN for real haze."""
    img = np.clip(_photo().astype(np.float64) * 0.6 + 70.0, 0, 255).astype(np.uint8)
    r = check_haze(img, _all_valid())
    assert r.status == "pass"
    assert r.metrics["black_point_dn"] > 70.0        # the haze condition holds
    assert r.metrics["contrast_dn"] > 60.0           # and contrast is what saves it


def test_an_axis_aligned_road_is_not_a_mosaic_seam():
    """The negative that motivates the half-frame test. A bright feature
    running parallel to the frame produces a large, perfectly sign-consistent
    per-pixel step at each of its two edges - the plan's pixel-only test
    flagged all four widths measured. Tested at the 1024 px production size,
    which is what the statistic is calibrated for."""
    for width in (4, 12, 30, 60):
        img = _photo(1024).astype(np.int32)
        img[:, 512:512 + width, :] += 70
        r = check_mosaic_seam(np.clip(img, 0, 255).astype(np.uint8), _all_valid(1024))
        assert r.status == "pass", f"{width}px road read as a seam"


def test_a_dark_canal_is_not_a_mosaic_seam():
    img = _photo(1024).astype(np.int32)
    img[:, 512:542, :] -= 50
    r = check_mosaic_seam(np.clip(img, 0, 255).astype(np.uint8), _all_valid(1024))
    assert r.status == "pass"


def test_a_seam_is_still_caught_at_the_production_crop_size():
    img = _photo(1024).astype(np.int32)
    img[:, 512:, :] += 25
    r = check_mosaic_seam(np.clip(img, 0, 255).astype(np.uint8), _all_valid(1024))
    assert r.status == "fail" and r.metrics["seam_count"] >= 1


def test_a_seam_away_from_the_frame_centre_is_caught():
    img = _photo(1024).astype(np.int32)
    img[:, 128:, :] += 25
    r = check_mosaic_seam(np.clip(img, 0, 255).astype(np.uint8), _all_valid(1024))
    assert r.status == "fail"


# ── the negatives measured on real orthophoto crops ───────────────────────────
# The 162 crops of the first live pipeline run (data/aerial/corpus_smoke, 1024
# px at 1.0 m, six sources) are the first REAL imagery these checks ever saw.
# The fixtures below reproduce the measured statistics; the crops themselves
# are not in the repo, so the numbers are embedded and cited.
def test_a_nodata_band_where_the_lattice_overruns_the_tile_is_not_a_seam():
    """The negative measured on real crops. On the live run `mosaic_seam`
    rejected 11 crops - 6 us_naip, 3 de_niedersachsen, 2 nz_linz - and EVERY
    ONE of them carried a nodata band along one frame edge, where the crop
    lattice overran the source tile (invalid fraction 4.7% to 9.4%). Zero of
    the 121 crops with 100% valid coverage registered a seam - 64 NAIP crops
    among them - which refutes the standing suspicion that section-line field
    boundaries in the NAIP block read as seams: they do not.

    The step being measured was the imagery/nodata boundary. That is
    `check_missing_pixels` and `check_source_border`'s business - both of them
    already rejected all 11 - so the seam check was contributing a reason that
    was not true, which design §5 invariant 5 exists to prevent. It must read
    the valid mask it is handed.
    """
    img = _photo(1024)
    valid = _all_valid(1024)
    img[:, 976:, :] = 0                # nodata fill, as the sources deliver it
    valid[:, 976:] = False             # 4.7% invalid: the measured NAIP case
    r = check_mosaic_seam(img, valid)
    assert r.status == "pass"
    assert r.metrics["seam_count"] == 0


def test_the_border_check_is_kept_because_real_crops_put_nodata_below_2_percent():
    """The POSITIVE measured on real crops - the reason `source_border` is
    kept exactly as it is while three sibling checks were changed.

    It rejected 23 real crops (15 us_naip, 6 de_niedersachsen, 2 nz_linz).
    Every one of them has an outermost frame line that is 100% invalid: not a
    marginal call, and not a tonal judgement. They are crop cells whose
    lattice overran the edge of the source tile.

    Six of the 23 - measured at 0.2%, 0.8%, 0.8%, 1.2%, 1.6% and 1.6% invalid
    - sit BELOW the 2% `check_missing_pixels` tolerates, so without this check
    they would ship with a nodata strip down one side. The narrowest, at
    naip_pc__epsg26911__460_5151, is a 2-pixel column: 0.2% of the frame,
    edge-line fraction 1.0. That is a 10x margin below the coverage floor and
    the entire reason the outermost-line statistic exists alongside the ring
    one. Not a threshold problem - a lattice/coverage one, and outside qc.py.

    Zero measured false positives: flat_edge_rows was 0 on all 121 crops with
    100% valid coverage, so the burned-in-border branch - the one at risk from
    calm water or unbroken snow quantising to constant lines - never fired on
    real imagery at all. All 23 rejections come from the edge-line test.
    """
    valid = _all_valid(1024)
    valid[:, -2:] = False                  # the measured 2-px NAIP collar
    img = _photo(1024)
    img[:, -2:, :] = 0
    r = check_source_border(img, valid)
    assert r.status == "fail" and r.name == "source_border"
    assert r.metrics["edge_line_invalid_fraction"] == 1.0
    # below what coverage alone would ever catch
    assert 1.0 - valid.mean() < MAX_INVALID_FRACTION
    assert check_missing_pixels(valid).status == "pass"


def test_a_real_seam_is_still_caught_when_part_of_the_frame_is_nodata():
    """Masking must not become a way to hide a seam: a genuine 25 DN step
    inside the valid area is still a seam when a nodata band sits elsewhere."""
    img = _photo(1024).astype(np.int32)
    img[:, 512:976, :] += 25
    img[:, 976:, :] = 0
    valid = _all_valid(1024)
    valid[:, 976:] = False
    r = check_mosaic_seam(np.clip(img, 0, 255).astype(np.uint8), valid)
    assert r.status == "fail" and r.metrics["seam_count"] >= 1


def test_ordinary_jpeg_delivery_is_not_severe_compression():
    """The negative that fixes MAX_BLOCKINESS. Orthophoto services routinely
    deliver q75-q90; the plan's 1.6 rejected everything below about q85, which
    would have emptied the pool. Measured: q90 1.47, q75 1.79, q60 2.27."""
    for quality in (90, 75, 60):
        r = check_severe_compression(_jpeg(_photo(), quality), _all_valid())
        assert r.status == "pass", f"q{quality} read as severe compression"
        assert r.metrics["blockiness"] < MAX_BLOCKINESS


def test_visibly_blocky_jpeg_is_still_severe_compression():
    for quality in (45, 30, 20):
        r = check_severe_compression(_jpeg(_photo(), quality), _all_valid())
        assert r.status == "fail", f"q{quality} read as acceptable"


def test_the_halo_statistic_measures_scene_detail_not_sharpening():
    """The measurement that RETIRED the sharpening_halo threshold.

    On the 162 real crops of the first live run, halo_ratio is unimodal and
    continuous - min 0.025, p5 0.304, median 0.540, p95 0.639, max 0.661 - and
    correlates +0.665 with mean_gradient. 83% of real orthophoto crops sat
    above the 0.45 threshold, so the check rejected 172 of 212 candidates,
    including every es_pnoa crop and 33 of 34 si_dof. Opened by eye, the
    highest-scoring crops are dense town centres with no visible ringing and
    the lowest are woodland: the statistic ranks CONTENT, not processing.

    The decisive control: unsharp-masking the real crops moves halo_ratio by
    at most +0.158 (x1.0, over nine crops spanning the range), while the
    between-scene spread on UNSHARPENED real imagery is 0.636. A featureless
    NAIP crop sharpened x2.5 - a gross, obvious halo - measures 0.070, an
    order of magnitude below an untouched Spanish town centre at 0.661.

    This test reproduces that inversion synthetically so it cannot regress:
    a smooth frame with a violent unsharp mask on it must still score below a
    merely detailed frame with none. No threshold on this statistic can
    separate the two populations, so there is no threshold - only a reported
    number and a QC_GAPS entry.
    """
    from scipy.ndimage import gaussian_filter
    base = _photo().astype(np.float64)
    violently_sharpened = np.clip(
        base + 2.5 * (base - gaussian_filter(base, sigma=(2.0, 2.0, 0.0))),
        0, 255).astype(np.uint8)
    rng = np.random.default_rng(2)
    merely_detailed = np.clip(_photo().astype(np.int32)
                              + rng.integers(0, 60, (N, N, 1)), 0, 255).astype(np.uint8)

    sharpened = measure_sharpening_halo(violently_sharpened, _all_valid())
    detailed = measure_sharpening_halo(merely_detailed, _all_valid())
    assert sharpened["halo_ratio"] < detailed["halo_ratio"]
    assert detailed["mean_gradient"] > sharpened["mean_gradient"]


def test_the_sharpening_halo_gap_carries_the_numbers_it_was_retired_on():
    """A demotion with no stated measurement is indistinguishable from giving
    up on a check, which is the failure mode this module exists to avoid."""
    joined = " ".join(_QC_GAPS).lower()
    assert "sharpening halo" in joined
    assert "0.661" in joined and "0.025" in joined      # the real range
    assert "162" in joined                              # the population it came from


def test_every_artefact_check_declares_the_limit_it_was_measured_to_have():
    joined = " ".join(_QC_GAPS).lower()
    for topic in ("cloud", "haze", "mosaic seam", "compression", "sharpening halo"):
        assert topic in joined, topic


# ── the suite's own contracts ─────────────────────────────────────────────────
def test_a_crop_with_no_valid_pixels_is_rejected_not_crashed():
    """The pixel-statistic checks read only valid pixels, so an empty mask has
    no statistic to report. They must say so, not raise and not invent a pass."""
    res = run_qc(np.zeros((64, 64, 3), np.uint8), np.zeros((64, 64), bool),
                 geometry="ortho", provenance=_prov(), bbox=_bbox())
    assert res.status == "reject"
    assert "missing_pixels" in res.reasons
    skipped = {c.name for c in res.checks if c.status == "skip"}
    assert skipped == {"cloud", "shadow", "haze", "false_colour", "colour_failure"}
    assert not (skipped & set(res.reasons))    # a skip is never a reason


def test_run_qc_carries_the_statistic_behind_every_check():
    """Invariant 5 is auditability, not just a reason string: the number each
    verdict was reached on has to survive into the record."""
    res = run_qc(_photo(), _all_valid(), geometry="ortho", provenance=_prov(),
                 bbox=_bbox())
    for key in ("invalid_fraction", "edge_line_invalid_fraction", "cloud_fraction",
                "shadow_fraction", "black_point_dn", "seam_count", "blockiness",
                "halo_ratio", "corr_rg", "colour_cast", "geometry",
                "max_corner_delta_m"):
        assert key in res.metrics, key


def test_quality_score_stays_bounded_whatever_the_metrics_say():
    for metrics in ({}, {"mean_gradient": 1e9, "cloud_fraction": -5.0},
                    {"blockiness": 0.0, "black_point_dn": -1.0, "halo_ratio": 99.0}):
        for vf in (-1.0, 0.0, 0.5, 1.0, 2.0):
            assert 0.0 <= quality_score(metrics, vf) <= 1.0


def test_quality_score_is_monotone_in_valid_coverage():
    m = {"cloud_fraction": 0.0, "black_point_dn": 20.0, "blockiness": 1.0,
         "halo_ratio": 0.0, "mean_gradient": 16.0}
    scores = [quality_score(m, vf) for vf in (0.5, 0.7, 0.9, 1.0)]
    assert scores == sorted(scores) and scores[0] < scores[-1]


def test_quality_score_ranks_detailed_content_above_flat_content():
    """This is the ordering the allocator's greedy fill consumes, so it is the
    property worth pinning: at equal cleanliness, more structure ranks higher."""
    m = {"cloud_fraction": 0.0, "black_point_dn": 40.0, "blockiness": 1.0,
         "halo_ratio": 0.0}
    farmland = quality_score({**m, "mean_gradient": 4.0}, 1.0)
    mixed = quality_score({**m, "mean_gradient": 15.6}, 1.0)
    urban = quality_score({**m, "mean_gradient": 70.0}, 1.0)
    assert farmland < mixed < urban


def test_quality_score_never_decides_admissibility():
    """A rejected crop scores 0 and an admitted one scores above 0, so the
    allocator can never resurrect a rejection by ranking it highly."""
    img = _photo()
    img[:100, :, :] = (240, 242, 238)
    bad = run_qc(img, _all_valid(), geometry="ortho", provenance=_prov(), bbox=_bbox())
    good = run_qc(_photo(), _all_valid(), geometry="ortho", provenance=_prov(),
                  bbox=_bbox())
    assert bad.score == 0.0 < good.score
