"""Crop / spatial-cell / split-block lattice tests (design D1, D2).

Pure geometry: no network, no I/O.

    python -m pytest data/aerial/tests/test_corpus_lattice.py -v
"""
from __future__ import annotations

import pytest

from data.aerial.corpus.lattice import (
    CROP_SIZE_M, MAX_TILES_PER_CROP, SPATIAL_CELL_SIZE_M, SPLIT_BLOCK_SIZE_M, Cell,
    LatticeError, bbox_for_cell_id, cell_bbox, cell_centre, cell_for_point,
    cell_from_id, cell_id, crop_bbox_from_id, crop_cell_from_id,
    crop_cells_covered, crop_cells_within, crop_id, spatial_cell_id_for,
    split_block_id_for,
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


# ── cells assembled from several source tiles ─────────────────────────────────
# `crop_cells_within` answers "which whole cells does THIS tile hold". A
# product whose tiles are smaller than the crop cell (swisstopo: 1 km items
# against 1024 m) can never answer that with anything, so the cell has to be
# assembled from the tiles around it instead.
CELL_450_98 = (460_800.0, 100_352.0, 461_824.0, 101_376.0)


def _tile_grid(x0, y0, size, nx, ny):
    """`nx` x `ny` abutting square tiles of `size` m from the SW corner."""
    return [(x0 + i * size, y0 + j * size, x0 + (i + 1) * size, y0 + (j + 1) * size)
            for i in range(nx) for j in range(ny)]


def test_a_cell_is_assembled_from_a_two_by_two_block_of_one_km_tiles():
    """The swisstopo shape: 1 km tiles, 1024 m cell. No tile holds a whole
    cell, but four of them together cover exactly one."""
    tiles = _tile_grid(460_300.0, 99_900.0, 1000.0, 2, 2)
    assert crop_cells_within("EPSG:3794", tiles[0]) == []      # no tile can do it alone
    covers, refused = crop_cells_covered("EPSG:3794", tiles)
    assert refused == ()
    assert len(covers) == 1
    assert (covers[0].cell.ix, covers[0].cell.iy) == (450, 98)
    assert cell_bbox(covers[0].cell) == CELL_450_98
    assert sorted(covers[0].tile_indices) == [0, 1, 2, 3]


def test_a_cell_the_tiles_only_partly_cover_is_not_admissible():
    """Three tiles of the four leave a quarter of the cell uncovered. That is
    a source border, and parent §9 rejects those outright - so the cell is
    never enumerated, exactly as `crop_cells_within` never enumerates a
    partly covered one."""
    tiles = _tile_grid(460_300.0, 99_900.0, 1000.0, 2, 2)[:3]
    covers, refused = crop_cells_covered("EPSG:3794", tiles)
    assert covers == () and refused == ()


def test_a_single_large_tile_gives_exactly_the_cells_it_contains():
    """The multi-tile enumeration must agree with the single-tile one where
    both apply, or the pool would change shape for every existing product."""
    bbox = (400_000.0, 80_000.0, 420_480.0, 100_480.0)
    covers, refused = crop_cells_covered("EPSG:3794", [bbox])
    assert refused == ()
    assert [(c.cell.ix, c.cell.iy) for c in covers] == [
        (c.ix, c.iy) for c in crop_cells_within("EPSG:3794", bbox)]
    assert all(c.tile_indices == (0,) for c in covers)


def test_contributors_are_ordered_by_the_ground_they_supply():
    """The first contributor is the tile that supplies most of the crop, so
    the crop's primary tile id is the honest one to record. Ties break on the
    caller's own order, so the pool stays deterministic."""
    tiles = _tile_grid(460_300.0, 99_900.0, 1000.0, 2, 2)
    covers, _ = crop_cells_covered("EPSG:3794", tiles)
    areas = []
    for idx in covers[0].tile_indices:
        xmin, ymin, xmax, ymax = tiles[idx]
        areas.append((min(xmax, CELL_450_98[2]) - max(xmin, CELL_450_98[0]))
                     * (min(ymax, CELL_450_98[3]) - max(ymin, CELL_450_98[1])))
    assert areas == sorted(areas, reverse=True)


def test_a_cell_needing_more_tiles_than_the_cap_is_reported_not_dropped():
    """Silent truncation is forbidden: a cell that would need more source
    tiles than the cap allows is refused WITH ITS COUNT, never assembled from
    the first `MAX_TILES_PER_CROP` of them."""
    assert MAX_TILES_PER_CROP == 9
    tiles = _tile_grid(460_750.0, 100_250.0, 350.0, 4, 4)
    covers, refused = crop_cells_covered("EPSG:3794", tiles)
    assert covers == ()
    assert len(refused) == 1
    cell, needed = refused[0]
    assert (cell.ix, cell.iy) == (450, 98)
    assert needed == 16


def test_the_tile_cap_can_be_lowered_by_the_caller():
    tiles = _tile_grid(460_300.0, 99_900.0, 1000.0, 2, 2)
    covers, refused = crop_cells_covered("EPSG:3794", tiles, max_tiles=3)
    assert covers == ()
    assert refused[0][1] == 4


def test_crop_cells_covered_is_deterministically_ordered():
    tiles = _tile_grid(460_300.0, 99_900.0, 1000.0, 4, 4)
    once = [(c.cell.ix, c.cell.iy) for c in crop_cells_covered("EPSG:3794", tiles)[0]]
    assert once == sorted(once)
    assert len(once) > 1
    assert once == [(c.cell.ix, c.cell.iy)
                    for c in crop_cells_covered("EPSG:3794", tiles)[0]]


def test_a_tile_that_supplies_no_ground_to_a_cell_is_not_a_contributor():
    """A tile abutting the cell along its eastern edge shares a line with it
    and no ground at all. Listing it would put a tile in the crop's re-fetch
    record that supplied none of its pixels, and would spend a whole fetch on
    it."""
    tiles = _tile_grid(460_300.0, 99_900.0, 1000.0, 2, 2)
    tiles.append((461_824.0, 100_352.0, 462_824.0, 101_376.0))   # abuts CELL_450_98
    covers, _ = crop_cells_covered("EPSG:3794", tiles)
    by_cell = {(c.cell.ix, c.cell.iy): c for c in covers}
    assert set(by_cell[(450, 98)].tile_indices) == {0, 1, 2, 3}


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
