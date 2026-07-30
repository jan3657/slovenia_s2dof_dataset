"""Geographically blocked splits, the 10 km buffer and the eval cap.

    python -m pytest data/aerial/tests/test_corpus_splits.py -v
"""
from __future__ import annotations

import math

import pytest

from data.aerial.corpus.splits import (
    BUFFER_M, MAX_BALANCE_TV, PILOT_EVAL_CAP, SPLIT_WEIGHTS,
    assign_split_block, balanced_subsample, buffer_discard, demote_blocks_to_cap,
    make_splits, marginal, min_inter_split_distance_m, tv_distance,
)
from data.aerial.tests.corpus_factory import make_pool

_M_PER_DEG = math.pi * 6_371_007.181 / 180.0


def test_weights_are_ninety_five_five():
    assert dict(SPLIT_WEIGHTS) == {"train": 90, "val": 5, "test": 5}


def test_the_pilot_eval_cap_is_six_hundred():
    """Decision S1: 3,000 / 250,000 = 1.2%, and 1.2% of 50,000 is 600."""
    assert PILOT_EVAL_CAP == 600


def test_block_assignment_is_deterministic_and_seed_sensitive():
    a = assign_split_block("blk:1:1", seed="one")
    assert a == assign_split_block("blk:1:1", seed="one")
    seeds = {assign_split_block("blk:1:1", seed=f"s{i}") for i in range(40)}
    assert len(seeds) > 1


def test_assignment_is_roughly_ninety_five_five():
    counts = {"train": 0, "val": 0, "test": 0}
    for i in range(4000):
        counts[assign_split_block(f"blk:{i}", seed="pilot-v1")] += 1
    assert 0.87 < counts["train"] / 4000 < 0.93
    assert 0.03 < counts["val"] / 4000 < 0.07
    assert 0.03 < counts["test"] / 4000 < 0.07


def test_whole_blocks_are_demoted_to_train_until_the_cap_fits():
    block_split = {"b1": "val", "b2": "val", "b3": "train"}
    counts = {"b1": 400, "b2": 400, "b3": 100}
    out, demoted = demote_blocks_to_cap(block_split, counts, cap=600, seed="s")
    kept = [b for b, s in out.items() if s == "val"]
    assert sum(counts[b] for b in kept) <= 600
    assert len(demoted) == 1
    assert out[list(demoted)[0]] == "train"


def test_nothing_is_demoted_when_the_split_already_fits():
    block_split = {"b1": "test", "b2": "train"}
    out, demoted = demote_blocks_to_cap(block_split, {"b1": 10, "b2": 5},
                                        cap=600, seed="s")
    assert demoted == {}
    assert out == block_split


def test_the_buffer_discards_the_training_crop_not_the_eval_crop():
    rows = [{"crop_id": "t1", "lon": 15.0, "lat": 46.0, "split": "train"},
            {"crop_id": "v1", "lon": 15.0, "lat": 46.0 + 5_000.0 / _M_PER_DEG,
             "split": "val"}]
    kept, discarded = buffer_discard(rows)
    assert "v1" in kept
    assert "t1" not in kept
    assert discarded[0][0] == "t1"
    assert discarded[0][1].startswith("buffer_10km:val:")


def test_crops_beyond_the_buffer_all_survive():
    rows = [{"crop_id": "t1", "lon": 15.0, "lat": 46.0, "split": "train"},
            {"crop_id": "v1", "lon": 15.0, "lat": 46.0 + 12_000.0 / _M_PER_DEG,
             "split": "val"}]
    kept, discarded = buffer_discard(rows)
    assert set(kept) == {"t1", "v1"}
    assert discarded == ()


def test_same_split_neighbours_are_never_discarded():
    rows = [{"crop_id": f"t{i}", "lon": 15.0 + i * 0.001, "lat": 46.0,
             "split": "train"} for i in range(5)]
    kept, discarded = buffer_discard(rows)
    assert len(kept) == 5
    assert discarded == ()


def test_the_measured_minimum_cross_split_distance_respects_the_buffer():
    rows = [{"crop_id": "t1", "lon": 15.0, "lat": 46.0, "split": "train"},
            {"crop_id": "v1", "lon": 15.0, "lat": 46.0 + 12_000.0 / _M_PER_DEG,
             "split": "val"}]
    d = min_inter_split_distance_m(rows)
    assert d == pytest.approx(12_000.0, rel=1e-3)
    assert d >= BUFFER_M


def test_the_measured_minimum_is_none_when_nothing_is_near():
    rows = [{"crop_id": "t1", "lon": 15.0, "lat": 46.0, "split": "train"},
            {"crop_id": "v1", "lon": 25.0, "lat": 46.0, "split": "val"}]
    assert min_inter_split_distance_m(rows) is None


def test_total_variation_is_zero_for_identical_marginals():
    rows = [{"block": "naip"}, {"block": "eu_rest"}]
    assert tv_distance(marginal(rows, "block"), marginal(rows, "block")) == 0.0


def test_total_variation_is_one_for_disjoint_marginals():
    a = marginal([{"block": "naip"}], "block")
    b = marginal([{"block": "eu_rest"}], "block")
    assert tv_distance(a, b) == pytest.approx(1.0)


def test_balanced_subsample_matches_the_reference_block_family_marginal():
    rows = []
    for block, n in (("naip", 70), ("eu_rest", 30)):
        for i in range(n):
            rows.append({"crop_id": f"{block}_{i}", "block": block,
                         "family": "agriculture", "season": "summer",
                         "provider": f"p{i % 3}", "admin_region": f"R{i % 4}"})
    picked = balanced_subsample(rows, cap=20, reference=rows)
    chosen = [r for r in rows if r["crop_id"] in set(picked)]
    assert len(picked) == 20
    assert tv_distance(marginal(chosen, "block"), marginal(rows, "block")) < 0.05


def test_balanced_subsample_returns_everything_below_the_cap():
    rows = [{"crop_id": "a", "block": "naip", "family": "forest",
             "season": "summer", "provider": "p", "admin_region": "R"}]
    assert balanced_subsample(rows, cap=10, reference=rows) == ("a",)


def test_balanced_subsample_spreads_providers_inside_a_cell():
    rows = []
    for i in range(30):
        rows.append({"crop_id": f"c{i:02d}", "block": "naip", "family": "forest",
                     "season": "summer", "provider": "big" if i < 25 else "small",
                     "admin_region": "R0"})
    picked = set(balanced_subsample(rows, cap=6, reference=rows))
    chosen = [r for r in rows if r["crop_id"] in picked]
    assert sum(1 for r in chosen if r["provider"] == "small") >= 2


def test_make_splits_assigns_every_surviving_crop_exactly_once():
    cands = make_pool(120, block="naip", step=25_000.0, per_row=12)
    families = {c.crop_id: "agriculture" for c in cands}
    seasons = {c.crop_id: "summer" for c in cands}
    res = make_splits(cands, families=families, seasons=seasons, cap=10)
    assert set(res.assignment) | {cid for cid, _ in res.discarded} == \
        {c.crop_id for c in cands}
    assert sum(res.counts.values()) == len(res.assignment)


def test_make_splits_never_leaves_two_splits_within_ten_kilometres():
    cands = make_pool(120, block="naip", step=25_000.0, per_row=12)
    families = {c.crop_id: "agriculture" for c in cands}
    seasons = {c.crop_id: "summer" for c in cands}
    res = make_splits(cands, families=families, seasons=seasons, cap=10)
    d = res.min_inter_split_distance_m
    assert d is None or d >= BUFFER_M


def test_make_splits_caps_the_eval_splits_and_reports_an_undersized_one():
    cands = make_pool(120, block="naip", step=25_000.0, per_row=12)
    families = {c.crop_id: "agriculture" for c in cands}
    seasons = {c.crop_id: "summer" for c in cands}
    res = make_splits(cands, families=families, seasons=seasons, cap=2)
    assert res.counts["val"] <= 2
    assert res.counts["test"] <= 2
    kinds = {(s.kind, s.split) for s in res.shortfalls}
    for split in ("val", "test"):
        if res.counts[split] < 2:
            assert ("eval_split_undersized", split) in kinds


def test_make_splits_is_deterministic():
    cands = make_pool(60, block="naip", step=25_000.0, per_row=6)
    families = {c.crop_id: "agriculture" for c in cands}
    seasons = {c.crop_id: "summer" for c in cands}
    kw = dict(families=families, seasons=seasons, cap=10)
    a = make_splits(cands, **kw)
    b = make_splits(cands, **kw)
    assert a.assignment == b.assignment
    assert a.discarded == b.discarded


def test_balance_is_reported_per_split_on_every_dimension():
    cands = make_pool(60, block="naip", step=25_000.0, per_row=6)
    families = {c.crop_id: "agriculture" for c in cands}
    seasons = {c.crop_id: "summer" for c in cands}
    res = make_splits(cands, families=families, seasons=seasons, cap=10)
    for split, dims in res.balance.items():
        assert set(dims) == {"block", "family", "season", "provider",
                             "admin_region"}
        assert all(0.0 <= v <= 1.0 for v in dims.values())
    assert MAX_BALANCE_TV == 0.10
