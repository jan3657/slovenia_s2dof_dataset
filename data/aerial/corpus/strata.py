"""Which quota family a ground cell belongs to, from the two GHSL rasters.

National discovery enumerates candidate cells across each source's real
footprint - hundreds of thousands of them - and every one needs a family
before it can be allocated. That is a local array lookup into the pair
`scripts/fetch_strata_layers.py` locks, not a network read per cell: the two
rasters share one 1 km Mollweide grid, so a single (col, row) addresses both.

THE ORDER OF THE RULE IS THE DECISION (design D2)
-------------------------------------------------
Built-up SURFACE fraction leads; the settlement class only breaks the ties it
leaves. An aerial crop shows form, not population, and the two disagree at
scale: measured over 184.0 M km2 of land, 48.1% of the cells GHS-SMOD calls
built are under 5% built by surface - populated peri-urban cells that would
photograph as fields. Sampling those to fill a built quota would buy crops
that do not look built. Do not reorder the rule.

WHY None IS AN ANSWER
---------------------
These two rasters separate built form, rural clusters and water. They cannot
separate agriculture from forest from mountain - that needs a land-cover layer
and is the refinement pass's job. A cell they cannot decide returns None so it
is refined later; it is never defaulted into a bucket, because a default is
indistinguishable from a measurement once it is in the pool.

The rasters are gitignored and rebuilt with

    python scripts/fetch_strata_layers.py

whose `strata_paths()` returns the (built_s, smod) pair `Strata.load` takes.
"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

import numpy as np
import rasterio
import shapely
from affine import Affine
from pyproj import Transformer
from rasterio.crs import CRS
from rasterio.windows import Window
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform as shapely_transform

# The six buckets the national pool is allocated against. Only three of them
# can be decided here; the other three are what the refinement pass splits the
# undecided cells into.
QUOTA_FAMILIES = ("built", "agriculture", "forest", "rural_village", "water",
                  "mountain")

# 10% of a square kilometre of built-up surface. Below it a cell photographs
# as countryside with buildings in it, which is `rural_village` at best.
BUILT_FRACTION_THRESHOLD = 0.10

# GHS-BUILT-S is uint32 m2 of built-up surface per cell and uses the top of
# the range as NoData; that value is JRC-documented, and asserted against the
# downloaded raster by `fetch_strata_layers.assert_expected_grid`. GHS-SMOD's
# -200 is not in the product's published class list - it was observed directly
# in the raster, and is asserted at fetch time too. Both matter: an unmasked
# BUILT-S NoData cell reads as 4295 km2 of built surface inside 1 km2, i.e.
# the most built-up land on Earth.
NODATA_BUILT = 4294967295
NODATA_SMOD = -200

# The GHS-SMOD degree-of-urbanisation classes this module consults by name.
# 13 is the rural cluster - a village, which is most of what Slovenia is made
# of; 10 is a water grid cell. The rest (11, 12, 21, 22, 23, 30) are read only
# through the built-surface rule above, on purpose: see D2 in the header.
SMOD_RURAL_CLUSTER = 13
SMOD_WATER = 10

WGS84 = "EPSG:4326"

# `census`'s seventh key. NOT a member of QUOTA_FAMILIES - nothing is ever
# allocated to it. It is the area the refinement pass still owes an answer
# for, and it is reported because a shortfall computed against six families
# that silently omit it would overstate supply.
UNDECIDED_KEY = "undecided"

# Family index -> name, and the code for "these two rasters cannot decide".
# The codes exist so the point lookup and the census share one implementation
# of the rule; two implementations of D2 would eventually disagree.
_UNDECIDED = -1
_FAMILY_CODE = {name: index for index, name in enumerate(QUOTA_FAMILIES)}

# Rows of the global grid classified per read. 512 rows of the real pair is
# ~111 MB of uint32 + int16; see `Strata.load` for why this is not one read.
_STRIP_ROWS = 512

# How finely a WGS84 geometry is chopped before being reprojected, in degrees.
# ~2 km, so the chord of each piece departs from the true Mollweide curve by
# far less than the 1 km cell the result is counted in.
_SEGMENT_DEGREES = 0.02


class StrataError(Exception):
    """Base for every refusal to stratify."""


class MissingStrataLayerError(StrataError, FileNotFoundError):
    pass


class MisalignedStrataError(StrataError, ValueError):
    """The two rasters are not one grid, so a cell index means two things."""


class SwappedStrataPairError(StrataError, ValueError):
    """The pair was handed over in the wrong order, or is not this pair.

    The alignment check cannot catch this on its own, which is the whole
    reason this exists: the two rasters ARE the same grid, so passing them
    the other way round is aligned, loads cleanly, and classifies every cell
    on Earth as undecided - built surface read as a class code is never 13 or
    10, and a class code read as m2 is never 10% of a square kilometre. A
    silent global miss is the worst failure this module can have, so the
    roles are checked by dtype, which is free and comes from the header.
    """


def family_codes(built: np.ndarray, smod: np.ndarray,
                 cell_area_m2: float = 1_000_000.0) -> np.ndarray:
    """The rule, in order, over two aligned arrays of the same shape.

    Returns an int8 array of indices into `QUOTA_FAMILIES`, or `_UNDECIDED`
    where the pair cannot decide.

    EACH RULE NEEDS ONLY THE RASTER IT READS
    ----------------------------------------
    SMOD NoData defers everything: without a class, not one of the three rules
    can be evaluated. BUILT-S NoData defers only rule 1 - and a cell whose
    built-up surface cannot be measured is a cell that cannot be SHOWN to be
    built, which is exactly what rules 2 and 3 need to know before they fire.
    So the order of D2 is preserved rather than bent, and water still gets
    classified.

    An earlier version deferred on NoData in either raster. Measured on the
    real pair: of 365,190,496 SMOD water cells, 327,178,842 - 89.6% - have
    BUILT-S NoData, so that rule threw away nine water cells in ten and turned
    each into a WorldCover network read this module exists to avoid. Water is
    5% of the corpus. Do not reintroduce the symmetry; it looks tidier and is
    wrong in the common case.
    """
    built = np.asarray(built)
    smod = np.asarray(smod)
    codes = np.full(built.shape, _UNDECIDED, dtype=np.int8)

    classified = smod != NODATA_SMOD
    # float64, because uint32 m2 divided as an integer floors every fraction
    # to zero and nothing would ever be built.
    fraction = built.astype(np.float64) / cell_area_m2
    is_built = (classified & (built != NODATA_BUILT)
                & (fraction >= BUILT_FRACTION_THRESHOLD))
    codes[is_built] = _FAMILY_CODE["built"]

    rest = classified & ~is_built
    codes[rest & (smod == SMOD_RURAL_CLUSTER)] = _FAMILY_CODE["rural_village"]
    codes[rest & (smod == SMOD_WATER)] = _FAMILY_CODE["water"]
    return codes


def _assert_roles(sources: dict) -> None:
    """Refuse a pair whose two rasters are not the ones the rule expects.

    BUILT-S is unsigned (m2, 0 .. 1e6, NoData at the top of the range); SMOD
    is signed (small class codes, NoData -200). That is header metadata, so
    the check is free, and it is the only thing standing between a swapped
    argument pair and a corpus in which nothing is ever built.
    """
    kinds = {role: np.dtype(src.dtypes[0]).kind
             for role, src in sources.items()}
    if kinds.get("built_s") != "u" or kinds.get("smod") != "i":
        raise SwappedStrataPairError(
            f"the strata pair does not look like (built_s, smod): built_s is "
            f"{sources['built_s'].dtypes[0]} (expected an unsigned integer m2 "
            f"raster) and smod is {sources['smod'].dtypes[0]} (expected a "
            f"signed integer class raster). Either the arguments are the wrong "
            f"way round, or the JRC products changed and the rule needs "
            f"rereading before anything is stratified against them.")


@dataclass(frozen=True, eq=False)
class Strata:
    """The classified grid: one family code per 1 km cell, in memory.

    Discovery asks for a family hundreds of thousands of times, so the answer
    has to be an array index rather than a windowed read.

    WHAT IS HELD, AND WHY IT IS NOT THE TWO RASTERS
    -----------------------------------------------
    The pair is 118 MB of compressed GeoTIFF but 36082 x 18000 cells: uint32
    plus int16 is 3.9 GB once decoded. The rule collapses both to one int8
    code per cell, so `load` applies it strip by strip and keeps only the
    result - 650 MB resident, with a ~111 MB read window, for exactly the same
    answers. A later task that needs the built-up MAGNITUDE rather than the
    family (say, to rank cells inside the built quota) has to reopen the
    raster; that is deliberate, and cheap, because it is a windowed read over
    one country rather than a global array kept alive for the whole run.
    """

    codes: np.ndarray
    transform: Affine
    crs: CRS

    @classmethod
    def load(cls, built_s: Path, smod: Path,
             strip_rows: int = _STRIP_ROWS) -> "Strata":
        """Open the (built_s, smod) pair, refusing anything but one grid.

        The alignment check is the whole safety argument of this module. Both
        rasters are addressed by the same (col, row), so a pair differing in
        size, origin, pixel or CRS would not mis-stratify some cells - it
        would mis-stratify every cell, silently and plausibly. It is four
        comparisons of header metadata, so it is made on every load rather
        than trusted from the lockfile.
        """
        with ExitStack() as stack:
            sources = {}
            for role, path in (("built_s", Path(built_s)), ("smod", Path(smod))):
                if not path.exists():
                    raise MissingStrataLayerError(
                        f"the {role} strata raster {path} is missing; build it "
                        f"with `python scripts/fetch_strata_layers.py`")
                sources[role] = stack.enter_context(rasterio.open(path))
            _assert_roles(sources)

            grids = {role: (src.width, src.height, str(src.crs),
                            tuple(src.transform)[:6])
                     for role, src in sources.items()}
            for field, left, right in zip(("width", "height", "crs", "transform"),
                                          grids["built_s"], grids["smod"]):
                if left != right:
                    raise MisalignedStrataError(
                        f"the strata rasters are not cell-aligned: {field} is "
                        f"{left} in {Path(built_s).name} and {right} in "
                        f"{Path(smod).name}, so one cell index would mean two "
                        f"different places on the ground")

            width, height, _, transform = grids["built_s"]
            transform = Affine(*transform)
            cell_area_m2 = abs(transform.a * transform.e)
            strip_rows = max(1, int(strip_rows))
            codes = np.empty((height, width), dtype=np.int8)
            for top in range(0, height, strip_rows):
                rows = min(strip_rows, height - top)
                window = Window(0, top, width, rows)
                codes[top:top + rows] = family_codes(
                    sources["built_s"].read(1, window=window),
                    sources["smod"].read(1, window=window),
                    cell_area_m2=cell_area_m2)
            return cls(codes=codes, transform=transform,
                       crs=sources["built_s"].crs)

    @property
    def shape(self) -> tuple[int, int]:
        """(height, width) of the shared grid, in cells."""
        return self.codes.shape

    @property
    def cell_area_km2(self) -> float:
        """Area of one cell. Mollweide is equal-area, so this is exact."""
        return abs(self.transform.a * self.transform.e) / 1_000_000.0

    def classify_cell(self, col: int, row: int) -> str | None:
        """The family of one cell, or None when the pair cannot decide it.

        A cell off the grid is None, not an exception and never a wrapped
        index: a negative index is the failure mode that would quietly answer
        with the far side of the world.
        """
        height, width = self.shape
        if not (0 <= col < width and 0 <= row < height):
            return None
        code = int(self.codes[row, col])
        return None if code == _UNDECIDED else QUOTA_FAMILIES[code]

    def classify(self, lon: float, lat: float) -> str | None:
        """The family at a WGS84 point. Longitude first, then latitude."""
        cell = self.cell_of(lon, lat)
        return None if cell is None else self.classify_cell(*cell)

    def cell_of(self, lon: float, lat: float) -> tuple[int, int] | None:
        """(col, row) for a WGS84 point, or None if it falls off the grid."""
        x, y = self._to_grid_crs.transform(lon, lat)
        if not (np.isfinite(x) and np.isfinite(y)):
            return None            # outside the projection's valid domain
        col, row = (~self.transform) * (x, y)
        col, row = int(np.floor(col)), int(np.floor(row))
        height, width = self.shape
        if not (0 <= col < width and 0 <= row < height):
            return None
        return col, row

    @cached_property
    def _to_grid_crs(self) -> Transformer:
        """WGS84 -> the raster's own CRS, always_xy so lon comes first.

        Built from `self.crs` rather than from a hardcoded ESRI:54009: the CRS
        the cells are actually in is the only one the inverse affine is valid
        for.

        Cached because pyproj does NOT cache it: measured on this host,
        `Transformer.from_crs` costs 5.8 ms and the transform it produces
        costs 0.001 ms. Rebuilding it per lookup would turn 500 000 candidate
        cells into 48 minutes of PROJ initialisation for 0.5 s of arithmetic -
        which is the very cost this module exists to avoid. `cached_property`
        writes through `__dict__`, so it works on a frozen dataclass.
        """
        return Transformer.from_crs(WGS84, str(self.crs), always_xy=True)


def load_strata() -> Strata:
    """The locked pair, in the one order that is correct.

    `strata_paths()` returns (built_s, smod) and `Strata.load` takes them in
    that order; keeping the two ends together in one place is what stops a
    caller from pairing them by hand and getting it backwards. Imported here
    rather than at module scope because `scripts/` is a script directory, not
    a dependency of the corpus package.
    """
    from scripts.fetch_strata_layers import strata_paths

    return Strata.load(*strata_paths())


def census(strata: Strata, geom_wgs84: BaseGeometry) -> dict[str, int]:
    """km2 of each quota family whose cell centre falls inside `geom_wgs84`.

    Every one of `QUOTA_FAMILIES` is a key, zero included, so two regions can
    be compared without checking for absent buckets, plus `UNDECIDED_KEY` for
    the cells these two rasters could not decide. The seventh key is not a
    family and nothing is ever allocated to it - it is what the refinement
    pass still owes an answer for. It is reported because Task 3 computes
    shortfalls from this: a census that dropped it would call a 16 km2 region
    "6 km2 of supply" and leave the caller unable to tell area that was
    refused from area that has not been looked at yet.

    So the seven values sum to the area of every cell whose centre is inside
    the geometry, and nothing measured goes missing.

    Membership is by cell centre, not by overlap: a partial cell cannot be
    sampled as a fraction of a crop, and the centre is what the enumerator
    will use when it picks cells.

    A footprint written across the antimeridian as longitudes past 180 is
    REFUSED rather than counted: reprojected, `box(179, -44, 181, -43)` spans
    x = -14 848 km .. +14 850 km, i.e. the whole world backwards, and the
    count would be quietly wrong for the one source this happens to (NZ).
    Split such a footprint into its two halves and add the censuses.
    """
    counts = dict.fromkeys(QUOTA_FAMILIES + (UNDECIDED_KEY,), 0.0)
    if geom_wgs84.is_empty:
        # An intersection that came back empty is "none of it", not a crash:
        # `.bounds` is () on an empty geometry and would fail to unpack below.
        return {name: int(round(area)) for name, area in counts.items()}
    minx, _, maxx, _ = geom_wgs84.bounds
    if minx < -180.0 or maxx > 180.0:
        raise ValueError(
            f"census needs a WGS84 geometry inside [-180, 180]; this one spans "
            f"longitude {minx} .. {maxx}, which reprojects to a band across the "
            f"whole world rather than to the strip it means. Split it at the "
            f"antimeridian and add the two censuses.")
    geom = _to_grid_crs_geometry(strata, geom_wgs84)
    window = _window_of(strata, geom)
    if window is not None:
        col0, col1, row0, row1 = window
        shapely.prepare(geom)
        centre_cols = np.arange(col0, col1) + 0.5
        # Row by row: the window can be a whole country, but one row of cell
        # centres is a few thousand points however large the country is.
        for row in range(row0, row1):
            xs, ys = strata.transform * (centre_cols,
                                         np.full_like(centre_cols, row + 0.5))
            inside = shapely.contains_xy(geom, xs, ys)
            if not inside.any():
                continue
            codes = strata.codes[row, col0:col1][inside]
            for code, hits in zip(*np.unique(codes, return_counts=True)):
                key = (UNDECIDED_KEY if int(code) == _UNDECIDED
                       else QUOTA_FAMILIES[int(code)])
                counts[key] += int(hits) * strata.cell_area_km2
    return {name: int(round(area)) for name, area in counts.items()}


def shortfalls(census: dict[str, float],
               targets: dict[str, float]) -> dict[str, int]:
    """km2 by which each family's supply falls short of its target.

    Families that can be filled are ABSENT, not zero, so an empty result means
    "every quota is reachable" and the caller can test it for truth.

    THIS IS DECIDED BEFORE ANY DRAWING (design D5)
    ----------------------------------------------
    The sampler draws candidate cells until each quota unit is filled or its
    supply is exhausted. "Exhausted" is knowable up front - it is arithmetic on
    the census - and knowing it up front is the whole point: a loop that
    discovers it by failing to fill spins for as long as its retry budget
    allows and then reports the same number. That failure mode cost this
    project a day in the fetch work; it is not being reintroduced here.

    UNDECIDED AREA IS NOT SUPPLY
    ----------------------------
    `census`'s seventh key is area the two rasters could not classify - what
    the refinement pass still owes an answer for. It cannot fill a quota now,
    so it never offsets a deficit; a block of unlooked-at ground must not read
    as a block of built ground. A deficit reported here may therefore shrink
    once refinement runs, which is the right direction to be wrong in: it
    over-reports the problem rather than hiding it.

    A family missing from `census` supplies nothing, so its whole target is the
    deficit. That is the case that matters most - a quota with no supply at all
    is exactly the one that must not be skipped for want of a key.

    Deficits are rounded to whole km2, and one that rounds to zero is not
    reported: the census counts 1 km cells, so a sub-cell gap is below the
    resolution of the thing being measured.

    `census` is the DICT `census()` returned, and inside this body it shadows
    that function. The name is the interface's, so it stays; anything here that
    needs to count ground has to be handed the counts, not recount them.
    """
    unknown = sorted(set(targets) - set(QUOTA_FAMILIES))
    if unknown:
        raise ValueError(
            f"targets name {unknown}, which are not quota families. The six "
            f"units the pool is allocated against are {list(QUOTA_FAMILIES)}; "
            f"{UNDECIDED_KEY!r} in particular is a census key and never an "
            f"allocation, so a target on it would report a deficit against a "
            f"quota that does not exist.")
    deficits = {}
    for family, target in targets.items():
        deficit = int(round(target - census.get(family, 0)))
        if deficit > 0:
            deficits[family] = deficit
    return deficits


def _window_of(strata: Strata, geom: BaseGeometry
               ) -> tuple[int, int, int, int] | None:
    """(col0, col1, row0, row1) of the grid `geom` touches, clipped, or None.

    A geometry wholly off the grid - an antarctic footprint, a bad bbox - is
    an empty count rather than an error: census answers "how much of each
    family is in here", and "none of it" is a valid answer.
    """
    if geom.is_empty:
        return None
    height, width = strata.shape
    minx, miny, maxx, maxy = geom.bounds
    inverse = ~strata.transform
    corners = [inverse * (x, y) for x in (minx, maxx) for y in (miny, maxy)]
    cols = [col for col, _ in corners]
    rows = [row for _, row in corners]
    col0 = max(0, int(np.floor(min(cols))))
    col1 = min(width, int(np.ceil(max(cols))))
    row0 = max(0, int(np.floor(min(rows))))
    row1 = min(height, int(np.ceil(max(rows))))
    if col0 >= col1 or row0 >= row1:
        return None
    return col0, col1, row0, row1


def _to_grid_crs_geometry(strata: Strata,
                          geom_wgs84: BaseGeometry) -> BaseGeometry:
    """Reproject a WGS84 geometry onto the raster grid, densified first.

    Mollweide's meridians are curves. A WGS84 edge reprojected corner to
    corner would cut across them and lose or gain cells along the way, so the
    edges are segmentized before the transform, at a fraction of the cell the
    result is counted in.
    """
    dense = shapely.segmentize(geom_wgs84, max_segment_length=_SEGMENT_DEGREES)
    return shapely_transform(strata._to_grid_crs.transform, dense)
