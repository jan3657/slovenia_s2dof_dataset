"""Feasibility planner tests.

    python -m pytest data/aerial/tests/test_plan.py -v
"""
from __future__ import annotations

from pathlib import Path

import pytest

from data.aerial.plan import (
    BLOCK_SHARES, CROP_KM2, TIER1_CROPS, TIER1_KM2, block_targets,
    feasibility_report, reachable_km2, transfer_hours,
)
from data.aerial.gate import DEFAULT_USES
from data.aerial.probe.runner import ProbeStore
from data.aerial.sources.loader import DEFAULT_REGISTRY_PATH, load_registry


def test_block_shares_sum_to_one():
    assert sum(BLOCK_SHARES.values()) == pytest.approx(1.0)


def test_tier1_area_matches_the_spec_arithmetic():
    """250,000 non-overlapping 1024^2 @ 1 m crops = ~262,144 km^2."""
    assert TIER1_KM2 == pytest.approx(TIER1_CROPS * CROP_KM2)
    assert TIER1_KM2 == pytest.approx(262_144.0, rel=1e-6)


def test_block_targets_split_the_total_by_share():
    t = block_targets()
    assert t["naip"] == pytest.approx(TIER1_KM2 * 0.35)
    assert t["si_neighbours"] == pytest.approx(TIER1_KM2 * 0.20)
    assert sum(t.values()) == pytest.approx(TIER1_KM2)


def test_block_targets_scale_with_crop_count():
    assert block_targets(1000)["naip"] == pytest.approx(1000 * CROP_KM2 * 0.35)


def test_transfer_hours_is_area_over_rate():
    assert transfer_hours(1000.0, 250.0) == pytest.approx(4.0)


def test_transfer_hours_is_infinite_at_zero_rate():
    assert transfer_hours(1000.0, 0.0) == float("inf")


def test_report_names_every_block(tmp_path):
    reg = load_registry(DEFAULT_REGISTRY_PATH)
    md = feasibility_report(reg, ProbeStore(tmp_path))
    for block in BLOCK_SHARES:
        assert block in md


def test_report_states_allow_only_and_total_side_by_side(tmp_path):
    reg = load_registry(DEFAULT_REGISTRY_PATH)
    md = feasibility_report(reg, ProbeStore(tmp_path))
    assert "allow-only" in md.lower()
    assert "total" in md.lower()


def test_report_flags_unmet_blocks_when_nothing_is_probed(tmp_path):
    """With no probe records nothing is release_ready, so every block is unmet."""
    reg = load_registry(DEFAULT_REGISTRY_PATH)
    md = feasibility_report(reg, ProbeStore(tmp_path))
    assert "UNMET" in md


def test_report_records_excluded_and_pending_sources(tmp_path):
    reg = load_registry(DEFAULT_REGISTRY_PATH)
    md = feasibility_report(reg, ProbeStore(tmp_path))
    assert "hr_dgu" in md and "fr_ign" in md


# --- Specific-hazard coverage -------------------------------------------
#
# These lock in the honest Phase 0 answer for the *actual* repo state (real
# registry, zero probe records on disk): nothing is release_ready, so
# nothing is gate-passing, so reachable km^2 must be exactly zero in every
# block and every block must be reported UNMET. This must never be tuned to
# look better - an honest UNMET here is the deliverable.

def test_reachable_km2_is_zero_for_every_block_with_no_probes():
    reg = load_registry(DEFAULT_REGISTRY_PATH)
    store = ProbeStore(Path("/nonexistent-probe-root-for-test"))
    allow = reachable_km2(reg, store, DEFAULT_USES, allow_only=True)
    total = reachable_km2(reg, store, DEFAULT_USES, allow_only=False)
    assert set(allow) == set(BLOCK_SHARES)
    assert all(v == 0.0 for v in allow.values())
    assert all(v == 0.0 for v in total.values())


def test_every_block_is_unmet_with_no_probes(tmp_path):
    reg = load_registry(DEFAULT_REGISTRY_PATH)
    md = feasibility_report(reg, ProbeStore(tmp_path))
    table_rows = [
        line for line in md.splitlines()
        if line.startswith("|") and any(block in line for block in BLOCK_SHARES)
    ]
    assert len(table_rows) == len(BLOCK_SHARES)
    for row in table_rows:
        assert "UNMET" in row, f"expected UNMET in row: {row}"


def test_under_covered_block_is_flagged_unmet_even_when_raw_coverage_is_huge(tmp_path):
    """naip's raw COVERAGE_KM2 figure (8,080,000 km^2) dwarfs its target
    (~91,750 km^2) - if the report naively compared target to declared
    coverage it would read 'ok'. With no probe records every naip route is
    gate-blocked, so reachable is 0 and the row must still read UNMET: the
    gate, not the raw coverage figure, decides the status."""
    reg = load_registry(DEFAULT_REGISTRY_PATH)
    md = feasibility_report(reg, ProbeStore(tmp_path))
    naip_rows = [line for line in md.splitlines() if line.startswith("| naip ")]
    assert len(naip_rows) == 1
    assert "UNMET" in naip_rows[0]
    assert "| naip | 91,750 | 0 | 0 | **UNMET** |" == naip_rows[0]


def test_transfer_hours_is_not_negative_at_negative_rate():
    """A zero or negative rate must not silently return a negative
    duration - it must return the same fail-safe (inf) as the zero case."""
    result = transfer_hours(1000.0, -5.0)
    assert result == float("inf")
    assert result >= 0
