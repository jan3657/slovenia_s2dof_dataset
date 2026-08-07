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

A quota cell's `family` is a QUOTA UNIT (spec D1's six), while a crop's
`SceneLabel.primary_family` is one of the ten RemoteCLIP scene families. The
allocator groups the pool through `plan_pool.quota_unit_of`, which is the one
bridge between the two vocabularies. Only the grouping changes: every crop
keeps its ten-family label, in the parquet and in `ccr_v1`.
"""
from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from fractions import Fraction
from types import MappingProxyType
from typing import Mapping, Sequence

from data.aerial.corpus.plan_pool import assert_quota_units, quota_unit_of
from data.aerial.corpus.proximity import SpatialIndex

BLOCKS = ("si_neighbours", "eu_rest", "naip", "southern")
BLOCK_SHARES: Mapping[str, Fraction] = MappingProxyType({
    "si_neighbours": Fraction(20, 100),
    "eu_rest": Fraction(30, 100),
    "naip": Fraction(35, 100),
    "southern": Fraction(15, 100),
})
PILOT_TOTAL = 50_000

# The entropy repair is O(outs x ins) cap evaluations per cell with rollback
# churn, so scarce transition supply is its worst case. Measured at quarter
# scale: fill costs 0.8 s regardless, repair costs 0.0 / 22.2 / 27.3 s as
# supply falls 35% / 25% / 18%, and worse than linearly at full scale (18%
# supply had not finished at 13 minutes). An unbounded repair yields no corpus
# at all, which is worse than a reported residual - so the search is bounded,
# deterministically, and says when the bound bound. 40 attempts per selected
# crop is ~30x the swap count any converging run needed in measurement.
DEFAULT_MAX_REPAIR_ATTEMPTS_PER_CROP = 40

# Parent §7: >=30% of crops above the land-cover entropy threshold. The
# threshold itself is label_cover.TRANSITION_ENTROPY_BITS.
MIN_TRANSITION_FRACTION = Fraction(30, 100)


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


# --- G1-c: the NAIP cap read against the REALIZED total (V2.3 §4.8) ---------
#
# `quota_table` computes targets as shares of the NOMINAL `--limit`, which is
# G1-a: with today's supply (9,869 non-NAIP crops against a 50k limit) the
# within-block reapportionment leaves NAIP at 63.9% of what actually ships,
# and the 35% figure describes a corpus that was never built. G1-c, the
# ratified default, reads the cap against the realized total instead: fill
# every non-NAIP block from its available supply, then let NAIP fill only up
# to 35% of the total that fill implies - the two-pass fixed point
# total ~= non_naip_filled / 0.65. `cap_mode="nominal"` is byte-identical to
# the code before this existed; nothing changes unless "realized" is asked
# for explicitly.
CAP_MODES = ("nominal", "realized")
NAIP_CAPPED_BLOCK = "naip"
# Southern is best-effort (V2.3 §4.8): its per-block target stays at its full
# renormalized demand so its shortfall is REPORTED through the ordinary
# deficit machinery, while its missing supply is reapportioned to the other
# non-NAIP blocks rather than shrinking the corpus - recorded, never
# hostage-taking.
BEST_EFFORT_BLOCKS = frozenset({"southern"})


@dataclass(frozen=True)
class RealizedTargets:
    """The G1-c two-pass fill over per-block supply, as block targets.

    `demands` are the renormalized non-NAIP shares of the non-NAIP portion of
    the limit; `fills` are those demands clamped to supply, with any shortfall
    reapportioned within the non-NAIP blocks, plus the resulting NAIP ceiling;
    `targets` are what the fill machinery is then run to - equal to `fills`
    except for best-effort blocks, which keep their demand so the deficit
    surfaces in the block and cell reports.
    """
    targets: Mapping[str, int]
    demands: Mapping[str, int]
    fills: Mapping[str, int]
    non_naip_filled: int
    projected_total: int


def realized_block_targets(limit: int, supply: Mapping[str, int]
                           ) -> RealizedTargets:
    """G1-c block targets from realized supply (V2.3 §4.8, ratified default).

    Two passes. First every non-NAIP block fills with min(its supply, its
    renormalized demand), a shortfall reapportioned to non-NAIP blocks that
    still have supply - so the fixed point is min(non-NAIP supply, 65% of the
    limit), distributed by the block shares. Then NAIP fills up to
    `0.35 x total_filled`, which via the two-pass formula is
    `non_naip_filled x 35/65` (floored, so the cap is an upper bound even
    after rounding), still under `limit` as a global ceiling.

    At today's measured supply {naip 38,473, si 5,214, eu 4,148, southern 507}
    this lands at 15,183 total with NAIP 5,314; at the post-A2 projection it
    is 50,000 limit-capped - the §4.8 options-table numbers, pinned by the
    regression tests.
    """
    if limit <= 0:
        raise ValueError("limit must be positive")
    nominal = largest_remainder(limit, dict(BLOCK_SHARES))
    non_naip = [b for b in BLOCKS if b != NAIP_CAPPED_BLOCK]
    demand_total = limit - nominal[NAIP_CAPPED_BLOCK]
    demands = largest_remainder(demand_total,
                                {b: BLOCK_SHARES[b] for b in non_naip})
    fills = {b: min(int(supply.get(b, 0)), demands[b]) for b in non_naip}
    deficit = demand_total - sum(fills.values())
    while deficit > 0:
        spare = {b: int(supply.get(b, 0)) - fills[b] for b in non_naip}
        absorbers = [b for b in non_naip if spare[b] > 0]
        if not absorbers:
            break
        extra = largest_remainder(deficit,
                                  {b: BLOCK_SHARES[b] for b in absorbers})
        for b in absorbers:
            got = min(spare[b], extra[b])
            fills[b] += got
            deficit -= got
        # Progress is guaranteed: largest_remainder hands out the WHOLE
        # deficit, so some absorber with spare receives at least one.

    non_naip_filled = sum(fills.values())
    share = BLOCK_SHARES[NAIP_CAPPED_BLOCK]
    ceiling = int(share / (1 - share) * non_naip_filled)
    naip = max(0, min(int(supply.get(NAIP_CAPPED_BLOCK, 0)), ceiling,
                      limit - non_naip_filled))
    targets = {b: (max(demands[b], fills[b]) if b in BEST_EFFORT_BLOCKS
                   else fills[b])
               for b in non_naip}
    targets[NAIP_CAPPED_BLOCK] = naip
    fills = {**fills, NAIP_CAPPED_BLOCK: naip}
    return RealizedTargets(targets=targets, demands=dict(demands),
                           fills=fills, non_naip_filled=non_naip_filled,
                           projected_total=non_naip_filled + naip)


def realized_quota_table(realized: RealizedTargets,
                         family_shares: Mapping[str, Fraction]
                         ) -> tuple[QuotaCell, ...]:
    """`quota_table`'s second level over G1-c block targets: families inside
    each block by largest remainder, so each block's marginal is exact."""
    cells: list[QuotaCell] = []
    for block in BLOCKS:
        per_family = largest_remainder(realized.targets.get(block, 0),
                                       dict(family_shares))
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


def _tiebreak(seed: str, crop_id: str) -> str:
    return hashlib.blake2b(f"{seed}|{crop_id}".encode(), digest_size=8).hexdigest()


def eligibility(candidates: Sequence, cover: Mapping, scene: Mapping
                ) -> tuple[list, dict[str, str]]:
    """Split the pool into quota-eligible crops and everything else, with a
    reason for every exclusion (design §5 invariant 5)."""
    ok, excluded = [], {}
    for c in candidates:
        if c.qc_status != "pass":
            excluded[c.crop_id] = f"qc:{c.qc_status}"
        elif not c.dedup_survivor:
            excluded[c.crop_id] = "dedup_non_survivor"
        elif c.crop_id not in cover or not cover[c.crop_id].usable:
            excluded[c.crop_id] = "cover_incomplete"
        elif c.crop_id not in scene:
            excluded[c.crop_id] = "scene_unlabelled"
        elif scene[c.crop_id].disputed:
            excluded[c.crop_id] = "family_disputed"
        elif c.block not in BLOCKS:
            excluded[c.crop_id] = f"unknown_block:{c.block}"
        else:
            ok.append(c)
    return ok, excluded


@dataclass(frozen=True)
class CellReport:
    block: str
    family: str
    target: int
    filled: int
    absorbed: int
    deficit: int
    eligible: int
    eligible_exhausted: bool
    rejections: tuple[tuple[str, int], ...]

    @property
    def binding_caps(self) -> tuple[str, ...]:
        return tuple(name for name, _ in self.rejections)


@dataclass(frozen=True)
class BlockReport:
    block: str
    target: int
    filled: int
    deficit: int


@dataclass(frozen=True)
class AllocationResult:
    selected: tuple[str, ...]
    by_cell: Mapping[tuple[str, str], tuple[str, ...]]
    cells: tuple[CellReport, ...]
    blocks: tuple[BlockReport, ...]
    excluded: Mapping[str, str]
    seed: str
    transition_fraction: float
    transition_swaps: int
    transition_repair_exhausted: bool
    caps: Caps
    # Which G1 cap semantics produced the targets, and - in realized mode -
    # the supply-derived projection they came from. Defaulted so a result
    # built before the mode existed reads as what it was: nominal.
    cap_mode: str = "nominal"
    realized: RealizedTargets | None = None

    @property
    def shortfall_cells(self) -> tuple[CellReport, ...]:
        return tuple(c for c in self.cells if c.deficit > 0)


class _Allocation:
    """Mutable fill state. Private: the public surface is `allocate`."""

    def __init__(self, candidates, cover, scene, quotas, family_shares, caps, seed):
        assert_quota_units(q.family for q in quotas)
        self.cover, self.scene, self.quotas = cover, scene, quotas
        self.family_shares, self.caps, self.seed = family_shares, caps, seed
        self.eligible, self.excluded = eligibility(candidates, cover, scene)
        self.by_cell: dict[tuple[str, str], list] = defaultdict(list)
        # Grouped by QUOTA UNIT, not by the ten-family label. A quota cell
        # says `built`; no crop is ever labelled `built` - it is labelled
        # `suburban` or `industrial` - so grouping by the raw label leaves the
        # built cell, 36% of the corpus, matching zero crops and reporting a
        # 100% deficit that reads like ordinary scarcity. The label itself is
        # untouched: it stays on the SceneLabel, in the parquet and in ccr_v1.
        for c in self.eligible:
            unit = quota_unit_of(scene[c.crop_id].primary_family)
            self.by_cell[(c.block, unit)].append(c)
        for pool in self.by_cell.values():
            pool.sort(key=lambda c: (-c.quality_score, _tiebreak(seed, c.crop_id)))
        self.by_id = {c.crop_id: c for c in self.eligible}
        self.block_targets = {b: sum(q.target for q in quotas if q.block == b)
                              for b in BLOCKS}
        self.ledger = CapLedger(caps, self.block_targets)
        self.cursor = {q.key: 0 for q in quotas}
        self.filled = {q.key: 0 for q in quotas}
        self.absorbed = {q.key: 0 for q in quotas}
        self.rejections = {q.key: defaultdict(int) for q in quotas}
        self.selected: dict[str, tuple[str, str]] = {}
        self.members: dict[tuple[str, str], list[str]] = {q.key: [] for q in quotas}

    def fill(self, key, want: int) -> int:
        """Take up to `want` more crops into `key`. The cursor never rewinds:
        during fill the caps are monotone, so a candidate a cap rejected once
        stays rejected."""
        pool = self.by_cell.get(key, [])
        i, taken = self.cursor[key], 0
        while taken < want and i < len(pool):
            c = pool[i]
            i += 1
            blocking = self.ledger.blocking_cap(c)
            if blocking is not None:
                self.rejections[key][blocking] += 1
                continue
            self.ledger.admit(c)
            self.selected[c.crop_id] = key
            self.members[key].append(c.crop_id)
            taken += 1
        self.cursor[key] = i
        return taken

    def _order(self, q):
        """Scarcest cell first: a cell whose supply barely covers its target
        must be served before an abundant one spends the block's shared
        provider, survey and region budget."""
        n = len(self.by_cell.get(q.key, ()))
        if q.target == 0:
            return (1, Fraction(0), q.block, q.family)
        return (0, Fraction(n, q.target), q.block, q.family)

    def run_fill(self) -> None:
        for q in sorted(self.quotas, key=self._order):
            self.filled[q.key] += self.fill(q.key, q.target)

    def run_reapportion(self) -> None:
        """Design D6 step 3: a shortfall is re-apportioned WITHIN the same
        block, so a scene shortfall never silently changes the block shares."""
        for block in BLOCKS:
            cells = [q for q in self.quotas if q.block == block]
            deficit = sum(max(0, q.target - self.filled[q.key]) for q in cells)
            while deficit > 0:
                absorbers = [q for q in cells
                             if self.cursor[q.key] < len(self.by_cell.get(q.key, ()))]
                if not absorbers:
                    break
                extra = largest_remainder(
                    deficit, {f"{q.block}|{q.family}": self.family_shares[q.family]
                              for q in absorbers})
                progress = 0
                for q in absorbers:
                    want = extra[f"{q.block}|{q.family}"]
                    if want <= 0:
                        continue
                    got = self.fill(q.key, want)
                    self.filled[q.key] += got
                    self.absorbed[q.key] += got
                    progress += got
                    deficit -= got
                if progress == 0:
                    break

    def transition_count(self) -> int:
        return sum(1 for cid in self.selected if self.cover[cid].is_transition)

    def run_entropy_repair(self, min_fraction: Fraction,
                           max_attempts: int | None = None) -> int:
        """Design D6: swap low-entropy selected crops for high-entropy
        alternates WITHIN the same quota cell, so no other constraint moves.

        Unlike `fill`, this scans a cell's whole pool: `release` lowers cap
        counts, so a candidate a cap rejected earlier may now be admissible.
        A swap the caps refuse is rolled back exactly - the released crop is
        re-admitted before moving on.

        Bounded: each candidate the caps are asked about costs one attempt.
        Exhausting the budget stops the search and sets
        `transition_repair_exhausted`, so a residual caused by the bound is
        never mistaken for one caused by supply running out.
        """
        total = len(self.selected)
        if total == 0:
            self.repair_exhausted = False
            return 0
        if max_attempts is None:
            max_attempts = DEFAULT_MAX_REPAIR_ATTEMPTS_PER_CROP * total
        attempts = 0
        self.repair_exhausted = False
        need = -(-(min_fraction.numerator * total) // min_fraction.denominator)
        have = self.transition_count()
        swaps = 0
        for key in sorted(self.members):
            if have >= need or attempts >= max_attempts:
                break
            chosen = set(self.members[key])
            outs = sorted((cid for cid in self.members[key]
                           if not self.cover[cid].is_transition),
                          key=lambda cid: (self.by_id[cid].quality_score, cid))
            ins = [c for c in self.by_cell.get(key, [])
                   if c.crop_id not in chosen and self.cover[c.crop_id].is_transition]
            for cid_out in outs:
                if have >= need or not ins or attempts >= max_attempts:
                    break
                c_out = self.by_id[cid_out]
                self.ledger.release(c_out)
                placed = None
                for j, c_in in enumerate(ins):
                    if attempts >= max_attempts:
                        break
                    attempts += 1
                    if self.ledger.blocking_cap(c_in) is None:
                        self.ledger.admit(c_in)
                        placed = j
                        break
                if placed is None:
                    self.ledger.admit(c_out)  # exact rollback
                    continue
                c_in = ins.pop(placed)
                self.members[key][self.members[key].index(cid_out)] = c_in.crop_id
                del self.selected[cid_out]
                self.selected[c_in.crop_id] = key
                have += 1
                swaps += 1
        self.repair_exhausted = attempts >= max_attempts and have < need
        return swaps

    def result(self, swaps: int, *, cap_mode: str = "nominal",
               realized: RealizedTargets | None = None) -> AllocationResult:
        cells = tuple(CellReport(
            block=q.block, family=q.family, target=q.target,
            filled=self.filled[q.key], absorbed=self.absorbed[q.key],
            deficit=max(0, q.target - self.filled[q.key]),
            eligible=len(self.by_cell.get(q.key, ())),
            eligible_exhausted=self.cursor[q.key] >= len(self.by_cell.get(q.key, ())),
            rejections=tuple(sorted((k, v) for k, v in self.rejections[q.key].items()
                                    if v)),
        ) for q in self.quotas)
        blocks = tuple(BlockReport(
            block=b, target=self.block_targets[b],
            filled=sum(self.filled[q.key] for q in self.quotas if q.block == b),
            deficit=max(0, self.block_targets[b]
                        - sum(self.filled[q.key] for q in self.quotas if q.block == b)),
        ) for b in BLOCKS)
        total = len(self.selected)
        return AllocationResult(
            selected=tuple(sorted(self.selected)),
            by_cell={k: tuple(v) for k, v in self.members.items() if v},
            cells=cells, blocks=blocks, excluded=self.excluded, seed=self.seed,
            transition_fraction=(self.transition_count() / total) if total else 0.0,
            transition_swaps=swaps,
            transition_repair_exhausted=getattr(self, "repair_exhausted", False),
            caps=self.caps, cap_mode=cap_mode, realized=realized)


def allocate(candidates: Sequence, *, cover: Mapping, scene: Mapping,
             quotas: Sequence[QuotaCell], family_shares: Mapping[str, Fraction],
             caps: Caps | None = None, seed: str = "pilot-v1",
             min_transition_fraction: Fraction = MIN_TRANSITION_FRACTION,
             max_repair_attempts: int | None = None,
             cap_mode: str = "nominal"
             ) -> AllocationResult:
    """`cap_mode="nominal"` (the default) runs `quotas` exactly as given -
    today's behaviour, G1-a. `cap_mode="realized"` (G1-c, V2.3 §4.8) keeps
    only `sum(q.target)` from `quotas` as the limit and recomputes the block
    targets from the ELIGIBLE pool's per-block supply via
    `realized_block_targets`, so the 35% NAIP share is a share of what
    actually ships. The within-block quota machinery is unchanged in both."""
    if cap_mode not in CAP_MODES:
        raise ValueError(f"cap_mode {cap_mode!r} not in {CAP_MODES}")
    realized = None
    if cap_mode == "realized":
        # Supply is the pool the fill will actually draw from - post-QC,
        # post-dedup, labelled and undisputed - which `eligibility` defines in
        # exactly one place. `_Allocation` re-runs it; it is a linear pass.
        eligible, _ = eligibility(candidates, cover, scene)
        supply = Counter(c.block for c in eligible)
        limit = sum(q.target for q in quotas)
        realized = realized_block_targets(limit, supply)
        quotas = realized_quota_table(realized, family_shares)
    state = _Allocation(candidates, cover, scene, quotas, family_shares,
                        caps or Caps(), seed)
    state.run_fill()
    state.run_reapportion()
    swaps = state.run_entropy_repair(min_transition_fraction, max_repair_attempts)
    return state.result(swaps, cap_mode=cap_mode, realized=realized)
