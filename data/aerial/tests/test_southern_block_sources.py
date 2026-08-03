"""The two southern promotions, as facts about the shipped registry (Task 18).

`test_registry_data.py` holds the per-source detail for the Wave A eight; this
file holds what is specific to `southern` gaining Queensland and Uruguay, plus
the one behavioural separation the promotion forced - "has an index" is not
"renders its pixels".

Nothing here reaches the network.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from data.aerial.corpus.attribution import PROVIDER_BY_SOURCE, REQUIRED_GRANULARITY
from data.aerial.drivers import arcgis_mosaic as am
from data.aerial.sources.loader import load_registry
from data.aerial.sources.stores import EvidenceStore, LicenceStore

ROOT = Path("data/aerial/sources")


@pytest.fixture(scope="module")
def registry():
    return load_registry(ROOT / "registry.yaml")


@pytest.fixture(scope="module")
def stores():
    return LicenceStore(ROOT / "licences"), EvidenceStore(ROOT / "evidence")


def _product(registry, source_id, product_id):
    src = next(s for s in registry.sources if s.id == source_id)
    return src, next(p for p in src.products if p.id == product_id)


# ── the block ────────────────────────────────────────────────────────────────
def test_southern_now_has_three_sources_in_three_countries(registry):
    southern = [s for s in registry.sources if s.block == "southern"]
    assert sorted(s.id for s in southern) == ["au_qld", "nz_linz", "uy_ideuy"]
    assert sorted(c for s in southern for c in s.countries) == ["AU", "NZ", "UY"]


def test_every_southern_source_has_a_provider_and_a_sub_national_unit(registry):
    """The §7.2 caps are computed over both. A source missing either draws
    zero cells or overruns a cap, and the national path refuses to start -
    but it refuses at run time, on a pass somebody has waited for."""
    for src in registry.sources:
        if src.block != "southern":
            continue
        assert src.id in PROVIDER_BY_SOURCE, src.id
        assert REQUIRED_GRANULARITY[src.id] not in ("", "country"), src.id


# ── Queensland: the licence filter, which is the point ───────────────────────
def test_queensland_reads_the_open_aerial_filter_from_the_one_shared_module():
    """One spelling of the clause in the process. Both drivers import it from
    `arcgis_mosaic`; neither carries a copy that could drift."""
    from data.aerial.drivers.discovery import arcgis_image_catalog as cat
    from data.aerial.drivers.raster import arcgis_export_image as exp

    assert cat.combine_where is am.combine_where
    assert exp.open_aerial_mosaic_rule is am.open_aerial_mosaic_rule
    assert exp.assert_request_filtered is am.assert_request_filtered


def test_the_queensland_route_is_the_export_not_the_wms(registry):
    """The service also publishes an OGC WMS that answers 200 anonymously. It
    is deliberately not registered: a GetMap cannot carry a mosaic rule, so it
    composes the whole mosaic including the Planet scene. This pins that the
    registry did not quietly take the easier route."""
    _, prod = _product(registry, "au_qld", "qld_sisp")
    route = next(r for r in prod.access_routes if r.id == "qld_export_image")
    assert route.raster.driver == "arcgis_export_image"
    assert route.raster.driver != "wms_getmap"
    assert route.discovery.driver == "arcgis_image_catalog"
    assert route.transport.auth == "none"
    assert route.transport.host_pin == "spatial-img.information.qld.gov.au"


def test_the_planet_clause_is_evidenced_on_the_route_not_under_rights(registry):
    """A copyrightText naming a third party is a fact about what the service
    composes, not an instrument that grants anything - the same placement
    ev_swisstopo_planet_01 has."""
    _, prod = _product(registry, "au_qld", "qld_sisp")
    route = prod.access_routes[0]
    assert "ev_au_qld_planet_01" in route.transport.evidence
    lic = registry.licences["au_qld_ccby40"]
    for right in lic.rights.values():
        assert "ev_au_qld_planet_01" not in right.evidence


def test_the_attribution_drops_the_planet_clause_only_because_the_route_does(registry):
    """The Queensland-only attribution string is TRUE only while the route
    excludes Planet scenes. That conditionality must be written down, or a
    future route on the same service inherits a false attribution."""
    lic = registry.licences["au_qld_ccby40"]
    assert "Planet" not in (lic.attribution.string or "")
    condition = lic.attribution.condition or ""
    assert "Planet" in condition
    assert am.OPEN_AERIAL_WHERE in condition


def test_queensland_native_gsd_excludes_the_drone_capture(registry):
    """The service-level pixelSizeX is 0.00503165 m, which is what an
    automated survey flagged the record on. It is the ONE drone scene's cell
    size, and the filter excludes it, so the product's declared range is the
    admitted scenes' own `lowps`: 0.05 m to 0.4 m."""
    _, prod = _product(registry, "au_qld", "qld_sisp")
    assert (prod.native_gsd_m.min, prod.native_gsd_m.max) == (0.05, 0.4)
    assert prod.native_gsd_m.min > 0.00503165


def test_queensland_delivers_at_its_coarsest_native_so_it_never_upsamples(registry):
    _, prod = _product(registry, "au_qld", "qld_sisp")
    route = prod.access_routes[0]
    assert route.delivered_gsd_m == prod.native_gsd_m.max == 0.4


def test_queensland_declares_the_smaller_of_the_two_asymmetric_ceilings(registry):
    """maxImageWidth is 7680 and maxImageHeight 4100; only the smaller is a
    safe per-axis ceiling."""
    _, prod = _product(registry, "au_qld", "qld_sisp")
    assert prod.access_routes[0].raster.max_request_px == 4100


def test_queensland_is_the_southern_blocks_only_day_precision_product(registry):
    """`capturestart`/`captureend` are per-scene epoch-ms, so this is the only
    southern product that can fill parent §8 season-quota cells."""
    by_id = {p.id: p for s in registry.sources if s.block == "southern"
             for p in s.products}
    assert by_id["qld_sisp"].acquisition.precision == "day"
    assert by_id["nz_imagery"].acquisition.precision == "range"
    assert by_id["ideuy_cn_032"].acquisition.precision == "range"


# ── Uruguay: the bit-depth decision ──────────────────────────────────────────
def test_uruguay_registers_the_asset_the_fetch_gate_can_actually_ingest(registry):
    """`corpus.fetch` refuses bit_depth != 8 and drops the crop under
    `unsupported_bit_depth`, because rescaling per crop inside a driver would
    be silent radiometric harmonisation. So the 16-bit variant is rejected
    LOUDLY - correct behaviour, and exactly what makes registering it
    dishonest, since every crop would be dropped."""
    from data.aerial.corpus.fetch import (
        FETCH_REJECT_REASONS, SUPPORTED_BIT_DEPTH,
    )
    from data.aerial.probe import measure_uy_ideuy as m_uy

    _, prod = _product(registry, "uy_ideuy", "ideuy_cn_032")
    assert prod.bit_depth == SUPPORTED_BIT_DEPTH == 8
    assert "unsupported_bit_depth" in FETCH_REJECT_REASONS
    assert m_uy.ASSET_PROPERTY == "RGBI_8bits"
    assert m_uy.REJECTED_ASSET_PROPERTY == "RGBI_16bit"
    assert m_uy.discovery_driver().asset_property == "RGBI_8bits"


def test_uruguay_declares_four_bands_because_band_four_is_nir_not_alpha(registry):
    """Measured, not assumed - colorinterp reports red/green/blue/UNDEFINED and
    the band carries continuous values. Slovenia's DOF has the opposite case
    and it is why split_footprint exists."""
    _, prod = _product(registry, "uy_ideuy", "ideuy_cn_032")
    assert tuple(prod.bands) == ("R", "G", "B", "N")


def test_uruguay_is_lossless_and_claims_no_overviews(registry):
    _, prod = _product(registry, "uy_ideuy", "ideuy_cn_032")
    assert prod.compression.lossy is False
    assert prod.compression.codec == "none"
    assert prod.access_routes[0].raster.overview_fidelity == "unknown"


def test_uruguay_cuts_its_crops_in_the_frame_its_files_are_written_in(registry):
    from data.aerial.probe import measure_uy_ideuy as m_uy

    import scripts.smoke_build as sb

    assert m_uy.TILE_EPSG == 5383
    assert sb.NATIONAL_COVERAGE["uy_ideuy/ideuy_cn_032"].crs == "EPSG:5383"


# ── licences ─────────────────────────────────────────────────────────────────
def test_the_uruguayan_instrument_is_not_upgraded_to_creative_commons(registry):
    """Design §6.5: recorded verbatim under its own name. No compatibility
    analysis has been done, so no claim is made - the same discipline
    ch_swisstopo_free_geodata and it_iodl20 get."""
    lic = registry.licences["uy_ideuy_lda"]
    assert lic.spdx is None
    assert lic.cc_compatible_claim is None
    assert "Licencia de Datos Abiertos" in lic.instrument


def test_the_uruguayan_attribution_carries_the_mandatory_change_note(registry):
    """The Nota de Origen makes it mandatory: "Los cambios, las ediciones, los
    nuevos diseños o modificaciones deben ser mencionados en la nota de
    origen." We cut and downsample, so it is not optional."""
    lic = registry.licences["uy_ideuy_lda"]
    assert lic.attribution.required is True
    assert "Modificado" in (lic.attribution.string or "")
    assert "IDEuy" in (lic.attribution.string or "")
    assert "Licencia de Datos Abiertos" in (lic.attribution.string or "")


def test_both_new_licences_archive_and_verify(registry, stores):
    lic_store, _ = stores
    for snapshot in ("au_qld_ccby40@2026-08-03", "uy_ideuy_lda@2026-08-03"):
        assert lic_store.verify(snapshot) is True


def test_the_rights_cite_the_grant_and_the_binding_sits_on_the_route(registry, stores):
    """The distinction this project has already been caught getting wrong
    twice. A CKAN `license_id` says who APPLIED a licence and grants nothing;
    citing it under rights is the error the de_bkg_dlde_by20 comment records.
    `test_no_allow_right_cites_evidence_belonging_to_another_licence` enforces
    the first half; this pins the second - that the binding is still recorded
    somewhere rather than dropped."""
    routes = {("au_qld", "ev_au_qld_ccby_01"),
              ("uy_ideuy", "ev_uy_ideuy_lda_01")}
    for source_id, evidence_id in routes:
        src = next(s for s in registry.sources if s.id == source_id)
        cited = {e for p in src.products for r in p.access_routes
                 for e in r.transport.evidence}
        assert evidence_id in cited, source_id

    for lic_id, grant in (("au_qld_ccby40", "ev_au_qld_ccby_grant_01"),
                          ("uy_ideuy_lda", "ev_uy_ideuy_grant_01")):
        lic = registry.licences[lic_id]
        for name, right in lic.rights.items():
            if right.decision == "allow":
                assert right.evidence == [grant], f"{lic_id}.{name}"


def test_the_uruguayan_grant_quote_really_grants_commercial_reuse(stores):
    """Read, not summarised. The clause must actually say the three things the
    promotion rests on: commercial use, redistribution, and adaptation."""
    _, ev_store = stores
    quote = ev_store.load("ev_uy_ideuy_grant_01").quote
    assert "comercial" in quote
    assert "distribuidos" in quote
    assert "adaptados" in quote and "transformados" in quote


def test_the_queensland_grant_quote_is_the_cc_by_licence_grant(stores):
    _, ev_store = stores
    quote = ev_store.load("ev_au_qld_ccby_grant_01").quote
    assert "reproduce and Share the Licensed Material" in quote
    assert "Share Adapted Material" in quote


# ── "has an index" is not "renders its pixels" ───────────────────────────────
def test_a_plan_that_renders_its_pixels_can_still_have_a_catalogue():
    """Queensland is the first route that is both, and conflating them is a
    counted-drop bug: the state is 1.73 M km2, SISP has flown a fraction of
    it, and every cell over the rest would be minted as fetchable, sent, and
    answered with a blank raster - dropping at fetch as a read failure instead
    of at discovery as `no_covering_item`."""
    from data.aerial.corpus.discover_pool import DiscoveryPlan
    from shapely.geometry import box

    common = dict(source_id="s", product_id="p", route_id="r", block="b",
                  country="AU", crs="EPSG:7856", footprint=box(0, 0, 1, 1),
                  licence_ref="l@2026-01-01", geometry="rendered_mosaic",
                  declared_bands=("R", "G", "B"), native_gsd_m=0.4,
                  delivered_gsd_m=0.4, href="https://x")

    both = DiscoveryPlan(route_rendered=True, has_item_index=True, **common)
    assert both.indexed is True

    plain_rendered = DiscoveryPlan(route_rendered=True, has_item_index=False,
                                   **common)
    assert plain_rendered.indexed is False


def test_an_unset_has_item_index_reproduces_the_old_rule_exactly():
    """Every plan that predates the field must behave bit-identically."""
    from data.aerial.corpus.discover_pool import DiscoveryPlan
    from shapely.geometry import box

    common = dict(source_id="s", product_id="p", route_id="r", block="b",
                  country="X", crs="EPSG:4326", footprint=box(0, 0, 1, 1),
                  licence_ref="l@2026-01-01", geometry="ortho",
                  declared_bands=("R", "G", "B"), native_gsd_m=0.4,
                  delivered_gsd_m=0.4, href="https://x")
    assert DiscoveryPlan(route_rendered=True, **common).indexed is False
    assert DiscoveryPlan(route_rendered=False, **common).indexed is True


def test_the_three_rendered_wave_a_products_still_skip_the_index():
    """The regression that would matter most: es_pnoa, nl_pdok and it_fvg have
    no discovery driver at all, so `national_plans` must hand them False."""
    import scripts.smoke_build as sb

    by_key = {p.key: p for p in sb.build_plans()}
    for key in ("es_pnoa/pnoa_ma", "nl_pdok/ortho25", "it_fvg/trueorto_1720"):
        assert by_key[key].discovery is None, key

    for key in ("au_qld/qld_sisp", "uy_ideuy/ideuy_cn_032",
                "nz_linz/nz_imagery", "us_naip/naip_pc",
                "ch_swisstopo/swissimage_dop10", "de_niedersachsen/dop20",
                "si_dof/dof050"):
        assert by_key[key].discovery is not None, key


# ── the plumbing a new source has to be reachable through ────────────────────
def test_every_release_ready_product_has_national_coverage():
    """The rule `national_plans` enforces at run time, checked at test time.

    A source promoted without a coverage entry raises on a pass somebody has
    already waited minutes for; a source promoted without a plan resolves
    nothing.
    """
    import scripts.smoke_build as sb
    from data.aerial.gate import DEFAULT_USES, usable_products
    from data.aerial.probe.runner import ProbeStore

    reg = load_registry(ROOT / "registry.yaml")
    store = ProbeStore(ROOT / "probes")
    keys = {f"{s.id}/{p.id}" for s, p in usable_products(reg, store, DEFAULT_USES)}
    assert {"au_qld/qld_sisp", "uy_ideuy/ideuy_cn_032"} <= keys
    assert keys <= set(sb.NATIONAL_COVERAGE)
    assert keys <= {p.key for p in sb.build_plans()}


def test_queensland_is_split_per_mga_zone_not_pinned_to_one(registry):
    """Pinning zone 56 would put Cairns seven degrees off its central meridian;
    pinning EPSG:3857 would misstate ground distance by 1/cos(latitude)."""
    import scripts.smoke_build as sb

    coverage = sb.NATIONAL_COVERAGE["au_qld/qld_sisp"]
    assert coverage.utm_zone_epsg_base == 7800     # GDA2020 / MGA
    assert coverage.crs == ""
    assert coverage.include_units == frozenset({"Queensland"})
    # 7800 + zone, the same arithmetic NAIP's NAD83 base uses.
    assert sb.utm_zone_epsg(56, coverage.utm_zone_epsg_base) == "EPSG:7856"


def test_both_new_products_are_in_exactly_one_of_the_index_tables():
    """A route in neither table is a route nobody measured."""
    import scripts.fetch_item_indexes as fii

    for key in ("au_qld/qld_sisp", "uy_ideuy/ideuy_cn_032"):
        assert (key in fii.INDEXED_ROUTES) ^ (key in fii.NOT_INDEXED), key
        if key in fii.INDEXED_ROUTES:
            assert fii.INDEXED_ROUTES[key].measurement.strip()
