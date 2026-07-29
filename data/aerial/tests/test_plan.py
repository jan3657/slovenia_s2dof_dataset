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
from data.aerial.probe.checks import GATING_CHECKS, CheckResult
from data.aerial.probe.runner import ProbeRecord, ProbeStore
from data.aerial.sources.loader import DEFAULT_REGISTRY_PATH, load_registry
from data.aerial.sources.schema import RIGHTS, AccessRoute, Licence, Product, Registry, Source


def _differentiating_registry_and_store(tmp_path):
    """A single product that `release_ready` approves overall, but whose
    rights are NOT uniformly `allow`: `redistribute_pixels_crops` is
    `conditional`, `condition_satisfied: true`. `legal_gate`/`release_ready`
    treat an explicit `allow` and a satisfied `conditional` as equally
    permissive - that is by design, the licence gate's own job - so this is
    the only way to make `reachable_km2(..., allow_only=True)` diverge from
    `reachable_km2(..., allow_only=False)`. Every other test in this module
    runs the real, no-probes registry, where every route is gate-blocked
    regardless of rights and both figures are always 0/0 - so on its own
    that suite would still pass if the `if allow_only: ... continue` branch
    in `reachable_km2` were inverted, always-true, or always-false (fix
    round 1, IMPORTANT 1).

    Uses source/product ids ("si_dof"/"dof050") that already have an entry
    in `COVERAGE_KM2` (20,273.0 km^2), so the divergence is visible as a
    real, non-zero number rather than 0 vs 0.

    Also attaches a passing `throughput` check (500.0 km^2/hour) to the same
    probe record, so this fixture doubles as the differentiating scenario
    for the per-route throughput reporting (fix round 1, IMPORTANT 2).
    """
    rights = {name: {"decision": "allow", "evidence": ["ev_x"],
                     "reviewed_on": "2026-07-29"} for name in RIGHTS}
    rights["redistribute_pixels_crops"] = {
        "decision": "conditional",
        "condition": "attribution displayed in-product",
        "condition_satisfied": True,
        "evidence": ["ev_x"],
    }
    rights["redistribute_model_outputs"] = {"decision": "unknown"}
    rights["redistribute_weights"] = {"decision": "unknown"}
    lic = Licence(id="lic", instrument="Test Licence", spdx=None,
                 snapshot_id="lic@2026-07-29", source_url="https://x",
                 text_sha256="a" * 64,
                 attribution={"required": True, "string": "© Test"},
                 rights=rights)
    route = AccessRoute(id="wms", rendered=True, verification="verified_2026-07-29",
                        delivered_gsd_m=0.5,
                        discovery={"driver": "ogc_wms_caps", "endpoint": "https://x"},
                        transport={"driver": "https", "auth": "none"},
                        raster={"driver": "wms_getmap"})
    prod = Product(id="dof050", geometry="ortho", native_gsd_m={"min": 0.5, "max": 0.5},
                  bands=["R", "G", "B"], bit_depth=8,
                  compression={"codec": "jpeg", "quality": 90, "lossy": True},
                  licence="lic@2026-07-29",
                  acquisition={"level": "tile", "precision": "day",
                              "provenance": "external_table"},
                  training_suitability={"rating": "preferred", "reasons": ["anchor"]},
                  access_routes=[route])
    src = Source(id="si_dof", name="Test SI DOF", block="si_neighbours",
                countries=["SI"], products=[prod])
    reg = Registry(licences={"lic": lic}, sources=[src])

    store = ProbeStore(tmp_path)
    store.write(ProbeRecord(
        run_id="run_1", source_id="si_dof", product_id="dof050", route_id="wms",
        started_utc="2026-07-29T00:00:00Z",
        checks=[CheckResult(name=n, status="pass") for n in GATING_CHECKS] +
               [CheckResult(name="throughput", status="pass",
                            metrics={"km2_per_hour": 500.0})],
        route_probed=True))
    return reg, store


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
    """Strengthened per fix-round-1 review: the original version of this
    test only grepped for the substrings "allow-only" and "total" appearing
    somewhere in the document, which the real no-probes registry (both
    figures always 0) would satisfy even if the two columns were swapped,
    duplicated, or always equal. Using the differentiating fixture, assert
    the two DIFFERENT values appear in the SAME table row."""
    reg, store = _differentiating_registry_and_store(tmp_path)
    md = feasibility_report(reg, store)
    assert "allow-only" in md.lower()
    assert "total" in md.lower()
    row = next(line for line in md.splitlines() if line.startswith("| si_neighbours "))
    cols = [c.strip() for c in row.strip("|").split("|")]
    assert cols[0] == "si_neighbours"
    assert cols[2] == "0"           # allow-only km²
    assert cols[3] == "20,273"      # total km²
    assert cols[2] != cols[3]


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
    # Match the "Reachable area by block" table rows exactly by their first
    # column, not by substring - the per-route throughput table's route
    # labels (e.g. "us_naip/naip_visualization/s3_cog") also contain block
    # names as substrings ("naip") and would otherwise be double-counted.
    table_rows = [
        line for line in md.splitlines()
        if line.startswith("|") and line.strip("|").split("|")[0].strip() in BLOCK_SHARES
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


# --- Fix round 1 (review): IMPORTANT 1 - the allow-only/total split ------
#
# Every test above this point runs against the real registry with an empty
# probe store, where every route is gate-blocked regardless of rights, so
# reachable_km2's allow_only=True and allow_only=False branches are always
# both exactly 0.0. That suite would pass even if the `if allow_only: ...
# continue` filter in reachable_km2 were inverted, always-true, or
# always-false. These tests use `_differentiating_registry_and_store`, a
# product that is release_ready but not uniformly `allow`, to prove the
# branch does something real.

def test_allow_only_and_total_diverge_when_a_right_is_conditional(tmp_path):
    reg, store = _differentiating_registry_and_store(tmp_path)
    allow = reachable_km2(reg, store, DEFAULT_USES, allow_only=True)
    total = reachable_km2(reg, store, DEFAULT_USES, allow_only=False)
    assert allow["si_neighbours"] == pytest.approx(0.0)
    assert total["si_neighbours"] == pytest.approx(20_273.0)
    assert allow != total


# --- Fix round 1 (review): IMPORTANT 2 - per-route km²/hour ---------------
#
# design §12 requires the report to state "per-route km²/hour" and whether
# the Tier 1 target is reachable and from where. transfer_hours existed but
# was never called from feasibility_report, and no throughput figure
# appeared in the generated markdown at all.

def test_report_shows_measured_throughput_and_the_implied_hours(tmp_path):
    reg, store = _differentiating_registry_and_store(tmp_path)
    md = feasibility_report(reg, store)
    row = next(line for line in md.splitlines() if line.startswith("| si_dof/dof050/wms "))
    expected_hours = transfer_hours(TIER1_KM2, 500.0)
    assert "500.0" in row
    assert f"{expected_hours:,.1f}" in row


def test_report_says_not_measured_when_no_throughput_probe_exists(tmp_path):
    """The real registry with an empty probe store has no throughput
    measurement for any route at all - the report must say so explicitly,
    never print a bare 0 that would read as a real (if bad) measurement."""
    reg = load_registry(DEFAULT_REGISTRY_PATH)
    md = feasibility_report(reg, ProbeStore(tmp_path))
    throughput_rows = [
        line for line in md.splitlines()
        if line.startswith("| si_dof/") or line.startswith("| us_naip/")
        or line.startswith("| at_basemap/")
    ]
    assert throughput_rows, "expected at least one per-route throughput row"
    for row in throughput_rows:
        assert "not measured" in row


# --- Fix round 1 (review): Minor 1 - block_targets guards the share sum ---

def test_block_targets_raises_if_block_shares_no_longer_sum_to_one(monkeypatch):
    import data.aerial.plan as plan_mod
    monkeypatch.setattr(plan_mod, "BLOCK_SHARES", {"a": 0.5, "b": 0.6})
    with pytest.raises(ValueError):
        plan_mod.block_targets()


# --- Fix round 1 (review): Minor 2 - reachable_km2 rejects unknown blocks -

def test_reachable_km2_raises_for_a_source_with_an_unknown_block(tmp_path):
    reg, store = _differentiating_registry_and_store(tmp_path)
    bad_src = reg.sources[0].model_copy(update={"block": "not_a_real_block"})
    bad_reg = reg.model_copy(update={"sources": [bad_src]})
    with pytest.raises(ValueError):
        reachable_km2(bad_reg, store, DEFAULT_USES, allow_only=False)
