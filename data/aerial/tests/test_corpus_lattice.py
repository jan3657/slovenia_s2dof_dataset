"""Crop / spatial-cell / split-block lattice tests (design D1, D2).

Pure geometry: no network, no I/O.

    python -m pytest data/aerial/tests/test_corpus_lattice.py -v
"""
from __future__ import annotations

import pytest

from data.aerial.corpus.lattice import (
    CROP_SIZE_M, SPATIAL_CELL_SIZE_M, SPLIT_BLOCK_SIZE_M, Cell, LatticeError,
    bbox_for_cell_id, cell_bbox, cell_centre, cell_for_point, cell_from_id, cell_id,
    crop_bbox_from_id, crop_cell_from_id, crop_cells_within, crop_id,
    spatial_cell_id_for, split_block_id_for,
)


def test_sizes_are_the_spec_values():
    assert CROP_SIZE_M == 1024.0
    assert SPATIAL_CELL_SIZE_M == 10_000.0
    assert SPLIT_BLOCK_SIZE_M == 20_000.0


def test_cell_corners_are_integer_multiples_of_the_cell_size():
    cell = cell_for_point("EPSG:3794", 460_123.5, 100_900.25, CROP_SIZE_M)
    xmin, ymin, xmax, ymax = cell_bbox(cell)
    assert xmin % CROP_SIZE_M == 0.0 and ymin % CROP_SIZE_M == 0.0
    assert xmax - xmin == CROP_SIZE_M and ymax - ymin == CROP_SIZE_M
    assert xmin <= 460_123.5 < xmax and ymin <= 100_900.25 < ymax


def test_cell_for_point_floors_toward_negative_infinity():
    """A negative easting must not round toward zero: EPSG:3794 northings and
    several projected CRSs run negative, and a cell that straddles zero would
    overlap its neighbour."""
    cell = cell_for_point("EPSG:25832", -1.0, -1.0, CROP_SIZE_M)
    assert (cell.ix, cell.iy) == (-1, -1)
    assert cell_bbox(cell) == (-1024.0, -1024.0, 0.0, 0.0)


def test_cell_centre_is_the_middle_of_the_cell():
    cell = Cell("EPSG:3794", CROP_SIZE_M, 449, 97)
    assert cell_centre(cell) == (449 * 1024.0 + 512.0, 97 * 1024.0 + 512.0)


def test_cell_id_round_trips():
    cell = Cell("EPSG:26915", CROP_SIZE_M, -12, 4795)
    cid = cell_id(cell)
    assert cid == "epsg26915_1024_-12_4795"
    assert cell_from_id(cid) == cell
    assert bbox_for_cell_id(cid) == cell_bbox(cell)


def test_cell_id_distinguishes_lattice_sizes_at_the_same_place():
    a = cell_id(cell_for_point("EPSG:3794", 460_000.0, 100_000.0, SPATIAL_CELL_SIZE_M))
    b = cell_id(cell_for_point("EPSG:3794", 460_000.0, 100_000.0, SPLIT_BLOCK_SIZE_M))
    assert a != b
    assert a == "epsg3794_10000_46_10"
    assert b == "epsg3794_20000_23_5"


def test_spatial_and_split_helpers_use_the_right_sizes():
    assert spatial_cell_id_for("EPSG:3794", 460_000.0, 100_000.0) == "epsg3794_10000_46_10"
    assert split_block_id_for("EPSG:3794", 460_000.0, 100_000.0) == "epsg3794_20000_23_5"


def test_crop_cells_within_yields_only_fully_contained_cells():
    """A partially covered cell would produce a crop with a source border,
    which parent §9 rejects — so it is never enumerated in the first place."""
    cells = crop_cells_within("EPSG:3794", (460_000.0, 100_000.0, 463_000.0, 102_100.0))
    boxes = [cell_bbox(c) for c in cells]
    assert boxes  # sanity
    for xmin, ymin, xmax, ymax in boxes:
        assert xmin >= 460_000.0 and ymin >= 100_000.0
        assert xmax <= 463_000.0 and ymax <= 102_100.0


def test_crop_cells_within_covers_an_exactly_aligned_bbox_completely():
    bbox = (0.0, 0.0, 2 * 1024.0, 3 * 1024.0)
    cells = crop_cells_within("EPSG:3794", bbox)
    assert len(cells) == 6
    assert {(c.ix, c.iy) for c in cells} == {(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2)}


def test_crop_cells_within_is_deterministically_ordered():
    bbox = (0.0, 0.0, 3 * 1024.0, 2 * 1024.0)
    once = [(c.ix, c.iy) for c in crop_cells_within("EPSG:3794", bbox)]
    assert once == sorted(once)
    assert once == [(c.ix, c.iy) for c in crop_cells_within("EPSG:3794", bbox)]


def test_crop_cells_within_is_empty_when_the_bbox_is_smaller_than_a_cell():
    assert crop_cells_within("EPSG:3794", (0.0, 0.0, 1000.0, 1000.0)) == []


def test_crops_do_not_overlap():
    cells = crop_cells_within("EPSG:3794", (0.0, 0.0, 3 * 1024.0, 3 * 1024.0))
    boxes = [cell_bbox(c) for c in cells]
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            overlap_x = min(a[2], b[2]) - max(a[0], b[0])
            overlap_y = min(a[3], b[3]) - max(a[1], b[1])
            assert overlap_x <= 0 or overlap_y <= 0


def test_crop_id_round_trips_to_product_and_cell():
    cell = Cell("EPSG:26915", CROP_SIZE_M, 364, -4795)
    cid = crop_id("naip_visualization", cell)
    assert cid == "naip_visualization__epsg26915__364_-4795"
    assert crop_cell_from_id(cid) == ("naip_visualization", cell)
    assert crop_bbox_from_id(cid) == cell_bbox(cell)


def test_crop_id_refuses_a_cell_that_is_not_the_crop_lattice():
    cell = Cell("EPSG:3794", SPATIAL_CELL_SIZE_M, 46, 10)
    with pytest.raises(LatticeError, match="1024"):
        crop_id("dof050", cell)


def test_crop_id_refuses_a_product_id_that_would_break_the_encoding():
    cell = Cell("EPSG:3794", CROP_SIZE_M, 1, 1)
    with pytest.raises(LatticeError, match="product_id"):
        crop_id("dof__050", cell)
    with pytest.raises(LatticeError, match="product_id"):
        crop_id("DOF/050", cell)


def test_cell_refuses_a_non_epsg_crs():
    with pytest.raises(LatticeError, match="EPSG"):
        Cell("WGS84", CROP_SIZE_M, 0, 0)


def test_cell_refuses_a_non_integral_or_non_positive_size():
    with pytest.raises(LatticeError, match="size_m"):
        Cell("EPSG:3794", 1024.5, 0, 0)
    with pytest.raises(LatticeError, match="size_m"):
        Cell("EPSG:3794", 0.0, 0, 0)


def test_cell_from_id_refuses_malformed_input():
    for bad in ("epsg3794_1024_1", "3794_1024_1_1", "epsg3794_1024_1_1_1", ""):
        with pytest.raises(LatticeError):
            cell_from_id(bad)
