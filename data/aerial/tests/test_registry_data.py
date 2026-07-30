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
    """Re-pointed by Wave A Task 3 (`de_niedersachsen`) and Task 4
    (`ch_swisstopo`). The rule the test encodes - the shipped source list is
    exactly what was planned, never a superset that grew by accident - is
    unchanged."""
    assert {s.id for s in registry.sources} == {
        "us_naip", "si_dof", "at_basemap", "de_niedersachsen", "ch_swisstopo"}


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


# --- Wave A, Task 3: Niedersachsen DOP20 -------------------------------------

def test_niedersachsen_anchors_the_eu_rest_block(registry):
    ni = next(s for s in registry.sources if s.id == "de_niedersachsen")
    assert ni.block == "eu_rest"
    assert ni.countries == ["DE"]
    prod = next(p for p in ni.products if p.id == "dop20")
    assert prod.native_gsd_m.min == 0.2 and prod.native_gsd_m.max == 0.2
    assert prod.bands == ["R", "G", "B"]


def test_niedersachsen_route_needs_no_credential(registry):
    ni = next(s for s in registry.sources if s.id == "de_niedersachsen")
    route = next(r for p in ni.products for r in p.access_routes if r.id == "stac_cog")
    assert route.transport.driver == "https" and route.transport.auth == "none"
    assert route.discovery.driver == "stac_items"
    assert route.raster.driver == "cog"
    assert route.rendered is False


def test_niedersachsen_declares_its_source_codec_as_measured(registry):
    """rasterio on dop20rgb_32_550_5802_2_ni_2025-03-06.tif reports
    compress=jpeg, so this is a lossy source and must not be recorded as
    lossless just because the container is a COG."""
    ni = next(s for s in registry.sources if s.id == "de_niedersachsen")
    prod = next(p for p in ni.products if p.id == "dop20")
    assert prod.compression.codec == "jpeg"
    assert prod.compression.lossy is True


def test_niedersachsen_licence_is_cc_by_40_with_the_lgln_year_attribution(registry, stores):
    lic_store, ev = stores
    lic = registry.licences["de_ni_lgln_ccby40"]
    assert lic.spdx == "CC-BY-4.0"
    assert lic.attribution.required is True
    assert "LGLN" in (lic.attribution.string or "")
    assert "[year]" in (lic.attribution.string or "")
    assert lic_store.verify(lic.snapshot_id) is True
    for right in lic.rights.values():
        if right.decision == "allow":
            assert right.evidence == ["ev_de_ni_ccby_01"]
    assert ev.load("ev_de_ni_ccby_01").quote in \
        lic_store.load(lic.snapshot_id).text


def test_niedersachsen_evidence_quote_appears_verbatim_in_its_own_archive(stores):
    """Same rule Task 1 established for NAIP: an evidence id is worth citing
    only if the archive it names still hashes to the recorded digest AND
    literally contains the quoted words. The archive here is the LGLN WMS
    AccessConstraints element - a CC-BY grant evidenced by a CC-BY notice,
    not by an unrelated document."""
    _, ev = stores
    rec = ev.load("ev_de_ni_ccby_01")
    assert rec.archived_path
    raw = Path(rec.archived_path).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == rec.sha256
    assert rec.quote in raw.decode("utf-8")


def test_niedersachsen_is_release_ready_and_gives_eu_rest_a_product(registry):
    from data.aerial.gate import release_ready
    from data.aerial.probe.runner import ProbeStore
    ni = next(s for s in registry.sources if s.id == "de_niedersachsen")
    prod = next(p for p in ni.products if p.id == "dop20")
    assert next(r for r in prod.access_routes
                if r.id == "stac_cog").verification == "verified_2026-07-30"
    res = release_ready(registry, ni, prod, ProbeStore(ROOT / "probes"),
                        ("train_research", "train_commercial",
                         "redistribute_pixels_crops"))
    assert res.ok, res.reasons


def test_the_niedersachsen_overview_fidelity_is_the_measured_value_not_unknown(registry):
    """Design §8.2: overview fidelity is measured per route, never assumed.
    Probe run_2026-07-30T09-05-13Z compared level-0 (0.4 m) against a 2x
    area-average of full resolution over a window SNAPPED onto the overview
    pixel grid, at all three AOIs: 31.01 dB (urban_hannover), 33.15 dB
    (heath_lueneburg), 33.46 dB (arable_meppen). All three sit between the
    30 dB `lossy` and 45 dB `safe` thresholds - which is what a JPEG source
    should look like - so the route-level value is `lossy`."""
    ni = next(s for s in registry.sources if s.id == "de_niedersachsen")
    prod = next(p for p in ni.products if p.id == "dop20")
    route = next(r for r in prod.access_routes if r.id == "stac_cog")
    assert route.raster.overview_fidelity == "lossy"


# --- Wave A, Task 4: swisstopo SWISSIMAGE 10 cm ------------------------------

def test_swisstopo_licence_is_the_statutory_instrument_not_creative_commons(registry):
    """Design §6.5: instruments are recorded verbatim and never upgraded.
    swisstopo's is a Swiss statutory open-data licence, and the STAC
    "license":"proprietary" field is a metadata artefact, not an identity."""
    lic = registry.licences["ch_swisstopo_free_geodata"]
    assert lic.spdx is None
    assert "Creative Commons" not in lic.instrument
    assert "proprietary" not in lic.instrument.lower()
    assert lic.attribution.required is True
    assert "swisstopo" in (lic.attribution.string or "")


def test_swisstopo_rights_cite_the_swisstopo_instrument_and_nothing_else(registry, stores):
    lic_store, ev = stores
    lic = registry.licences["ch_swisstopo_free_geodata"]
    for name, right in lic.rights.items():
        if right.decision == "allow":
            assert right.evidence == ["ev_swisstopo_ogd_01"], name
    assert ev.load("ev_swisstopo_ogd_01").quote in lic_store.load(lic.snapshot_id).text


def test_the_swisstopo_grant_evidence_actually_grants_commercial_use_and_redistribution(stores):
    """The `allow` on train_commercial and redistribute_pixels_* rests on this
    one archived sentence; if the archive ever stops containing it verbatim,
    the permission stops being backed. Checked here rather than assumed from
    the licence's name."""
    _, ev = stores
    rec = ev.load("ev_swisstopo_ogd_01")
    assert rec.archived_path
    raw = Path(rec.archived_path).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == rec.sha256
    text = raw.decode("utf-8")
    assert rec.quote in text
    assert "used commercially" in rec.quote
    assert "distributed and made accessible" in rec.quote


def test_the_stac_proprietary_field_is_evidenced_separately_from_the_licence(registry, stores):
    """The "license":"proprietary" observation is real and worth recording,
    but it is a transport/metadata note - it must never appear as evidence for
    a rights `allow`, which is what would silently turn a STAC field into a
    licence identity."""
    _, ev = stores
    rec = ev.load("ev_swisstopo_stac_proprietary_01")
    raw = Path(rec.archived_path).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == rec.sha256
    assert rec.quote in raw.decode("utf-8")
    lic = registry.licences["ch_swisstopo_free_geodata"]
    for name, right in lic.rights.items():
        assert "ev_swisstopo_stac_proprietary_01" not in right.evidence, name
    ch = next(s for s in registry.sources if s.id == "ch_swisstopo")
    route = next(r for p in ch.products for r in p.access_routes if r.id == "stac_cog")
    assert route.transport.evidence == ["ev_swisstopo_stac_proprietary_01"]


def test_swisstopo_is_admitted_only_because_v13_removed_the_gsd_floor(registry):
    ch = next(s for s in registry.sources if s.id == "ch_swisstopo")
    prod = next(p for p in ch.products if p.id == "swissimage_dop10")
    assert prod.native_gsd_m.min == 0.1 and prod.native_gsd_m.max == 0.1
    assert prod.native_gsd_m.max <= 1.0
    assert ch.block == "si_neighbours"


def test_swisstopo_route_is_the_native_cog_not_the_web_mercator_tarball(registry):
    ch = next(s for s in registry.sources if s.id == "ch_swisstopo")
    route = next(r for p in ch.products for r in p.access_routes if r.id == "stac_cog")
    assert route.rendered is False
    assert route.discovery.driver == "stac_items"
    assert route.discovery.endpoint == "https://data.geo.admin.ch/api/stac/v0.9"
    assert route.raster.driver == "cog"
    assert route.transport.auth == "none"
    assert "swissimage-dop10" in (ch.notes or "")


def test_swisstopo_acquisition_precision_is_year_not_day(registry):
    """Every item reports datetime YYYY-01-01T00:00:00Z - a year-start
    sentinel, not a flight day. Declaring `day` would let §8 season quotas be
    computed from a fabricated date."""
    ch = next(s for s in registry.sources if s.id == "ch_swisstopo")
    prod = next(p for p in ch.products if p.id == "swissimage_dop10")
    assert prod.acquisition.precision == "year"
    assert prod.acquisition.level == "asset"


def test_swisstopo_is_release_ready(registry):
    from data.aerial.gate import release_ready
    from data.aerial.probe.runner import ProbeStore
    ch = next(s for s in registry.sources if s.id == "ch_swisstopo")
    prod = next(p for p in ch.products if p.id == "swissimage_dop10")
    assert next(r for r in prod.access_routes
                if r.id == "stac_cog").verification == "verified_2026-07-30"
    res = release_ready(registry, ch, prod, ProbeStore(ROOT / "probes"),
                        ("train_research", "train_commercial",
                         "redistribute_pixels_crops"))
    assert res.ok, res.reasons


def test_swisstopo_route_is_not_an_upsample(registry):
    """delivered 0.1 m == native 0.1 m; _upsample_reason must stay silent."""
    from data.aerial.gate import _upsample_reason
    ch = next(s for s in registry.sources if s.id == "ch_swisstopo")
    prod = next(p for p in ch.products if p.id == "swissimage_dop10")
    for route in prod.access_routes:
        assert _upsample_reason(route, prod) is None


def test_the_swisstopo_overview_fidelity_is_the_measured_value_and_it_is_bad(registry):
    """Design §8.2: measured per route, never assumed - and the measurement is
    recorded even when it costs a 4x bandwidth saving. Probe
    run_2026-07-30T09-14-45Z compared level-0 (0.2 m) against a 2x
    area-average of full resolution over a window SNAPPED onto the overview
    pixel grid (so this is not the registration-error artefact Task 1 found):
    33.50 dB (alpine_zermatt), 31.35 dB (urban_zurich), 29.07 dB
    (arable_seeland). The worst window falls below the 30 dB `lossy` floor, so
    the conservative route-level classification is `unusable` and overview
    reads must not be taken on this route."""
    ch = next(s for s in registry.sources if s.id == "ch_swisstopo")
    prod = next(p for p in ch.products if p.id == "swissimage_dop10")
    route = next(r for r in prod.access_routes if r.id == "stac_cog")
    assert route.raster.overview_fidelity == "unusable"
