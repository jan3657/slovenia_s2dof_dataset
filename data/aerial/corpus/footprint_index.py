"""Candidate crop cells drawn from a product's real footprint (design D3).

Discovery today ceilings at ~672 crops because a human placed the AOI boxes by
hand. This module answers the question that replaces the human: given the
ground a source actually covers, which non-overlapping 1024 m crop cells could
be drawn from it, and give me `limit` of them.

Two properties carry the whole module.

  * NON-OVERLAP IS INHERITED, NOT RE-DERIVED. Cells are minted by
    `corpus.lattice`, whose 1024 m grid is snapped to the CRS origin, so two
    distinct (col, row) pairs can never overlap (parent §4). Nothing here does
    its own grid arithmetic beyond a vectorised copy of `lattice.cell_centre`,
    which `test_cells_are_minted_by_the_shared_lattice` and
    `test_every_accepted_cell_has_its_centre_on_the_footprint` pin back to the
    lattice's own functions. A second lattice that drifted from the first
    would break the corpus's core geometric invariant silently.

  * THE COVERING RANGE IS NEVER MATERIALISED. A national footprint is millions
    of cells - a CONUS box in EPSG:5070 is over ten million - and building that
    list to sample from it is the memory bug that would stop the 50,000-crop
    pilot dead. Index pairs are drawn DIRECTLY from the covering range with a
    seeded RNG and rejected if the cell centre misses the footprint.

Rejection sampling needs a stop condition or a footprint that is mostly ocean
spins for ever, which is the exact failure mode this project has already had
to remove from its fetch path. `draw_budget` is that stop condition: when it
is exhausted `candidate_cells` RETURNS SHORT rather than looping, and a caller
that asked for `limit` and got fewer has measured a supply shortfall (design
D4/D5) - it has not hit an error.

Pure geometry: no network, no I/O, no clock.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
import shapely
from pyproj import Transformer
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform as shapely_transform

from data.aerial.corpus.lattice import (
    CROP_SIZE_M, Cell, LatticeError, cell_bbox, cell_for_point,
)

#: Footprints arrive in lon/lat, the one CRS every route's catalogue can speak.
FOOTPRINT_CRS = "EPSG:4326"

# Longest footprint edge, in degrees, allowed to survive projection unbroken.
# A straight lon/lat edge is a curve in a projected CRS, and a four-corner box
# projected corner-to-corner would cut that curve off. ~0.05 deg is ~5 km,
# which keeps the error under a millimetre at these latitudes while costing a
# real national outline (already thousands of vertices) essentially nothing.
DENSIFY_DEG = 0.05

# Draws allowed per cell asked for, when the caller names no budget. Generous
# on purpose: at 64 a footprint covering a sixteenth of its own bounding box
# still fills its limit, and the cost of an unnecessary draw is one vectorised
# point-in-polygon test.
DRAWS_PER_CELL = 64
MIN_DRAW_BUDGET = 1024

# Draws evaluated per point-in-polygon call. Containment is vectorised, so the
# batch is what keeps a five-million-draw national pass in seconds rather than
# minutes; it has no effect on the result, only on how it is computed.
_DRAW_BATCH = 4096


class FootprintIndexError(ValueError):
    pass


@dataclass(frozen=True)
class CellRef:
    """One candidate cell: where it is, in whose CRS, and its ground.

    `col`/`row` are `lattice.Cell.ix`/`iy` under the names the sampler (Task 5)
    and `Strata.classify_cell` use. `bbox` is `lattice.cell_bbox` of exactly
    those indices and is carried rather than recomputed so a consumer never has
    to know the cell size to know the ground.
    """
    crs: str
    col: int
    row: int
    bbox: tuple[float, float, float, float]

    def cell(self) -> Cell:
        """The lattice cell this refers to - for `cell_id`, `crop_id`,
        `spatial_cell_id_for` and everything else keyed on the lattice."""
        return Cell(crs=self.crs, size_m=CROP_SIZE_M, ix=self.col, iy=self.row)


@lru_cache(maxsize=32)
def _transformer(crs: str) -> Transformer:
    """One transformer per target CRS. `Transformer.from_crs` costs milliseconds
    and a national pass would otherwise rebuild it per footprint."""
    return Transformer.from_crs(FOOTPRINT_CRS, crs, always_xy=True)


def _validate_crs(crs: str) -> None:
    """The lattice decides what a CRS name means here, so `candidate_cells`
    cannot admit a name `cell_id` would later refuse."""
    try:
        Cell(crs=crs, size_m=CROP_SIZE_M, ix=0, iy=0)
    except LatticeError as exc:
        raise FootprintIndexError(str(exc)) from exc


def project_footprint(footprint_wgs84: BaseGeometry, crs: str) -> BaseGeometry:
    """`footprint_wgs84` in `crs`, densified first so no long edge is cut."""
    _validate_crs(crs)
    if footprint_wgs84.is_empty:
        raise FootprintIndexError(
            "footprint is empty: there is no ground to enumerate. An empty "
            "footprint is a discovery bug upstream, not a zero-cell result.")
    xmin, ymin, xmax, ymax = footprint_wgs84.bounds
    if not (-180.0 <= xmin and xmax <= 180.0 and -90.0 <= ymin and ymax <= 90.0):
        # Almost always an ALREADY-PROJECTED footprint handed in by mistake.
        # Left to run it would project silently into nonsense metres and hand
        # back cells for ground nobody surveyed, so it is refused here.
        raise FootprintIndexError(
            f"footprint bounds {footprint_wgs84.bounds} are not lon/lat; "
            f"`candidate_cells` takes the footprint in {FOOTPRINT_CRS} and "
            f"projects it into {crs} itself.")
    projected = shapely_transform(_transformer(crs).transform,
                                  footprint_wgs84.segmentize(DENSIFY_DEG))
    if not all(math.isfinite(v) for v in projected.bounds):
        raise FootprintIndexError(
            f"footprint does not project finitely into {crs}: its bounds came "
            f"back {projected.bounds}. The footprint and the CRS almost "
            f"certainly belong to different parts of the world.")
    return projected


def covering_index_range(footprint_wgs84: BaseGeometry,
                         crs: str) -> tuple[int, int, int, int]:
    """`(col0, row0, col1, row1)`, upper bounds EXCLUSIVE, of the lattice cells
    that could hold any of the footprint.

    Returned as four integers, never as the cells themselves: for a national
    footprint the product of the two spans is in the millions, and the point of
    this module is that that number is only ever arithmetic.
    """
    return _covering_index_range(project_footprint(footprint_wgs84, crs), crs)


def _covering_index_range(projected: BaseGeometry,
                          crs: str) -> tuple[int, int, int, int]:
    xmin, ymin, xmax, ymax = projected.bounds
    lo = cell_for_point(crs, xmin, ymin, CROP_SIZE_M)
    hi = cell_for_point(crs, xmax, ymax, CROP_SIZE_M)
    return (lo.ix, lo.iy, hi.ix + 1, hi.iy + 1)


def default_draw_budget(limit: int, covering_cells: int) -> int:
    """How many draws `candidate_cells` allows itself when told nothing.

    Bounded by the SMALLER of what was asked for and what exists: a limit of
    5,000 over a footprint holding nine cells must not buy itself 320,000
    draws to rediscover the same nine.
    """
    return max(MIN_DRAW_BUDGET, DRAWS_PER_CELL * min(limit, covering_cells))


def candidate_cells(footprint_wgs84: BaseGeometry, crs: str, seed: int,
                    limit: int, *,
                    draw_budget: int | None = None) -> tuple[CellRef, ...]:
    """Up to `limit` distinct, non-overlapping candidate cells on `footprint_wgs84`.

    `footprint_wgs84` is a shapely geometry in lon/lat; `crs` is the product's
    own projected CRS, which is the CRS the lattice - and therefore the crop -
    is defined in. Nothing is reprojected but the footprint itself.

    Deterministic under `seed`: same footprint, same CRS, same seed, same
    tuple, in the same order. The ORDER is the draw order and is part of the
    contract, because the sampler downstream fills quota units in the order it
    is handed cells.

    Returns FEWER than `limit` when the draw budget runs out before the limit
    does. That is a measurement, not a failure: it means the footprint's supply
    is thin relative to what was asked of it, which is precisely what design D4
    wants reported instead of spun against.
    """
    if limit < 0:
        raise FootprintIndexError(f"limit must not be negative, got {limit!r}")
    if draw_budget is not None and draw_budget < 1:
        raise FootprintIndexError(
            f"draw_budget must be at least 1 draw, got {draw_budget!r}")

    projected = project_footprint(footprint_wgs84, crs)
    if limit == 0:
        return ()

    col0, row0, col1, row1 = _covering_index_range(projected, crs)
    n_cols, n_rows = col1 - col0, row1 - row0
    total = n_cols * n_rows
    budget = (default_draw_budget(limit, total) if draw_budget is None
              else draw_budget)

    # Prepared once: without this every draw rebuilds the polygon's edge index
    # and a national pass becomes minutes of work.
    shapely.prepare(projected)
    rng = random.Random(seed)
    accepted: list[CellRef] = []
    seen: set[tuple[int, int]] = set()
    drawn = 0

    while drawn < budget and len(accepted) < limit:
        size = min(_DRAW_BATCH, budget - drawn)
        # One flat draw per cell, split into (col, row): drawing from the flat
        # range is what makes "do not materialise the range" true - `total` is
        # a number, never a list.
        flat = np.fromiter((rng.randrange(total) for _ in range(size)),
                           dtype=np.int64, count=size)
        drawn += size
        cols = col0 + flat // n_rows
        rows = row0 + flat % n_rows
        # Vectorised `lattice.cell_centre`; the tests pin the two equal.
        inside = shapely.contains_xy(projected,
                                     cols * CROP_SIZE_M + CROP_SIZE_M / 2.0,
                                     rows * CROP_SIZE_M + CROP_SIZE_M / 2.0)
        for col, row, hit in zip(cols.tolist(), rows.tolist(), inside.tolist()):
            if not hit or (col, row) in seen:
                continue
            seen.add((col, row))
            accepted.append(CellRef(crs=crs, col=col, row=row,
                                    bbox=cell_bbox(Cell(crs=crs,
                                                        size_m=CROP_SIZE_M,
                                                        ix=col, iy=row))))
            if len(accepted) == limit:
                break

    return tuple(accepted)
