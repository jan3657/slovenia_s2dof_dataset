"""bbox -> pixel window for north-up AND south-up rasters.

`rasterio.windows.from_bounds` assumes a north-up transform (negative `e`, row
0 at the top). AT BEV's DOP BigTIFFs are stored SOUTH-UP - their bounds come
back `bottom=2750000 > top=2700000`, i.e. a positive `e`, row 0 at the southern
edge - and `from_bounds` raises `WindowError: Bounds and transform are
inconsistent` on them.

The file is fine and reads perfectly. What was wrong is the assumption. A
pixel-window read (`Window(0, 0, 512, 512)`) succeeds against these rasters and
never touches the bounds conversion, which is exactly how the source first
looked verified when the fetch path could not read it.

The helper is orientation-agnostic: it derives the window from the transform
actually present rather than from an assumed sign. North-up behaviour must be
IDENTICAL to what `from_bounds` produced, since every existing source depends
on it.
"""
from __future__ import annotations

import pytest
from rasterio.transform import Affine
from rasterio.windows import from_bounds

from data.aerial.drivers.raster.affine_window import window_from_bounds

# 1000 m across, 0.5 m pixels -> 2000 x 2000
NORTH_UP = Affine(0.5, 0.0, 450000.0, 0.0, -0.5, 5001000.0)
# Same ground, stored bottom-up: origin at the SOUTHERN edge, positive `e`.
SOUTH_UP = Affine(0.5, 0.0, 450000.0, 0.0, 0.5, 5000000.0)
BBOX = (450100.0, 5000200.0, 450300.0, 5000400.0)   # 200 x 200 m


def test_north_up_matches_rasterio_exactly():
    """Every existing source reads through this path; it must not shift by a
    pixel."""
    got = window_from_bounds(BBOX, NORTH_UP)
    want = from_bounds(*BBOX, transform=NORTH_UP)
    assert got.col_off == pytest.approx(want.col_off)
    assert got.row_off == pytest.approx(want.row_off)
    assert got.width == pytest.approx(want.width)
    assert got.height == pytest.approx(want.height)


def test_south_up_does_not_raise():
    """The bug: rasterio refuses this outright."""
    with pytest.raises(Exception):
        from_bounds(*BBOX, transform=SOUTH_UP)
    window_from_bounds(BBOX, SOUTH_UP)          # must not raise


def test_south_up_window_covers_the_requested_ground():
    """The real property. Not "a window came back" - the window must map back
    to the ground that was asked for."""
    w = window_from_bounds(BBOX, SOUTH_UP)
    left, top = SOUTH_UP * (w.col_off, w.row_off)
    right, bottom = SOUTH_UP * (w.col_off + w.width, w.row_off + w.height)
    xs, ys = sorted((left, right)), sorted((top, bottom))
    assert xs[0] == pytest.approx(BBOX[0])
    assert xs[1] == pytest.approx(BBOX[2])
    assert ys[0] == pytest.approx(BBOX[1])
    assert ys[1] == pytest.approx(BBOX[3])


def test_both_orientations_give_the_same_size():
    """Same ground, same pixel size, so the same number of pixels - only the
    row offset differs."""
    n = window_from_bounds(BBOX, NORTH_UP)
    s = window_from_bounds(BBOX, SOUTH_UP)
    assert n.width == pytest.approx(s.width)
    assert n.height == pytest.approx(s.height)


def test_south_up_row_offset_is_measured_from_the_southern_edge():
    """A south-up raster's row 0 is its SOUTHERN edge, so a crop 200 m north
    of the origin starts 400 rows in at 0.5 m - not near the far end."""
    w = window_from_bounds(BBOX, SOUTH_UP)
    assert w.row_off == pytest.approx(400.0)
    assert w.height == pytest.approx(400.0)


def test_north_up_row_offset_is_measured_from_the_top():
    w = window_from_bounds(BBOX, NORTH_UP)
    assert w.row_off == pytest.approx((5001000.0 - 5000400.0) / 0.5)


def test_a_rotated_transform_is_refused_not_silently_wrong():
    """Rotation/shear means axis-aligned bounds do not map to an axis-aligned
    window at all. Refuse rather than return a plausible wrong box."""
    rotated = Affine(0.5, 0.1, 450000.0, 0.1, -0.5, 5001000.0)
    with pytest.raises(ValueError, match="(?i)rotat|shear"):
        window_from_bounds(BBOX, rotated)


def test_degenerate_bbox_is_refused():
    with pytest.raises(ValueError, match="(?i)degenerate"):
        window_from_bounds((450100.0, 5000200.0, 450100.0, 5000400.0), NORTH_UP)
