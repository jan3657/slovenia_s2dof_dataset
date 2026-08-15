"""The stratified allocator: quotas, caps, greedy fill, shortfall report
(design D6 and §7).

    python -m pytest data/aerial/tests/test_corpus_allocate.py -v
"""
from __future__ import annotations

from fractions import Fraction

import pytest

from data.aerial.corpus.allocate import (
    BLOCKS, BLOCK_SHARES, PILOT_TOTAL, largest_remainder, quota_table,
)
from data.aerial.corpus.label_scene import load_family_table

FAMILY_SHARES = load_family_table().shares


def test_block_shares_are_the_pilot_numbers():
    assert PILOT_TOTAL == 50_000
    assert BLOCKS == ("si_neighbours", "eu_rest", "naip", "southern")
    assert BLOCK_SHARES["si_neighbours"] == Fraction(20, 100)
    assert BLOCK_SHARES["eu_rest"] == Fraction(30, 100)
    assert BLOCK_SHARES["naip"] == Fraction(35, 100)
    assert BLOCK_SHARES["southern"] == Fraction(15, 100)
    assert sum(BLOCK_SHARES.values()) == Fraction(1)


def test_largest_remainder_sums_exactly():
    out = largest_remainder(7, {"a": Fraction(1, 3), "b": Fraction(1, 3),
                                "c": Fraction(1, 3)})
    assert sum(out.values()) == 7
    assert sorted(out.values()) == [2, 2, 3]


def test_largest_remainder_ties_break_on_key():
    out = largest_remainder(1, {"b": Fraction(1, 2), "a": Fraction(1, 2)})
    assert out == {"a": 1, "b": 0}


def test_largest_remainder_refuses_a_negative_total():
    with pytest.raises(ValueError, match="must not be negative"):
        largest_remainder(-1, {"a": Fraction(1)})


def test_the_pilot_quota_table_is_exactly_the_design_numbers():
    cells = quota_table(PILOT_TOTAL, FAMILY_SHARES)
    got = {(c.block, c.family): c.target for c in cells}
    assert len(cells) == 40
    assert sum(c.target for c in cells) == 50_000
    assert got[("si_neighbours", "agriculture")] == 2200
    assert got[("si_neighbours", "forest")] == 1800
    assert got[("si_neighbours", "rural_village")] == 1500
    assert got[("si_neighbours", "suburban")] == 1200
    assert got[("si_neighbours", "dense_urban")] == 800
    assert got[("si_neighbours", "industrial")] == 700
    assert got[("si_neighbours", "transport")] == 500
    assert got[("si_neighbours", "water")] == 500
    assert got[("si_neighbours", "mountain")] == 400
    assert got[("si_neighbours", "construction")] == 400
    assert got[("eu_rest", "agriculture")] == 3300
    assert got[("eu_rest", "construction")] == 600
    assert got[("naip", "agriculture")] == 3850
    assert got[("naip", "industrial")] == 1225
    assert got[("naip", "construction")] == 700
    assert got[("southern", "agriculture")] == 1650
    # design §7.1 names these two as the smallest cells in the pilot
    assert got[("southern", "mountain")] == 300
    assert got[("southern", "construction")] == 300


def test_block_totals_are_the_pilot_shares():
    cells = quota_table(PILOT_TOTAL, FAMILY_SHARES)
    for block, total in (("si_neighbours", 10_000), ("eu_rest", 15_000),
                         ("naip", 17_500), ("southern", 7_500)):
        assert sum(c.target for c in cells if c.block == block) == total


def test_block_shares_hold_inside_every_scene_family():
    """Design §7.1: block shares are enforced WITHIN each scene family, which
    is stronger than independent marginals."""
    cells = quota_table(PILOT_TOTAL, FAMILY_SHARES)
    for family in FAMILY_SHARES:
        row = {c.block: c.target for c in cells if c.family == family}
        total = sum(row.values())
        assert row["si_neighbours"] / total == pytest.approx(0.20)
        assert row["eu_rest"] / total == pytest.approx(0.30)
        assert row["naip"] / total == pytest.approx(0.35)
        assert row["southern"] / total == pytest.approx(0.15)


def test_family_totals_are_the_parent_shares():
    cells = quota_table(PILOT_TOTAL, FAMILY_SHARES)
    for family, share in FAMILY_SHARES.items():
        total = sum(c.target for c in cells if c.family == family)
        assert total == int(share * PILOT_TOTAL)


def test_an_odd_total_still_sums_exactly():
    cells = quota_table(1_001, FAMILY_SHARES)
    assert sum(c.target for c in cells) == 1_001


def test_quota_table_covers_every_block_and_family():
    """Spec D1: `quota_table` is a generic two-level apportionment - it does
    not hardcode the ten-family shape, so it works unchanged over the six
    collapsed quota units (`QUOTA_FAMILY_SHARES`), which is what the national
    discovery sampler feeds it. The ten-family RemoteCLIP label
    (`scene.primary_family`) is a separate field, untouched here."""
    from data.aerial.corpus.plan_pool import QUOTA_FAMILY_SHARES

    cells = quota_table(1000, QUOTA_FAMILY_SHARES)
    assert {c.family for c in cells} == set(QUOTA_FAMILY_SHARES)
    assert {c.block for c in cells} == set(BLOCKS)
    assert sum(c.target for c in cells) == 1000


# --- caps ---------------------------------------------------------------
import math
from dataclasses import dataclass, replace

from data.aerial.corpus.allocate import CAP_NAMES, CapLedger, Caps

_M_PER_DEG = math.pi * 6_371_007.181 / 180.0

# Caps deliberately out of the way, for tests about fill logic rather than
# caps. The share caps are fractions OF THE BLOCK TARGET, and these unit tests
# use targets of 5-20 crops, where int(0.15 * 5) == 0 would block everything.
LOOSE = Caps(provider_share=Fraction(10), survey_share=Fraction(10),
             admin_region_share=Fraction(10), source_share=Fraction(10),
             per_source_tile=999, per_spatial_cell_default=999)


@dataclass(frozen=True)
class C:
    """The subset of CropCandidate the allocator reads. Kept local so that a
    cap test states its own inputs; end-to-end tests use corpus_factory."""
    crop_id: str
    block: str = "naip"
    source_id: str = "us_naip"
    provider: str = "usda"
    survey_id: str = "s0"
    admin_region: str = "R0"
    tile_id: str = "t0"
    spatial_cell_id: str = "c0"
    centroid_lonlat: tuple = (15.0, 46.0)
    quality_score: float = 0.9
    qc_status: str = "pass"
    dedup_survivor: bool = True


def test_cap_names_are_the_documented_caps_in_evaluation_order():
    assert CAP_NAMES == ("provider", "source_share", "survey", "admin_region",
                         "source_tile", "spatial_cell", "min_separation")


def test_default_caps_are_the_design_numbers():
    caps = Caps()
    assert caps.provider_share == Fraction(50, 100)
    assert caps.survey_share == Fraction(15, 100)
    assert caps.admin_region_share == Fraction(20, 100)
    assert caps.per_source_tile == 4
    assert caps.min_separation_m == 2_000.0


def test_provider_cap_binds_at_half_the_block_target():
    ledger = CapLedger(Caps(), {"eu_rest": 15_000})
    assert ledger.limit("provider", "eu_rest") == 7_500
    assert ledger.limit("survey", "eu_rest") == 2_250
    assert ledger.limit("admin_region", "eu_rest") == 3_000


def test_provider_cap_is_not_applied_to_naip_or_southern():
    """Design §7.2: parent §3 DEFINES those blocks as single programmes."""
    assert Caps().provider_cap_exempt_blocks == frozenset({"naip", "southern"})
    ledger = CapLedger(replace(LOOSE, provider_share=Fraction(50, 100)), {"naip": 4})
    for i in range(4):
        c = C(crop_id=f"x{i}", block="naip", tile_id=f"t{i}",
              spatial_cell_id=f"c{i}", centroid_lonlat=(15.0 + i * 0.1, 46.0))
        assert ledger.blocking_cap(c) != "provider"
        ledger.admit(c)


def test_provider_cap_does_apply_to_the_other_two_blocks():
    ledger = CapLedger(replace(LOOSE, provider_share=Fraction(50, 100)),
                       {"eu_rest": 4})
    for i in range(2):
        ledger.admit(C(crop_id=f"x{i}", block="eu_rest", tile_id=f"t{i}",
                       spatial_cell_id=f"c{i}",
                       centroid_lonlat=(15.0 + i * 0.1, 46.0)))
    blocked = C(crop_id="x9", block="eu_rest", tile_id="t9",
                spatial_cell_id="c9", centroid_lonlat=(16.0, 46.0))
    assert ledger.blocking_cap(blocked) == "provider"


def test_no_single_source_may_exceed_its_share_of_the_whole_corpus():
    """The corpus-wide anti-dominance cap, which no per-block cap supplies.

    Every existing cap is keyed `(block, ...)`, and the provider cap - the only
    one about who supplied the pixels - exempts `naip` outright, because parent
    §3 defines that block as a single programme. Nothing therefore bounded one
    source's share of the CORPUS, and the first 50k build shipped 61.6% NAIP
    while every per-block cap was satisfied.

    Adding supply cannot fix that on its own: the allocator would keep taking
    NAIP wherever NAIP was admissible, and keep failing the same invariant.
    """
    ledger = CapLedger(replace(LOOSE, source_share=Fraction(50, 100)),
                       {"naip": 6, "eu_rest": 4})
    for i in range(5):
        c = C(crop_id=f"n{i}", block="naip", source_id="us_naip",
              tile_id=f"t{i}", spatial_cell_id=f"c{i}",
              centroid_lonlat=(15.0 + i * 0.1, 46.0))
        assert ledger.blocking_cap(c) is None, f"blocked early at {i}"
        ledger.admit(c)

    # Half of the ten-crop corpus is now us_naip, so the next one is refused
    # even though its own block still has room and no per-block cap binds.
    over = C(crop_id="n9", block="naip", source_id="us_naip", tile_id="t9",
             spatial_cell_id="c9", centroid_lonlat=(17.0, 46.0))
    assert ledger.blocking_cap(over) == "source_share"

    # A different source is unaffected: the cap is per source, not a global
    # brake on the allocator.
    other = C(crop_id="e0", block="eu_rest", source_id="es_pnoa", tile_id="t8",
              spatial_cell_id="c8", centroid_lonlat=(18.0, 46.0))
    assert ledger.blocking_cap(other) is None


def test_the_source_cap_is_counted_across_blocks_not_within_one():
    """A source serving two blocks is still one source.

    us_naip only serves `naip` today, but ch_swisstopo already appears in
    si_neighbours and at_bev is planned for eu_rest; a cap that reset per block
    would let a source reach 50% of each and dominate the corpus anyway.
    """
    ledger = CapLedger(replace(LOOSE, source_share=Fraction(50, 100)),
                       {"naip": 4, "eu_rest": 4})
    for i, block in enumerate(("naip", "naip", "eu_rest", "eu_rest")):
        ledger.admit(C(crop_id=f"x{i}", block=block, source_id="one_source",
                       tile_id=f"t{i}", spatial_cell_id=f"c{i}",
                       centroid_lonlat=(15.0 + i * 0.1, 46.0)))
    blocked = C(crop_id="x9", block="eu_rest", source_id="one_source",
                tile_id="t9", spatial_cell_id="c9", centroid_lonlat=(19.0, 46.0))
    assert ledger.blocking_cap(blocked) == "source_share"


def test_releasing_a_crop_gives_its_source_budget_back():
    """`admit` and `release` are exact inverses; the entropy repair swaps
    crops out and would otherwise leak source budget on every swap."""
    ledger = CapLedger(replace(LOOSE, source_share=Fraction(50, 100)),
                       {"naip": 4})
    crops = [C(crop_id=f"x{i}", source_id="us_naip", tile_id=f"t{i}",
               spatial_cell_id=f"c{i}", centroid_lonlat=(15.0 + i * 0.1, 46.0))
             for i in range(2)]
    for c in crops:
        ledger.admit(c)
    extra = C(crop_id="x9", source_id="us_naip", tile_id="t9",
              spatial_cell_id="c9", centroid_lonlat=(17.0, 46.0))
    assert ledger.blocking_cap(extra) == "source_share"
    ledger.release(crops[0])
    assert ledger.blocking_cap(extra) is None


def test_source_tile_cap_is_four():
    ledger = CapLedger(replace(LOOSE, per_source_tile=4), {"naip": 1000})
    for i in range(4):
        ledger.admit(C(crop_id=f"x{i}", tile_id="same", spatial_cell_id=f"c{i}",
                       centroid_lonlat=(15.0 + i * 0.1, 46.0)))
    blocked = C(crop_id="x4", tile_id="same", spatial_cell_id="c9",
                centroid_lonlat=(15.9, 46.0))
    assert ledger.blocking_cap(blocked) == "source_tile"


def test_spatial_cell_cap_is_thirty_for_si_neighbours_and_twelve_elsewhere():
    """Design §7.2: parent §3 draws si_neighbours at ~30% sampling density, so
    a 12-crop cap there would contradict the parent spec, not tighten it."""
    caps = Caps()
    assert caps.spatial_cell_limit("si_neighbours") == 30
    assert caps.spatial_cell_limit("eu_rest") == 12
    assert caps.spatial_cell_limit("naip") == 12
    assert caps.spatial_cell_limit("southern") == 12


def test_minimum_separation_blocks_a_near_neighbour():
    ledger = CapLedger(LOOSE, {"naip": 1000})
    ledger.admit(C(crop_id="a", tile_id="t1", spatial_cell_id="c1",
                   centroid_lonlat=(15.0, 46.0)))
    near = C(crop_id="b", tile_id="t2", spatial_cell_id="c2",
             centroid_lonlat=(15.0, 46.0 + 1_500.0 / _M_PER_DEG))
    far = C(crop_id="c", tile_id="t3", spatial_cell_id="c3",
            centroid_lonlat=(15.0, 46.0 + 2_500.0 / _M_PER_DEG))
    assert ledger.blocking_cap(near) == "min_separation"
    assert ledger.blocking_cap(far) is None


def test_release_undoes_admit():
    """The entropy repair swaps crops in and out, so the ledger must be
    reversible or a swap would leak a count."""
    ledger = CapLedger(replace(LOOSE, per_source_tile=4), {"naip": 1000})
    c = C(crop_id="a", tile_id="t1", spatial_cell_id="c1")
    ledger.admit(c)
    ledger.release(c)
    assert ledger.count("source_tile", "t1") == 0
    assert ledger.blocking_cap(C(crop_id="b", tile_id="t1",
                                 spatial_cell_id="c1")) is None


def test_releasing_a_crop_that_was_never_admitted_is_an_error():
    ledger = CapLedger(LOOSE, {"naip": 1000})
    with pytest.raises(KeyError):
        ledger.release(C(crop_id="ghost"))


def test_admit_refuses_a_blocked_candidate():
    ledger = CapLedger(LOOSE, {"naip": 1000})
    ledger.admit(C(crop_id="a", tile_id="t1", spatial_cell_id="c1"))
    with pytest.raises(ValueError, match="min_separation"):
        ledger.admit(C(crop_id="b", tile_id="t2", spatial_cell_id="c2"))


# --- fill and shortfall -------------------------------------------------
from data.aerial.corpus.allocate import QuotaCell, allocate


@dataclass(frozen=True)
class Cov:
    usable: bool = True
    is_transition: bool = False


@dataclass(frozen=True)
class Sc:
    primary_family: str = "agriculture"
    disputed: bool = False


def pool(n, *, block="naip", family="agriculture", step_m=3_000.0,
         transition=False, **over):
    """`n` candidates on a 20-wide grid `step_m` apart, quality descending."""
    cands, cover, scene = [], {}, {}
    for i in range(n):
        cid = f"{block}_{family}_{i:04d}"
        lat = 46.0 + (i // 20) * step_m / _M_PER_DEG
        lon = 15.0 + (i % 20) * step_m / (_M_PER_DEG * math.cos(math.radians(46.0)))
        cands.append(C(crop_id=cid, block=block, centroid_lonlat=(lon, lat),
                       tile_id=f"{block}_{family}_tile{i // 4}",
                       spatial_cell_id=f"{block}_{family}_cell{i // 8}",
                       quality_score=1.0 - i / (10.0 * n), **over))
        cover[cid] = Cov(is_transition=transition)
        scene[cid] = Sc(primary_family=family)
    return cands, cover, scene


def merge(*pools):
    cands, cover, scene = [], {}, {}
    for cc, cv, sc in pools:
        cands.extend(cc)
        cover.update(cv)
        scene.update(sc)
    return cands, cover, scene


def quotas(targets):
    return tuple(QuotaCell(b, f, t) for (b, f), t in targets.items())


def test_a_cell_fills_in_quality_order():
    cands, cover, scene = pool(20)
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 5}),
                   family_shares=FAMILY_SHARES, caps=LOOSE)
    assert len(res.selected) == 5
    assert res.selected == tuple(sorted(c.crop_id for c in cands[:5]))


def test_ineligible_crops_are_excluded_with_a_reason():
    cands, cover, scene = pool(6)
    scene[cands[0].crop_id] = Sc(disputed=True)
    cands[1] = replace(cands[1], qc_status="reject_cloud")
    cands[2] = replace(cands[2], dedup_survivor=False)
    cover[cands[3].crop_id] = Cov(usable=False)
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 10}),
                   family_shares=FAMILY_SHARES, caps=LOOSE)
    assert res.excluded[cands[0].crop_id] == "family_disputed"
    assert res.excluded[cands[1].crop_id] == "qc:reject_cloud"
    assert res.excluded[cands[2].crop_id] == "dedup_non_survivor"
    assert res.excluded[cands[3].crop_id] == "cover_incomplete"
    assert len(res.selected) == 2


def test_the_shortfall_report_names_the_binding_cap_and_counts_it():
    cands, cover, scene = pool(40)
    cands = [replace(c, tile_id="one_tile") for c in cands]
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 20}),
                   family_shares=FAMILY_SHARES,
                   caps=replace(LOOSE, per_source_tile=4))
    cell = res.cells[0]
    assert cell.filled == 4
    assert cell.deficit == 16
    assert cell.binding_caps == ("source_tile",)
    assert dict(cell.rejections)["source_tile"] == 36
    assert res.shortfall_cells == (cell,)


def test_an_exhausted_pool_is_reported_without_a_cap():
    cands, cover, scene = pool(3)
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 10}),
                   family_shares=FAMILY_SHARES, caps=LOOSE)
    assert res.cells[0].deficit == 7
    assert res.cells[0].eligible == 3
    assert res.cells[0].eligible_exhausted is True
    assert res.cells[0].rejections == ()


def test_a_shortfall_is_reapportioned_inside_its_block_only():
    """Design D6 step 3: a scene shortfall must never move the block shares."""
    cands, cover, scene = merge(
        pool(2, block="naip", family="agriculture"),
        pool(40, block="naip", family="forest"),
        pool(40, block="eu_rest", family="agriculture"))
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 10,
                                  ("naip", "forest"): 10,
                                  ("eu_rest", "agriculture"): 10}),
                   family_shares=FAMILY_SHARES, caps=LOOSE)
    by = {(c.block, c.family): c for c in res.cells}
    assert by[("naip", "agriculture")].filled == 2
    assert by[("naip", "forest")].filled == 18
    assert by[("naip", "forest")].absorbed == 8
    assert by[("eu_rest", "agriculture")].filled == 10
    assert by[("eu_rest", "agriculture")].absorbed == 0
    blocks = {b.block: b for b in res.blocks}
    assert blocks["naip"].filled == 20
    assert blocks["naip"].deficit == 0


def test_backfill_reaches_the_total_when_a_block_cannot_be_filled():
    """Owner decision 2026-08-13: the stratification numbers are targets to
    work towards, and the achieved coverage may vary. Reaching the CROP COUNT
    is what matters.

    Within-block reapportionment cannot do this: a block whose supply is simply
    absent - southern holds 725 usable NZ crops against a 7,500 target - has
    nothing to reapportion to, so the corpus lands short by the whole block.
    Backfill takes the remaining allowance to whatever ground exists.

    Every hard cap still applies: source share, separation, source tile,
    spatial cell. Backfill relaxes the SHAPE, never the anti-dominance rules.
    """
    cands, cover, scene = merge(
        pool(2, block="southern", family="agriculture"),
        pool(60, block="naip", family="agriculture"))
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("southern", "agriculture"): 20,
                                  ("naip", "agriculture"): 20}),
                   family_shares=FAMILY_SHARES, caps=LOOSE)
    assert len(res.selected) == 40, (
        f"backfill did not reach the total: {len(res.selected)} of 40")
    blocks = {b.block: b for b in res.blocks}
    assert blocks["southern"].filled == 2, "southern supply is genuinely 2"
    assert blocks["naip"].filled == 38, "the rest came from where ground exists"


def test_backfill_never_breaks_a_cap():
    """The count is negotiable; anti-dominance is not."""
    cands, cover, scene = merge(
        pool(20, block="southern", family="agriculture", source_id="nz_linz"),
        pool(60, block="naip", family="agriculture", source_id="us_naip"))
    # Two sources, because a 50% cap over a single-source pool is not a cap
    # that can hold - it is a corpus that would have to be emptied to "pass".
    tight = replace(LOOSE, source_share=Fraction(50, 100))
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("southern", "agriculture"): 20,
                                  ("naip", "agriculture"): 20}),
                   family_shares=FAMILY_SHARES, caps=tight)
    from collections import Counter
    by_source = Counter(c.source_id for c in cands
                        if c.crop_id in set(res.selected))
    cap = int(0.5 * 40)
    assert max(by_source.values()) <= cap, (
        f"backfill broke the source cap: {dict(by_source)} against {cap}")


def test_backfill_is_reported_rather_than_silent():
    """A corpus whose shape came from backfill must say so."""
    cands, cover, scene = merge(
        pool(2, block="southern", family="agriculture"),
        pool(60, block="naip", family="agriculture"))
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("southern", "agriculture"): 20,
                                  ("naip", "agriculture"): 20}),
                   family_shares=FAMILY_SHARES, caps=LOOSE)
    assert res.backfilled == 18, f"backfill count not reported: {res.backfilled}"


def test_a_block_that_cannot_be_filled_reports_a_block_deficit():
    cands, cover, scene = pool(3, block="southern", family="agriculture")
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("southern", "agriculture"): 10}),
                   family_shares=FAMILY_SHARES, caps=LOOSE)
    blocks = {b.block: b for b in res.blocks}
    assert blocks["southern"].target == 10
    assert blocks["southern"].filled == 3
    assert blocks["southern"].deficit == 7


def test_allocation_is_deterministic_and_seed_sensitive():
    cands, cover, scene = pool(20)
    cands = [replace(c, quality_score=0.5) for c in cands]
    kw = dict(cover=cover, scene=scene,
              quotas=quotas({("naip", "agriculture"): 5}),
              family_shares=FAMILY_SHARES, caps=LOOSE)
    assert allocate(cands, seed="one", **kw).selected == \
        allocate(cands, seed="one", **kw).selected
    assert allocate(cands, seed="one", **kw).selected != \
        allocate(cands, seed="two", **kw).selected


def test_every_selected_crop_is_recorded_against_its_cell():
    cands, cover, scene = merge(pool(6, family="agriculture"),
                                pool(6, family="forest"))
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 3,
                                  ("naip", "forest"): 3}),
                   family_shares=FAMILY_SHARES, caps=LOOSE)
    assert sorted(cid for ids in res.by_cell.values() for cid in ids) == \
        list(res.selected)
    assert len(res.by_cell[("naip", "agriculture")]) == 3
    assert len(res.by_cell[("naip", "forest")]) == 3


# --- transition-entropy repair ------------------------------------------
from data.aerial.corpus.allocate import MIN_TRANSITION_FRACTION


def test_the_transition_quota_is_thirty_percent():
    assert MIN_TRANSITION_FRACTION == Fraction(30, 100)


def test_entropy_repair_swaps_within_the_cell_until_the_quota_is_met():
    cands, cover, scene = pool(20)
    for i, c in enumerate(cands):
        cover[c.crop_id] = Cov(is_transition=(i >= 10))
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 10}),
                   family_shares=FAMILY_SHARES, caps=LOOSE)
    assert res.transition_fraction >= 0.30
    assert res.transition_swaps == 3
    assert len(res.selected) == 10
    assert len(res.by_cell[("naip", "agriculture")]) == 10


def test_repair_does_not_run_when_the_quota_is_already_met():
    cands, cover, scene = pool(20, transition=True)
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 10}),
                   family_shares=FAMILY_SHARES, caps=LOOSE)
    assert res.transition_swaps == 0
    assert res.transition_fraction == 1.0


def test_a_residual_shortfall_is_reported_not_hidden():
    """No transition alternates exist, so the fraction stays 0 and the
    packaging shortfall report must say so."""
    cands, cover, scene = pool(20)
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 10}),
                   family_shares=FAMILY_SHARES, caps=LOOSE)
    assert res.transition_fraction == 0.0
    assert res.transition_swaps == 0


def test_a_swap_blocked_by_a_cap_is_rolled_back_exactly():
    """The one transition alternate shares a source tile that is already at
    its cap, so the swap must fail and the original crop must come back."""
    cands, cover, scene = pool(8)
    cands = [replace(c, tile_id="shared") for c in cands]
    for i, c in enumerate(cands):
        cover[c.crop_id] = Cov(is_transition=(i == 7))
    caps = replace(LOOSE, per_source_tile=4)
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 4}),
                   family_shares=FAMILY_SHARES, caps=caps)
    assert len(res.selected) == 4
    assert res.transition_swaps == 1
    assert res.transition_fraction == pytest.approx(0.25)


def test_the_repair_never_changes_the_cell_counts():
    cands, cover, scene = merge(pool(20, family="agriculture"),
                                pool(20, family="forest"))
    for i, c in enumerate(cands):
        cover[c.crop_id] = Cov(is_transition=(i % 20) >= 10)
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 6,
                                  ("naip", "forest"): 6}),
                   family_shares=FAMILY_SHARES, caps=LOOSE)
    assert len(res.by_cell[("naip", "agriculture")]) == 6
    assert len(res.by_cell[("naip", "forest")]) == 6
    assert res.transition_fraction >= 0.30


# ── the entropy repair must be bounded ───────────────────────────────────────
def _scarce_transition_pool(n=60, n_transition=30):
    """A cell needing many swaps to reach the quota, so a small budget binds
    BEFORE supply runs out. With too few alternates the loop exhausts `ins`
    first and the residual is a supply shortfall, not a budget one - the two
    must stay distinguishable, which is the point of the flag."""
    cands, cover, scene = pool(n)
    for i, c in enumerate(cands):
        cover[c.crop_id] = Cov(is_transition=(i >= n - n_transition))
    return cands, cover, scene


def test_entropy_repair_is_bounded_and_reports_exhausting_its_budget():
    """Measured at quarter scale: fill costs 0.8 s regardless, but repair goes
    0.0 s / 22.2 s / 27.3 s as transition supply falls 35% / 25% / 18%, and
    worse than linearly at full scale - 18% supply had not finished at 13
    minutes. The loop is O(outs x ins) cap evaluations per cell with rollback
    churn, so scarce supply is its worst case.

    An unbounded repair yields no corpus at all, which is worse than a
    reported residual. The budget must therefore bind, be deterministic, and
    SAY that it bound - a residual indistinguishable from "supply ran out" is
    not auditable."""
    cands, cover, scene = _scarce_transition_pool()
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 40}),
                   family_shares=FAMILY_SHARES, caps=LOOSE,
                   max_repair_attempts=1)
    assert res.transition_repair_exhausted is True
    assert res.transition_swaps <= 1
    # and the residual is real, not a rounding artefact
    assert res.transition_fraction < 0.30


def test_entropy_repair_reports_not_exhausted_when_it_reaches_the_target():
    cands, cover, scene = pool(20)
    for i, c in enumerate(cands):
        cover[c.crop_id] = Cov(is_transition=(i >= 10))
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 10}),
                   family_shares=FAMILY_SHARES, caps=LOOSE,
                   max_repair_attempts=10_000)
    assert res.transition_repair_exhausted is False
    assert res.transition_fraction >= 0.30


# ── the ten-family label vs the six quota units ─────────────────────────────
def _shifted(p, *, dlon):
    """One `pool` moved east, so two pools can share a block without their
    identical grids colliding under the 2 km separation cap."""
    cands, cover, scene = p
    return ([replace(c, centroid_lonlat=(c.centroid_lonlat[0] + dlon,
                                         c.centroid_lonlat[1])) for c in cands],
            cover, scene)


def test_the_built_quota_is_filled_by_the_five_built_families():
    """Spec D1 collapsed the quota to six units, but no crop is ever LABELLED
    `built` - the ten-family RemoteCLIP label says `suburban` or `industrial`.
    Grouping the pool by the raw label leaves the `built` cell, 36% of the
    corpus, matching zero crops and reporting a 100% deficit with no error
    raised. That is the silent starvation this mapping exists to close."""
    from data.aerial.corpus.plan_pool import QUOTA_FAMILY_SHARES

    cands, cover, scene = merge(
        pool(6, block="naip", family="suburban"),
        _shifted(pool(6, block="naip", family="industrial"), dlon=1.0))
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "built"): 8}),
                   family_shares=QUOTA_FAMILY_SHARES, caps=LOOSE)
    cell = res.cells[0]
    assert cell.eligible == 12, "both built families belong to the built cell"
    assert cell.filled == 8
    assert cell.deficit == 0
    assert len(res.by_cell[("naip", "built")]) == 8
    picked = res.by_cell[("naip", "built")]
    assert any("suburban" in cid for cid in picked)
    assert any("industrial" in cid for cid in picked)
    # ...and the ten-family label is untouched by the grouping: the crops are
    # COUNTED as built, they are still LABELLED suburban and industrial.
    assert {scene[cid].primary_family for cid in picked} == {
        "suburban", "industrial"}


def test_every_scene_family_maps_to_a_quota_unit():
    """Asserted over the family table itself, so a new scene family cannot be
    added to the YAML without this test noticing it has no quota unit."""
    from data.aerial.corpus.plan_pool import QUOTA_FAMILY_SHARES, QUOTA_UNIT_OF

    assert set(QUOTA_UNIT_OF) == set(load_family_table().family_ids)
    assert set(QUOTA_UNIT_OF.values()) == set(QUOTA_FAMILY_SHARES)
    assert {f for f, u in QUOTA_UNIT_OF.items() if u == "built"} == {
        "suburban", "dense_urban", "industrial", "transport", "construction"}
    for same in ("agriculture", "forest", "rural_village", "water", "mountain"):
        assert QUOTA_UNIT_OF[same] == same


def test_an_unmapped_scene_family_raises_and_names_itself():
    """Silently dropping the crop into a bucket, or discarding it, is how a
    100% deficit gets reported as an ordinary shortfall."""
    from data.aerial.corpus.plan_pool import (
        QUOTA_FAMILY_SHARES, UnknownSceneFamilyError, quota_unit_of,
    )

    cands, cover, scene = pool(3, block="naip", family="agriculture")
    scene[cands[0].crop_id] = Sc(primary_family="orbital_habitat")
    with pytest.raises(UnknownSceneFamilyError, match="orbital_habitat"):
        allocate(cands, cover=cover, scene=scene,
                 quotas=quotas({("naip", "agriculture"): 2}),
                 family_shares=QUOTA_FAMILY_SHARES, caps=LOOSE)
    with pytest.raises(UnknownSceneFamilyError, match="orbital_habitat"):
        quota_unit_of("orbital_habitat")


def test_a_quota_cell_naming_a_scene_family_rather_than_a_unit_raises():
    """The mirror of the same bug. Now that the pool is grouped by unit, a
    quota cell keyed on a ten-family label - which is what
    `quota_table(n, FamilyTable.shares)` still produces - can never be filled,
    and would report its own 100% deficit as ordinary scarcity."""
    from data.aerial.corpus.plan_pool import NotAQuotaUnitError

    cands, cover, scene = pool(4, block="naip", family="suburban")
    with pytest.raises(NotAQuotaUnitError, match="suburban") as excinfo:
        allocate(cands, cover=cover, scene=scene,
                 quotas=quotas({("naip", "suburban"): 2}),
                 family_shares=FAMILY_SHARES, caps=LOOSE)
    assert "built" in str(excinfo.value), "say which unit it belongs to"


def test_the_two_quota_tables_cannot_drift_apart(monkeypatch):
    """`QUOTA_UNIT_OF` and `QUOTA_FAMILY_SHARES` are one decision written
    twice. A unit in one and not the other is either a quota cell nothing can
    fill or a share nothing can claim, so the agreement is checked rather than
    trusted - and checked here with the tables actually disagreeing, so the
    check cannot pass vacuously."""
    from data.aerial.corpus import plan_pool

    monkeypatch.setitem(plan_pool.QUOTA_UNIT_OF, "suburban", "megacity")
    with pytest.raises(ValueError, match="megacity"):
        plan_pool.assert_quota_units_agree()
    monkeypatch.undo()
    assert plan_pool.assert_quota_units_agree() is None


def test_a_disputed_crop_is_still_excluded_before_grouping():
    """`family_disputed` carries `primary_family=None` and is excluded by
    `eligibility` BEFORE grouping, so it needs no mapping entry. If that order
    ever changed, the unmapped-family guard would raise on the None instead of
    the crop being quietly excluded - which is what this asserts."""
    from data.aerial.corpus.plan_pool import QUOTA_FAMILY_SHARES, QUOTA_UNIT_OF

    assert "family_disputed" not in QUOTA_UNIT_OF
    cands, cover, scene = pool(4, block="naip", family="suburban")
    scene[cands[0].crop_id] = Sc(primary_family=None, disputed=True)
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "built"): 3}),
                   family_shares=QUOTA_FAMILY_SHARES, caps=LOOSE)
    assert res.excluded[cands[0].crop_id] == "family_disputed"
    assert len(res.selected) == 3
    assert cands[0].crop_id not in res.selected


def test_entropy_repair_budget_is_deterministic():
    """Same inputs and same budget must give the same corpus - a bounded
    search that varied run to run would break reproducibility, the property
    the whole seeded pipeline rests on."""
    cands, cover, scene = _scarce_transition_pool()
    runs = [allocate(cands, cover=cover, scene=scene,
                     quotas=quotas({("naip", "agriculture"): 40}),
                     family_shares=FAMILY_SHARES, caps=LOOSE,
                     max_repair_attempts=1) for _ in range(3)]
    picked = [tuple(sorted(r.selected)) for r in runs]
    assert picked[0] == picked[1] == picked[2]


def test_the_source_cap_binds_on_the_corpus_that_ships_not_the_target():
    """A short corpus must not loosen the cap in proportion.

    `CapLedger` sizes the source limit as `share x corpus_target`, which is
    right while the allocator still expects to reach that target and wrong the
    moment it does not. M1 shipped 37,742 against a 50,000 target with 22,968
    NAIP crops: under the 25,000 the target-based limit allowed, and 60.9% of
    what actually shipped. The allocator enforced one denominator and the
    milestone checked another.

    So the cap is re-applied to the achieved corpus at the end, dropping the
    excess rather than reporting it.
    """
    cands, cover, scene = merge(
        pool(4, block="southern", family="agriculture", source_id="nz_linz"),
        pool(60, block="naip", family="agriculture", source_id="us_naip"))
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("southern", "agriculture"): 30,
                                  ("naip", "agriculture"): 30}),
                   family_shares=FAMILY_SHARES,
                   caps=replace(LOOSE, source_share=Fraction(50, 100)))
    from collections import Counter
    shipped = Counter(c.source_id for c in cands if c.crop_id in set(res.selected))
    total = sum(shipped.values())
    assert total > 0
    for source, n in shipped.items():
        assert n <= total * 0.5 + 1e-9, (
            f"{source} is {n}/{total} = {n/total:.1%} of the corpus that shipped")


def test_the_rebalance_keeps_the_largest_corpus_the_cap_allows():
    """Trimming must stop as soon as the cap holds, not overshoot.

    With 4 non-NAIP and plenty of NAIP, the largest corpus at 50% is 8.
    """
    cands, cover, scene = merge(
        pool(4, block="southern", family="agriculture", source_id="nz_linz"),
        pool(60, block="naip", family="agriculture", source_id="us_naip"))
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("southern", "agriculture"): 30,
                                  ("naip", "agriculture"): 30}),
                   family_shares=FAMILY_SHARES,
                   caps=replace(LOOSE, source_share=Fraction(50, 100)))
    assert len(res.selected) == 8, f"expected 8, got {len(res.selected)}"


# --- the cap after split attrition ---------------------------------------
def test_trimming_to_the_source_cap_works_on_any_row_set():
    """The cap has to hold on the rows that SHIP, and allocation is not the
    last thing that removes rows.

    The allocator rebalances to <=50% and then the 10 km split buffer discards
    ~10% of the selection. That discard is not uniform across sources, so the
    mix drifts back: M1 was rebalanced to 50% and shipped at 51.55%. The cap is
    enforced at one stage and checked at a later one, with attrition in
    between, which is the same shape of bug as sizing the cap against the
    target instead of the corpus.
    """
    from data.aerial.corpus.allocate import trim_to_source_cap

    rows = ([{"crop_id": f"n{i}", "source_id": "us_naip", "quality_score": 0.9}
             for i in range(60)]
            + [{"crop_id": f"e{i}", "source_id": "es_pnoa", "quality_score": 0.9}
               for i in range(20)])
    kept, dropped = trim_to_source_cap(rows, share=0.5)
    from collections import Counter
    counts = Counter(r["source_id"] for r in kept)
    assert max(counts.values()) <= len(kept) * 0.5 + 1e-9, counts
    assert len(kept) == 40, f"expected the largest corpus at 50%, got {len(kept)}"
    assert dropped == {"us_naip": 40}


def test_trimming_leaves_a_conforming_set_untouched():
    from data.aerial.corpus.allocate import trim_to_source_cap

    rows = ([{"crop_id": f"n{i}", "source_id": "us_naip", "quality_score": 0.9}
             for i in range(10)]
            + [{"crop_id": f"e{i}", "source_id": "es_pnoa", "quality_score": 0.9}
               for i in range(10)])
    kept, dropped = trim_to_source_cap(rows, share=0.5)
    assert len(kept) == 20 and dropped == {}


def test_trimming_refuses_to_empty_a_single_source_corpus():
    """A cap no size can satisfy must not be "satisfied" by deleting the
    corpus it protects."""
    from data.aerial.corpus.allocate import trim_to_source_cap

    rows = [{"crop_id": f"n{i}", "source_id": "us_naip", "quality_score": 0.9}
            for i in range(10)]
    kept, dropped = trim_to_source_cap(rows, share=0.5)
    assert len(kept) == 10 and dropped == {}


def test_trimming_works_on_objects_not_only_on_dicts():
    """Production passes `CropCandidate` objects, not mappings.

    The first version of this tie-break called `r.get("crop_id")`, which every
    dict-based test satisfied and which raised `AttributeError` the moment the
    real build reached it - a fixture that did not match production, in the
    exact shape this file complains about elsewhere.
    """
    from data.aerial.corpus.allocate import trim_to_source_cap

    rows = ([C(crop_id=f"n{i}", source_id="us_naip") for i in range(30)]
            + [C(crop_id=f"e{i}", source_id="es_pnoa") for i in range(10)])
    kept, dropped = trim_to_source_cap(
        rows, share=0.5,
        source_key=lambda c: c.source_id,
        quality_key=lambda c: c.quality_score)
    from collections import Counter
    counts = Counter(c.source_id for c in kept)
    assert max(counts.values()) <= len(kept) * 0.5 + 1e-9, counts
    assert len(kept) == 20 and dropped == {"us_naip": 20}
