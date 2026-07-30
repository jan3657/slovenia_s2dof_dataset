"""Tests over the real registry.yaml — the shipped data, not a fixture.

    python -m pytest data/aerial/tests/test_registry_data.py -v
"""
from __future__ import annotations

import hashlib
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
    assert {s.id for s in registry.sources} == {"us_naip", "si_dof", "at_basemap",
                                                "nz_linz"}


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


def test_si_dof_pending_routes_are_never_usable(registry):
    """Replaces test_si_dof_has_only_the_verified_wms_route_usable, whose
    assertion ("gurs_wms is the only non-pending SI route") was a Phase 0
    statement of which SI routes had been probed by then - Wave A Task 9
    probes a second one. The invariant that actually matters is kept, and
    strengthened from a string comparison into the gate's own verdict: a
    route with no real probe behind it may not be selected."""
    from data.aerial.gate import route_usable
    from data.aerial.probe.runner import ProbeStore
    si = next(s for s in registry.sources if s.id == "si_dof")
    prod = next(p for p in si.products if p.id == "dof050")
    store = ProbeStore(ROOT / "probes")
    pending = [r for r in prod.access_routes if r.verification == "pending"]
    assert pending, "the test only means something while a pending SI route exists"
    for route in pending:
        assert route_usable(route, store, "si_dof", "dof050").ok is False, route.id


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
    """Parent §4 (V1.3): admission binds on native GSD being 1.0 m or finer,
    with deliberately NO lower bound - the V1.2 0.25 m floor was withdrawn
    because it rejected imagery *sharper* than 0.25 m while admitting a
    rendered Web-Mercator copy of the same photography. `native_gsd_m` must
    still be strictly greater than 0; a non-positive GSD is a corrupt record,
    not fine imagery."""
    for src in registry.sources:
        for prod in src.products:
            assert 0.0 < prod.native_gsd_m.min <= prod.native_gsd_m.max <= 1.0, prod.id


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


# --- Wave A, Task 1: NAIP Planetary Computer ---------------------------------

def test_naip_has_an_anonymous_planetary_computer_product(registry):
    naip = next(s for s in registry.sources if s.id == "us_naip")
    pc = next(p for p in naip.products if p.id == "naip_pc")
    route = next(r for r in pc.access_routes if r.id == "pc_blob_cog")
    assert route.transport.driver == "https"
    assert route.transport.auth == "none"
    assert route.transport.host_pin == "naipeuwest.blob.core.windows.net"
    assert route.preference == 1
    assert route.raster.driver == "cog"
    assert route.discovery.driver == "stac"


def test_the_requester_pays_naip_routes_are_retained_but_demoted(registry):
    """They 403 anonymously; they stay recorded, ranked below the PC route."""
    naip = next(s for s in registry.sources if s.id == "us_naip")
    rp = [(p.id, r) for p in naip.products for r in p.access_routes
          if r.transport.auth == "requester_pays"]
    assert {p for p, _ in rp} == {"naip_visualization", "naip_analytic", "naip_source"}
    for prod_id, route in rp:
        assert route.preference == 2, prod_id


def test_naip_attribution_names_usda_not_the_aws_registry_template(registry):
    """registry.opendata.aws auto-generates 'NAIP on AWS was accessed on DATE
    from ...' for every dataset; the upstream naip.yaml has no Citation field,
    so that string is not USDA-authored and is wrong for a Microsoft-hosted
    fetch."""
    lic = registry.licences["us_naip_pd_attrib"]
    assert "NAIP on AWS" not in (lic.attribution.string or "")
    assert "USDA Farm Service Agency" in (lic.attribution.string or "")
    assert "Aerial Photography Field Office" in (lic.attribution.string or "")


def test_naip_pc_route_evidence_is_recorded(registry, stores):
    _, ev = stores
    naip = next(s for s in registry.sources if s.id == "us_naip")
    pc = next(p for p in naip.products if p.id == "naip_pc")
    route = next(r for r in pc.access_routes if r.id == "pc_blob_cog")
    assert set(route.transport.evidence) == {"ev_naip_pc_anon_01", "ev_naip_attrib_usda_01"}
    for ev_id in route.transport.evidence:
        assert ev.exists(ev_id)
        assert ev.load(ev_id).quote.strip()


def test_naip_pc_evidence_quotes_appear_verbatim_in_their_own_archives(stores):
    """An evidence id is worth citing only if the archived snapshot it names
    actually contains the quoted words and still hashes to the recorded
    digest. A quote that is not a literal substring of its own archive is an
    unbacked claim, however plausible it reads."""
    _, ev = stores
    for ev_id in ("ev_naip_pc_anon_01", "ev_naip_attrib_usda_01"):
        rec = ev.load(ev_id)
        assert rec.archived_path, ev_id
        raw = Path(rec.archived_path).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == rec.sha256, ev_id
        assert rec.quote in raw.decode("utf-8"), ev_id


def test_naip_pc_route_is_verified_and_release_ready(registry):
    from data.aerial.gate import release_ready
    from data.aerial.probe.runner import ProbeStore
    naip = next(s for s in registry.sources if s.id == "us_naip")
    pc = next(p for p in naip.products if p.id == "naip_pc")
    route = next(r for r in pc.access_routes if r.id == "pc_blob_cog")
    assert route.verification == "verified_2026-07-30"
    res = release_ready(registry, naip, pc, ProbeStore(ROOT / "probes"),
                        ("train_research", "redistribute_pixels_crops"))
    assert res.ok, res.reasons


def test_the_naip_pc_overview_fidelity_is_the_measured_value_not_unknown(registry):
    """Design §8.2: overview fidelity is measured per route, never assumed.
    Probe run_2026-07-30T08-47-15Z measured 44.47 / 44.52 / 54.79 dB across
    the three AOIs, so the conservative route-level classification is
    `lossy` - the worst window sits just under the 45 dB `safe` threshold."""
    naip = next(s for s in registry.sources if s.id == "us_naip")
    pc = next(p for p in naip.products if p.id == "naip_pc")
    route = next(r for r in pc.access_routes if r.id == "pc_blob_cog")
    assert route.raster.overview_fidelity == "lossy"


# --- Wave A, Task 6: NZ LINZ nz-imagery --------------------------------------

def test_nz_linz_anchors_the_southern_block(registry):
    nz = next(s for s in registry.sources if s.id == "nz_linz")
    assert nz.block == "southern"
    assert nz.countries == ["NZ"]
    prod = next(p for p in nz.products if p.id == "nz_imagery")
    assert prod.native_gsd_m.min == 0.25 and prod.native_gsd_m.max == 0.25


def test_nz_licence_is_cc_by_40_international_not_a_new_zealand_port(registry):
    lic = registry.licences["nz_linz_ccby40"]
    assert lic.spdx == "CC-BY-4.0"
    assert "International" in lic.instrument
    assert "New Zealand" not in lic.instrument


def test_nz_attribution_names_the_per_survey_licensor_not_linz(registry):
    """LINZ does not own the copyright in all of this imagery and the dataset's
    own registry entry credits "(insert the licensor)" (ev_nz_licensor_01)."""
    lic = registry.licences["nz_linz_ccby40"]
    assert "[licensor]" in (lic.attribution.string or "")
    assert (lic.attribution.condition or "").strip()
    assert "licensor" in (lic.attribution.condition or "")


def test_nz_rights_cite_the_archived_cc_by_legal_code(registry, stores):
    lic_store, ev = stores
    lic = registry.licences["nz_linz_ccby40"]
    for name, right in lic.rights.items():
        if right.decision == "allow":
            assert right.evidence == ["ev_nz_linz_ccby_01"], name
    assert ev.load("ev_nz_linz_ccby_01").quote in lic_store.load(lic.snapshot_id).text


def test_nz_route_is_anonymous_static_stac_and_not_requester_pays(registry):
    nz = next(s for s in registry.sources if s.id == "nz_linz")
    route = next(r for p in nz.products for r in p.access_routes if r.id == "s3_static_cog")
    assert route.discovery.driver == "stac_static"
    assert route.transport.driver == "https" and route.transport.auth == "none"
    assert route.raster.driver == "cog"
    assert route.rendered is False


def test_nz_overviews_are_declared_lossy_and_evidenced(registry, stores):
    """LINZ COGs use lossless WEBP for the main image and LOSSY WEBP for
    overviews (ev_linz_webp_01), so the bandwidth optimisation does not apply
    to this route."""
    _, ev = stores
    nz = next(s for s in registry.sources if s.id == "nz_linz")
    route = next(r for p in nz.products for r in p.access_routes if r.id == "s3_static_cog")
    assert route.raster.overview_fidelity == "lossy"
    assert "ev_linz_webp_01" in route.transport.evidence
    assert ev.exists("ev_linz_webp_01")


def test_nz_acquisition_precision_is_range_and_the_limit_is_recorded(registry):
    """Item datetime is null and start/end repeat the collection's whole
    flying season, so per-tile dates are a range. Parent §8 season quotas may
    not be computed from `precision: range` alone (design §9)."""
    nz = next(s for s in registry.sources if s.id == "nz_linz")
    prod = next(p for p in nz.products if p.id == "nz_imagery")
    assert prod.acquisition.precision == "range"
    assert any("season" in r for r in prod.training_suitability.reasons)


def test_nz_evidence_quotes_appear_verbatim_in_their_own_archives(stores):
    """An evidence id is worth citing only if the archived snapshot it names
    actually contains the quoted words and still hashes to the recorded
    digest."""
    _, ev = stores
    for ev_id in ("ev_nz_linz_ccby_01", "ev_nz_licensor_01"):
        rec = ev.load(ev_id)
        assert rec.archived_path, ev_id
        raw = Path(rec.archived_path).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == rec.sha256, ev_id
        assert rec.quote in raw.decode("utf-8"), ev_id


def test_nz_linz_is_release_ready_and_gives_southern_a_product(registry):
    from data.aerial.gate import release_ready
    from data.aerial.probe.runner import ProbeStore
    nz = next(s for s in registry.sources if s.id == "nz_linz")
    prod = next(p for p in nz.products if p.id == "nz_imagery")
    assert next(r for r in prod.access_routes
                if r.id == "s3_static_cog").verification == "verified_2026-07-30"
    res = release_ready(registry, nz, prod, ProbeStore(ROOT / "probes"),
                        ("train_research", "train_commercial",
                         "redistribute_pixels_crops"))
    assert res.ok, res.reasons
    assert nz.block == "southern"


def test_nz_probe_record_resolved_a_licensor_for_every_selected_collection():
    from data.aerial.probe.runner import ProbeStore
    rec = ProbeStore(ROOT / "probes").latest("nz_linz", "nz_imagery", "s3_static_cog")
    assert rec is not None
    check = next(c for c in rec.checks if c.name == "licensor_resolved")
    assert check.status == "pass", check.detail
    assert check.metrics["distinct_licensors"]


def test_nz_probe_record_reports_season_unknown_rather_than_inventing_one():
    """A flying-season range is not a season. The probe records "unknown" for
    every AOI, and the product's own reasons say so."""
    from data.aerial.probe.runner import ProbeStore
    rec = ProbeStore(ROOT / "probes").latest("nz_linz", "nz_imagery", "s3_static_cog")
    assert rec is not None
    check = next(c for c in rec.checks if c.name == "season_unknown_note")
    seasons = check.metrics["season_by_aoi"]
    assert seasons and set(seasons.values()) == {"unknown"}


def test_nz_probe_record_says_what_the_bounded_walk_left_unexamined():
    """A bounded static-catalog walk that does not report its bound reads as
    complete national coverage when it is nothing of the kind."""
    from data.aerial.probe.runner import ProbeStore
    rec = ProbeStore(ROOT / "probes").latest("nz_linz", "nz_imagery", "s3_static_cog")
    assert rec is not None
    disc = next(c for c in rec.checks if c.name == "discovery")
    walk = disc.metrics["walk_stats_by_aoi"]
    assert walk
    for aoi, stats in walk.items():
        assert set(stats) == {"children_total", "examined", "matched",
                              "cap_reached", "unexamined"}, aoi
        assert stats["matched"] >= 1, aoi


# --- Wave A, Task 9: SI DOF native download route ---------------------------

def test_si_dof_native_route_is_preference_1_and_the_wms_is_retained(registry):
    si = next(s for s in registry.sources if s.id == "si_dof")
    prod = next(p for p in si.products if p.id == "dof050")
    by_id = {r.id: r for r in prod.access_routes}
    assert set(by_id) == {"jv_download_dof", "gurs_wms", "jgp_bulk"}
    assert by_id["jv_download_dof"].preference == 1
    assert by_id["jv_download_dof"].rendered is False
    assert by_id["gurs_wms"].preference == 2
    assert by_id["gurs_wms"].verification == "verified_2026-07-29"
    assert by_id["jgp_bulk"].verification == "pending"


def test_si_dof_native_route_uses_the_wfs_index_and_the_whole_file_geotiff(registry):
    si = next(s for s in registry.sources if s.id == "si_dof")
    route = next(r for p in si.products for r in p.access_routes
                 if r.id == "jv_download_dof")
    assert route.discovery.driver == "wfs_feature"
    assert route.discovery.endpoint == "https://ipi.eprostor.gov.si/wfs-si-gurs/wfs"
    assert route.transport.driver == "https" and route.transport.auth == "none"
    assert route.raster.driver == "geotiff"
    assert route.raster.overview_fidelity == "unknown"
    assert "ev_si_jv_native_01" in route.transport.evidence


def test_si_dof_source_compression_is_uncompressed_as_measured(registry):
    """The old value (jpeg q90) described the WMS's transit encoding. The
    product-level field is the codec AT SOURCE, and the native sheet reports
    compress=None."""
    si = next(s for s in registry.sources if s.id == "si_dof")
    prod = next(p for p in si.products if p.id == "dof050")
    assert prod.compression.codec == "none"
    assert prod.compression.lossy is False


def test_si_dof_acquisition_provenance_now_names_the_wfs_survey_year(registry):
    si = next(s for s in registry.sources if s.id == "si_dof")
    prod = next(p for p in si.products if p.id == "dof050")
    assert prod.acquisition.provenance in ("ttn5_formula", "wfs_leto_snemanja")
    assert "LETO_SNEMANJA" in (si.notes or "")


def test_si_jv_native_evidence_quote_appears_verbatim_in_its_own_archive(stores):
    _, ev = stores
    rec = ev.load("ev_si_jv_native_01")
    assert rec.archived_path
    raw = Path(rec.archived_path).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == rec.sha256
    assert rec.quote in raw.decode("utf-8")


def test_si_dof_native_route_is_verified_and_the_product_stays_release_ready(registry):
    from data.aerial.gate import release_ready, route_usable
    from data.aerial.probe.runner import ProbeStore
    si = next(s for s in registry.sources if s.id == "si_dof")
    prod = next(p for p in si.products if p.id == "dof050")
    store = ProbeStore(ROOT / "probes")
    native = next(r for r in prod.access_routes if r.id == "jv_download_dof")
    assert native.verification == "verified_2026-07-30"
    assert route_usable(native, store, "si_dof", "dof050").ok
    res = release_ready(registry, si, prod, store,
                        ("train_research", "train_commercial",
                         "redistribute_pixels_crops"))
    assert res.ok, res.reasons


def test_si_dof_native_probe_recorded_the_footprint_band_finding():
    from data.aerial.probe.runner import ProbeStore
    rec = ProbeStore(ROOT / "probes").latest("si_dof", "dof050", "jv_download_dof")
    assert rec is not None
    note = next(c for c in rec.checks if c.name == "footprint_band_note")
    assert "not NIR" in note.detail
    # Both probed windows contain real footprint holes, so the mask is doing
    # work on this route rather than being a constant opaque alpha.
    assert note.metrics and all(0.0 < v < 1.0 for v in note.metrics.values())


def test_si_dof_native_probe_read_three_bands_in_the_sheets_own_crs():
    from data.aerial.probe.runner import ProbeStore
    rec = ProbeStore(ROOT / "probes").latest("si_dof", "dof050", "jv_download_dof")
    assert rec is not None
    georef = [c for c in rec.checks if c.name == "georeferencing"]
    assert georef and all(c.status == "pass" and c.metrics["crs_honoured"]
                          for c in georef)
    reads = [c for c in rec.checks if c.name == "native_read"]
    assert reads and all(c.status == "pass" and c.metrics["shape"][2] == 3
                         for c in reads)
