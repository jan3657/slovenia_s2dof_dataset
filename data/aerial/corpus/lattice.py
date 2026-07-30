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

CROP_SIZE_M = 1024.0
SPATIAL_CELL_SIZE_M = 10_000.0
SPLIT_BLOCK_SIZE_M = 20_000.0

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
