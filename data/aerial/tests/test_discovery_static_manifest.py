"""`StaticManifestDiscovery`, offline.

The fixture feature is a real one, copied verbatim from the live IDEuy national
grid on 2026-08-03, so a fixture cannot drift into agreeing with a driver that
has stopped working.
"""
from __future__ import annotations

from datetime import date

import pytest

from data.aerial.drivers.discovery.static_manifest import (
    StaticManifestDiscovery, StaticManifestError,
)

BASE = "https://visualizador.ide.uy/descargas/datos/CN_Remesa_09/02_Ortoimagenes"

FEATURE = {
    "type": "Feature",
    "properties": {
        "Nombre": "C17A6",
        "Remesa": "09",
        "RGBI_16bit": f"{BASE}/01_RGBI_16bits/C17A6_RGBI_16_Remesa_09.tif",
        "RGBI_8bits": f"{BASE}/02_RGBI_8bits/C17A6_RGBI_8_Remesa_09.tif",
        "RGB_JPG": f"{BASE}/03_RGB_8bits/C17A6_RGB_8_Remesa_09.jpg",
        "RGB_JGW": f"{BASE}/03_RGB_8bits/C17A6_RGB_8_Remesa_09.jgw",
        "Metadato_g": "https://visualizador.ide.uy/geonetwork/srv/spa/catalog"
                      ".search#/metadata/50238df5-fded-c64a-be66-5a80d4399587",
    },
    "geometry": {"type": "MultiPolygon", "coordinates": [[[
        [-53.88, -32.625], [-53.82, -32.625], [-53.82, -32.67],
        [-53.88, -32.67], [-53.88, -32.625]]]]},
}

FAR_AWAY = {
    "type": "Feature",
    "properties": dict(FEATURE["properties"], Nombre="Z99Z9"),
    "geometry": {"type": "Polygon", "coordinates": [[
        [-56.5, -34.9], [-56.4, -34.9], [-56.4, -35.0], [-56.5, -35.0],
        [-56.5, -34.9]]]},
}


class FakeSession:
    def __init__(self, payload):
        self.payload = payload
        self.calls = 0

    def get(self, url, **kw):
        self.calls += 1
        payload = self.payload

        class _R:
            def raise_for_status(self_inner):
                return None

            def json(self_inner):
                return payload

        return _R()


@pytest.fixture()
def patched(monkeypatch):
    def install(features):
        session = FakeSession({"type": "FeatureCollection", "features": features})
        monkeypatch.setattr(
            "data.aerial.drivers.discovery.static_manifest.http_session.session",
            lambda: session)
        return session

    return install


def _driver(**kw):
    opts = dict(endpoint="https://example.test/grilla.geojson",
                source_id="uy_ideuy", product_id="ideuy_cn_032",
                asset_property="RGBI_8bits", name_property="Nombre",
                tile_epsg=5383, native_gsd_m=0.32,
                acquired_precision="range",
                acquired_start=date(2017, 1, 1), acquired_end=date(2018, 12, 31))
    opts.update(kw)
    return StaticManifestDiscovery(**opts)


# --- the asset choice, which is the whole reason this driver has a knob ------
def test_the_asset_property_is_required_and_not_defaulted():
    """A feature offers the same sheet at four bit depths and codecs. Guessing
    is how a route reads a JPEG where the registry promised a GeoTIFF."""
    with pytest.raises(ValueError, match="asset_property"):
        StaticManifestDiscovery(endpoint="https://x", tile_epsg=5383)


def test_the_tile_epsg_is_required_and_not_defaulted():
    """The manifest is CRS84 and the files are not, so the frame a crop is cut
    in cannot be read from the manifest."""
    with pytest.raises(ValueError, match="tile_epsg"):
        StaticManifestDiscovery(endpoint="https://x", asset_property="RGBI_8bits")


def test_the_href_is_the_named_asset_and_nothing_else(patched):
    patched([FEATURE])
    tile = _driver().search((-53.9, -32.7, -53.8, -32.6))[0]
    assert tile.href == FEATURE["properties"]["RGBI_8bits"]
    assert "16bits" not in tile.href and ".jpg" not in tile.href


def test_asking_for_the_16_bit_asset_yields_the_16_bit_href(patched):
    """The knob really is a knob - which is what makes registering the 8-bit
    one a decision rather than an accident of the code."""
    patched([FEATURE])
    tile = _driver(asset_property="RGBI_16bit").search(
        (-53.9, -32.7, -53.8, -32.6))[0]
    assert tile.href == FEATURE["properties"]["RGBI_16bit"]


def test_the_collection_records_which_asset_this_index_holds(patched):
    """An index built for the 8-bit asset cannot answer for the 16-bit one, so
    the lock has to be able to tell them apart."""
    assert _driver().collection == "RGBI_8bits"
    assert _driver(asset_property="RGBI_16bit").collection == "RGBI_16bit"


# --- refusals ----------------------------------------------------------------
def test_a_feature_with_no_asset_url_is_refused_not_given_an_empty_href(patched):
    """A pool entry with no href is a crop that can never be fetched and is
    kept anyway - the silent starvation this workstream has closed six times."""
    broken = {"type": "Feature",
              "properties": {"Nombre": "C17A6"},
              "geometry": FEATURE["geometry"]}
    patched([broken])
    with pytest.raises(StaticManifestError, match="RGBI_8bits"):
        _driver().search((-53.9, -32.7, -53.8, -32.6))


def test_a_feature_with_no_name_is_refused(patched):
    broken = {"type": "Feature",
              "properties": {"RGBI_8bits": "https://x/a.tif"},
              "geometry": FEATURE["geometry"]}
    patched([broken])
    with pytest.raises(StaticManifestError, match="Nombre"):
        _driver().search((-53.9, -32.7, -53.8, -32.6))


def test_a_feature_with_no_geometry_is_refused(patched):
    broken = {"type": "Feature", "properties": FEATURE["properties"],
              "geometry": None}
    patched([broken])
    with pytest.raises(StaticManifestError, match="no geometry"):
        _driver().search((-53.9, -32.7, -53.8, -32.6))


def test_an_empty_manifest_is_refused_rather_than_cached(patched):
    """An empty manifest answers every bucket 'no covering item', which is
    indistinguishable from a country with no imagery."""
    patched([])
    with pytest.raises(StaticManifestError, match="no features"):
        _driver().search((-53.9, -32.7, -53.8, -32.6))


# --- the one GET -------------------------------------------------------------
def test_the_manifest_is_fetched_once_however_many_searches_are_run(patched):
    session = patched([FEATURE, FAR_AWAY])
    driver = _driver()
    for _ in range(5):
        driver.search((-53.9, -32.7, -53.8, -32.6))
    assert session.calls == 1
    assert driver.http_requests == 1


def test_harvest_yields_every_sheet_from_the_one_get(patched):
    session = patched([FEATURE, FAR_AWAY])
    items = list(_driver().harvest())
    assert session.calls == 1
    assert sorted(i.tile.tile_id for i in items) == ["C17A6", "Z99Z9"]


def test_the_harvested_tile_is_the_same_object_the_live_search_returns(patched):
    patched([FEATURE])
    harvested = [i.tile for i in _driver().harvest()]
    patched([FEATURE])
    searched = _driver().search((-53.9, -32.7, -53.8, -32.6))
    assert harvested == searched


def test_the_wgs84_bbox_kept_for_the_index_is_the_features_own(patched):
    patched([FEATURE])
    item = next(iter(_driver().harvest()))
    assert item.bbox4326 == (-53.88, -32.67, -53.82, -32.625)


# --- geometry and search -----------------------------------------------------
def test_only_intersecting_sheets_come_back(patched):
    patched([FEATURE, FAR_AWAY])
    tiles = _driver().search((-53.9, -32.7, -53.8, -32.6))
    assert [t.tile_id for t in tiles] == ["C17A6"]


def test_the_tile_bbox_is_in_the_declared_projected_crs(patched):
    from pyproj import Transformer

    patched([FEATURE])
    tile = _driver().search((-53.9, -32.7, -53.8, -32.6))[0]
    assert tile.tile_crs == "EPSG:5383"
    tr = Transformer.from_crs("EPSG:4326", "EPSG:5383", always_xy=True)
    xs, ys = tr.transform([-53.88, -53.82, -53.88, -53.82],
                          [-32.67, -32.67, -32.625, -32.625])
    assert tile.bbox == pytest.approx((min(xs), min(ys), max(xs), max(ys)))


def test_a_multipolygon_and_a_polygon_are_both_understood(patched):
    patched([FEATURE, FAR_AWAY])
    assert len(list(_driver().harvest())) == 2


def test_the_declared_campaign_range_is_carried_onto_every_tile(patched):
    patched([FEATURE])
    tile = _driver().search((-53.9, -32.7, -53.8, -32.6))[0]
    assert tile.acquired_precision == "range"
    assert tile.acquired_start == date(2017, 1, 1)
    assert tile.acquired_end == date(2018, 12, 31)


def test_the_limit_is_honoured(patched):
    patched([FEATURE, FAR_AWAY])
    wide = (-57.0, -35.5, -53.0, -32.0)
    assert len(_driver().search(wide, limit=1)) == 1


def test_a_sheet_outside_the_requested_vintage_is_filtered_out(patched):
    patched([FEATURE])
    assert _driver().search((-53.9, -32.7, -53.8, -32.6),
                            vintage=(2022, 2024)) == []


def test_a_sheet_inside_the_requested_vintage_is_kept(patched):
    patched([FEATURE])
    assert _driver().search((-53.9, -32.7, -53.8, -32.6), vintage=(2017, 2018))
