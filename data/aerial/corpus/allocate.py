"""The deterministic stratified allocator (design D6, §7.1, §7.2).

Selection is ONE constrained allocation over a labelled candidate pool, not a
pipeline of filters (design §1). Everything upstream produces candidates with
labels; this module decides what ships, and says exactly what it could not do.

Design §7.1: block shares are enforced WITHIN each scene family, so the quota
cell target is the exact product

    target[block][family] = 50_000 * block_share[block] * family_share[family]

Apportionment is two-level - blocks first, then families inside each block -
so both marginals are exact by construction rather than by arithmetic luck,
and the 40 cells sum to exactly 50,000.

Shares are `Fraction`s, not floats: 0.35 * 0.07 * 50000 is 1224.9999999999998
in binary floating point, and a quota table that sums to 49,999 because of
that is a bug nobody would find.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from fractions import Fraction
from types import MappingProxyType
from typing import Mapping

from data.aerial.corpus.proximity import SpatialIndex

BLOCKS = ("si_neighbours", "eu_rest", "naip", "southern")
BLOCK_SHARES: Mapping[str, Fraction] = MappingProxyType({
    "si_neighbours": Fraction(20, 100),
    "eu_rest": Fraction(30, 100),
    "naip": Fraction(35, 100),
    "southern": Fraction(15, 100),
})
PILOT_TOTAL = 50_000


def largest_remainder(total: int, weights: Mapping[str, Fraction]) -> dict[str, int]:
    """Apportion `total` across `weights` so the parts sum to exactly `total`.
    Ties on the remainder break on the key, so the result is deterministic."""
    if total < 0:
        raise ValueError("total must not be negative")
    denom = sum(Fraction(w) for w in weights.values())
    if denom <= 0:
        raise ValueError("weights must sum to a positive value")
    ideal = {k: Fraction(total) * Fraction(w) / denom for k, w in weights.items()}
    out = {k: int(v) for k, v in ideal.items()}
    remaining = total - sum(out.values())
    order = sorted(weights, key=lambda k: (-(ideal[k] - out[k]), str(k)))
    for k in order[:remaining]:
        out[k] += 1
    return out


@dataclass(frozen=True)
class QuotaCell:
    block: str
    family: str
    target: int

    @property
    def key(self) -> tuple[str, str]:
        return (self.block, self.family)


def quota_table(total: int, family_shares: Mapping[str, Fraction]
                ) -> tuple[QuotaCell, ...]:
    per_block = largest_remainder(total, dict(BLOCK_SHARES))
    cells: list[QuotaCell] = []
    for block in BLOCKS:
        per_family = largest_remainder(per_block[block], dict(family_shares))
        for family in family_shares:
            cells.append(QuotaCell(block, family, per_family[family]))
    return tuple(cells)


# Evaluation order. `blocking_cap` names the FIRST cap that would be violated;
# the fill loop counts rejections per cap, so a cell blocked by two caps shows
# both in aggregate in the shortfall report.
CAP_NAMES = ("provider", "survey", "admin_region", "source_tile",
             "spatial_cell", "min_separation")


@dataclass(frozen=True)
class Caps:
    """Design §7.2. Hard upper bounds, evaluated incrementally.

    Two calibrations must not be silently changed:

    * `si_neighbours` gets 30 crops per 10 km cell, not 12. Parent §3 states
      that block is drawn at "~30% sampling density"; a 12% cap would be
      stricter than the parent spec's own design for the block, which is a
      contradiction, not rigour.
    * The provider cap does NOT apply to `naip` or `southern`. Parent §3
      DEFINES those blocks as single programmes (USDA NAIP; NZ LINZ and
      verified-open southern), so a provider cap makes them infeasible by
      construction. Anti-dominance there is carried by the survey,
      administrative-region, source-tile, spatial-cell and separation caps,
      which the dataset card states explicitly rather than leaving implicit.
    """
    provider_share: Fraction = Fraction(50, 100)
    survey_share: Fraction = Fraction(15, 100)
    admin_region_share: Fraction = Fraction(20, 100)
    per_source_tile: int = 4
    per_spatial_cell_default: int = 12
    per_spatial_cell_by_block: Mapping[str, int] = field(
        default_factory=lambda: MappingProxyType({"si_neighbours": 30}))
    min_separation_m: float = 2_000.0
    provider_cap_exempt_blocks: frozenset = frozenset({"naip", "southern"})

    def spatial_cell_limit(self, block: str) -> int:
        return self.per_spatial_cell_by_block.get(block, self.per_spatial_cell_default)


class CapLedger:
    """Incremental cap state. `blocking_cap` never mutates; `admit` and
    `release` are exact inverses, which the entropy repair (Task 10) relies on
    when it swaps a crop out to try another in."""

    _SHARE_CAPS = ("provider", "survey", "admin_region")

    def __init__(self, caps: Caps, block_targets: Mapping[str, int]) -> None:
        self.caps = caps
        self.block_targets = dict(block_targets)
        self._counts: dict[str, dict] = {
            name: defaultdict(int) for name in
            ("provider", "survey", "admin_region", "source_tile", "spatial_cell")}
        self._sep = SpatialIndex(caps.min_separation_m)

    def limit(self, name: str, block: str) -> int:
        share = {"provider": self.caps.provider_share,
                 "survey": self.caps.survey_share,
                 "admin_region": self.caps.admin_region_share}[name]
        return int(Fraction(share) * self.block_targets.get(block, 0))

    @staticmethod
    def _keys(c) -> dict[str, object]:
        return {"provider": (c.block, c.provider),
                "survey": (c.block, c.survey_id),
                "admin_region": (c.block, c.admin_region),
                "source_tile": c.tile_id,
                "spatial_cell": c.spatial_cell_id}

    def blocking_cap(self, c) -> str | None:
        keys = self._keys(c)
        if c.block not in self.caps.provider_cap_exempt_blocks:
            if self._counts["provider"][keys["provider"]] >= self.limit("provider", c.block):
                return "provider"
        for name in ("survey", "admin_region"):
            if self._counts[name][keys[name]] >= self.limit(name, c.block):
                return name
        if self._counts["source_tile"][keys["source_tile"]] >= self.caps.per_source_tile:
            return "source_tile"
        if (self._counts["spatial_cell"][keys["spatial_cell"]]
                >= self.caps.spatial_cell_limit(c.block)):
            return "spatial_cell"
        lon, lat = c.centroid_lonlat
        if self._sep.any_within(lon, lat, exclude=c.crop_id) is not None:
            return "min_separation"
        return None

    def admit(self, c) -> None:
        blocking = self.blocking_cap(c)
        if blocking is not None:
            raise ValueError(f"{c.crop_id} is blocked by the {blocking} cap")
        for name, key in self._keys(c).items():
            self._counts[name][key] += 1
        lon, lat = c.centroid_lonlat
        self._sep.add(c.crop_id, lon, lat)

    def release(self, c) -> None:
        if c.crop_id not in self._sep:
            raise KeyError(f"{c.crop_id} was never admitted")
        for name, key in self._keys(c).items():
            self._counts[name][key] -= 1
        self._sep.remove(c.crop_id)

    def count(self, name: str, key) -> int:
        return self._counts[name][key]
