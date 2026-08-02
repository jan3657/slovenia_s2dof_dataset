"""The seeded quota-filling sampler (design D4/D5, plan Task 5).

Everything before this module measures; this one decides. It takes each
product's real footprint, asks `strata.census` how much ground of each quota
unit is actually inside it, reduces every target the ground cannot meet to what
the ground has, moves the freed-up quota to blocks that can absorb it, and only
then draws.

WHY THE CENSUS COMES FIRST, AND WHY THAT IS THE WHOLE POINT
-----------------------------------------------------------
`southern` is 0.8x short: NZ has 2,153 km2 of >=10%-built ground against the
2,831 km2 its 15% share of the pilot needs. A sampler that discovered this by
failing to fill would draw, reject, redraw and redraw until some retry budget
ran out, then report the same number the census could have told it in
milliseconds - and it would burn a national footprint's worth of draws doing
it. That failure mode has already cost this project a day in the fetch path.

So the reduction is arithmetic on the census, done ONCE, before a single cell
is drawn, and the enumerator is never asked for more ground than the census
says exists. `test_a_block_whose_supply_is_short_is_capped_not_spun_on` asserts
that last clause directly - on the size of the ask, not only on the answer -
because ten cells of ground yields ten crops whether or not the target was
capped, so a test that only checked the answer would pass with the guard
deleted.

WHAT COUNTS AS SUPPLY (and the one place it is not the census verbatim)
-----------------------------------------------------------------------
`strata` decides three of the six units - `built`, `rural_village`, `water` -
and returns None for everything else, because separating agriculture from
forest from mountain needs a land-cover layer these two rasters are not.

For the three it decides, supply IS the census. For the three it cannot,
supply is the census plus the UNDECIDED area, because undecided ground is
exactly and only where a refined agriculture/forest/mountain crop can come
from; counting it as zero would cap those three quotas at zero and the corpus
would ship built ground and water. It is not double-counted per unit in any
useful sense - the three refinable units share one pool of undecided ground -
so a per-unit cap can still be jointly infeasible. That residue is not
guessed at here: it shows up as an ordinary unfilled unit in `shortfalls`
after drawing, with `refin` in its reason.

Note the asymmetry against `strata.shortfalls`, which deliberately never lets
undecided area offset a deficit. That function answers "is this quota provably
unreachable from what we have MEASURED", and undecided ground is unmeasured.
This module answers "what is the largest target worth attempting", and for a
unit no raster can decide, unmeasured ground is the only ground there is.

THE §7.2 CAPS: FOUR ENFORCED, ONE DECLARED DEFERRED
---------------------------------------------------
The draw is made under `PoolCaps`, using `plan_pool.PoolCapLedger` - the same
ledger `build_pool` enforces with, so the two enumeration paths cannot drift
into two readings of §7.2 - and `cap_binds` counts the rejections per cap.

Four of the five caps rest on identity this stage genuinely has:

  * `provider` is the source's organisation, straight out of the registry.
  * `spatial_cell` is 10 km of ground under the crop's own centre.
  * `admin_region` is resolved from that centre against the plan's boundary
    layer. It does NOT need tile identity: `_synthetic_tile` mints an id that
    deliberately matches no `attribution` tile-id decoder, so every region here
    comes from the polygon the crop's centre falls in - real geography, and if
    anything more trustworthy than a decode of somebody's filename.
  * `survey` is (product x region x year) with the year taken from the PLAN's
    declared acquisition window rather than from a per-tile date. That
    partition is real but COARSER than the one fetch will compute: several
    survey years inside one product and region collapse into one key here. It
    therefore binds conservatively - earlier than the true partition would,
    never later - which is the safe direction for an anti-dominance cap and
    the wrong direction for a shortfall, so a unit short for that reason says
    so in `reasons`.

The fifth, `source_tile`, is NOT enforced, and is declared rather than
silently skipped. National discovery works from footprints, not from item
indexes; which real tile carries a given crop is a per-route question answered
at fetch time, and several routes (WMS, WMTS) have no tile index at all. The
tile minted here is the crop's own cell, so every entry carries a tile id no
other entry shares and a cap of 4 crops per tile could not bind if it were
applied - it would report a guarantee it never made. So it is left out of
`cap_binds` entirely (an entry sitting at 0 reads as "enforced, never bound")
and named in `DiscoveryResult.deferred_caps`, with its reason in
`DEFERRED_CAP_REASONS`. `test_the_source_tile_cap_is_declared_deferred_...`
proves the "could not bind" claim rather than asserting it.

A caller that ships this pool must still pass it through `allocate`, which
enforces the source-tile cap and the 2 km separation over crops that by then
carry real tiles. That is a wiring requirement for the ingest path, and it is
recorded here rather than half-done.

No network, no clock. `cover_refiner` is a callable so the one part that would
reach out - a WorldCover read - is injected, and every test passes a fake.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Callable, Mapping, Sequence

from pyproj import Transformer
from rasterio.warp import transform_bounds
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from data.aerial.corpus.attribution import (
    AdminRegionResolver, AdminRegionUnresolvedError, admin_region_for,
    provider_for, survey_id_for,
)
from data.aerial.corpus.footprint_index import CellRef, candidate_cells
from data.aerial.corpus.lattice import (
    CROP_SIZE_M, cell_centre, crop_id, spatial_cell_id_for, split_block_id_for,
)
from data.aerial.corpus.plan_pool import (
    DEFAULT_POOL_CAPS, PILOT_BLOCK_SHARES, POOL_CAP_NAMES, PoolCapLedger,
    PoolCaps, PoolEntry, PoolRefusal, PoolResult, QUOTA_FAMILY_SHARES,
    assert_quota_units, quota_unit_of,
)
from data.aerial.corpus.strata import (
    BUILT_FRACTION_THRESHOLD, QUOTA_FAMILIES, UNDECIDED_KEY, census,
)
from data.aerial.types import SourceTile

#: Ground one crop consumes. The census counts equal-area cells, so a km2 count
#: divided by this is a count of crops - which is what makes a target expressed
#: in crops comparable with a supply measured in ground.
CROP_AREA_KM2 = (CROP_SIZE_M / 1000.0) ** 2

#: The units the two GHSL rasters can decide on their own. Everything else in
#: `QUOTA_FAMILIES` comes back None from `Strata` and needs the refiner - see
#: the module header for why that changes what "supply" means for them.
DECIDABLE_UNITS: tuple[str, ...] = ("built", "rural_village", "water")
REFINABLE_UNITS: tuple[str, ...] = tuple(u for u in QUOTA_FAMILIES
                                         if u not in DECIDABLE_UNITS)

#: Safety factor on the census-derived ask (see `pass_limit`). Draws are
#: random, so hitting the expected number of a unit's cells exactly would need
#: luck; 4x the expectation is enough that one pass fills, and `MAX_DRAW_ROUNDS`
#: catches the rest.
#:
#: It is a factor on an ask the census DERIVES, never the ask itself. A fixed
#: 4 x target was the first implementation and it was wrong in the way that
#: matters: measured on a 400-cell footprint holding 10 built cells it filled 2
#: of 10 and reported the other 8 as an ordinary shortfall. built is ~2% of
#: NAIP's ground, so at national scale that under-fill is most of the corpus's
#: largest quota, silently.
CANDIDATES_PER_CROP = 4

#: Cells asked for in one pass, whatever the arithmetic says. A unit that is
#: one part in ten thousand of its footprint would otherwise ask for ten
#: thousand draws per crop, and `candidate_cells` materialises every cell it
#: accepts: Task 4 measured 85,000 cells from a CONUS-sized box at 2.5 s and
#: 39 MB, so this bound is about 6 s and ~90 MB per pass, and the total is
#: bounded by `MAX_DRAW_ROUNDS` times that. A unit that stays short under it is
#: REPORTED short - which is the whole posture of this module, and better than
#: an unbounded draw that dies of memory halfway through a national run.
MAX_CELLS_PER_PASS = 200_000

#: The §7.2 caps this stage cannot evaluate, and why. Machine-readable because
#: a cap that cannot bind has to be DECLARED rather than skipped: a report
#: reading `DiscoveryResult.deferred_caps` gets the name, and this gets the
#: sentence to print beside it.
DEFERRED_CAP_REASONS: Mapping[str, str] = {
    "source_tile": (
        "source_tile: national discovery draws from footprints, not from item "
        "indexes - which real tile carries a crop is a per-route question "
        "answered at fetch time, and WMS/WMTS routes have no tile index at "
        "all. The tile recorded here is the crop's own cell, so every entry "
        "carries a tile id no other entry shares and a cap of "
        f"{DEFAULT_POOL_CAPS.source_tile_max} crops per tile could not bind. "
        "It is enforced downstream, by `allocate`, over real tiles."),
}

#: What discovery enforces, and what it defers. Kept as a pair so a reader
#: never has to infer one from the other.
DISCOVERY_DEFERRED_CAPS: tuple[str, ...] = tuple(sorted(DEFERRED_CAP_REASONS))
DISCOVERY_ENFORCED_CAPS: tuple[str, ...] = tuple(
    name for name in POOL_CAP_NAMES if name not in DEFERRED_CAP_REASONS)

#: Passes allowed over a block before it is reported short. A second pass only
#: ever helps when the first drew an unlucky family mix; a pass that accepts
#: nothing new ends the block immediately, so this is the outer bound, not the
#: usual cost.
MAX_DRAW_ROUNDS = 4


class DiscoveryError(ValueError):
    """Base for every refusal to discover."""


class UnplannedBlockError(DiscoveryError):
    """A plan names a block with no share of the corpus.

    Raised rather than defaulted to an equal share: a block invented by a typo
    would silently take ground from the four real ones and the pool would look
    fine.
    """


@dataclass(frozen=True)
class DiscoveryPlan:
    """One product's real footprint, plus everything a `PoolEntry` needs.

    This is the national-scale replacement for `smoke_build.SourcePlan`'s
    hand-placed `aois`: the same product, described by the ground it actually
    covers rather than by six boxes somebody typed.

    `footprint` is a shapely geometry in EPSG:4326; `crs` is the product's own
    projected CRS, which is the CRS its crops are cut in (nothing reprojects,
    design D1).

    `boundaries` is this product's admin-region resolver. It lives on the plan
    rather than on `discover_pool` because the layer that answers for Germany
    is not the layer that answers for the rest of the world - `admin_ne10m`
    carries ZERO German features and Kreise come from `admin_de_kreise` - so
    one global resolver would silently hand `de_niedersachsen` no region and
    every one of its crops would be refused with nothing to show for it.
    """
    source_id: str
    product_id: str
    route_id: str
    block: str
    country: str
    crs: str
    footprint: BaseGeometry
    licence_ref: str
    geometry: str
    declared_bands: tuple[str, ...]
    native_gsd_m: float
    delivered_gsd_m: float
    route_rendered: bool
    href: str
    acquired_start: object = None
    acquired_end: object = None
    acquired_precision: str = "unknown"
    boundaries: AdminRegionResolver | None = None

    @property
    def key(self) -> str:
        return f"{self.source_id}/{self.product_id}"


@dataclass(frozen=True)
class BlockCensus:
    """What one block was asked for, what it has, and what it ended up owing.

    Four numbers per unit, kept apart on purpose. `target` is the share of the
    corpus this block was allocated; `supply` is what the census measured;
    `capped` is `target` reduced to `supply`; `final` is `capped` after other
    blocks' deficits landed on it. Collapsing any two of them would make it
    impossible to tell a block that was short from a block that absorbed
    somebody else's shortfall.
    """
    block: str
    counts: Mapping[str, int]
    supply: Mapping[str, int]
    target: Mapping[str, int]
    capped: Mapping[str, int]
    final: Mapping[str, int]


@dataclass(frozen=True)
class Redistribution:
    """Where one unit's freed-up quota went, and how much of it went nowhere."""
    unit: str
    deficit: int
    moved: Mapping[str, int]
    unplaced: int


@dataclass(frozen=True)
class DiscoveryResult(PoolResult):
    """A `PoolResult`, plus the measurements the decision rested on.

    A subclass rather than four more fields on `PoolResult`: `write_pool`
    reads exactly the four base fields, so a discovered pool persists through
    the existing codec untouched (design D6) while `smoke_build`'s report can
    still read the census and the redistribution it is required to record.

    Be exact about the cost of that: `read_pool` returns a plain `PoolResult`,
    so THESE FOUR FIELDS DO NOT SURVIVE A ROUND TRIP. They are measurements
    about how the pool was built, and the machine that built it is the machine
    that reports them - the same argument `plan_pool` makes for writing the
    refusals down at all. A resuming machine that needs them must read them
    from the ingest report, not from the pool.
    """
    blocks: tuple[BlockCensus, ...] = ()
    redistribution: tuple[Redistribution, ...] = ()
    reasons: Mapping[str, str] = field(default_factory=dict)
    built_threshold: float = BUILT_FRACTION_THRESHOLD
    #: §7.2 caps this stage could not evaluate, named so that a report can say
    #: which guarantees the pool does NOT yet carry. `cap_binds` holds exactly
    #: the caps that WERE enforced, so the two together are the whole story and
    #: neither an absent key nor a zero has to be guessed at. Reasons are in
    #: `DEFERRED_CAP_REASONS`.
    deferred_caps: tuple[str, ...] = ()


def unit_ground_km2(counts: Mapping[str, int], unit: str) -> float:
    """The censused ground a unit's crops can come from.

    Its own area for the three the rasters decide; its own area PLUS the
    undecided area for the three they cannot - see the module header.
    """
    km2 = float(counts.get(unit, 0))
    if unit in REFINABLE_UNITS:
        km2 += float(counts.get(UNDECIDED_KEY, 0))
    return km2


def pass_limit(remaining: Mapping[str, int], counts: Mapping[str, int],
               factor: int = CANDIDATES_PER_CROP,
               ceiling: int = MAX_CELLS_PER_PASS) -> int:
    """How many candidate cells one pass over a footprint should ask for.

    A cell is drawn uniformly from the footprint, so the share of draws that
    land on a unit's ground is that unit's share of the census. Wanting `n`
    crops of a unit that is a fraction `f` of the footprint therefore needs
    about `n / f` draws - and `f` is measured, not assumed, which is the only
    reason this number can be computed at all instead of retried into.

    The MAXIMUM over the units still wanted, not the sum: one draw is
    classified once and can fill whichever unit it turns out to be, so the
    units share their draws rather than each paying for their own.

    Returns 0 when nothing is wanted or nothing is on the ground; a unit whose
    supply the census put at zero contributes nothing to the ask, because no
    number of draws over ground that does not exist will find it.

    `counts` is the census of the whole BLOCK, while the draw it sizes is over
    one product's footprint. Where a block holds several products with
    different mixes that is an approximation, and a deliberate one: censusing
    every product separately would cost a second pass over the strata array per
    product, and a mis-sized ask costs a bounded number of extra draws, which
    the pass loop then corrects. It is the ask that is estimated, never the
    supply - the cap above is measured per block and is what bounds all of it.
    """
    total_km2 = float(sum(counts.get(k, 0)
                          for k in QUOTA_FAMILIES + (UNDECIDED_KEY,)))
    needs = [n * total_km2 / unit_ground_km2(counts, unit)
             for unit, n in remaining.items()
             if n > 0 and unit_ground_km2(counts, unit) > 0]
    if not needs or total_km2 <= 0:
        return 0
    return max(1, min(int(ceiling), int(math.ceil(factor * max(needs)))))


def supply_crops(counts: Mapping[str, int]) -> dict[str, int]:
    """Census km2 -> how many crops of each unit that ground could yield.

    A crop cell is 1024 m, so it consumes `CROP_AREA_KM2` of ground and two
    crops can never be cut from the same square kilometre - the lattice makes
    their centres 1024 m apart. Division, then, is an upper bound rather than
    an estimate, which is the right direction for a cap: over-stating supply
    means the residue is discovered while drawing and REPORTED, whereas
    under-stating it would refuse ground that exists.
    """
    return {unit: int(math.floor(unit_ground_km2(counts, unit) / CROP_AREA_KM2
                                 + 0.5))
            for unit in QUOTA_FAMILIES}


def block_targets(targets: Mapping[str, int], blocks: Sequence[str],
                  shares: Mapping[str, float] | None = None,
                  ) -> dict[str, dict[str, int]]:
    """Split each unit's corpus-wide target across the blocks present.

    Largest remainder, so every unit's per-block targets sum to exactly what
    was asked for; a unit that lost a crop to rounding would be reported short
    for a reason that has nothing to do with the ground.

    Shares are renormalised over the blocks actually planned. Discovery for one
    block alone is a legitimate run (a single product being measured), and
    without renormalisation it would quietly ask for 15% of the corpus.
    """
    shares = dict(PILOT_BLOCK_SHARES if shares is None else shares)
    unknown = sorted(set(blocks) - set(shares))
    if unknown:
        raise UnplannedBlockError(
            f"plans name block(s) {unknown}, which have no share of the corpus; "
            f"the blocks the pilot is apportioned over are "
            f"{sorted(shares)}. A block with no share cannot be given a target, "
            f"and defaulting one would take ground from the blocks that have one.")
    present = sorted(set(blocks))
    total_share = sum(shares[b] for b in present)
    if total_share <= 0:
        raise UnplannedBlockError(
            f"the blocks planned ({present}) have zero share between them")

    out: dict[str, dict[str, int]] = {b: {} for b in present}
    for unit in sorted(targets):
        want = int(targets[unit])
        exact = {b: want * shares[b] / total_share for b in present}
        got = {b: int(math.floor(v)) for b, v in exact.items()}
        order = sorted(present,
                       key=lambda b: (-(exact[b] - math.floor(exact[b])), b))
        for b in order[:want - sum(got.values())]:
            got[b] += 1
        for b in present:
            out[b][unit] = got[b]
    return out


def redistribute(target: Mapping[str, Mapping[str, int]],
                 supply: Mapping[str, Mapping[str, int]],
                 ) -> tuple[dict[str, dict[str, int]], tuple[Redistribution, ...]]:
    """Cap every block at its measured supply, then move the freed quota.

    The controller's decision, in code: a block is capped at what the census
    measured and the deficit is redistributed **proportionally to blocks with
    headroom**. Returns `(final, records)` where `final[block][unit]` is the
    target actually attempted.

    SEVERAL BLOCKS SHORT AT ONCE IS NOT AMBIGUOUS
    ---------------------------------------------
    Deficits are pooled per unit before anything is handed out, so it makes no
    difference which short block is considered first; only the total matters.
    The hand-out is one round of proportional-to-headroom with largest
    remainder, repeated until the deficit is placed or no headroom is left -
    repeated because one block's headroom can bind mid-round, and a single
    proportional pass would then leave quota unplaced while ground for it still
    existed. Blocks are visited in sorted order and ties are broken by name, so
    the result does not depend on dict ordering.

    Quota that finds no headroom anywhere is NOT quietly dropped: it stays in
    `Redistribution.unplaced`, and the block it came from still reports its own
    deficit in `shortfalls`. The corpus is smaller than asked for and says so.
    """
    blocks = sorted(target)
    final = {b: {u: min(target[b][u], supply[b].get(u, 0)) for u in target[b]}
             for b in blocks}
    records: list[Redistribution] = []
    units = sorted({u for b in blocks for u in target[b]})

    for unit in units:
        deficit = sum(target[b][unit] - final[b][unit] for b in blocks)
        if deficit <= 0:
            continue
        moved: dict[str, int] = {}
        left = deficit
        while left > 0:
            headroom = {b: supply[b].get(unit, 0) - final[b][unit]
                        for b in blocks}
            headroom = {b: h for b, h in headroom.items() if h > 0}
            if not headroom:
                break
            take = min(left, sum(headroom.values()))
            total_h = sum(headroom.values())
            exact = {b: take * h / total_h for b, h in headroom.items()}
            give = {b: min(int(math.floor(v)), headroom[b])
                    for b, v in exact.items()}
            order = sorted(headroom,
                           key=lambda b: (-(exact[b] - math.floor(exact[b])), b))
            for b in order:
                if sum(give.values()) >= take:
                    break
                if give[b] < headroom[b]:
                    give[b] += 1
            if not any(give.values()):
                break
            for b, n in give.items():
                if not n:
                    continue
                final[b][unit] += n
                moved[b] = moved.get(b, 0) + n
                left -= n
        records.append(Redistribution(
            unit=unit, deficit=deficit,
            moved={b: n for b, n in sorted(moved.items())}, unplaced=left))
    return final, tuple(records)


def _draw_seed(seed: int, *parts: str) -> int:
    """A distinct but reproducible seed per (block, product, pass).

    Hashed rather than added: `seed + round` would make two runs one seed apart
    share most of their draws, and "deterministic" would quietly come to mean
    "correlated".
    """
    payload = "|".join([str(seed), *parts]).encode()
    return int.from_bytes(hashlib.blake2b(payload, digest_size=8).digest(), "big")


def _unit_of(label: str | None) -> str | None:
    """A refiner's answer as a quota unit.

    Accepts either vocabulary: the six quota units, or the ten scene families
    `quota_unit_of` maps onto them. `None` is "the refiner could not decide",
    which is a legitimate answer and leaves the cell unused; a label in neither
    vocabulary raises, because a silently dropped label reads exactly like
    ordinary scarcity.
    """
    if label is None:
        return None
    if label in QUOTA_FAMILY_SHARES:
        return label
    return quota_unit_of(label)


def _synthetic_tile(plan: DiscoveryPlan, ref: CellRef) -> SourceTile:
    """The crop's own ground as a source tile.

    National discovery works from footprints, not from item indexes: which
    real tile carries a given crop is a per-route question answered at fetch
    time, and several routes (WMS, WMTS) have no tile index at all. So the
    tile recorded here is the cell itself, exactly as
    `smoke_build._synth_tiles` mints one per AOI for a rendered route.

    The id deliberately contains no `_dddd` and no `xx_m_`: `attribution`'s
    NAIP and LINZ decoders read regions out of real tile ids by pattern, and a
    synthetic id that happened to match one would invent an admin region out of
    lattice arithmetic.
    """
    return SourceTile(
        source_id=plan.source_id, product_id=plan.product_id,
        tile_id=f"{plan.product_id}#{ref.col}#{ref.row}", bbox=ref.bbox,
        tile_crs=plan.crs, native_gsd_m=plan.native_gsd_m,
        acquired_start=plan.acquired_start, acquired_end=plan.acquired_end,
        acquired_precision=plan.acquired_precision, href=plan.href)


def _entry(plan: DiscoveryPlan, ref: CellRef, provider: str) -> PoolEntry:
    """One `PoolEntry` for one drawn cell. Raises `AdminRegionUnresolvedError`
    exactly where `plan_pool._candidates_for_product` does, and for the same
    reason: a country-level region would cap the whole block at 20%."""
    cell = ref.cell()
    centroid = _centroid_lonlat(plan.crs, ref.bbox)
    tile = _synthetic_tile(plan, ref)
    admin_region = admin_region_for(plan.source_id, tile, centroid,
                                    country=plan.country,
                                    boundaries=plan.boundaries)
    cx, cy = cell_centre(cell)
    return PoolEntry(
        crop_id=crop_id(plan.product_id, cell), source_id=plan.source_id,
        product_id=plan.product_id, route_id=plan.route_id,
        tile_id=tile.tile_id, block=plan.block, provider=provider,
        survey_id=survey_id_for(plan.product_id, admin_region,
                                plan.acquired_start),
        admin_region=admin_region, crs=plan.crs, bbox=ref.bbox,
        centroid_lonlat=centroid,
        spatial_cell_id=spatial_cell_id_for(plan.crs, cx, cy),
        split_block_id=split_block_id_for(plan.crs, cx, cy),
        native_gsd_m=plan.native_gsd_m, delivered_gsd_m=plan.delivered_gsd_m,
        acquired_start=plan.acquired_start, acquired_end=plan.acquired_end,
        acquired_precision=plan.acquired_precision,
        licence_ref=plan.licence_ref, route_rendered=plan.route_rendered,
        geometry=plan.geometry, declared_bands=tuple(plan.declared_bands),
        href=plan.href, tile=tile)


def _centroid_lonlat(crs: str,
                     bbox: tuple[float, float, float, float]
                     ) -> tuple[float, float]:
    """The lon/lat a crop RECORDS. Midpoint of the reprojected bbox, which is
    what `plan_pool.build_pool` records, so the two discovery paths cannot
    disagree about where the same crop is."""
    lon_min, lat_min, lon_max, lat_max = transform_bounds(crs, "EPSG:4326", *bbox)
    return ((lon_min + lon_max) / 2.0, (lat_min + lat_max) / 2.0)


@lru_cache(maxsize=32)
def _to_wgs84(crs: str) -> Transformer:
    """One transformer per product CRS; `Transformer.from_crs` costs
    milliseconds and a national pass would rebuild it per cell."""
    return Transformer.from_crs(crs, "EPSG:4326", always_xy=True)


def _draw_point(crs: str, ref: CellRef) -> tuple[float, float]:
    """The lon/lat a candidate cell is CLASSIFIED at.

    Measured on this host: `transform_bounds` costs 202 us and a cached point
    transform 1.2 us, i.e. 17.2 s against 0.1 s per 85,000. Every drawn cell
    is classified and most are then discarded, so the draw takes the cheap one
    and only an ACCEPTED cell pays for the exact centroid above. The two agree
    to well under a metre over a 1024 m cell -
    `test_the_point_a_cell_is_classified_at_is_the_centroid_it_records` pins
    that - which is four orders of magnitude inside the 1 km strata cell the
    answer is looked up in.
    """
    return _to_wgs84(crs).transform(*cell_centre(ref.cell()))


def discover_pool(plans: Sequence[DiscoveryPlan], strata, targets: Mapping[str, int],
                  seed: int,
                  cover_refiner: Callable[[Sequence[CellRef]],
                                          Sequence[str | None]] | None = None,
                  *, caps: PoolCaps = DEFAULT_POOL_CAPS,
                  block_shares: Mapping[str, float] | None = None,
                  candidates_per_crop: int = CANDIDATES_PER_CROP,
                  max_cells_per_pass: int = MAX_CELLS_PER_PASS,
                  max_rounds: int = MAX_DRAW_ROUNDS) -> DiscoveryResult:
    """Draw a candidate pool from real footprints, against a censused quota.

    `targets` is quota unit -> crops for the whole corpus; it is split across
    the blocks the plans name, capped at each block's measured supply,
    redistributed, and only then drawn against.

    `cover_refiner` is handed the `CellRef`s the strata could not decide - and
    only those, and only ones actually drawn - and returns one family per cell,
    in order, `None` for "could not decide". In production it wraps
    `label_cover.read_cover_window`, which is already deadline-guarded; it is a
    callable so that no test can reach the network.

    It takes `CellRef`s rather than bare bboxes, which is a widening of the
    plan's wording and is deliberate: `read_cover_window(crop_bbox, crop_crs)`
    needs the CRS, a block can hold products in several CRSs (NAIP alone spans
    UTM zones), and a bare bbox in that setting is ambiguous. `CellRef` already
    carries both, so nothing has to be paired up by position.

    `caps` are the §7.2 anti-dominance caps. Four of the five are enforced as
    the draw proceeds and counted in `cap_binds`; `source_tile` is declared in
    `DiscoveryResult.deferred_caps` instead - see the module header for why,
    and for why declaring it beats applying it over a synthetic identity.

    Shortfalls are reported against what each block was ASKED for, not against
    the capped target it was given - a cap that hid the deficit it created
    would be the same silent success this module exists to prevent. Keys are
    `"<block>/<unit>"`; `DiscoveryResult.reasons` says why for each one, and a
    unit held short by a cap rather than by the ground says which cap.
    """
    plans = list(plans)
    if not plans:
        raise DiscoveryError(
            "discover_pool was given no plans; there is no ground to draw from. "
            "An empty plan list is a wiring bug upstream, not an empty pool.")
    assert_quota_units(targets)
    if any(int(n) < 0 for n in targets.values()):
        raise DiscoveryError(f"targets must not be negative: {dict(targets)}")
    if candidates_per_crop < 1 or max_rounds < 1 or max_cells_per_pass < 1:
        raise DiscoveryError(
            f"candidates_per_crop ({candidates_per_crop}), max_rounds "
            f"({max_rounds}) and max_cells_per_pass ({max_cells_per_pass}) "
            f"must all be at least 1")

    by_block: dict[str, list[DiscoveryPlan]] = {}
    for plan in plans:
        by_block.setdefault(plan.block, []).append(plan)
    for block in by_block:
        by_block[block].sort(key=lambda p: (p.source_id, p.product_id))

    # --- 1. census, 2. cap, 3. redistribute: all before a single draw --------
    counts = {block: census(strata, unary_union([p.footprint for p in group]))
              for block, group in sorted(by_block.items())}
    supply = {block: supply_crops(c) for block, c in counts.items()}
    target = block_targets(targets, sorted(by_block), block_shares)
    final, redistributed = redistribute(target, supply)
    moved_to = {r.unit: r.moved for r in redistributed}

    # The share caps are fractions OF THE BLOCK, and the block being built is
    # the post-redistribution one: `final`, not `target`. A block whose ground
    # forced its target down to a third would otherwise get a provider budget
    # sized for a corpus it is not going to have, and the cap would sit above
    # the whole block and never bind.
    ledger = PoolCapLedger(
        caps, {block: sum(units.values()) for block, units in final.items()},
        enforced=DISCOVERY_ENFORCED_CAPS)

    entries: list[PoolEntry] = []
    refusals: list[PoolRefusal] = []
    blocks_out: list[BlockCensus] = []
    shortfall: dict[str, int] = {}
    reasons: dict[str, str] = {}

    for block in sorted(by_block):
        group = by_block[block]
        remaining = dict(final[block])
        filled = {unit: 0 for unit in final[block]}
        seen: set[str] = set()
        unresolved: dict[str, int] = {}
        # cap rejections for THIS block, per unit, so a unit short because a
        # cap bound is not reported as a unit short because the draw was
        # unlucky - which is the advice `_reason` would otherwise give.
        blocked: dict[str, dict[str, int]] = {}

        for rnd in range(max_rounds):
            if not any(n > 0 for n in remaining.values()):
                break
            before = len(entries)
            for plan in group:
                limit = pass_limit(remaining, counts[block],
                                   factor=candidates_per_crop,
                                   ceiling=max_cells_per_pass)
                if limit <= 0:
                    break
                provider = provider_for(plan.source_id)
                drawn = candidate_cells(
                    plan.footprint, plan.crs,
                    seed=_draw_seed(seed, block, plan.key, str(rnd)),
                    limit=limit)

                undecided: list[CellRef] = []
                for ref in drawn:
                    if crop_id(plan.product_id, ref.cell()) in seen:
                        continue
                    unit = strata.classify(*_draw_point(plan.crs, ref))
                    if unit is None:
                        undecided.append(ref)
                        continue
                    if remaining.get(unit, 0) <= 0:
                        continue
                    _accept(plan, ref, provider, unit, entries, seen,
                            remaining, filled, unresolved, ledger, blocked)

                if cover_refiner is None or not undecided:
                    continue
                # Refined in chunks the size of what is still wanted, so a
                # WorldCover read is only ever paid for a cell that could still
                # fill something. The chunk shrinks as units fill and the list
                # shrinks every pass, so this terminates.
                while undecided:
                    need = sum(remaining.get(u, 0) for u in REFINABLE_UNITS
                               if remaining.get(u, 0) > 0)
                    if need <= 0:
                        break
                    batch, undecided = undecided[:need], undecided[need:]
                    labels = list(cover_refiner(tuple(batch)))
                    if len(labels) != len(batch):
                        raise DiscoveryError(
                            f"cover_refiner was handed {len(batch)} cells and "
                            f"returned {len(labels)} labels; the answers are "
                            f"matched to the cells by position, so a short or "
                            f"long list would label the wrong ground")
                    progressed = False
                    for ref, label in zip(batch, labels):
                        unit = _unit_of(label)
                        if unit is None or remaining.get(unit, 0) <= 0:
                            continue
                        if _accept(plan, ref, provider, unit, entries, seen,
                                   remaining, filled, unresolved, ledger,
                                   blocked):
                            progressed = True
                    if not progressed:
                        break
            if len(entries) == before:
                # A pass that accepted nothing new has run out of ground it can
                # use; another pass over the same footprint with another seed
                # would draw from the same cells and accept nothing again. This
                # is the bound of last resort - the census cap above is what
                # normally makes it unnecessary.
                break

        for source_product, count in sorted(unresolved.items()):
            source_id, product_id = source_product.split("/", 1)
            refusals.append(PoolRefusal(
                source_id, product_id,
                f"admin_region_unresolved: {count} drawn cell(s) had no "
                f"sub-national administrative unit; a country-level value would "
                f"cap this block at 20% of its target (design §7.2), so they are "
                f"refused. Give the plan the boundary layer that covers this "
                f"product - `admin_ne10m` carries no German features and Kreise "
                f"come from `admin_de_kreise`."))

        for unit in sorted(target[block]):
            asked = target[block][unit]
            deficit = asked - filled[unit]
            if deficit <= 0:
                continue
            key = f"{block}/{unit}"
            shortfall[key] = deficit
            reasons[key] = _reason(block, unit, asked, supply[block][unit],
                                   final[block][unit], filled[unit],
                                   moved_to.get(unit, {}),
                                   cover_refiner is not None,
                                   blocked.get(unit, {}))
        blocks_out.append(BlockCensus(
            block=block, counts=dict(counts[block]), supply=dict(supply[block]),
            target=dict(target[block]),
            capped={u: min(target[block][u], supply[block].get(u, 0))
                    for u in target[block]},
            final=dict(final[block])))

    return DiscoveryResult(
        entries=tuple(entries), refusals=tuple(refusals),
        cap_binds=dict(ledger.binds), shortfalls=shortfall,
        blocks=tuple(blocks_out), redistribution=redistributed, reasons=reasons,
        built_threshold=BUILT_FRACTION_THRESHOLD,
        deferred_caps=tuple(ledger.deferred))


def _accept(plan: DiscoveryPlan, ref: CellRef, provider: str, unit: str,
            entries: list, seen: set, remaining: dict, filled: dict,
            unresolved: dict, ledger: PoolCapLedger,
            blocked: dict) -> bool:
    """Mint the entry, or count why it could not be minted. True if accepted."""
    try:
        entry = _entry(plan, ref, provider)
    except AdminRegionUnresolvedError:
        unresolved[plan.key] = unresolved.get(plan.key, 0) + 1
        # Marked seen so the next pass does not re-resolve the same cell and
        # count the same refusal again.
        seen.add(crop_id(plan.product_id, ref.cell()))
        return False
    blocking = ledger.blocking_cap(entry)
    if blocking is not None:
        ledger.reject(blocking)
        blocked.setdefault(unit, {})
        blocked[unit][blocking] = blocked[unit].get(blocking, 0) + 1
        # Marked seen, and `remaining` deliberately left alone. Cap counts only
        # ever grow and the limits are fixed, so a cell blocked once is blocked
        # for the rest of the run; re-offering it next pass would count the
        # same rejection twice and find the same answer. Leaving `remaining`
        # untouched is what lets the draw go looking for the crop somewhere the
        # cap has room, and what makes it a reported SHORTFALL if there is
        # nowhere - never a silently smaller quota.
        seen.add(entry.crop_id)
        return False
    ledger.admit(entry)
    entries.append(entry)
    seen.add(entry.crop_id)
    remaining[unit] -= 1
    filled[unit] += 1
    return True


def _reason(block: str, unit: str, asked: int, supply_n: int, attempted: int,
            got: int, moved: Mapping[str, int], had_refiner: bool,
            blocked: Mapping[str, int]) -> str:
    """Why one unit came up short, in the terms the decision was made in.

    A cap that turned crops away is APPENDED to the ground-based reason rather
    than replacing it, because both can be true at once - a block can be short
    of ground AND have hit its provider ceiling on the ground it had - and the
    two call for opposite actions. Without it a cap-held unit reads as an
    unlucky draw and the reason below advises raising the pass budget, which
    would spend a national footprint's worth of draws on a limit that is not
    going to move.
    """
    return _ground_reason(block, unit, asked, supply_n, attempted, got, moved,
                          had_refiner, blocked) + _cap_note(unit, blocked)


def _cap_note(unit: str, blocked: Mapping[str, int]) -> str:
    if not blocked:
        return ""
    named = ", ".join(f"{cap} ({n})" for cap, n in sorted(blocked.items()))
    return (f" The §7.2 anti-dominance cap(s) {named} turned away "
            f"{sum(blocked.values())} further {unit!r} cell(s). Raising the "
            f"pass budget will not fill those; only more ground under a "
            f"different provider, survey, region or 10 km cell will.")


def _ground_reason(block: str, unit: str, asked: int, supply_n: int,
                   attempted: int, got: int, moved: Mapping[str, int],
                   had_refiner: bool, blocked: Mapping[str, int]) -> str:
    if supply_n < asked:
        where = (", ".join(f"{b} +{n}" for b, n in moved.items() if n)
                 or "nowhere with headroom")
        return (f"supply: the census measured {supply_n} crop(s) of {unit!r} "
                f"ground inside {block}'s footprint against a target of {asked}, "
                f"so the target was reduced to the supply before drawing. The "
                f"{asked - supply_n} freed crop(s) went to {where}.")
    if unit in REFINABLE_UNITS and not had_refiner:
        return (f"no cover_refiner: {unit!r} is not a unit the strata rasters "
                f"can decide, so its crops can only come from undecided cells "
                f"being refined, and no refiner was supplied. {got} of {asked} "
                f"filled.")
    if unit in REFINABLE_UNITS:
        return (f"refinement: {got} of {asked} {unit!r} crop(s) filled. The "
                f"three refinable units share one pool of undecided ground, so "
                f"a per-unit supply of {supply_n} can still be jointly "
                f"infeasible, and the refiner labelled the drawn cells "
                f"otherwise.")
    if blocked:
        # Without this branch the one below would advise raising the pass
        # budget, and the cap note would then contradict it in the same
        # sentence. The ground was reached; a cap sent it back.
        return (f"caps: {got} of {asked} {unit!r} crop(s) filled from "
                f"{attempted} attempted, against a censused {supply_n}. The "
                f"ground is there and the draw reached it.")
    return (f"draw: {got} of {asked} {unit!r} crop(s) filled from {attempted} "
            f"attempted, though the census measured {supply_n}. The ground is "
            f"there and the draw did not reach it inside its pass budget - "
            f"raise `candidates_per_crop`, `max_cells_per_pass` or "
            f"`max_rounds`, in that order, and measure.")
