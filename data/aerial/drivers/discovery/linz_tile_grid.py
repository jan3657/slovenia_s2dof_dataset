"""The NZ Topo50 tile grid: LINZ item ids that carry their own geometry.

This is the New Zealand analogue of `data/slovenia/metadata_dof.py`'s TTN5
sheet-name decode, and it exists for the same reason: the identifier already
holds the geometry, so it can be READ instead of walked.

Every item in `s3://nz-imagery` is named `{sheet}_{scale}_{index}` on the NZ
Topo50 sheet grid, and its own COG's bounds are a closed-form function of that
name. Without this, deciding whether one item covers one crop cell costs an
HTTP GET of the item document - 2,105 of them for one collection, and there
are 823 collections holding 1,409,008 objects. With it, that decision costs
nothing at all, and the catalogue only has to be asked WHICH items exist.

The grid, as published by LINZ and re-verified here:

* Sheets are 24,000 x 36,000 m in EPSG:2193 (NZGD2000 / NZ Transverse
  Mercator), laid out row-major from a NW origin of (988000, 6234000) at
  sheet ``AS00``.
* The sheet letter pair runs over a **24-letter alphabet that skips I and O**
  (they are unreadable next to 1 and 0 on a printed sheet). Using the full 26
  shifts every sheet past "H" by a whole sheet - 36 km of ground - which is a
  plausible-looking bbox over the wrong place.
* Within a sheet there are ``n = 50000 / scale`` tiles per edge, numbered
  1-based from the NW corner. The index is ``RRCC`` at every scale the imagery
  uses except 1:500, where ``n`` is 100 and it is ``RRRCCC``.

Verified live 2026-08-03 against the pixels themselves: `tile_bounds` matched
`rasterio.open("/vsicurl/...").bounds` to 0.0000 m on CB08_5000_0107,
BS24_5000_0703 and BQ29_2000_0409, and matched the item documents' own WGS84
bboxes to under a centimetre on eight more across four scales. `tile_ids_in`
- the inverse - round-trips every one of the 284 modern RGB collections' first
items. (The upstream survey placed all 551,388 tiles of the 2026-07-30
catalogue with 0 errors and 0 out-of-bounds by the same arithmetic.)
"""
from __future__ import annotations

import math
import re

#: Sheet letters. 24, not 26: I and O are skipped.
TOPO50_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ"
_LETTER_INDEX = {c: i for i, c in enumerate(TOPO50_ALPHABET)}

#: Sheet size and the NW corner of sheet AS00, in EPSG:2193 metres.
SHEET_WIDTH_M = 24000.0
SHEET_HEIGHT_M = 36000.0
ORIGIN_EASTING = 988000.0
ORIGIN_NORTHING = 6234000.0

#: Sheet AS00 is the grid's origin, so every other sheet's row is measured
#: from it. Sheet rows increase SOUTHWARD.
_ORIGIN_SHEET = "AS"

#: The mapping the whole module rests on: 1:50,000 is one sheet, so a scale
#: denominator of `s` divides each sheet edge into `50000 / s` tiles.
SHEET_SCALE_DENOMINATOR = 50000

TILE_CRS = "EPSG:2193"

_TILE_ID = re.compile(r"^(?P<sheet>[A-Z]{2}\d{2})_(?P<scale>\d+)_(?P<index>\d+)$")


class LinzTileIdError(ValueError):
    """A tile id that is not on the Topo50 grid.

    Raised rather than skipped or approximated: the failure mode this replaces
    is a crop carrying a plausible bbox for ground its pixels are not on, and
    that is data corruption rather than a missing crop.
    """


def _origin_row() -> int:
    return _LETTER_INDEX[_ORIGIN_SHEET[0]] * len(TOPO50_ALPHABET) \
        + _LETTER_INDEX[_ORIGIN_SHEET[1]]


def tiles_per_sheet_edge(scale: int) -> int:
    """`n`, the number of tiles along one sheet edge at this scale."""
    if scale <= 0 or SHEET_SCALE_DENOMINATOR % scale:
        raise LinzTileIdError(
            f"scale {scale!r} does not divide the 1:{SHEET_SCALE_DENOMINATOR} "
            f"sheet into a whole number of tiles, so it names no Topo50 grid")
    return SHEET_SCALE_DENOMINATOR // scale


def index_digits(scale: int) -> int:
    """Digits per axis in the index. 1:500 packs 100 tiles per edge and needs
    three; every coarser scale the imagery uses needs two. Reading a 1:500 id
    with two digits shifts the tile by tens of kilometres."""
    return 3 if tiles_per_sheet_edge(scale) >= 100 else 2


def parse_tile_id(tile_id: str) -> tuple[str, int, str]:
    """`(sheet, scale, index)`, validated. See `LinzTileIdError`."""
    m = _TILE_ID.match(tile_id or "")
    if not m:
        raise LinzTileIdError(
            f"{tile_id!r} is not a Topo50 tile id; the shape is "
            f"'{{2 letters}}{{2 digits}}_{{scale}}_{{index}}', e.g. "
            f"'CB08_5000_0107'")
    sheet, scale, index = m.group("sheet"), int(m.group("scale")), m.group("index")
    if sheet[0] not in _LETTER_INDEX or sheet[1] not in _LETTER_INDEX:
        raise LinzTileIdError(
            f"tile id {tile_id!r} uses sheet letters {sheet[:2]!r}, and the "
            f"Topo50 alphabet is {TOPO50_ALPHABET!r} - it skips I and O")
    width = index_digits(scale)
    if len(index) != 2 * width:
        raise LinzTileIdError(
            f"tile id {tile_id!r} carries a {len(index)}-digit index; at "
            f"1:{scale} there are {tiles_per_sheet_edge(scale)} tiles per "
            f"sheet edge, so the index is {2 * width} digits")
    return sheet, scale, index


def sheet_row_col(sheet: str) -> tuple[int, int]:
    """`(row, col)` of a sheet, rows increasing southward from ``AS00``."""
    return (_LETTER_INDEX[sheet[0]] * len(TOPO50_ALPHABET)
            + _LETTER_INDEX[sheet[1]] - _origin_row(), int(sheet[2:]))


def sheet_name(row: int, col: int) -> str | None:
    """The inverse of `sheet_row_col`, or None where no sheet exists.

    None rather than an exception: enumerating a bbox near the grid's edge
    legitimately walks off it, and that is not an error - it is ground with no
    sheet, which the catalogue would not list an item for anyway.
    """
    v = row + _origin_row()
    n = len(TOPO50_ALPHABET)
    if v < 0 or v >= n * n or col < 0 or col > 99:
        return None
    return f"{TOPO50_ALPHABET[v // n]}{TOPO50_ALPHABET[v % n]}{col:02d}"


def tile_bounds(tile_id: str) -> tuple[float, float, float, float]:
    """`(minx, miny, maxx, maxy)` of a tile, in EPSG:2193 metres.

    Exact, not approximate: verified to 0.0000 m against the COGs themselves.
    """
    sheet, scale, index = parse_tile_id(tile_id)
    row, col = sheet_row_col(sheet)
    n = tiles_per_sheet_edge(scale)
    w, h = SHEET_WIDTH_M / n, SHEET_HEIGHT_M / n
    d = index_digits(scale)
    r, c = int(index[:d]), int(index[d:])
    left = ORIGIN_EASTING + col * SHEET_WIDTH_M + (c - 1) * w
    top = ORIGIN_NORTHING - row * SHEET_HEIGHT_M - (r - 1) * h
    return (left, top - h, left + w, top)


def tile_ids_in(bbox: tuple[float, float, float, float], scale: int) -> list[str]:
    """Every tile id at `scale` whose footprint MEETS `bbox`, in EPSG:2193.

    The inverse of `tile_bounds`, and the reason a bbox question never has to
    become an item fetch: the caller intersects this with the ids the
    collection actually lists, and gets the covering tiles for nothing.

    Returned in ascending (row, col) order so a walk of the same box twice
    gives the same answer twice; determinism here is what makes the pool
    reproducible under seed.
    """
    n = tiles_per_sheet_edge(scale)
    w, h = SHEET_WIDTH_M / n, SHEET_HEIGHT_M / n
    d = index_digits(scale)
    minx, miny, maxx, maxy = bbox
    if maxx <= minx or maxy <= miny:
        return []
    out: list[str] = []
    # Global tile indices, counting east from the origin easting and SOUTH
    # from the origin northing, so a row index is a row index at every scale.
    for gr in range(math.floor((ORIGIN_NORTHING - maxy) / h),
                    math.ceil((ORIGIN_NORTHING - miny) / h)):
        for gc in range(math.floor((minx - ORIGIN_EASTING) / w),
                        math.ceil((maxx - ORIGIN_EASTING) / w)):
            col, c = divmod(gc, n)
            row, r = divmod(gr, n)
            sheet = sheet_name(row, col)
            if sheet is None:
                continue
            out.append(f"{sheet}_{scale}_{r + 1:0{d}d}{c + 1:0{d}d}")
    return out
