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
