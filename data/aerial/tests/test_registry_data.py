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
    """Re-pointed by every Wave A source task. The rule the test encodes -
    the shipped source list is exactly what was planned, never a superset
    that grew by accident - is unchanged."""
    assert {s.id for s in registry.sources} == {
        "at_basemap",
        # 2026-08-11, multi-source expansion: BEV's national 20 cm DOP, the
        # cheapest route on the sibling survey's shortlist (0.44 s/crop).
        # Added deliberately, so this set is re-pointed rather than relaxed.
        "at_bev",
        "ch_swisstopo",
        "de_niedersachsen",
        "es_pnoa",
        "it_fvg",
        "nl_pdok",
        "nz_linz",
        "si_dof",
        "us_naip"}


def test_worldcover_is_a_stratification_source_not_an_imagery_source(registry):
    """10 m would fail the 0.25-1.0 m imagery rule; it belongs in its own block.

    The set stays pinned exactly - a new stratification layer must be a
    deliberate edit here, not a silent addition. corpus Task 14 added the two
    admin boundary layers that turn a crop centroid into a sub-national
    administrative region; national discovery Task 1 added the two GHSL
    rasters every quota decision now rests on. None of the five is imagery:
    at 1 km, GHSL is three orders of magnitude coarser than the 0.25-1.0 m
    rule, which is precisely why it stratifies rather than ships.
    """
    expected = {"esa_worldcover", "natural_earth_admin1", "de_bkg_vg250_kreise",
                "jrc_ghs_built_s", "jrc_ghs_smod"}
    assert {s.id for s in registry.stratification_sources} == expected
    for not_imagery in sorted(expected):
        assert not_imagery not in {s.id for s in registry.sources}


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

# --- Wave A, Task 10: Spain PNOA ---------------------------------------------

def test_pnoa_is_the_eu_rest_blocks_second_provider(registry):
    es = next(s for s in registry.sources if s.id == "es_pnoa")
    assert es.block == "eu_rest"
    assert es.countries == ["ES"]
    prod = next(p for p in es.products if p.id == "pnoa_ma")
    assert prod.bands == ["R", "G", "B"]
    # Measured per-mosaic-element resolutions on 2026-07-30: 0.15 (Sevilla,
    # Lugo), 0.25 (Madrid, Barcelona); the service's own abstract names 0.50
    # as the coarsest PNOA MA mosaic.
    assert prod.native_gsd_m.min == 0.15
    assert prod.native_gsd_m.max == 0.5


def test_pnoa_route_never_upsamples(registry):
    """delivered_gsd_m must be >= the COARSEST native value anywhere in
    coverage. PNOA MA is a mixed-resolution mosaic; delivering 0.25 m
    nationally would upsample the 0.50 m zones, which parent §4 forbids."""
    es = next(s for s in registry.sources if s.id == "es_pnoa")
    prod = next(p for p in es.products if p.id == "pnoa_ma")
    route = next(r for r in prod.access_routes if r.id == "ign_wms")
    assert route.delivered_gsd_m >= prod.native_gsd_m.max
    assert route.delivered_gsd_m == 0.5


def test_pnoa_route_needs_no_credential_and_is_a_wms_route(registry):
    es = next(s for s in registry.sources if s.id == "es_pnoa")
    route = next(r for p in es.products for r in p.access_routes if r.id == "ign_wms")
    assert route.transport.driver == "https" and route.transport.auth == "none"
    assert route.discovery.driver == "ogc_wms_caps"
    assert route.raster.driver == "wms_getmap"
    assert route.rendered is True          # server-rendered mosaic, ablatable


def test_pnoa_declares_the_request_ceiling_its_capabilities_publish(registry):
    """<MaxWidth>4096</MaxWidth><MaxHeight>4096</MaxHeight> in the live
    GetCapabilities, confirmed by request: 4096x4096 returns 50,364,884 bytes
    of image/tiff and 4097x4097 returns a ServiceExceptionReport, "Image size
    out of range, WIDTH and HEIGHT must be between 1 and 4096 pixels"
    (measured 2026-07-30). Declared so the driver splits rather than being
    refused; at this route's 0.5 m a 1024 m crop is 2048 px and needs no
    split, but nothing in the pipeline guarantees the crop size."""
    es = next(s for s in registry.sources if s.id == "es_pnoa")
    route = next(r for p in es.products for r in p.access_routes if r.id == "ign_wms")
    assert route.raster.max_request_px == 4096


def test_fvg_declares_a_request_ceiling_its_capabilities_do_not_publish(registry):
    """This service publishes NO MaxWidth/MaxHeight. Its real ceiling is
    GeoServer's render-memory budget - measured 2026-07-30, 4729x4729 serves
    (67,095,439 bytes) and 4730x4730 answers HTTP 200 with
    <ServiceException code="MaxMemoryExceeded">, "Rendering request would use
    65545KB, whilst the maximum memory allowed is 65536KB". A 1024 m crop at
    the declared 0.2 m is 5120x5120 and was refused for "76800KB" on the first
    live corpus run: 16 of 16 crops lost. 4096 is declared rather than the
    measured 4729 because 4096x4096 = 49,152 KB sits well inside the budget
    and was itself measured to serve."""
    it = next(s for s in registry.sources if s.id == "it_fvg")
    route = next(r for p in it.products for r in p.access_routes if r.id == "irdat_wms")
    assert route.raster.max_request_px == 4096
    # The declared GSD is what the service delivers and is NOT lowered to dodge
    # the ceiling; the fix is more requests, not less fidelity.
    assert route.delivered_gsd_m == 0.2


def test_pnoa_records_its_mosaic_seam_source(registry):
    """Dates come from a SECOND layer, OI.MosaicElement, not from the imagery
    layer. Recording that as seam_source is what lets a later stage re-derive
    a crop's date instead of guessing it."""
    es = next(s for s in registry.sources if s.id == "es_pnoa")
    prod = next(p for p in es.products if p.id == "pnoa_ma")
    assert prod.geometry == "rendered_mosaic"
    assert prod.acquisition.level == "tile"
    assert prod.acquisition.precision == "month"
    assert prod.acquisition.seam_source == "OI.MosaicElement"


def test_pnoa_licence_is_cc_by_40_with_the_derived_work_form(registry, stores):
    lic_store, ev = stores
    lic = registry.licences["es_ign_ccby40"]
    assert lic.spdx == "CC-BY-4.0"
    assert lic.attribution.required is True
    assert "scne.es" in (lic.attribution.string or "")
    assert "Obra derivada de" in (lic.attribution.string or "")
    assert lic_store.verify(lic.snapshot_id) is True
    text = lic_store.load(lic.snapshot_id).text
    for right in lic.rights.values():
        if right.decision == "allow":
            assert right.evidence == ["ev_es_ign_ccby_01"]
    assert ev.load("ev_es_ign_ccby_01").quote in text
    assert ev.load("ev_es_pnoa_inband_01").quote in text


def test_pnoa_is_release_ready_and_is_eu_rests_second_provider(registry):
    from data.aerial.gate import release_ready
    from data.aerial.probe.runner import ProbeStore
    es = next(s for s in registry.sources if s.id == "es_pnoa")
    prod = next(p for p in es.products if p.id == "pnoa_ma")
    assert next(r for r in prod.access_routes
                if r.id == "ign_wms").verification == "verified_2026-07-30"
    res = release_ready(registry, es, prod, ProbeStore(ROOT / "probes"),
                        ("train_research", "train_commercial",
                         "redistribute_pixels_crops"))
    assert res.ok, res.reasons
    eu = {s.id for s in registry.sources if s.block == "eu_rest"}
    # The plan asserts {"de_niedersachsen", "es_pnoa"} <= eu. de_niedersachsen
    # is Wave A Task 3, landing on a sibling branch, so on this branch only
    # PNOA is assertable. Task 13's close-out re-asserts the full provider set
    # once the branches are merged.
    assert "es_pnoa" in eu


# --- Wave A, Task 11: Netherlands PDOK ---------------------------------------

def test_pdok_is_the_eu_rest_blocks_third_provider(registry):
    nl = next(s for s in registry.sources if s.id == "nl_pdok")
    assert nl.block == "eu_rest"
    assert nl.countries == ["NL"]
    prod = next(p for p in nl.products if p.id == "ortho25")
    assert prod.native_gsd_m.min == 0.25 and prod.native_gsd_m.max == 0.25
    assert prod.bands == ["R", "G", "B"]


def test_pdok_route_uses_the_native_rd_tile_matrix_not_web_mercator(registry):
    """PDOK publishes a real EPSG:28992 tile matrix set alongside EPSG:3857.
    Taking the Mercator one would be a reprojection of an already-rendered
    mosaic - a second resampling, for no reason."""
    nl = next(s for s in registry.sources if s.id == "nl_pdok")
    route = next(r for p in nl.products for r in p.access_routes if r.id == "pdok_wmts_rd")
    assert route.raster.driver == "wmts_tile"
    assert route.raster.level == 13
    assert route.discovery.driver == "ogc_wmts_caps"
    assert "EPSG:28992" in (nl.notes or "")
    assert route.transport.driver == "https" and route.transport.auth == "none"
    assert route.rendered is True


def test_pdok_route_never_upsamples(registry):
    """The RD matrix has no level at 0.25 m: level 13 is 0.42 m and level 14
    is 0.21 m. Level 14 would interpolate a 0.25 m source up, which parent §4
    forbids, so the route takes 13."""
    nl = next(s for s in registry.sources if s.id == "nl_pdok")
    prod = next(p for p in nl.products if p.id == "ortho25")
    route = next(r for r in prod.access_routes if r.id == "pdok_wmts_rd")
    assert route.delivered_gsd_m == 0.42
    assert route.delivered_gsd_m >= prod.native_gsd_m.max


def test_pdok_pins_a_dated_vintage_rather_than_the_moving_actueel_layer(registry):
    """`Actueel_ortho25` changes under you every year, so a probe record
    against it could never be reproduced and the product would have no
    knowable acquisition year at all."""
    nl = next(s for s in registry.sources if s.id == "nl_pdok")
    prod = next(p for p in nl.products if p.id == "ortho25")
    assert prod.acquisition.level == "product"
    assert prod.acquisition.precision == "year"
    assert "2024_ortho25" in (nl.notes or "")
    assert "Actueel" in (nl.notes or "")


def test_pdok_licence_is_cc_by_40_not_public_domain(registry, stores):
    """The capabilities say Fees=none / AccessConstraints=none, which is not
    a public-domain grant. The ISO 19115 record the capabilities link to says
    attribution to Beeldmateriaal.nl is mandatory, under CC BY 4.0."""
    lic_store, ev = stores
    lic = registry.licences["nl_beeldmateriaal_ccby40"]
    assert lic.spdx == "CC-BY-4.0"
    assert lic.attribution.required is True
    assert "Beeldmateriaal.nl" in (lic.attribution.string or "")
    assert lic_store.verify(lic.snapshot_id) is True
    text = lic_store.load(lic.snapshot_id).text
    for right in lic.rights.values():
        if right.decision == "allow":
            assert right.evidence == ["ev_nl_pdok_ccby_01"]
    assert ev.load("ev_nl_pdok_ccby_01").quote in text
    assert ev.load("ev_nl_pdok_keyless_01").quote in text


def test_pdok_is_release_ready_and_completes_eu_rests_three_providers(registry):
    from data.aerial.gate import release_ready
    from data.aerial.probe.runner import ProbeStore
    nl = next(s for s in registry.sources if s.id == "nl_pdok")
    prod = next(p for p in nl.products if p.id == "ortho25")
    assert next(r for r in prod.access_routes
                if r.id == "pdok_wmts_rd").verification == "verified_2026-07-30"
    res = release_ready(registry, nl, prod, ProbeStore(ROOT / "probes"),
                        ("train_research", "train_commercial",
                         "redistribute_pixels_crops"))
    assert res.ok, res.reasons
    eu = {s.id for s in registry.sources if s.block == "eu_rest"}
    # The plan asserts {"de_niedersachsen", "es_pnoa", "nl_pdok"} <= eu.
    # de_niedersachsen is Wave A Task 3, landing on a sibling branch, so only
    # the two providers this branch owns are assertable here. Task 13's
    # close-out re-asserts the full set once the branches are merged.
    assert {"es_pnoa", "nl_pdok"} <= eu


# --- Wave A, Task 12: Italy Friuli-Venezia Giulia -----------------------------

def test_fvg_gives_si_neighbours_its_margin(registry):
    """SI and CH are each clipped at 5,000 by the 50% provider cap, so the
    block lands on exactly its 10,000 target with zero slack for QC and dedup
    attrition (design §7.3). FVG is the third provider."""
    it = next(s for s in registry.sources if s.id == "it_fvg")
    assert it.block == "si_neighbours"
    assert it.countries == ["IT"]
    providers = {s.id for s in registry.sources if s.block == "si_neighbours"}
    # The plan asserts {"si_dof", "ch_swisstopo", "it_fvg"} <= providers.
    # ch_swisstopo is Wave A Task 4, landing on a sibling branch, so only the
    # providers this branch can see are assertable; Task 13's close-out
    # re-asserts the full set once the branches are merged.
    assert {"si_dof", "it_fvg"} <= providers
    prod = next(p for p in it.products if p.id == "trueorto_1720")
    assert prod.native_gsd_m.min == 0.2 and prod.native_gsd_m.max == 0.2
    assert prod.bands == ["R", "G", "B"]
    assert prod.geometry == "true_ortho"


def test_fvg_pins_the_easting_first_crs_not_the_declared_northing_first_one(registry):
    """EPSG:3045 is ETRS89/UTM33N in the authority's N,E order, and it is the
    only projected CRS the layer advertises. WmsGetMapRaster flips the BBOX
    only for GEOGRAPHIC CRSs, so a route pinned to 3045 would send
    easting-first and get HTTP 200 with a pure white raster - measured
    2026-07-30. The route pins EPSG:32633, which the server honours and
    echoes, and which returns identical imagery."""
    it = next(s for s in registry.sources if s.id == "it_fvg")
    notes = it.notes or ""
    assert "EPSG:32633" in notes
    assert "EPSG:3045" in notes
    route = next(r for p in it.products for r in p.access_routes if r.id == "irdat_wms")
    assert route.raster.driver == "wms_getmap"
    assert route.discovery.driver == "ogc_wms_caps"
    assert route.transport.driver == "https" and route.transport.auth == "none"
    assert route.rendered is True


def test_fvg_route_delivers_at_native_resolution(registry):
    it = next(s for s in registry.sources if s.id == "it_fvg")
    prod = next(p for p in it.products if p.id == "trueorto_1720")
    route = next(r for r in prod.access_routes if r.id == "irdat_wms")
    assert route.delivered_gsd_m == 0.2 == prod.native_gsd_m.max


def test_fvg_acquisition_is_a_multi_year_range_not_a_fabricated_date(registry):
    """The layer is a 2017-2020 survey composite, there is no per-block date
    index (the workspace's WFS declares zero feature types), and the only
    date signal is the layer identifier. Recording that as `range` is what
    makes data/aerial/acquisition.py label these crops season 'unknown'
    rather than assigning one."""
    it = next(s for s in registry.sources if s.id == "it_fvg")
    prod = next(p for p in it.products if p.id == "trueorto_1720")
    assert prod.acquisition.level == "product"
    assert prod.acquisition.precision == "range"


def test_fvg_licence_is_iodl_20_and_every_allow_cites_a_backing_quote(registry, stores):
    lic_store, ev = stores
    lic = registry.licences["it_iodl20"]
    assert lic.spdx is None          # IODL 2.0 has no SPDX identifier; do not invent one
    assert "Italian Open Data Licence v2.0" in lic.instrument
    assert lic.attribution.required is True
    assert lic_store.verify(lic.snapshot_id) is True
    text = lic_store.load(lic.snapshot_id).text
    expected = ["ev_it_iodl_grant_01", "ev_it_iodl_commercial_01",
                "ev_it_fvg_adoption_01", "ev_it_fvg_dgr_01"]
    for name in ("train_research", "train_commercial", "redistribute_pixels_source",
                 "redistribute_pixels_crops", "redistribute_examples"):
        right = lic.rights[name]
        assert right.decision == "allow", name
        assert right.evidence == expected, name
    for ev_id in expected:
        assert ev.load(ev_id).quote in text, ev_id


def test_fvg_records_that_the_licence_binding_is_catalogue_level(registry):
    """The WMS says AccessConstraints NONE and the per-dataset IRDAT records
    carry no licence field. That is a real weakness in the evidence chain and
    must be stated, not glossed."""
    it = next(s for s in registry.sources if s.id == "it_fvg")
    notes = it.notes or ""
    assert "catalogue-level" in notes
    assert "AccessConstraints" in notes


def test_fvg_is_no_longer_listed_as_an_unverified_pending_candidate(registry):
    """it_fvg was recorded as 'licence entirely unverified'. Now that it is a
    real source with an archived licence chain, leaving that line in place
    would contradict the registry's own evidence."""
    assert "it_fvg" in {s.id for s in registry.sources}
    assert "it_fvg" not in " ".join(registry.pending_candidates)


def test_fvg_is_release_ready_and_gives_si_neighbours_a_third_provider(registry):
    from data.aerial.gate import release_ready
    from data.aerial.probe.runner import ProbeStore
    it = next(s for s in registry.sources if s.id == "it_fvg")
    prod = next(p for p in it.products if p.id == "trueorto_1720")
    assert next(r for r in prod.access_routes
                if r.id == "irdat_wms").verification == "verified_2026-07-30"
    res = release_ready(registry, it, prod, ProbeStore(ROOT / "probes"),
                        ("train_research", "train_commercial",
                         "redistribute_pixels_crops"))
    assert res.ok, res.reasons
    sn = {s.id for s in registry.sources if s.block == "si_neighbours"}
    # The plan asserts {"si_dof", "ch_swisstopo", "it_fvg"} <= sn.
    # ch_swisstopo is Wave A Task 4, landing on a sibling branch; Task 13's
    # close-out re-asserts the full set once the branches are merged.
    assert {"si_dof", "it_fvg"} <= sn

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
