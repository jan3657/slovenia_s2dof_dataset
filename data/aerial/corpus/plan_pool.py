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

A crop cell is admissible when the tiles of one product COVER it, not when one
tile contains it. swisstopo publishes 1 km items against the 1024 m cell, so
under containment its 41,291 km2 could never yield a single crop. Assembly is
per CRS (nothing reprojects, design D1), capped at `MAX_TILES_PER_CROP` with
every cell over the cap refused and counted, and every contributing tile is
charged against the §7.2 source-tile cap.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import os
import tempfile
from dataclasses import dataclass, field
from datetime import date
from fractions import Fraction
from pathlib import Path
from typing import Mapping, Sequence

from pyproj import CRS
from rasterio.warp import transform_bounds

from data.aerial.acquisition import merge_acquisition
from data.aerial.corpus.attribution import (
    AdminRegionUnresolvedError, UnknownProviderError, admin_region_for,
    provider_for, survey_id_for,
)
from data.aerial.corpus.lattice import (
    CROP_SIZE_M, MAX_TILES_PER_CROP, cell_bbox, cell_centre, crop_cells_covered,
    crop_id, spatial_cell_id_for, split_block_id_for,
)
from data.aerial.gate import DEFAULT_USES, release_ready, selectable_routes
from data.aerial.sources.schema import Registry
from data.aerial.types import SourceTile

PILOT_CROPS = 50_000
PILOT_BLOCK_SHARES: dict[str, float] = {
    "si_neighbours": 0.20, "eu_rest": 0.30, "naip": 0.35, "southern": 0.15}
POOL_OVERBUILD = 1.7

# Spec D1: the five built families merge into one quota unit. No cheap global
# layer distinguishes suburban from industrial from transport - WorldCover has
# one built class, and SMOD's gradient separates density, not function. Every
# crop still carries its ten-family RemoteCLIP label; only the QUOTA changes.
QUOTA_FAMILY_SHARES: dict[str, Fraction] = {
    "built": Fraction(36, 100),          # was suburban 12 + dense_urban 8
                                         #   + industrial 7 + transport 5
                                         #   + construction 4
    "agriculture": Fraction(22, 100),
    "forest": Fraction(18, 100),
    "rural_village": Fraction(15, 100),
    "water": Fraction(5, 100),
    "mountain": Fraction(4, 100),
}

# The bridge between the two vocabularies, and the ONLY one. A crop is
# LABELLED with one of the ten scene families (`SceneLabel.primary_family`,
# from RemoteCLIP under the WorldCover admissible set); it is COUNTED against
# one of the six quota units above. Those are different questions, so they are
# different fields - but the allocator has to group the pool by the unit it is
# filling, and without this table it groups by the label and the `built` cell
# matches nothing at all.
#
# It lives beside `QUOTA_FAMILY_SHARES` so the two cannot drift: every value
# here is a key there, and `assert_quota_units_agree` says so at import time.
# Do not inline "the five built families" at a call site - that is how a
# fourth copy of a constant gets born.
QUOTA_UNIT_OF: dict[str, str] = {
    "suburban": "built",
    "dense_urban": "built",
    "industrial": "built",
    "transport": "built",
    "construction": "built",
    "agriculture": "agriculture",
    "forest": "forest",
    "rural_village": "rural_village",
    "water": "water",
    "mountain": "mountain",
}


class UnknownSceneFamilyError(ValueError):
    """A scene family with no quota unit. Raised, never defaulted: a family
    quietly swept into a bucket - or dropped - would show up as a deficit in
    some cell, and a deficit is indistinguishable from ordinary scarcity.

    A ValueError rather than a KeyError on purpose - a stray `except KeyError`
    around a dict lookup must not be able to swallow it."""


def quota_unit_of(family: str) -> str:
    """The quota unit a ten-family scene label is counted against.

    `family_disputed` is NOT a key: a disputed crop carries
    `primary_family=None` and `allocate.eligibility` excludes it before any
    grouping happens, so it never reaches here. If that order ever changes
    this raises rather than inventing a unit for it."""
    try:
        return QUOTA_UNIT_OF[family]
    except KeyError:
        raise UnknownSceneFamilyError(
            f"scene family {family!r} has no quota unit; add it to "
            f"QUOTA_UNIT_OF in data/aerial/corpus/plan_pool.py (known "
            f"families: {', '.join(sorted(QUOTA_UNIT_OF))})") from None


class NotAQuotaUnitError(ValueError):
    """A quota cell keyed on something the pool is never grouped under. It can
    only ever report a 100% deficit, which reads exactly like scarcity - the
    mirror of the bug `QUOTA_UNIT_OF` exists to close."""


def assert_quota_units(families) -> None:
    """Every quota cell must name a quota UNIT. `quota_table(n, table.shares)`
    still happily builds a ten-family table, and a `suburban` cell allocated
    against a unit-grouped pool matches nothing at all."""
    stray = sorted(set(families) - set(QUOTA_UNIT_OF.values()))
    if stray:
        detail = ", ".join(
            f"{f!r} (a scene family; its quota unit is {QUOTA_UNIT_OF[f]!r})"
            if f in QUOTA_UNIT_OF else repr(f) for f in stray)
        raise NotAQuotaUnitError(
            f"quota cells name {detail}, which is not a quota unit; the pool "
            f"is grouped by unit, so such a cell can never be filled. Build "
            f"the table from QUOTA_FAMILY_SHARES "
            f"({', '.join(sorted(QUOTA_FAMILY_SHARES))}).")


def assert_quota_units_agree() -> None:
    """The two tables are one design decision written twice; a unit in one and
    not the other is a starved quota cell or an unreachable share."""
    units, shares = set(QUOTA_UNIT_OF.values()), set(QUOTA_FAMILY_SHARES)
    if units != shares:
        raise ValueError(
            f"QUOTA_UNIT_OF maps to {sorted(units)} but QUOTA_FAMILY_SHARES "
            f"declares {sorted(shares)}")


assert_quota_units_agree()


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

#: The five §7.2 caps expressible over a `PoolEntry`, in the order they are
#: evaluated. The order decides only which cap is NAMED for a crop that
#: violates two at once; either way the crop is rejected. (The 2 km minimum
#: separation is the sixth §7.2 cap and is deliberately not here - see the
#: module header: it constrains SELECTION, and applying it to a pool would
#: delete the alternates the allocator needs.)
POOL_CAP_NAMES: tuple[str, ...] = ("source_tile", "spatial_cell", "provider",
                                   "survey", "admin_region")


class PoolCapLedger:
    """Incremental §7.2 cap state over `PoolEntry`, evaluated as crops arrive.

    Shared by `build_pool` and `discover_pool.discover_pool` so the two
    enumeration paths cannot drift into two different readings of §7.2. It is
    deliberately NOT `allocate.CapLedger`: that one keys the source-tile cap on
    the bare tile id, carries the 2 km separation index this stage must not
    apply, and reads an `allocate.Caps` whose shares are `Fraction`s. Both are
    right for selection and wrong for pool construction, so they stay apart
    and this one holds what the pool stage means.

    `enforced` names the caps this ledger evaluates. It is not a dial for
    loosening the corpus - it exists because at DISCOVERY time one cap,
    `source_tile`, is computed over identity that does not exist yet. A cap
    left out of `enforced` is absent from `binds` entirely rather than sitting
    there at 0, because a 0 reads as "enforced, never bound" and that silence
    is the whole failure mode this parameter exists to break. `deferred` names
    what was left out, so a caller can say so in its report.

    Counts are kept for every cap including the deferred ones, so `count` can
    be used to SHOW that a deferred cap could not have bound.
    """

    _SHARES = ("provider", "survey", "admin_region")

    def __init__(self, caps: PoolCaps, block_targets: Mapping[str, int], *,
                 enforced: Sequence[str] = POOL_CAP_NAMES) -> None:
        unknown = sorted(set(enforced) - set(POOL_CAP_NAMES))
        if unknown:
            raise ValueError(
                f"unknown cap name(s) {unknown}; the caps this stage can "
                f"evaluate are {list(POOL_CAP_NAMES)}")
        self.caps = caps
        self.block_targets = dict(block_targets)
        chosen = set(enforced)
        self.enforced = tuple(n for n in POOL_CAP_NAMES if n in chosen)
        self.deferred = tuple(n for n in POOL_CAP_NAMES if n not in chosen)
        self.binds: dict[str, int] = {name: 0 for name in self.enforced}
        self._counts: dict[str, dict] = {name: {} for name in POOL_CAP_NAMES}

    def limit(self, name: str, block: str) -> int:
        if name in self._SHARES:
            fraction = {"provider": self.caps.provider_fraction,
                        "survey": self.caps.survey_fraction,
                        "admin_region": self.caps.admin_region_fraction}[name]
            return int(math.floor(fraction * self.block_targets.get(block, 0)))
        if name == "source_tile":
            return self.caps.source_tile_max
        return self.caps.spatial_cell_cap(block)

    @staticmethod
    def _keys(e: PoolEntry) -> dict[str, list]:
        """The counter keys one crop charges, per cap.

        A source tile is identified by (source, product, tile id), not by tile
        id alone: tile-id namespaces are per product, and several sources share
        a block, so keying on the block would make two unrelated tiles that
        happen to share a name share one 4-crop budget.

        EVERY contributing tile is charged, not just the primary one: a
        mosaicked crop is carried by all of its tiles, and charging only the
        largest would let a tile appear in unlimited crops as long as it was
        never the biggest contributor to any of them - which is exactly the
        dominance §7.2 caps exist to prevent. Hence a list per cap.
        """
        return {
            "source_tile": [(e.source_id, e.product_id, t.tile_id)
                            for t in e.tiles],
            "spatial_cell": [(e.block, e.spatial_cell_id)],
            "provider": [(e.block, e.provider)],
            "survey": [(e.block, e.survey_id)],
            "admin_region": [(e.block, e.admin_region)],
        }

    def blocking_cap(self, e: PoolEntry) -> str | None:
        """The first enforced cap this crop would violate, or None. Pure."""
        keys = self._keys(e)
        for name in self.enforced:
            if name == "provider" and e.block in self.caps.provider_exempt_blocks:
                continue
            limit = self.limit(name, e.block)
            counts = self._counts[name]
            if any(counts.get(k, 0) >= limit for k in keys[name]):
                return name
        return None

    def admit(self, e: PoolEntry) -> None:
        for name, keys in self._keys(e).items():
            counts = self._counts[name]
            for key in keys:
                counts[key] = counts.get(key, 0) + 1

    def reject(self, name: str) -> None:
        """Record that one crop was turned away by `name`."""
        self.binds[name] += 1

    def count(self, name: str, key) -> int:
        return self._counts[name].get(key, 0)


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
    # Every OTHER tile the crop is assembled from, ordered by the ground each
    # supplies. Empty for the ordinary case of a tile larger than the crop
    # cell; non-empty wherever the product's tiles are smaller than 1024 m
    # (swisstopo publishes 1 km items), which is the only way that ground is
    # reachable at all. `tile` is the largest contributor, never "the first
    # one found".
    extra_tiles: tuple[SourceTile, ...] = ()

    @property
    def tiles(self) -> tuple[SourceTile, ...]:
        """Every source tile this crop is cut from, largest contributor first."""
        return (self.tile,) + tuple(self.extra_tiles)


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

    projected: list = []
    for tile in tiles:
        if not CRS.from_user_input(tile.tile_crs).is_projected:
            refusals.append(PoolRefusal(src.id, prod.id, "tile_crs_not_projected"))
            continue
        projected.append(tile)

    unresolved_region = 0
    contributing: set[str] = set()
    over_cap: list[tuple] = []
    # Grouped by CRS, because a cell is only assembled from tiles that share
    # one: several products span more than one UTM zone (NAIP, PNOA), and
    # nothing here reprojects (design D1). Sorted by tile id so the pool does
    # not depend on the order discovery happened to return.
    by_crs: dict[str, list] = {}
    for tile in projected:
        by_crs.setdefault(tile.tile_crs, []).append(tile)

    for crs, group in sorted(by_crs.items()):
        group = sorted(group, key=lambda t: t.tile_id)
        covers, refused = crop_cells_covered(crs, [t.bbox for t in group])
        over_cap.extend(refused)
        for cover in covers:
            cell = cover.cell
            cell_tiles = tuple(group[i] for i in cover.tile_indices)
            contributing.update(t.tile_id for t in cell_tiles)
            primary = cell_tiles[0]
            bbox = cell_bbox(cell)
            cx, cy = cell_centre(cell)
            lon_min, lat_min, lon_max, lat_max = transform_bounds(
                crs, "EPSG:4326", *bbox)
            centroid = ((lon_min + lon_max) / 2.0, (lat_min + lat_max) / 2.0)
            try:
                admin_region = admin_region_for(src.id, primary, centroid,
                                                country=country,
                                                boundaries=boundaries)
            except AdminRegionUnresolvedError:
                # A country-level fallback would cap the whole block at 20%
                # (design §7.2). Drop the crop and count it instead; the
                # refusal below names the total so an unusable boundary layer
                # is impossible to miss.
                unresolved_region += 1
                continue
            start, end, precision = merge_acquisition(
                [(t.acquired_start, t.acquired_end, t.acquired_precision)
                 for t in cell_tiles])
            out.append(PoolEntry(
                crop_id=crop_id(prod.id, cell),
                source_id=src.id, product_id=prod.id, route_id=route.id,
                # One tile id, because the shipped table has one column for it:
                # it names the tile that supplies MOST of the crop, and
                # `tiles`/`extra_tiles` carries the rest for the re-fetch record.
                tile_id=primary.tile_id, block=src.block, provider=provider,
                survey_id=survey_id_for(prod.id, admin_region, start),
                admin_region=admin_region, crs=crs, bbox=bbox,
                centroid_lonlat=centroid,
                spatial_cell_id=spatial_cell_id_for(crs, cx, cy),
                split_block_id=split_block_id_for(crs, cx, cy),
                # The COARSEST contributing tile: a crop is only as detailed as
                # its worst part, and claiming the finest would let a crop half
                # made of 1.0 m imagery advertise 0.1 m.
                native_gsd_m=max(t.native_gsd_m for t in cell_tiles),
                delivered_gsd_m=route.delivered_gsd_m,
                acquired_start=start, acquired_end=end,
                acquired_precision=precision,
                licence_ref=prod.licence, route_rendered=route.rendered,
                geometry=prod.geometry, declared_bands=tuple(prod.bands),
                href=primary.href, tile=primary, extra_tiles=cell_tiles[1:]))

    no_cell_tiles = len(projected) - len(contributing)
    if no_cell_tiles:
        # Without this the product could be absent from the pool SILENTLY: a
        # selectable route, tiles discovered, no refusal raised, nothing in the
        # pool. Measured 2026-07-30, that is what ch_swisstopo did - its items
        # are 1 km squares against a 1024 m crop cell. Assembling neighbouring
        # tiles fixes that where the neighbours exist; where they do not (a
        # survey edge, an outlying sheet, a strip narrower than the cell) the
        # ground is genuinely unreachable and must still be counted.
        refusals.append(PoolRefusal(
            src.id, prod.id,
            f"no_crop_cells: {no_cell_tiles} of {len(projected)} projected tile(s) "
            f"contribute to no whole {int(CROP_SIZE_M)} m crop cell, alone or "
            f"assembled with their neighbours; without this refusal the product "
            f"would be absent from the pool with nothing recorded"))
    if over_cap:
        refusals.append(PoolRefusal(
            src.id, prod.id,
            f"too_many_source_tiles: {len(over_cap)} covered crop cell(s) need up "
            f"to {max(n for _, n in over_cap)} source tiles, over the cap of "
            f"{MAX_TILES_PER_CROP}; they are refused whole rather than assembled "
            f"from part of their tiles, which would ship a crop with a hole in it"))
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
    # Every cap this stage can express is enforced here: unlike discovery,
    # which works from ground geometry, `build_pool` is handed the real
    # `SourceTile`s, so `source_tile` has an identity to count.
    ledger = PoolCapLedger(caps, targets)

    for e in candidates:
        target = targets.get(e.block)
        if target is None or per_block[e.block] >= target:
            continue
        blocking = ledger.blocking_cap(e)
        if blocking is not None:
            ledger.reject(blocking)
            continue

        ledger.admit(e)
        accepted.append(e)
        per_block[e.block] += 1

    shortfalls = {b: t - per_block.get(b, 0) for b, t in targets.items()
                  if t - per_block.get(b, 0) > 0}
    return PoolResult(entries=tuple(accepted), refusals=tuple(refusals),
                      cap_binds=dict(ledger.binds), shortfalls=shortfalls)


# ── carrying a built pool to another machine ─────────────────────────────────
#
# The pool is derived from `tiles_by_product`, which is discovery output, which
# is a network call. A run split across two machines - the one that can reach
# the endpoints, and the one with the GPUs - therefore CANNOT re-derive the
# pool on the second machine: discovery there is a second, different network
# call, and it may legitimately answer differently (a STAC catalogue changes, a
# WMS advertises a new vintage, a static manifest is re-cut). A rebuilt pool
# would ask for crops the fetch never fetched and silently drop others.
#
# So a built pool is written down, whole - entries AND the refusals, cap binds
# and shortfalls, because those are facts about pool construction that only the
# machine which built it can know, and `ingest_report.json` reports them on
# both sides of the split.
#
# JSON, for the same reason the crop sidecars and the ingest report are JSON:
# it is inspectable with no tooling, and `PoolEntry`/`SourceTile` are already
# flat, frozen dataclasses of scalars, tuples and dates. Floats round-trip
# exactly (`repr` is what `json` emits), which is what lets a resumed run be
# byte-identical to the run it resumes rather than merely equivalent.
# Written COMPACTLY, unlike the report: a 250k-crop pool is ~150 MB compact and
# twice that indented, and this is a transport record between two machines, not
# a document anybody reads end to end - `python -m json.tool` reflows it.
def _date_str(value: date | None) -> str | None:
    return value.isoformat() if value else None


def _date_or_none(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def _tile_to_json(tile: SourceTile) -> dict:
    d = {f.name: getattr(tile, f.name) for f in dataclasses.fields(tile)}
    d["bbox"] = list(tile.bbox)
    d["acquired_start"] = _date_str(tile.acquired_start)
    d["acquired_end"] = _date_str(tile.acquired_end)
    return d


def _tile_from_json(d: dict) -> SourceTile:
    return SourceTile(**{**d, "bbox": tuple(d["bbox"]),
                         "acquired_start": _date_or_none(d["acquired_start"]),
                         "acquired_end": _date_or_none(d["acquired_end"])})


def _entry_to_json(entry: PoolEntry) -> dict:
    d = {f.name: getattr(entry, f.name) for f in dataclasses.fields(entry)}
    d["bbox"] = list(entry.bbox)
    d["centroid_lonlat"] = list(entry.centroid_lonlat)
    d["declared_bands"] = list(entry.declared_bands)
    d["acquired_start"] = _date_str(entry.acquired_start)
    d["acquired_end"] = _date_str(entry.acquired_end)
    d["tile"] = _tile_to_json(entry.tile)
    d["extra_tiles"] = [_tile_to_json(t) for t in entry.extra_tiles]
    return d


def _entry_from_json(d: dict) -> PoolEntry:
    return PoolEntry(**{**d,
                        "bbox": tuple(d["bbox"]),
                        "centroid_lonlat": tuple(d["centroid_lonlat"]),
                        "declared_bands": tuple(d["declared_bands"]),
                        "acquired_start": _date_or_none(d["acquired_start"]),
                        "acquired_end": _date_or_none(d["acquired_end"]),
                        "tile": _tile_from_json(d["tile"]),
                        "extra_tiles": tuple(_tile_from_json(t)
                                             for t in d["extra_tiles"])})


def _pool_to_json(result: PoolResult) -> dict:
    return {"entries": [_entry_to_json(e) for e in result.entries],
            "refusals": [dataclasses.asdict(r) for r in result.refusals],
            "cap_binds": dict(result.cap_binds),
            "shortfalls": dict(result.shortfalls)}


def _pool_from_json(payload: Mapping) -> PoolResult:
    return PoolResult(
        entries=tuple(_entry_from_json(d) for d in payload["entries"]),
        refusals=tuple(PoolRefusal(**r) for r in payload["refusals"]),
        cap_binds=dict(payload["cap_binds"]),
        shortfalls=dict(payload["shortfalls"]))


def write_pool(result: PoolResult, path: Path, *, stamp: Mapping | None = None) -> Path:
    """Persist a built pool. Atomic, like every other artefact this pipeline
    writes: a run killed mid-write must leave the previous pool intact rather
    than a truncated one that the resuming machine would fail to parse.

    `stamp` records the build profile the pool was DISCOVERED under. It rides
    with the pool because a pool is the record of which crops passed which
    gate: resuming a privately-gated pool as a release build would package
    crops that never passed a redistribution gate at any point.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = _pool_to_json(result)
    if stamp is not None:
        payload["build"] = dict(stamp)
    # A UNIQUE temp name, not `path + ".tmp"`. Two writers sharing one temp
    # name do not merely interleave: the first `replace` moves the file out
    # from under the second, whose own `replace` then fails with
    # FileNotFoundError. That is a live hazard now that lanes run concurrently
    # over one output root - `fetch._atomic_write` already uses `mkstemp` for
    # the same reason, and this was the one artefact that did not.
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent),
                                    prefix=path.name + ".", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(json.dumps(payload, sort_keys=True,
                                    separators=(",", ":")) + "\n")
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return path


def read_pool_stamp(path: Path) -> dict | None:
    """The build stamp a pool was written with, or None if it predates them.

    Deliberately separate from `read_pool`: the stamp is about the RUN that
    produced the pool, not about its contents, and keeping it off `PoolResult`
    means nothing that constructs a pool in a test has to know about it.
    """
    payload = json.loads(Path(path).read_text())
    got = payload.get("build")
    return dict(got) if got else None


def read_pool(path: Path) -> PoolResult:
    return _pool_from_json(json.loads(Path(path).read_text()))
