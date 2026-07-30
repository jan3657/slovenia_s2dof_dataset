"""Crop, spatial-cell and split-block lattices (design D1, D2).

A crop is a 1024 m x 1024 m square whose corners are integer multiples of
1024 m in the NATIVE PROJECTED CRS of the product it comes from. Nothing here
reprojects: reprojection would resample admitted imagery a second time, which
parent §4's "area-antialiased downsampling" does not sanction.

Snapping to the CRS origin makes three properties free:

  * crops within one product never overlap (parent §4 wants non-overlapping
    crops by default);
  * a crop's footprint is recoverable from its id alone, with no global index;
  * the 10 km spatial cell and 20 km split block a crop belongs to are the
    same arithmetic at a different size.

Cross-source overlap - two countries, or two vintages of one country, over the
same ground - is NOT handled here. It is dedup's job (design D4).

Pure functions only: no network, no I/O, no clock.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Sequence

CROP_SIZE_M = 1024.0
SPATIAL_CELL_SIZE_M = 10_000.0
SPLIT_BLOCK_SIZE_M = 20_000.0

# Most source tiles a single crop may be assembled from (`crop_cells_covered`).
# A 1024 m cell laid over a 1 km tile grid spans at most three tile columns and
# three tile rows whatever the alignment, so 9 covers the smallest tiles any
# Wave A source publishes (swisstopo, 1 km) with nothing to spare. Anything
# needing more is a product whose tiles are so small that one crop would mean
# ten-plus requests, and that is a decision for a human, not a silent default:
# such cells are REPORTED, never truncated to the first nine.
MAX_TILES_PER_CROP = 9

_CRS_RE = re.compile(r"^EPSG:(\d+)$")
_CELL_ID_RE = re.compile(r"^epsg(\d+)_(\d+)_(-?\d+)_(-?\d+)$")
_PRODUCT_ID_RE = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)*$")
_CROP_ID_RE = re.compile(r"^(?P<product>[a-z0-9_]+)__epsg(?P<epsg>\d+)__"
                         r"(?P<ix>-?\d+)_(?P<iy>-?\d+)$")


class LatticeError(ValueError):
    pass


@dataclass(frozen=True)
class Cell:
    """One lattice cell. `size_m` is part of the identity: the same ground
    belongs to a crop cell, a spatial cell and a split block simultaneously,
    and their ids must not collide."""
    crs: str
    size_m: float
    ix: int
    iy: int

    def __post_init__(self) -> None:
        if not _CRS_RE.fullmatch(self.crs):
            raise LatticeError(
                f"crs {self.crs!r} must be of the form 'EPSG:<code>'; the lattice "
                f"is defined in the product's own projected CRS (design D1)")
        if self.size_m <= 0 or self.size_m != int(self.size_m):
            raise LatticeError(
                f"size_m must be a positive whole number of metres, got {self.size_m!r}")


def _epsg(crs: str) -> str:
    m = _CRS_RE.fullmatch(crs)
    if m is None:
        raise LatticeError(f"crs {crs!r} must be of the form 'EPSG:<code>'")
    return m.group(1)


def cell_for_point(crs: str, x: float, y: float, size_m: float) -> Cell:
    """The cell containing (x, y). Floors toward negative infinity, so cells
    tile the plane without a gap or an overlap across the origin."""
    return Cell(crs=crs, size_m=size_m,
                ix=math.floor(x / size_m), iy=math.floor(y / size_m))


def cell_bbox(cell: Cell) -> tuple[float, float, float, float]:
    s = cell.size_m
    return (cell.ix * s, cell.iy * s, (cell.ix + 1) * s, (cell.iy + 1) * s)


def cell_centre(cell: Cell) -> tuple[float, float]:
    s = cell.size_m
    return (cell.ix * s + s / 2.0, cell.iy * s + s / 2.0)


def cell_id(cell: Cell) -> str:
    return f"epsg{_epsg(cell.crs)}_{int(cell.size_m)}_{cell.ix}_{cell.iy}"


def cell_from_id(value: str) -> Cell:
    m = _CELL_ID_RE.fullmatch(value)
    if m is None:
        raise LatticeError(f"{value!r} is not a cell id of the form "
                           f"'epsg<code>_<size_m>_<ix>_<iy>'")
    return Cell(crs=f"EPSG:{m.group(1)}", size_m=float(m.group(2)),
                ix=int(m.group(3)), iy=int(m.group(4)))


def bbox_for_cell_id(value: str) -> tuple[float, float, float, float]:
    return cell_bbox(cell_from_id(value))


def crop_cells_within(crs: str, bbox: tuple[float, float, float, float],
                      *, size_m: float = CROP_SIZE_M) -> list[Cell]:
    """Every cell FULLY CONTAINED in `bbox`, in ascending (ix, iy) order.

    Fully contained, not merely intersecting: a partly covered cell yields a
    crop with a source border, which parent §9 rejects outright. Enumerating
    only whole cells means that rejection never has to happen.
    """
    xmin, ymin, xmax, ymax = bbox
    ix0, ix1 = math.ceil(xmin / size_m), math.floor(xmax / size_m)
    iy0, iy1 = math.ceil(ymin / size_m), math.floor(ymax / size_m)
    return [Cell(crs=crs, size_m=size_m, ix=ix, iy=iy)
            for ix in range(ix0, ix1)
            for iy in range(iy0, iy1)]


@dataclass(frozen=True)
class CellCover:
    """One crop cell and the source tiles that supply its ground.

    `tile_indices` indexes the sequence the caller passed in, ordered by the
    ground each tile supplies (most first) so the leading entry is the crop's
    primary tile. Ties keep the caller's own order, which is what makes the
    pool reproducible.
    """
    cell: Cell
    tile_indices: tuple[int, ...]


def _clip(box: tuple[float, float, float, float],
          cell: tuple[float, float, float, float]):
    xmin, ymin = max(box[0], cell[0]), max(box[1], cell[1])
    xmax, ymax = min(box[2], cell[2]), min(box[3], cell[3])
    if xmax - xmin <= 0.0 or ymax - ymin <= 0.0:
        return None
    return (xmin, ymin, xmax, ymax)


def _union_area(rects: list[tuple[float, float, float, float]]) -> float:
    """Exact area of the union of a few axis-aligned rectangles.

    Coordinate compression rather than inclusion-exclusion: the rectangles
    here are tile footprints clipped to one cell, so there are at most a
    handful and overlaps are common (adjacent survey tiles often share a
    metre or two). Summing areas would double-count that overlap and call a
    cell covered when it has a hole.
    """
    xs = sorted({v for r in rects for v in (r[0], r[2])})
    ys = sorted({v for r in rects for v in (r[1], r[3])})
    area = 0.0
    for i in range(len(xs) - 1):
        x0, x1 = xs[i], xs[i + 1]
        cx = (x0 + x1) / 2.0
        for j in range(len(ys) - 1):
            y0, y1 = ys[j], ys[j + 1]
            cy = (y0 + y1) / 2.0
            if any(r[0] <= cx <= r[2] and r[1] <= cy <= r[3] for r in rects):
                area += (x1 - x0) * (y1 - y0)
    return area


def crop_cells_covered(crs: str, bboxes: Sequence[tuple[float, float, float, float]],
                       *, size_m: float = CROP_SIZE_M,
                       max_tiles: int = MAX_TILES_PER_CROP,
                       ) -> tuple[tuple[CellCover, ...], tuple[tuple[Cell, int], ...]]:
    """Every cell FULLY COVERED by the union of `bboxes`, and the tiles that
    cover it, in ascending (ix, iy) order.

    `crop_cells_within` asks whether ONE tile holds a whole cell. A product
    whose tiles are smaller than the cell can never answer yes - swisstopo
    publishes 1 km items against the 1024 m cell - and its ground would be
    unreachable for ever. This asks the question that actually matters:
    is this cell's ground available, from however many tiles?

    Fully covered, not merely intersected, exactly as `crop_cells_within`
    requires: a hole in the middle of the union is a source border, which
    parent §9 rejects. The valid mask still governs downstream; this only
    decides which cells are worth attempting.

    Returns `(covers, refused)`. `refused` names every cell that IS covered
    but needs more than `max_tiles` source tiles, with the count it needed -
    silently assembling from the first few, or silently dropping it, would
    both hide real ground behind a number nobody chose.
    """
    if size_m <= 0:
        raise LatticeError(f"size_m must be positive, got {size_m!r}")
    by_cell: dict[tuple[int, int], list[int]] = {}
    for i, box in enumerate(bboxes):
        xmin, ymin, xmax, ymax = box
        if xmax <= xmin or ymax <= ymin:
            continue
        for ix in range(math.floor(xmin / size_m), math.ceil(xmax / size_m)):
            for iy in range(math.floor(ymin / size_m), math.ceil(ymax / size_m)):
                by_cell.setdefault((ix, iy), []).append(i)

    covers: list[CellCover] = []
    refused: list[tuple[Cell, int]] = []
    cell_area = size_m * size_m
    for (ix, iy), indices in sorted(by_cell.items()):
        cell = Cell(crs=crs, size_m=size_m, ix=ix, iy=iy)
        box = cell_bbox(cell)
        clipped = [(i, c) for i, c in ((i, _clip(bboxes[i], box)) for i in indices)
                   if c is not None]
        if not clipped:
            continue
        # A relative tolerance, not an exact compare: tile bounds arrive as
        # floats from a service and a cell 1 part in 10^9 short of covered is
        # covered.
        if _union_area([c for _, c in clipped]) < cell_area * (1.0 - 1e-9):
            continue
        ordered = sorted(clipped,
                         key=lambda ic: (-(ic[1][2] - ic[1][0]) * (ic[1][3] - ic[1][1]),
                                         ic[0]))
        if len(ordered) > max_tiles:
            refused.append((cell, len(ordered)))
            continue
        covers.append(CellCover(cell=cell, tile_indices=tuple(i for i, _ in ordered)))
    return tuple(covers), tuple(refused)


def spatial_cell_id_for(crs: str, x: float, y: float) -> str:
    """10 km x 10 km cell id, snapped in the crop's own CRS (design §7.2)."""
    return cell_id(cell_for_point(crs, x, y, SPATIAL_CELL_SIZE_M))


def split_block_id_for(crs: str, x: float, y: float) -> str:
    """20 km x 20 km split block id, snapped in the crop's own CRS (design D2)."""
    return cell_id(cell_for_point(crs, x, y, SPLIT_BLOCK_SIZE_M))


def crop_id(product_id: str, cell: Cell) -> str:
    """Deterministic crop id from (product_id, crs, lattice indices).

    `product_id` must be globally unique across the registry for this to be a
    unique key; `plan_pool.assert_unique_product_ids` enforces that at pool
    construction rather than assuming it here.
    """
    if cell.size_m != CROP_SIZE_M:
        raise LatticeError(
            f"crop ids are only defined on the {int(CROP_SIZE_M)} m crop lattice, "
            f"got size_m={cell.size_m}")
    if not _PRODUCT_ID_RE.fullmatch(product_id):
        raise LatticeError(
            f"product_id {product_id!r} must be lowercase alphanumeric with single "
            f"underscores; a double underscore or a path separator would make the "
            f"crop id ambiguous or unsafe as a filename")
    return f"{product_id}__epsg{_epsg(cell.crs)}__{cell.ix}_{cell.iy}"


def crop_cell_from_id(value: str) -> tuple[str, Cell]:
    m = _CROP_ID_RE.fullmatch(value)
    if m is None:
        raise LatticeError(f"{value!r} is not a crop id of the form "
                           f"'<product_id>__epsg<code>__<ix>_<iy>'")
    return m.group("product"), Cell(crs=f"EPSG:{m.group('epsg')}", size_m=CROP_SIZE_M,
                                    ix=int(m.group("ix")), iy=int(m.group("iy")))


def crop_bbox_from_id(value: str) -> tuple[float, float, float, float]:
    return cell_bbox(crop_cell_from_id(value)[1])
