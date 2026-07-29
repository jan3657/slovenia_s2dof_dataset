"""Tests over the real registry.yaml — the shipped data, not a fixture.

    python -m pytest data/aerial/tests/test_registry_data.py -v
"""
from __future__ import annotations

from pathlib import Path

import pytest

from data.aerial.sources.loader import (
    DEFAULT_REGISTRY_PATH, iter_routes, load_registry, schema_valid,
)
from data.aerial.sources.stores import EvidenceStore, LicenceStore

ROOT = Path("data/aerial/sources")


@pytest.fixture(scope="module")
def registry():
    return load_registry(DEFAULT_REGISTRY_PATH)


@pytest.fixture(scope="module")
def stores():
    return LicenceStore(ROOT / "licences"), EvidenceStore(ROOT / "evidence")


def test_registry_is_schema_valid_with_no_errors(registry, stores):
    lic, ev = stores
    errors = [i for i in schema_valid(registry, licence_store=lic, evidence_store=ev)
              if i.level == "error"]
    assert errors == [], f"schema_valid errors: {errors}"


def test_first_source_set_is_exactly_as_planned(registry):
    assert {s.id for s in registry.sources} == {"us_naip", "si_dof", "at_basemap"}


def test_worldcover_is_a_stratification_source_not_an_imagery_source(registry):
    """10 m would fail the 0.25-1.0 m imagery rule; it belongs in its own block."""
    assert {s.id for s in registry.stratification_sources} == {"esa_worldcover"}
    assert "esa_worldcover" not in {s.id for s in registry.sources}


def test_naip_licence_is_public_domain_with_attribution_not_cc0(registry):
    lic = registry.licences["us_naip_pd_attrib"]
    assert lic.instrument == "US Public Domain with Attribution"
    assert lic.spdx is None
    assert lic.attribution.required is True


def test_naip_buckets_are_all_requester_pays(registry):
    naip = next(s for s in registry.sources if s.id == "us_naip")
    for prod in naip.products:
        for route in prod.access_routes:
            if route.transport.driver == "s3":
                assert route.transport.auth == "requester_pays", prod.id


def test_si_dof_has_only_the_verified_wms_route_usable(registry):
    """Global constraint: only the verified SI DOF WMS route may be used."""
    si = next(s for s in registry.sources if s.id == "si_dof")
    prod = next(p for p in si.products if p.id == "dof050")
    verified = [r for r in prod.access_routes if r.verification != "pending"]
    assert [r.id for r in verified] == ["gurs_wms"]
    assert verified[0].raster.driver == "wms_getmap"


def test_si_dof_jgp_bulk_route_is_pending(registry):
    si = next(s for s in registry.sources if s.id == "si_dof")
    prod = next(p for p in si.products if p.id == "dof050")
    jgp = next(r for r in prod.access_routes if r.id == "jgp_bulk")
    assert jgp.verification == "pending"


def test_si_dof_does_not_claim_dof025_or_nir(registry):
    """Design §5.4: these are unverified and must not be encoded as products."""
    si = next(s for s in registry.sources if s.id == "si_dof")
    assert {p.id for p in si.products} == {"dof050"}


def test_austria_route_is_level_19_and_not_rendered_free(registry):
    at = next(s for s in registry.sources if s.id == "at_basemap")
    prod = at.products[0]
    route = next(r for r in prod.access_routes if r.id == "wmts_z19")
    assert route.raster.level == 19
    assert route.rendered is True


def test_austria_route_quality_is_unset_until_measured(registry):
    """Global constraint: no fidelity claim without measurement."""
    at = next(s for s in registry.sources if s.id == "at_basemap")
    for route in at.products[0].access_routes:
        assert route.route_quality is None


def test_austria_transport_pins_a_single_host(registry):
    """maps2.wien.gv.at 503s through this proxy (design §5.8)."""
    at = next(s for s in registry.sources if s.id == "at_basemap")
    route = next(r for r in at.products[0].access_routes if r.id == "wmts_z19")
    assert route.transport.host_pin == "maps.wien.gv.at"


def test_every_product_native_gsd_is_within_the_admission_band(registry):
    for src in registry.sources:
        for prod in src.products:
            assert 0.25 <= prod.native_gsd_m.min <= prod.native_gsd_m.max <= 1.0, prod.id


def test_weights_and_output_rights_are_unknown_everywhere(registry):
    """Deferred question 4: both stay unknown project-wide until reviewed."""
    for lic in registry.licences.values():
        assert lic.rights["redistribute_weights"].decision == "unknown"
        assert lic.rights["redistribute_model_outputs"].decision == "unknown"


def test_excluded_sources_are_recorded_with_reasons(registry):
    assert set(registry.excluded) >= {"hr_dgu", "hu_lechner", "de_bkg_dop20"}
    for reason in registry.excluded.values():
        assert reason.strip()


def test_pending_candidates_are_recorded_but_not_sources(registry):
    ids = {s.id for s in registry.sources}
    assert "fr_ign" in " ".join(registry.pending_candidates)
    assert "fr_ign" not in ids


def test_every_licence_snapshot_file_exists_and_verifies(registry, stores):
    lic_store, _ = stores
    for lic in registry.licences.values():
        assert lic_store.verify(lic.snapshot_id) is True


def test_every_route_declares_a_delivered_gsd(registry):
    for _, _, route in iter_routes(registry):
        assert route.delivered_gsd_m > 0
