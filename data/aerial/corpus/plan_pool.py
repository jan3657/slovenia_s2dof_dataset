"""Candidate pool construction (design D3, §7.1, §7.2).

The pool is over-built 1.7x against the shipped target, because QC rejection,
dedup and the split buffer all remove candidates AFTER they are labelled. It
is built deterministically from a seed, and it is built UNDER the §7.2
anti-dominance caps, so the allocator is never handed a pool that already
violates them.

Which caps apply here, and why:

  * Count caps (source tile <= 4, spatial cell <= 12, or <= 30 for
    si_neighbours) are applied at their EXACT §7.2 bound, not scaled by the
    over-build. Over-building buys BREADTH - more distinct tiles and cells -
    not more crops from the same tile. Scaling these would hand the allocator
    a pool that violates the cap it is supposed to enforce.
  * Fraction caps (provider <= 50%, survey <= 15%, region <= 20%) are applied
    as the same fractions of the POOL block target. Fractions scale, so a pool
    respecting them leaves the allocator a feasible region.
  * The 2 km minimum separation between selected crop centres is NOT applied
    here. It constrains which crops are SELECTED; applying it to the pool
    would delete the alternates the allocator needs when a cap binds.

Nothing enters the pool from a product `gate.release_ready` refuses (design §5
invariant 1), and the route drawn through is whichever `gate.selectable_routes`
prefers - the gate's own accessor, so pool and gate cannot drift apart.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from datetime import date
from typing import Mapping, Sequence

from pyproj import CRS
from rasterio.warp import transform_bounds

from data.aerial.corpus.attribution import (
    AdminRegionUnresolvedError, UnknownProviderError, admin_region_for,
    provider_for, survey_id_for,
)
from data.aerial.corpus.lattice import (
    CROP_SIZE_M, cell_bbox, cell_centre, crop_cells_within, crop_id,
    spatial_cell_id_for, split_block_id_for,
)
from data.aerial.gate import DEFAULT_USES, release_ready, selectable_routes
from data.aerial.sources.schema import Registry
from data.aerial.types import SourceTile

PILOT_CROPS = 50_000
PILOT_BLOCK_SHARES: dict[str, float] = {
    "si_neighbours": 0.20, "eu_rest": 0.30, "naip": 0.35, "southern": 0.15}
POOL_OVERBUILD = 1.7


class DuplicateProductIdError(ValueError):
    pass


def assert_unique_product_ids(registry: Registry) -> None:
    """`crop_id` is (product_id, crs, lattice indices). The registry only
    enforces product-id uniqueness WITHIN a source, so two sources declaring
    the same product id would mint colliding crop ids for the same ground in
    the same CRS. Refuse rather than silently merge two programmes."""
    seen: dict[str, str] = {}
    for src in registry.sources:
        for prod in src.products:
            if prod.id in seen:
                raise DuplicateProductIdError(
                    f"product id {prod.id!r} is declared by both {seen[prod.id]!r} "
                    f"and {src.id!r}; crop ids are keyed on product id and would "
                    f"collide")
            seen[prod.id] = src.id


def pool_targets(total_crops: int = PILOT_CROPS,
                 shares: Mapping[str, float] = None,
                 overbuild: float = POOL_OVERBUILD) -> dict[str, int]:
    """Per-block pool sizes, apportioned by largest remainder so they sum
    exactly to `round(total_crops * overbuild)`."""
    shares = dict(PILOT_BLOCK_SHARES if shares is None else shares)
    total = round(total_crops * overbuild)
    exact = {b: total * s for b, s in shares.items()}
    out = {b: int(math.floor(v)) for b, v in exact.items()}
    remainder = total - sum(out.values())
    order = sorted(shares, key=lambda b: (-(exact[b] - math.floor(exact[b])), b))
    for b in order[:remainder]:
        out[b] += 1
    return out


@dataclass(frozen=True)
class PoolCaps:
    provider_fraction: float = 0.50
    provider_exempt_blocks: frozenset[str] = frozenset({"naip", "southern"})
    survey_fraction: float = 0.15
    admin_region_fraction: float = 0.20
    source_tile_max: int = 4
    spatial_cell_max: int = 12
    spatial_cell_max_by_block: Mapping[str, int] = field(
        default_factory=lambda: {"si_neighbours": 30})

    def spatial_cell_cap(self, block: str) -> int:
        return self.spatial_cell_max_by_block.get(block, self.spatial_cell_max)


DEFAULT_POOL_CAPS = PoolCaps()


@dataclass(frozen=True)
class PoolEntry:
    crop_id: str
    source_id: str
    product_id: str
    route_id: str
    tile_id: str
    block: str
    provider: str
    survey_id: str
    admin_region: str
    crs: str
    bbox: tuple[float, float, float, float]
    centroid_lonlat: tuple[float, float]
    spatial_cell_id: str
    split_block_id: str
    native_gsd_m: float
    delivered_gsd_m: float
    acquired_start: date | None
    acquired_end: date | None
    acquired_precision: str
    licence_ref: str
    route_rendered: bool
    geometry: str
    declared_bands: tuple[str, ...]
    href: str
    tile: SourceTile


@dataclass(frozen=True)
class PoolRefusal:
    source_id: str
    product_id: str
    reason: str


@dataclass(frozen=True)
class PoolResult:
    entries: tuple[PoolEntry, ...]
    refusals: tuple[PoolRefusal, ...]
    cap_binds: Mapping[str, int]
    shortfalls: Mapping[str, int]


def _order_key(seed: int, crop_id_value: str) -> str:
    """A stable pseudo-random order. Seeded, so the pool is reproducible;
    hashed, so products and tiles interleave instead of one product filling a
    block before the next is reached."""
    return hashlib.blake2b(f"{seed}|{crop_id_value}".encode(),
                           digest_size=16).hexdigest()


def _candidates_for_product(src, prod, route, tiles, refusals,
                            boundaries) -> list[PoolEntry]:
    out: list[PoolEntry] = []
    country = src.countries[0] if src.countries else "XX"
    try:
        provider = provider_for(src.id)
    except UnknownProviderError as exc:
        refusals.append(PoolRefusal(src.id, prod.id, f"unknown_provider: {exc}"))
        return out
    unresolved_region = 0
    no_cell_tiles = 0
    projected_tiles = 0
    for tile in tiles:
        if not CRS.from_user_input(tile.tile_crs).is_projected:
            refusals.append(PoolRefusal(src.id, prod.id, "tile_crs_not_projected"))
            continue
        projected_tiles += 1
        cells = crop_cells_within(tile.tile_crs, tile.bbox)
        if not cells:
            # A source tile smaller than the crop lattice cell yields nothing,
            # and without this it yields nothing SILENTLY: the product keeps a
            # selectable route, discovers tiles, raises no refusal, and simply
            # never appears in the pool. Measured 2026-07-30, that is exactly
            # what ch_swisstopo does - its items are 1 km squares against a
            # 1024 m crop cell, so no cell is ever fully contained.
            no_cell_tiles += 1
        for cell in cells:
            bbox = cell_bbox(cell)
            cx, cy = cell_centre(cell)
            lon_min, lat_min, lon_max, lat_max = transform_bounds(
                tile.tile_crs, "EPSG:4326", *bbox)
            centroid = ((lon_min + lon_max) / 2.0, (lat_min + lat_max) / 2.0)
            try:
                admin_region = admin_region_for(src.id, tile, centroid,
                                                country=country,
                                                boundaries=boundaries)
            except AdminRegionUnresolvedError:
                # A country-level fallback would cap the whole block at 20%
                # (design §7.2). Drop the crop and count it instead; the
                # refusal below names the total so an unusable boundary layer
                # is impossible to miss.
                unresolved_region += 1
                continue
            out.append(PoolEntry(
                crop_id=crop_id(prod.id, cell),
                source_id=src.id, product_id=prod.id, route_id=route.id,
                tile_id=tile.tile_id, block=src.block, provider=provider,
                survey_id=survey_id_for(prod.id, admin_region, tile.acquired_start),
                admin_region=admin_region, crs=tile.tile_crs, bbox=bbox,
                centroid_lonlat=centroid,
                spatial_cell_id=spatial_cell_id_for(tile.tile_crs, cx, cy),
                split_block_id=split_block_id_for(tile.tile_crs, cx, cy),
                native_gsd_m=tile.native_gsd_m, delivered_gsd_m=route.delivered_gsd_m,
                acquired_start=tile.acquired_start, acquired_end=tile.acquired_end,
                acquired_precision=tile.acquired_precision,
                licence_ref=prod.licence, route_rendered=route.rendered,
                geometry=prod.geometry, declared_bands=tuple(prod.bands),
                href=tile.href, tile=tile))
    if no_cell_tiles:
        refusals.append(PoolRefusal(
            src.id, prod.id,
            f"no_crop_cells: {no_cell_tiles} of {projected_tiles} projected tile(s) "
            f"contain no whole {int(CROP_SIZE_M)} m crop cell; a tile smaller than "
            f"the crop lattice can never yield a crop, and without this refusal the "
            f"product would be absent from the pool with nothing recorded"))
    if unresolved_region:
        refusals.append(PoolRefusal(
            src.id, prod.id,
            f"admin_region_unresolved: {unresolved_region} crop(s) had no "
            f"sub-national administrative unit; a country-level value would cap "
            f"this block at 20% of its target (design §7.2), so they are refused"))
    return out


def build_pool(*, registry: Registry, probe_store, tiles_by_product,
               targets: Mapping[str, int], seed: int,
               caps: PoolCaps = DEFAULT_POOL_CAPS,
               boundaries=None,
               uses: Sequence[str] = DEFAULT_USES) -> PoolResult:
    """Enumerate candidate crops, deterministically, under the pool caps.

    `tiles_by_product` maps `(source_id, product_id)` to the discovered
    `SourceTile`s for that product. Discovery is the caller's job: it is the
    only part that touches the network, and keeping it out of here is what
    lets the pool be tested offline and replayed byte-for-byte from a stored
    tile list.

    `boundaries` is a `corpus.attribution.CentroidRegion` over first-level
    sub-national admin polygons. Six of the nine Wave A sources carry no
    region field at all, so without it every one of their crops is refused -
    which is the intended behaviour, not a crash, because the alternative is
    a country-level `admin_region` that caps a single-country block at 20%
    of its own target.
    """
    assert_unique_product_ids(registry)
    refusals: list[PoolRefusal] = []
    candidates: list[PoolEntry] = []

    for src in registry.sources:
        for prod in src.products:
            verdict = release_ready(registry, src, prod, probe_store, uses)
            if not verdict.ok:
                refusals.append(PoolRefusal(
                    src.id, prod.id, "not_release_ready: " + "; ".join(verdict.reasons)))
                continue
            routes = selectable_routes(registry, src, prod, probe_store, uses)
            if not routes:
                refusals.append(PoolRefusal(src.id, prod.id, "no_selectable_route"))
                continue
            tiles = list(tiles_by_product.get((src.id, prod.id), ()))
            if not tiles:
                refusals.append(PoolRefusal(src.id, prod.id, "no_tiles_discovered"))
                continue
            candidates.extend(_candidates_for_product(
                src, prod, routes[0], tiles, refusals, boundaries))

    candidates.sort(key=lambda e: (_order_key(seed, e.crop_id), e.crop_id))

    accepted: list[PoolEntry] = []
    per_block: dict[str, int] = {b: 0 for b in targets}
    by_provider: dict[tuple[str, str], int] = {}
    by_survey: dict[tuple[str, str], int] = {}
    by_region: dict[tuple[str, str], int] = {}
    by_tile: dict[tuple[str, str, str], int] = {}
    by_cell: dict[tuple[str, str], int] = {}
    cap_binds: dict[str, int] = {"provider": 0, "survey": 0, "admin_region": 0,
                                 "source_tile": 0, "spatial_cell": 0}

    for e in candidates:
        target = targets.get(e.block)
        if target is None or per_block[e.block] >= target:
            continue
        # A source tile is identified by (source, product, tile id), not by
        # tile id alone: tile-id namespaces are per product, and several
        # sources share a block, so keying on the block would make two
        # unrelated tiles that happen to share a name share one 4-crop budget.
        tile_key = (e.source_id, e.product_id, e.tile_id)
        if by_tile.get(tile_key, 0) >= caps.source_tile_max:
            cap_binds["source_tile"] += 1
            continue
        if by_cell.get((e.block, e.spatial_cell_id), 0) >= caps.spatial_cell_cap(e.block):
            cap_binds["spatial_cell"] += 1
            continue
        if (e.block not in caps.provider_exempt_blocks
                and by_provider.get((e.block, e.provider), 0)
                >= math.floor(caps.provider_fraction * target)):
            cap_binds["provider"] += 1
            continue
        if (by_survey.get((e.block, e.survey_id), 0)
                >= math.floor(caps.survey_fraction * target)):
            cap_binds["survey"] += 1
            continue
        if (by_region.get((e.block, e.admin_region), 0)
                >= math.floor(caps.admin_region_fraction * target)):
            cap_binds["admin_region"] += 1
            continue

        accepted.append(e)
        per_block[e.block] += 1
        by_tile[tile_key] = by_tile.get(tile_key, 0) + 1
        for book, key in ((by_provider, e.provider), (by_survey, e.survey_id),
                          (by_region, e.admin_region), (by_cell, e.spatial_cell_id)):
            book[(e.block, key)] = book.get((e.block, key), 0) + 1

    shortfalls = {b: t - per_block.get(b, 0) for b, t in targets.items()
                  if t - per_block.get(b, 0) > 0}
    return PoolResult(entries=tuple(accepted), refusals=tuple(refusals),
                      cap_binds=cap_binds, shortfalls=shortfalls)
