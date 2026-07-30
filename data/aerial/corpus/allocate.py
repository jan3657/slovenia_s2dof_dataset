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

from dataclasses import dataclass
from fractions import Fraction
from types import MappingProxyType
from typing import Mapping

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
