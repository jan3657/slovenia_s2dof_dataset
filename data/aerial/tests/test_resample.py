"""Resampling tests — the only place reprojection happens (design §7.2).

All offline: synthetic arrays, no network, no files.

    python -m pytest data/aerial/tests/test_resample.py -v
"""
from __future__ import annotations

import numpy as np
import pytest

from data.aerial.grid.resample import (
    ResampleError, area_downsample, grid_for_bbox, to_target_grid,
)
from data.aerial.types import GridSpec, NativeRead, Provenance, Radiometry

RNG = np.random.default_rng(1)


def _rad(n=3):
    return Radiometry(dtype="uint8", bit_depth=8, nodata=None,
                      band_order=("R", "G", "B")[:n], colour_space="sRGB",
                      scale=(1.0,) * n, offset=(0.0,) * n, codec="none")


def _prov(gsd=0.5, crs="EPSG:3794", transform=None):
    return Provenance(source_id="s", product_id="p", route_id="r", tile_id="t",
                      native_window=(0, 0, 0, 0), level=None,
                      transform=transform or (gsd, 0.0, 0.0, 0.0, -gsd, 0.0),
                      crs=crs, source_file_sha256=None, licence_ref="l@2026-07-29",
                      route_rendered=False, delivered_gsd_m=gsd)


def _read(pixels, valid=None, gsd=0.5, crs="EPSG:3794", transform=None):
    valid = np.ones(pixels.shape[:2], bool) if valid is None else valid
    return NativeRead(pixels=pixels, valid=valid, radiometry=_rad(pixels.shape[2]),
                      provenance=_prov(gsd, crs, transform))


# ── area_downsample ───────────────────────────────────────────────────────────
def test_area_downsample_of_constant_block_preserves_value():
    px = np.full((8, 8, 3), 100, np.uint8)
    out, valid = area_downsample(px, np.ones((8, 8), bool), factor=2.0)
    assert out.shape == (4, 4, 3)
    assert np.all(out == 100)
    assert valid.all()


def test_area_downsample_averages_rather_than_subsamples():
    """A 2x2 checkerboard must average to the mean, not pick a corner."""
    px = np.zeros((2, 2, 1), np.uint8)
    px[0, 0, 0] = px[1, 1, 0] = 200
    out, _ = area_downsample(px, np.ones((2, 2), bool), factor=2.0)
    assert out.shape == (1, 1, 1)
    assert 95 <= int(out[0, 0, 0]) <= 105, f"expected ~100, got {out[0, 0, 0]}"


def test_area_downsample_excludes_invalid_pixels_from_the_average():
    px = np.zeros((2, 2, 1), np.uint8)
    px[0, 0, 0] = 200      # the only valid pixel
    valid = np.zeros((2, 2), bool)
    valid[0, 0] = True
    out, out_valid = area_downsample(px, valid, factor=2.0)
    assert out_valid[0, 0] == False  # only 25% coverage, below MIN_VALID_FRACTION


def test_area_downsample_keeps_output_valid_when_majority_covered():
    px = np.full((2, 2, 1), 80, np.uint8)
    valid = np.ones((2, 2), bool)
    valid[1, 1] = False    # 75% coverage
    out, out_valid = area_downsample(px, valid, factor=2.0)
    assert out_valid[0, 0] == True
    assert int(out[0, 0, 0]) == 80


def test_area_downsample_rejects_factor_below_one():
    """Upsampling is not this function's job and must not happen silently."""
    with pytest.raises(ResampleError, match="factor"):
        area_downsample(np.zeros((4, 4, 3), np.uint8), np.ones((4, 4), bool), factor=0.5)


def test_area_downsample_handles_non_integer_factor():
    px = np.full((10, 10, 3), 50, np.uint8)
    out, _ = area_downsample(px, np.ones((10, 10), bool), factor=2.5)
    assert out.shape == (4, 4, 3)
    assert np.all(out == 50)


def test_area_downsample_preserves_dtype():
    px = np.full((8, 8, 3), 100, np.uint8)
    out, _ = area_downsample(px, np.ones((8, 8), bool), factor=2.0)
    assert out.dtype == np.uint8


def test_area_downsample_non_integer_factor_weights_by_overlap_area():
    """A non-integer factor must split a straddling source pixel's weight
    between the two output cells it overlaps, not assign it wholly to one
    (regression: block boundaries were previously rounded to whole source
    pixels, which is nearest-block averaging, not area averaging).

    10 columns, value steps from 0 (cols 0-3) to 100 (cols 4-9), factor=2.5,
    so out_w=4 and each output column spans a 2.5-column source window:
      col0 -> [0.0, 2.5): cols 0,1 (w=1 each) + col2 (w=0.5)      -> all 0
      col1 -> [2.5, 5.0): col2 (w=0.5) + col3 (w=1) + col4 (w=1)  -> straddles the edge
      col2 -> [5.0, 7.5): cols 5,6 (w=1 each) + col7 (w=0.5)      -> all 100
      col3 -> [7.5, 10.0): col7 (w=0.5) + cols 8,9 (w=1 each)     -> all 100
    col1's hand-derived value: (0*0.5 + 0*1 + 100*1) / 2.5 = 100/2.5 = 40.
    A whole-pixel-block implementation instead pools columns 2,3,4 unweighted
    -> (0+0+100)/3 ≈ 33, which is what this module used to return.
    """
    px = np.zeros((10, 10, 1), np.uint8)
    px[:, 4:, 0] = 100
    out, valid = area_downsample(px, np.ones((10, 10), bool), factor=2.5)
    assert out.shape == (4, 4, 1)
    assert valid.all()
    assert int(out[0, 0, 0]) == 0
    assert int(out[0, 1, 0]) == 40, f"expected 40 (area-weighted), got {out[0, 1, 0]}"
    assert int(out[0, 2, 0]) == 100
    assert int(out[0, 3, 0]) == 100


def test_area_downsample_exactly_half_coverage_is_valid():
    """MIN_VALID_FRACTION (0.5) is inclusive: exactly half-valid coverage must
    be marked valid, not invalid, and the value must come only from the valid
    half — pins the boundary so a `>=` -> `>` refactor would be caught."""
    px = np.zeros((2, 2, 1), np.uint8)
    px[0, 0, 0] = 40
    px[0, 1, 0] = 60      # the two valid pixels average to 50
    px[1, 0, 0] = 255
    px[1, 1, 0] = 255     # the two invalid pixels must be excluded
    valid = np.array([[True, True], [False, False]])
    out, out_valid = area_downsample(px, valid, factor=2.0)
    assert out_valid[0, 0] == True
    assert int(out[0, 0, 0]) == 50


# ── grid_for_bbox ─────────────────────────────────────────────────────────────
def test_grid_for_bbox_produces_the_expected_shape():
    g = grid_for_bbox("EPSG:3794", (500000.0, 100000.0, 501024.0, 101024.0), 1.0)
    assert (g.width, g.height) == (1024, 1024)
    assert g.gsd_m == 1.0
    assert g.crs == "EPSG:3794"


def test_grid_for_bbox_transform_is_north_up():
    g = grid_for_bbox("EPSG:3794", (500000.0, 100000.0, 501024.0, 101024.0), 1.0)
    a, b, c, d, e, f = g.transform
    assert a == 1.0 and e == -1.0
    assert c == 500000.0 and f == 101024.0


# ── to_target_grid ────────────────────────────────────────────────────────────
def test_to_target_grid_same_crs_downsample_produces_target_shape():
    px = np.full((2048, 2048, 3), 120, np.uint8)
    read = _read(px, gsd=0.5, transform=(0.5, 0, 500000.0, 0, -0.5, 101024.0))
    target = grid_for_bbox("EPSG:3794", (500000.0, 100000.0, 501024.0, 101024.0), 1.0)
    out = to_target_grid([read], target)
    assert out.pixels.shape == (1024, 1024, 3)
    assert out.grid.gsd_m == 1.0
    assert np.all(out.pixels[out.valid] == 120)


def test_to_target_grid_carries_every_contributing_provenance():
    px = np.full((2048, 2048, 3), 120, np.uint8)
    a = _read(px, gsd=0.5, transform=(0.5, 0, 500000.0, 0, -0.5, 101024.0))
    b = _read(px, gsd=0.5, transform=(0.5, 0, 500000.0, 0, -0.5, 101024.0))
    target = grid_for_bbox("EPSG:3794", (500000.0, 100000.0, 501024.0, 101024.0), 1.0)
    out = to_target_grid([a, b], target)
    assert len(out.provenances) == 2


def test_to_target_grid_mosaics_adjacent_reads_into_one_full_crop():
    """Four adjacent reads, each covering a quarter of the target, must
    assemble into ONE fully valid grid whose quadrants keep their own values.

    Regression: coverage used to be divided by the number of reads, so a crop
    assembled from N disjoint tiles reported 1/N coverage per pixel and the
    whole crop went invalid for N > 2 - which is exactly the swisstopo case
    (1 km items against a 1024 m cell). Coverage is a property of the ground,
    not of how many files it arrived in.
    """
    target = grid_for_bbox("EPSG:3794", (500000.0, 100000.0, 501024.0, 101024.0), 1.0)
    values = {(0, 0): 10, (0, 1): 60, (1, 0): 110, (1, 1): 160}   # (row, col)
    reads = []
    for (row, col), value in values.items():
        px = np.full((1024, 1024, 3), value, np.uint8)
        x0 = 500000.0 + col * 512.0
        ymax = 101024.0 - row * 512.0
        reads.append(_read(px, gsd=0.5, transform=(0.5, 0, x0, 0, -0.5, ymax)))

    out = to_target_grid(reads, target)
    assert out.valid.all(), f"only {out.valid.mean():.3f} of the mosaic is valid"
    assert len(out.provenances) == 4
    # Quadrant interiors keep their own value ...
    assert (out.pixels[:500, :500] == 10).all()
    assert (out.pixels[:500, 524:] == 60).all()
    assert (out.pixels[524:, :500] == 110).all()
    assert (out.pixels[524:, 524:] == 160).all()
    # ... and so do the pixels either side of both seams: no blend, no black line.
    assert int(out.pixels[511, 511, 0]) == 10
    assert int(out.pixels[511, 512, 0]) == 60
    assert int(out.pixels[512, 511, 0]) == 110
    assert int(out.pixels[512, 512, 0]) == 160


def test_to_target_grid_still_rejects_a_mosaic_that_leaves_a_hole():
    """Three of the four quadrants is 75% - above the minimum - but the fourth
    quadrant is still a hole and must stay invalid, not be filled from its
    neighbours."""
    target = grid_for_bbox("EPSG:3794", (500000.0, 100000.0, 501024.0, 101024.0), 1.0)
    reads = []
    for row, col in ((0, 0), (0, 1), (1, 0)):
        px = np.full((1024, 1024, 3), 90, np.uint8)
        reads.append(_read(px, gsd=0.5,
                           transform=(0.5, 0, 500000.0 + col * 512.0, 0, -0.5,
                                      101024.0 - row * 512.0)))
    out = to_target_grid(reads, target)
    assert out.valid[:500, :].all()
    assert not out.valid[524:, 524:].any()
    assert abs(float(out.valid.mean()) - 0.75) < 0.01


def test_to_target_grid_marks_uncovered_area_invalid():
    """A read covering only the left half must leave the right half invalid."""
    px = np.full((2048, 1024, 3), 90, np.uint8)
    read = _read(px, gsd=0.5, transform=(0.5, 0, 500000.0, 0, -0.5, 101024.0))
    target = grid_for_bbox("EPSG:3794", (500000.0, 100000.0, 501024.0, 101024.0), 1.0)
    out = to_target_grid([read], target)
    assert out.valid[:, :400].all()
    assert not out.valid[:, 600:].any()


def test_to_target_grid_rejects_an_empty_read_list():
    target = grid_for_bbox("EPSG:3794", (0, 0, 1024, 1024), 1.0)
    with pytest.raises(ResampleError, match="no reads"):
        to_target_grid([], target)


def test_to_target_grid_reprojects_across_crs():
    """EPSG:3857 source into EPSG:3794 target must land in the right place."""
    px = np.full((512, 512, 3), 77, np.uint8)
    # A small patch near Ljubljana expressed in Web Mercator.
    read = _read(px, gsd=1.0, crs="EPSG:3857",
                 transform=(1.0, 0, 1608000.0, 0, -1.0, 5787000.0))
    target = grid_for_bbox("EPSG:3794", (460000.0, 100000.0, 460512.0, 100512.0), 1.0)
    out = to_target_grid([read], target)
    assert out.pixels.shape == (512, 512, 3)
    assert out.grid.crs == "EPSG:3794"


def test_to_target_grid_never_upsamples_silently():
    """A read coarser than the target must raise, not invent detail."""
    px = np.full((256, 256, 3), 60, np.uint8)
    read = _read(px, gsd=4.0, transform=(4.0, 0, 500000.0, 0, -4.0, 101024.0))
    target = grid_for_bbox("EPSG:3794", (500000.0, 100000.0, 501024.0, 101024.0), 1.0)
    with pytest.raises(ResampleError, match="coarser"):
        to_target_grid([read], target)


def test_to_target_grid_excludes_invalid_source_pixels_from_composited_value():
    """A read block with one invalid pixel valued far from its valid
    neighbours must not contaminate the composited average (regression: the
    valid mask used to be reprojected only to gate the output boolean, never
    to weight the pixel values fed into the same reprojection).

    Target grid is 2x2 at 1.0 m; the read is 4x4 at 0.5 m over the identical
    bbox, so output pixel (0, 0) is sourced 1:1 from source rows[0:2],
    cols[0:2]: three pixels valued 100 (valid) and one valued 200 (marked
    invalid) -- 75% coverage, above MIN_VALID_FRACTION. Hand-derived value:
    mean of the three valid 100s, excluding the invalid 200, is exactly 100.
    The pre-fix implementation returned 125 (the unweighted mean of all four,
    (100+100+100+200)/4).
    """
    px = np.full((4, 4, 3), 50, np.uint8)
    valid = np.ones((4, 4), bool)
    px[0:2, 0:2, :] = 100
    px[0, 0, :] = 200       # the only invalid pixel in that block
    valid[0, 0] = False
    read = _read(px, valid=valid, gsd=0.5,
                 transform=(0.5, 0, 500000.0, 0, -0.5, 100002.0))
    target = grid_for_bbox("EPSG:3794", (500000.0, 100000.0, 500002.0, 100002.0), 1.0)
    out = to_target_grid([read], target)
    assert out.valid[0, 0] == True
    assert int(out.pixels[0, 0, 0]) == 100, f"expected 100, got {out.pixels[0, 0, 0]}"


def test_to_target_grid_exactly_half_coverage_is_valid():
    """MIN_VALID_FRACTION (0.5) is inclusive here too: an output pixel sourced
    from exactly 50% valid input area must be marked valid, and the
    composited value must come only from the valid half -- pins the boundary
    for the merge path the way the area_downsample test pins it for the
    single-kernel path."""
    px = np.full((4, 4, 3), 50, np.uint8)
    valid = np.ones((4, 4), bool)
    px[0:2, 0:2, :] = 100
    px[0, 0, :] = 200
    px[0, 1, :] = 200
    valid[0, 0] = False
    valid[0, 1] = False    # exactly 2 of 4 source pixels valid -> 50% coverage
    read = _read(px, valid=valid, gsd=0.5,
                 transform=(0.5, 0, 500000.0, 0, -0.5, 100002.0))
    target = grid_for_bbox("EPSG:3794", (500000.0, 100000.0, 500002.0, 100002.0), 1.0)
    out = to_target_grid([read], target)
    assert out.valid[0, 0] == True
    assert int(out.pixels[0, 0, 0]) == 100  # mean of the two remaining valid 100s
