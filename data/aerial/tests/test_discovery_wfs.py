"""Offline tests for the WFS 2.0 feature-index discovery driver.

    python -m pytest data/aerial/tests/test_discovery_wfs.py -v
"""
from __future__ import annotations

from data.aerial.drivers import http_session

# The drivers reach the network through the process-wide pooled session
# (drivers/http_session.py). Stubbing module-level `requests` stopped
# intercepting when they were pooled, and these tests silently began
# making real network calls - so they patch the session itself.
_SESSION = http_session.session()

from datetime import date
from urllib.parse import parse_qs, urlsplit

import pytest

from data.aerial.drivers.discovery.wfs_feature import (
    WfsFeatureDiscovery, build_getfeature_url, feature_bbox, wfs_feature_to_tile,
)
from data.aerial.sources.schema import DISCOVERY_DRIVERS, IMPLEMENTED_DRIVERS

ENDPOINT = "https://ipi.eprostor.gov.si/wfs-si-gurs/wfs"
HREF = "https://ipi.eprostor.gov.si/jv-api/v1/download-dof"

# Shape measured live 2026-07-30.
FEATURE = {
    "type": "Feature", "id": "PS_LIST5.1050", "geometry_name": "GEOM",
    "geometry": {"type": "Polygon", "coordinates": [[
        [434750, 100000], [437000, 100000], [437000, 103000],
        [434750, 103000], [434750, 100000]]]},
    "properties": {"FEATUREID": 1050, "NOMENKLA": "D0642", "SEKCIJA": "N D 06",
                   "ST_LISTA": None, "LETO_SNEMANJA": "2024"},
    "bbox": [434750, 100000, 437000, 103000],
}


def test_wfs_feature_is_a_legal_and_implemented_discovery_driver():
    assert "wfs_feature" in DISCOVERY_DRIVERS
    assert "wfs_feature" in IMPLEMENTED_DRIVERS["discovery"]


def test_feature_bbox_prefers_the_declared_bbox():
    assert feature_bbox(FEATURE) == (434750.0, 100000.0, 437000.0, 103000.0)


def test_feature_bbox_falls_back_to_the_geometry_when_none_is_declared():
    f = {k: v for k, v in FEATURE.items() if k != "bbox"}
    assert feature_bbox(f) == (434750.0, 100000.0, 437000.0, 103000.0)


def test_feature_bbox_raises_when_there_is_neither():
    with pytest.raises(ValueError, match="no bbox and no usable geometry"):
        feature_bbox({"type": "Feature", "properties": {}})


def test_wfs_feature_to_tile_carries_the_survey_year_at_year_precision():
    t = wfs_feature_to_tile(FEATURE, source_id="si_dof", product_id="dof050",
                            tile_crs="EPSG:3794", tile_id_property="NOMENKLA",
                            year_property="LETO_SNEMANJA", native_gsd_m=0.5, href=HREF)
    assert t.tile_id == "D0642"
    assert t.tile_crs == "EPSG:3794"
    assert t.bbox == (434750.0, 100000.0, 437000.0, 103000.0)
    assert t.native_gsd_m == 0.5
    assert t.href == HREF
    assert t.acquired_precision == "year"
    assert t.acquired_start == date(2024, 1, 1)
    assert t.acquired_end == date(2024, 12, 31)


def test_wfs_feature_to_tile_records_absence_rather_than_inventing_a_date():
    f = {**FEATURE, "properties": {**FEATURE["properties"], "LETO_SNEMANJA": None}}
    t = wfs_feature_to_tile(f, source_id="si_dof", product_id="dof050",
                            tile_crs="EPSG:3794", tile_id_property="NOMENKLA",
                            year_property="LETO_SNEMANJA", native_gsd_m=0.5, href=HREF)
    assert t.acquired_start is None and t.acquired_end is None
    assert t.acquired_precision == "range"


def test_wfs_feature_to_tile_raises_on_an_unusable_year_rather_than_guessing():
    f = {**FEATURE, "properties": {**FEATURE["properties"], "LETO_SNEMANJA": "recently"}}
    with pytest.raises(ValueError, match="not a four-digit year"):
        wfs_feature_to_tile(f, source_id="si_dof", product_id="dof050",
                            tile_crs="EPSG:3794", tile_id_property="NOMENKLA",
                            year_property="LETO_SNEMANJA", native_gsd_m=0.5, href=HREF)


def test_wfs_feature_to_tile_raises_when_the_id_property_is_missing():
    f = {**FEATURE, "properties": {"LETO_SNEMANJA": "2024"}}
    with pytest.raises(KeyError, match="NOMENKLA"):
        wfs_feature_to_tile(f, source_id="si_dof", product_id="dof050",
                            tile_crs="EPSG:3794", tile_id_property="NOMENKLA",
                            year_property="LETO_SNEMANJA", native_gsd_m=0.5, href=HREF)


def test_build_getfeature_url_is_a_valid_wfs_2_0_request_with_a_crs_qualified_bbox():
    url = build_getfeature_url(ENDPOINT, "SI.GURS.DTS:PS_LIST5",
                               (434750.0, 100000.0, 437000.0, 103000.0),
                               "EPSG:3794", 5, {"REFERER_APP_CODE": "JV"})
    q = parse_qs(urlsplit(url).query)
    assert q["service"] == ["WFS"] and q["version"] == ["2.0.0"]
    assert q["request"] == ["GetFeature"]
    assert q["typeNames"] == ["SI.GURS.DTS:PS_LIST5"]
    assert q["outputFormat"] == ["application/json"]
    assert q["srsName"] == ["EPSG:3794"]
    assert q["count"] == ["5"]
    assert q["REFERER_APP_CODE"] == ["JV"]
    # WFS 2.0 permits a CRS URI as the fifth bbox element; without it the
    # server would interpret the numbers in its own default CRS.
    assert q["bbox"] == ["434750.0,100000.0,437000.0,103000.0,EPSG:3794"]


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def test_search_reprojects_the_wgs84_aoi_into_the_services_own_crs(monkeypatch):
    """DiscoveryDriver.search takes a WGS84 AOI by protocol, but this service
    indexes in EPSG:3794; sending degrees would select nothing."""
    seen: list[str] = []

    def fake_get(url, **kw):
        seen.append(url)
        return _Resp({"features": [FEATURE], "numberMatched": 1})

    monkeypatch.setattr(_SESSION, "get", fake_get)
    d = WfsFeatureDiscovery(endpoint=ENDPOINT, type_names="SI.GURS.DTS:PS_LIST5",
                            source_id="si_dof", product_id="dof050",
                            tile_id_property="NOMENKLA", year_property="LETO_SNEMANJA",
                            native_gsd_m=0.5, href=HREF, srs_name="EPSG:3794",
                            extra_params={"REFERER_APP_CODE": "JV"})
    tiles = d.search((14.79, 45.94, 14.82, 45.97), limit=1)
    assert len(tiles) == 1 and tiles[0].tile_id == "D0642"
    bbox = parse_qs(urlsplit(seen[0]).query)["bbox"][0]
    xs = [float(v) for v in bbox.split(",")[:4]]
    # Slovenian D96/TM eastings are ~370,000-625,000 and northings
    # ~29,000-196,000 - metres, not degrees.
    assert 300_000 < xs[0] < xs[2] < 700_000
    assert 20_000 < xs[1] < xs[3] < 250_000


def test_search_honours_limit(monkeypatch):
    monkeypatch.setattr(_SESSION, "get",
                        lambda url, **kw: _Resp({"features": [FEATURE, FEATURE, FEATURE]}))
    d = WfsFeatureDiscovery(endpoint=ENDPOINT, type_names="t", source_id="s",
                            product_id="p", tile_id_property="NOMENKLA",
                            year_property="LETO_SNEMANJA", native_gsd_m=0.5, href=HREF,
                            srs_name="EPSG:3794")
    assert len(d.search((14.79, 45.94, 14.82, 45.97), limit=2)) == 2


def test_search_filters_by_vintage_on_the_survey_year(monkeypatch):
    older = {**FEATURE, "properties": {**FEATURE["properties"],
                                       "NOMENKLA": "D0502", "LETO_SNEMANJA": "2019"}}
    monkeypatch.setattr(_SESSION, "get",
                        lambda url, **kw: _Resp({"features": [FEATURE, older]}))
    d = WfsFeatureDiscovery(endpoint=ENDPOINT, type_names="t", source_id="s",
                            product_id="p", tile_id_property="NOMENKLA",
                            year_property="LETO_SNEMANJA", native_gsd_m=0.5, href=HREF,
                            srs_name="EPSG:3794")
    tiles = d.search((14.79, 45.94, 14.82, 45.97), vintage=(2023, 2026), limit=10)
    assert [t.tile_id for t in tiles] == ["D0642"]


def test_get_driver_returns_a_real_wfs_feature_driver():
    from data.aerial.drivers.registry import get_driver
    d = get_driver("discovery", "wfs_feature", endpoint=ENDPOINT, type_names="t",
                   source_id="s", product_id="p", tile_id_property="NOMENKLA",
                   year_property="LETO_SNEMANJA", native_gsd_m=0.5, href=HREF)
    assert isinstance(d, WfsFeatureDiscovery)
    assert d.name == "wfs_feature"
