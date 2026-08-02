"""Candidate-cell enumeration over a real footprint (plan Task 4).

Pure geometry: no network, no I/O. Every footprint here is a shapely box built
inline, never a downloaded boundary.

    python -m pytest data/aerial/tests/test_corpus_footprint_index.py -v
"""
from __future__ import annotations

import dataclasses
import time

import pytest
from pyproj import Transformer
from shapely.geometry import Point, Polygon, box

from data.aerial.corpus.footprint_index import (
    CellRef, FootprintIndexError, candidate_cells, covering_index_range,
)
from data.aerial.corpus.lattice import CROP_SIZE_M, Cell, cell_bbox, cell_centre


def test_cells_tile_the_footprint_without_overlapping():
    cells = candidate_cells(box(14.50, 46.05, 14.53, 46.07),
                            crs="EPSG:3794", seed=1, limit=50)
    assert cells
    boxes = [c.bbox for c in cells]
    assert len(set(boxes)) == len(boxes)                      # no duplicates
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            assert not (a[0] < b[2] and b[0] < a[2]
                        and a[1] < b[3] and b[1] < a[3]), "cells overlap"


def test_enumeration_is_deterministic_under_seed():
    f = box(14.50, 46.05, 14.60, 46.10)
    a = candidate_cells(f, crs="EPSG:3794", seed=7, limit=40)
    b = candidate_cells(f, crs="EPSG:3794", seed=7, limit=40)
    assert a == b
    assert candidate_cells(f, crs="EPSG:3794", seed=8, limit=40) != a


def test_the_seed_changes_which_cells_are_drawn_not_only_their_order():
    """The footprint above holds fewer cells than the limit, so every seed
    returns the same set in a different order and would pass the test above
    even if the seed only shuffled. On a footprint that is genuinely sampled -
    40,000 cells available, 40 asked for - the seed must choose different
    ground."""
    f = box(14.0, 46.0, 15.0, 47.0)
    seven = {(c.col, c.row) for c in
             candidate_cells(f, crs="EPSG:3794", seed=7, limit=40)}
    eight = {(c.col, c.row) for c in
             candidate_cells(f, crs="EPSG:3794", seed=8, limit=40)}
    assert len(seven) == len(eight) == 40
    assert seven != eight


def test_limit_is_respected():
    cells = candidate_cells(box(14.0, 46.0, 15.0, 47.0),
                            crs="EPSG:3794", seed=1, limit=25)
    assert len(cells) == 25


def test_cells_are_minted_by_the_shared_lattice():
    """The bbox must be `lattice.cell_bbox` of the same indices, not a second
    lattice's arithmetic. Two lattices that drift apart break the corpus's
    non-overlap invariant silently (parent §4)."""
    cells = candidate_cells(box(14.50, 46.05, 14.60, 46.10),
                            crs="EPSG:3794", seed=3, limit=20)
    assert cells
    for ref in cells:
        assert ref.crs == "EPSG:3794"
        assert ref.bbox == cell_bbox(
            Cell(crs=ref.crs, size_m=CROP_SIZE_M, ix=ref.col, iy=ref.row))
        assert ref.bbox[0] % CROP_SIZE_M == 0.0
        assert ref.bbox[1] % CROP_SIZE_M == 0.0
        assert ref.bbox[2] - ref.bbox[0] == CROP_SIZE_M
        assert ref.bbox[3] - ref.bbox[1] == CROP_SIZE_M


def test_every_accepted_cell_has_its_centre_on_the_footprint():
    """The acceptance test is the cell centre, so a drawn cell is never off in
    the sea beside the footprint. Checked against an independently projected
    copy of the footprint, not the implementation's own geometry."""
    footprint = box(14.50, 46.05, 14.70, 46.15)
    cells = candidate_cells(footprint, crs="EPSG:3794", seed=5, limit=30)
    assert cells
    tr = Transformer.from_crs("EPSG:4326", "EPSG:3794", always_xy=True)
    projected = Polygon([tr.transform(x, y)
                         for x, y in footprint.exterior.coords]).buffer(1.0)
    for ref in cells:
        cx, cy = cell_centre(Cell(crs=ref.crs, size_m=CROP_SIZE_M,
                                  ix=ref.col, iy=ref.row))
        assert projected.covers(Point(cx, cy)), f"{ref} centre is off-footprint"


def test_a_footprint_smaller_than_the_limit_returns_what_it_has_and_stops():
    """A limit the ground cannot satisfy must exhaust the draw budget and
    return, not spin. This project has removed exactly that failure mode from
    its fetch path once already."""
    started = time.perf_counter()
    cells = candidate_cells(box(14.50, 46.05, 14.54, 46.08),
                            crs="EPSG:3794", seed=1, limit=5_000)
    elapsed = time.perf_counter() - started
    assert 0 < len(cells) < 5_000
    assert elapsed < 20.0, f"budget exhaustion took {elapsed:.1f}s"


def test_the_draw_budget_bounds_the_work():
    """An explicit budget caps the number of draws, so a caller can bound the
    cost of a footprint that is mostly ocean."""
    footprint = box(14.0, 46.0, 15.0, 47.0)
    stingy = candidate_cells(footprint, crs="EPSG:3794", seed=1, limit=500,
                             draw_budget=10)
    assert len(stingy) <= 10
    generous = candidate_cells(footprint, crs="EPSG:3794", seed=1, limit=500)
    assert len(generous) == 500


def test_a_continental_footprint_is_never_materialised():
    """The memory bug that would stop the 50,000-crop pilot: building the
    covering index range as a list. A CONUS-sized box is over ten million
    cells; drawing 200 of them must not depend on the range's size."""
    footprint = box(-125.0, 25.0, -66.0, 50.0)
    col0, row0, col1, row1 = covering_index_range(footprint, "EPSG:5070")
    assert (col1 - col0) * (row1 - row0) > 10_000_000

    started = time.perf_counter()
    cells = candidate_cells(footprint, crs="EPSG:5070", seed=11, limit=200)
    elapsed = time.perf_counter() - started
    assert len(cells) == 200
    assert elapsed < 20.0, f"drawing 200 cells took {elapsed:.1f}s"
    assert all(col0 <= c.col < col1 and row0 <= c.row < row1 for c in cells)


def test_the_covering_range_never_excludes_ground_the_reference_projection_finds():
    """A straight lon/lat edge is a curve once projected, and a four-corner box
    projected corner-to-corner cuts that curve off - ground silently outside
    the range can never be drawn. `rasterio.warp.transform_bounds` is this
    codebase's reference reprojection (`dedup.py` pins itself to it); it
    densifies 21 points to an edge, we densify finer, so our range may be wider
    but must never be narrower."""
    from rasterio.warp import transform_bounds

    footprint = box(13.37, 45.42, 16.61, 46.88)          # Slovenia's bbox
    col0, row0, col1, row1 = covering_index_range(footprint, "EPSG:3794")
    xmin, ymin, xmax, ymax = transform_bounds("EPSG:4326", "EPSG:3794",
                                              *footprint.bounds)
    assert col0 * CROP_SIZE_M <= xmin and xmax <= col1 * CROP_SIZE_M
    assert row0 * CROP_SIZE_M <= ymin and ymax <= row1 * CROP_SIZE_M


def test_cellref_is_a_frozen_record_of_the_agreed_fields():
    ref = CellRef(crs="EPSG:3794", col=450, row=98,
                  bbox=cell_bbox(Cell(crs="EPSG:3794", size_m=CROP_SIZE_M,
                                      ix=450, iy=98)))
    assert [f.name for f in dataclasses.fields(ref)] == ["crs", "col", "row", "bbox"]
    with pytest.raises(dataclasses.FrozenInstanceError):
        ref.col = 1                                            # type: ignore[misc]
    assert ref.cell() == Cell(crs="EPSG:3794", size_m=CROP_SIZE_M, ix=450, iy=98)


def test_a_limit_of_zero_draws_nothing():
    assert candidate_cells(box(14.0, 46.0, 15.0, 47.0),
                           crs="EPSG:3794", seed=1, limit=0) == ()


@pytest.mark.parametrize("override", [{"limit": -1}, {"draw_budget": 0}])
def test_nonsense_bounds_are_refused(override):
    kwargs = {"crs": "EPSG:3794", "seed": 1, "limit": 10}
    kwargs.update(override)
    with pytest.raises(FootprintIndexError):
        candidate_cells(box(14.0, 46.0, 15.0, 47.0), **kwargs)


def test_an_empty_footprint_is_refused():
    with pytest.raises(FootprintIndexError):
        candidate_cells(box(14.0, 46.0, 15.0, 47.0).buffer(-1_000.0),
                        crs="EPSG:3794", seed=1, limit=10)


def test_an_already_projected_footprint_is_refused():
    """Handing in EPSG:3794 metres where lon/lat was expected would project
    into nonsense and return cells for ground nobody surveyed."""
    with pytest.raises(FootprintIndexError, match="not lon/lat"):
        candidate_cells(box(461_307.0, 101_211.0, 469_073.0, 106_811.0),
                        crs="EPSG:3794", seed=1, limit=10)


def test_a_malformed_crs_is_refused():
    with pytest.raises(FootprintIndexError):
        candidate_cells(box(14.0, 46.0, 15.0, 47.0),
                        crs="3794", seed=1, limit=10)
