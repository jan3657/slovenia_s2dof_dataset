"""provider / survey_id / admin_region derivation (design §7.2 caps).

admin_region is SUB-NATIONAL by contract: a country-level value would make
the 20% region cap infeasible for any single-country block. No network: the
boundary polygons are built inline.

    python -m pytest data/aerial/tests/test_corpus_attribution.py -v
"""
from __future__ import annotations

import json
import re
from datetime import date

import pytest

from data.aerial.corpus.attribution import (
    ADMIN_DECODERS, PROVIDER_BY_SOURCE, REQUIRED_GRANULARITY,
    AdminRegionUnresolvedError, CentroidRegion, TileIdPatternRegion,
    UnknownProviderError, admin_region_for, load_admin_boundaries, provider_for,
    survey_id_for,
)
from data.aerial.types import SourceTile


def _tile(tile_id="mn_m_4409415_sw_15_060_20220726", source_id="us_naip",
          product_id="naip_visualization"):
    return SourceTile(source_id=source_id, product_id=product_id, tile_id=tile_id,
                      bbox=(0.0, 0.0, 1024.0, 1024.0), tile_crs="EPSG:26915",
                      native_gsd_m=0.6, acquired_start=date(2022, 7, 26),
                      acquired_end=date(2022, 7, 26), acquired_precision="day",
                      href="https://example.invalid/x.tif")


def _geojson():
    """Two toy 'statistical regions' around the Slovenian crop centroid."""
    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"name": "osrednjeslovenska"},
         "geometry": {"type": "Polygon", "coordinates": [
             [[14.0, 45.8], [14.6, 45.8], [14.6, 46.3], [14.0, 46.3], [14.0, 45.8]]]}},
        {"type": "Feature", "properties": {"name": "gorenjska"},
         "geometry": {"type": "Polygon", "coordinates": [
             [[14.6, 45.8], [15.2, 45.8], [15.2, 46.3], [14.6, 46.3], [14.6, 45.8]]]}},
    ]}


# ── provider ──────────────────────────────────────────────────────────────────
def test_provider_is_the_organisation_not_the_source_id():
    assert provider_for("us_naip") == "USDA FSA/APFO"
    assert provider_for("si_dof") == "GURS"
    assert PROVIDER_BY_SOURCE["ch_swisstopo"] == "swisstopo"


def test_an_unregistered_source_fails_closed():
    with pytest.raises(UnknownProviderError, match="cn_unknown"):
        provider_for("cn_unknown")


# ── the granularity contract ──────────────────────────────────────────────────
def test_every_source_declares_the_sub_national_unit_it_must_produce():
    """The cap is only meaningful if the unit is sub-national; the table is
    the machine-readable statement of that, and it must cover every source
    that has a provider."""
    assert set(REQUIRED_GRANULARITY) == set(PROVIDER_BY_SOURCE)
    for source_id, unit in REQUIRED_GRANULARITY.items():
        assert unit not in ("country", "nation", ""), source_id


def test_slovenia_is_recorded_at_statistical_region_not_country():
    assert REQUIRED_GRANULARITY["si_dof"] == "statistical_region"


def test_niedersachsen_is_recorded_at_landkreis_not_land():
    assert REQUIRED_GRANULARITY["de_niedersachsen"] == "landkreis"


# ── decoders ──────────────────────────────────────────────────────────────────
def test_tile_id_pattern_resolver_extracts_the_state():
    r = TileIdPatternRegion(re.compile(r"^(?P<region>[a-z]{2})_m_"))
    assert r.region_for(_tile(), (-94.0, 44.0)) == "mn"


def test_tile_id_pattern_resolver_returns_none_when_it_does_not_match():
    r = TileIdPatternRegion(re.compile(r"^(?P<region>[a-z]{2})_m_"))
    assert r.region_for(_tile(tile_id="something-else"), (-94.0, 44.0)) is None


def test_naip_is_decoded_from_its_tile_id():
    assert admin_region_for("us_naip", _tile(), (-94.0, 44.0), country="US") == "US-MN"


# ── centroid point-in-polygon ─────────────────────────────────────────────────
def test_centroid_resolver_finds_the_containing_region():
    r = CentroidRegion(_geojson(), property_name="name")
    assert r.region_for(_tile(), (14.3, 46.0)) == "osrednjeslovenska"
    assert r.region_for(_tile(), (14.9, 46.0)) == "gorenjska"


def test_centroid_resolver_returns_none_outside_every_polygon():
    r = CentroidRegion(_geojson(), property_name="name")
    assert r.region_for(_tile(), (50.0, 50.0)) is None


def test_load_admin_boundaries_reads_a_geojson_file(tmp_path):
    path = tmp_path / "si_nuts3.geojson"
    path.write_text(json.dumps(_geojson()))
    boundaries = load_admin_boundaries(path, property_name="name")
    assert boundaries.region_for(_tile(), (14.3, 46.0)) == "osrednjeslovenska"


def test_slovenia_resolves_to_a_statistical_region_via_the_centroid():
    """SI has no per-tile region metadata, so the centroid is the mechanism -
    and the answer must not be 'SI-SI'."""
    boundaries = CentroidRegion(_geojson(), property_name="name")
    got = admin_region_for("si_dof", _tile(source_id="si_dof", product_id="dof050",
                                           tile_id="D0510"),
                           (14.3, 46.0), country="SI", boundaries=boundaries)
    assert got == "SI-osrednjeslovenska"
    assert got != "SI-SI"


def test_two_slovenian_crops_in_different_regions_are_different_units():
    boundaries = CentroidRegion(_geojson(), property_name="name")
    tile = _tile(source_id="si_dof", product_id="dof050", tile_id="D0510")
    a = admin_region_for("si_dof", tile, (14.3, 46.0), country="SI",
                         boundaries=boundaries)
    b = admin_region_for("si_dof", tile, (14.9, 46.0), country="SI",
                         boundaries=boundaries)
    assert a != b


# ── failure is loud ───────────────────────────────────────────────────────────
def test_an_unresolvable_region_raises_rather_than_falling_back_to_the_country():
    """A country bucket would silently cap a whole block at 20%; the caller
    records a refusal instead (design §7.2)."""
    with pytest.raises(AdminRegionUnresolvedError, match="si_dof"):
        admin_region_for("si_dof", _tile(source_id="si_dof", product_id="dof050"),
                         (14.3, 46.0), country="SI", boundaries=None)


def test_a_centroid_outside_the_boundary_layer_raises():
    boundaries = CentroidRegion(_geojson(), property_name="name")
    with pytest.raises(AdminRegionUnresolvedError, match="centroid"):
        admin_region_for("si_dof", _tile(source_id="si_dof", product_id="dof050"),
                         (99.0, 9.0), country="SI", boundaries=boundaries)


def test_a_source_with_no_decoder_still_resolves_through_the_centroid():
    boundaries = CentroidRegion(_geojson(), property_name="name")
    got = admin_region_for("ch_swisstopo",
                           _tile(source_id="ch_swisstopo", product_id="swissimage"),
                           (14.9, 46.0), country="CH", boundaries=boundaries)
    assert got == "CH-gorenjska"      # toy polygons; the mechanism is the point


def test_a_decoder_that_misses_falls_through_to_the_centroid_not_the_country():
    boundaries = CentroidRegion(_geojson(), property_name="name")
    got = admin_region_for("us_naip", _tile(tile_id="no-state-here"),
                           (14.3, 46.0), country="US", boundaries=boundaries)
    assert got == "US-osrednjeslovenska"


def test_every_source_with_a_provider_has_a_declared_decoder_or_centroid_entry():
    for source_id in PROVIDER_BY_SOURCE:
        assert source_id in REQUIRED_GRANULARITY
        # ADMIN_DECODERS is optional per source; the centroid layer covers the
        # rest, so the only hard requirement is a declared granularity.
        if source_id in ADMIN_DECODERS:
            assert ADMIN_DECODERS[source_id] is not None


# ── survey ────────────────────────────────────────────────────────────────────
def test_survey_id_is_programme_by_region_by_year():
    assert survey_id_for("naip_visualization", "US-MN", date(2022, 7, 26)) == \
        "naip_visualization:US-MN:2022"


def test_survey_id_of_an_undated_tile_is_a_single_conservative_group():
    assert survey_id_for("naip_visualization", "US-MN", None) == \
        "naip_visualization:US-MN:undated"
