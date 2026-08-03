"""`ArcgisImageCatalogDiscovery`, offline.

No test here reaches the network: the catalogue is a fake whose rows are the
ones the LIVE Queensland service actually returned on 2026-08-03, copied
verbatim from the probe record, so a fixture cannot drift into agreeing with a
driver that has stopped working.

The licence tests here are the pair of `test_arcgis_mosaic_filter.py`. That
file pins the clause and the guards; this one pins that the DRIVER uses them -
on every request it builds, and on every row it is handed.
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from data.aerial.drivers import arcgis_mosaic as am
from data.aerial.drivers.discovery.arcgis_image_catalog import (
    ArcgisCatalogError, ArcgisCatalogPagingOverrun, ArcgisImageCatalogDiscovery,
)

MGA_BASE = 7800
ZONES = (54, 55, 56)


def _ring(w, s, e, n):
    return {"rings": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}


#: Brisbane, zone 56 only. Attributes verbatim from the live 2026-08-03 query.
BRISBANE = {
    "attributes": {"objectid": 5672, "name": "Brisbane_LGA_2022_10cm_SISP",
                   "year": 2022, "res_value": 10, "acq_platform": 1,
                   "product_type": 3, "lowps": 0.1, "highps": 291.6,
                   "capturestart": 1658620800000, "captureend": 1662940800000},
    "geometry": _ring(152.8, -27.7, 153.3, -27.3)}

#: The Planet mosaic, statewide. This is what an UNFILTERED request returns.
PLANET = {
    "attributes": {"objectid": 4790, "name": "QSat_2017_240cm_Planet_Q3_v2",
                   "year": 2017, "res_value": 240, "acq_platform": 2,
                   "product_type": 1, "lowps": 2.38865713,
                   "highps": 15671.979453420001,
                   "capturestart": 1498867200000, "captureend": 1506729600000},
    "geometry": _ring(138.0, -29.5, 154.0, -10.0)}

#: A scene straddling the 150 E meridian, i.e. the zones 55/56 boundary.
STRADDLER = {
    "attributes": {"objectid": 9001, "name": "Straddler_2022_10cm_SISP",
                   "year": 2022, "res_value": 10, "acq_platform": 1,
                   "product_type": 3, "lowps": 0.1, "highps": 100.0,
                   "capturestart": 1658620800000, "captureend": 1662940800000},
    "geometry": _ring(149.5, -23.5, 150.5, -23.0)}


class FakeSession:
    """Records every request and answers from a scripted list of pages."""

    def __init__(self, pages):
        self.pages = list(pages)
        self.calls: list[dict] = []

    def get(self, url, params=None, **kw):
        self.calls.append({"url": url, "params": dict(params or {})})
        payload = self.pages[min(len(self.calls) - 1, len(self.pages) - 1)]

        class _R:
            def raise_for_status(self_inner):
                return None

            def json(self_inner):
                return payload

        return _R()


@pytest.fixture()
def patched(monkeypatch):
    def install(pages):
        session = FakeSession(pages)
        monkeypatch.setattr(
            "data.aerial.drivers.discovery.arcgis_image_catalog.http_session.session",
            lambda: session)
        return session

    return install


def _driver(**kw):
    return ArcgisImageCatalogDiscovery(
        endpoint="https://example.test/arcgis/rest/services/Basemaps/"
                 "LatestStateProgram_AllUsers/ImageServer",
        source_id="au_qld", product_id="qld_sisp",
        utm_zone_epsg_base=MGA_BASE, zones=ZONES, **kw)


# --- the filter, on the driver -----------------------------------------------
def test_every_search_request_carries_the_open_aerial_clause(patched):
    session = patched([{"features": [BRISBANE]}])
    _driver().search((152.8, -27.7, 153.3, -27.3))
    assert session.calls, "the driver issued no request"
    for call in session.calls:
        assert call["params"]["where"] == am.OPEN_AERIAL_WHERE


def test_every_harvest_request_carries_the_open_aerial_clause(patched):
    session = patched([{"features": [BRISBANE], "exceededTransferLimit": False}])
    list(_driver().harvest())
    assert session.calls
    for call in session.calls:
        assert call["params"]["where"] == am.OPEN_AERIAL_WHERE


def test_the_filter_fields_are_requested_explicitly_not_via_a_wildcard(patched):
    """A service that quietly stopped returning acq_platform would make the row
    guard refuse everything - which is the right direction to fail. Asking for
    `outFields=*` would let it look like the field simply was not there."""
    session = patched([{"features": [BRISBANE]}])
    _driver().search((152.8, -27.7, 153.3, -27.3))
    fields = session.calls[0]["params"]["outFields"].split(",")
    assert "*" not in fields
    assert "acq_platform" in fields and "lowps" in fields


def test_a_planet_row_that_comes_back_anyway_is_refused_not_mapped(patched):
    """The guard that fires if the clause is ever dropped from the request.

    The fake answers with the real Planet row regardless of what was asked,
    which is exactly what the live service would do to a request that lost its
    `where`. The driver must raise rather than turn it into a SourceTile.
    """
    patched([{"features": [BRISBANE, PLANET]}])
    with pytest.raises(am.RestrictedRightsScene) as exc:
        _driver().search((152.8, -27.7, 153.3, -27.3))
    assert "QSat_2017_240cm_Planet_Q3_v2" in str(exc.value)


def test_harvest_refuses_a_planet_row_too(patched):
    patched([{"features": [PLANET], "exceededTransferLimit": False}])
    with pytest.raises(am.RestrictedRightsScene):
        list(_driver().harvest())


def test_the_constructor_offers_no_way_to_ask_for_an_unfiltered_catalogue():
    import inspect

    params = inspect.signature(ArcgisImageCatalogDiscovery.__init__).parameters
    assert not {"where", "mosaic_rule", "include_satellite"} & set(params)


# --- zones -------------------------------------------------------------------
def test_a_scene_inside_one_zone_yields_exactly_one_tile(patched):
    patched([{"features": [BRISBANE]}])
    tiles = _driver().search((152.8, -27.7, 153.3, -27.3))
    assert [t.tile_crs for t in tiles] == ["EPSG:7856"]
    assert tiles[0].tile_id == "Brisbane_LGA_2022_10cm_SISP__z56"


def test_a_scene_straddling_a_meridian_yields_one_tile_per_zone(patched):
    patched([{"features": [STRADDLER]}])
    tiles = _driver().search((149.5, -23.5, 150.5, -23.0))
    assert sorted(t.tile_crs for t in tiles) == ["EPSG:7855", "EPSG:7856"]
    assert sorted(t.tile_id for t in tiles) == [
        "Straddler_2022_10cm_SISP__z55", "Straddler_2022_10cm_SISP__z56"]


def test_the_zone_tiles_are_clipped_to_their_band_not_the_whole_footprint():
    """Reprojecting an UNCLIPPED footprint into a zone it only partly reaches
    claims ground the zone plan would then draw over - tens of kilometres of
    it, at this latitude.

    Two assertions, because they fail for different reasons. The first is that
    each tile is the envelope of its own CLIPPED corners: an envelope, so it
    takes the widest of the footprint's two latitudes rather than the middle
    one, which is what a bbox has to be to cover the polygon it describes. The
    second is the one the clipping exists for - the eastern tile's western edge
    is the reprojection of the MERIDIAN, not of the footprint's far side.
    """
    from pyproj import Transformer

    driver = _driver()
    tiles = {t.tile_crs: t for t in driver.tiles_for_feature(STRADDLER)}

    # zone 55 is 149.5 .. 150.0 of the footprint, zone 56 is 150.0 .. 150.5
    for epsg, west, east in ((7855, 149.5, 150.0), (7856, 150.0, 150.5)):
        tile = tiles[f"EPSG:{epsg}"]
        tr = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
        xs, ys = tr.transform([west, east, west, east],
                              [-23.5, -23.5, -23.0, -23.0])
        assert tile.bbox == pytest.approx((min(xs), min(ys), max(xs), max(ys)))

    # ...and the clip is what makes that true. Unclipped, the zone 56 tile
    # would start a full degree further west - measured here rather than
    # asserted as a round number, so the test states the size of the error it
    # is preventing.
    tr56 = Transformer.from_crs("EPSG:4326", "EPSG:7856", always_xy=True)
    unclipped_xs, _ = tr56.transform([149.5, 150.5, 149.5, 150.5],
                                     [-23.5, -23.5, -23.0, -23.0])
    clipped = tiles["EPSG:7856"]
    assert clipped.bbox[0] - min(unclipped_xs) > 50_000, (
        "the zone 56 tile's western edge is not the meridian - it still "
        "carries ground that belongs to zone 55")
    assert (clipped.bbox[2] - clipped.bbox[0]) < 0.6 * (
        max(unclipped_xs) - min(unclipped_xs))


def test_a_zone_the_footprint_never_reaches_gets_no_tile(patched):
    patched([{"features": [BRISBANE]}])
    tiles = _driver().search((152.8, -27.7, 153.3, -27.3))
    assert "EPSG:7854" not in {t.tile_crs for t in tiles}


def test_the_declared_zones_are_required_not_guessed_from_the_rows():
    """They have to agree exactly with the zones national_plans splits the
    footprint into; deriving them here would let the two disagree in silence."""
    with pytest.raises(ValueError, match="zones"):
        ArcgisImageCatalogDiscovery(endpoint="https://x/ImageServer",
                                    utm_zone_epsg_base=MGA_BASE)


# --- dates and geometry ------------------------------------------------------
def test_capture_dates_are_read_as_utc_days():
    tile = _driver().tiles_for_feature(BRISBANE)[0]
    assert tile.acquired_start == date(2022, 7, 24)
    assert tile.acquired_end == date(2022, 9, 12)
    assert tile.acquired_precision == "day"


def test_native_gsd_comes_from_lowps_not_from_the_res_value_label():
    """`res_value` is centimetres and is a label; `lowps` is the number the
    licence filter is applied to, so it is also what the tile declares."""
    tile = _driver().tiles_for_feature(BRISBANE)[0]
    assert tile.native_gsd_m == 0.1


def test_a_row_with_no_geometry_is_refused_not_given_a_guessed_footprint():
    row = {"attributes": dict(BRISBANE["attributes"]), "geometry": None}
    with pytest.raises(ArcgisCatalogError, match="no geometry"):
        _driver().tiles_for_feature(row)


def test_the_href_is_the_service_because_export_image_is_windowed_by_bbox():
    tile = _driver(href="https://example.test/svc").tiles_for_feature(BRISBANE)[0]
    assert tile.href == "https://example.test/svc"


# --- paging ------------------------------------------------------------------
def test_harvest_pages_until_the_transfer_limit_clears(patched):
    session = patched([
        {"features": [BRISBANE], "exceededTransferLimit": True},
        {"features": [STRADDLER], "exceededTransferLimit": False},
    ])
    items = list(_driver().harvest())
    assert len(session.calls) == 2
    assert session.calls[1]["params"]["resultOffset"] == 1
    assert sorted(i.tile.tile_id for i in items) == [
        "Brisbane_LGA_2022_10cm_SISP__z56",
        "Straddler_2022_10cm_SISP__z55", "Straddler_2022_10cm_SISP__z56"]


def test_harvest_refuses_to_page_forever(patched):
    patched([{"features": [BRISBANE], "exceededTransferLimit": True}])
    with pytest.raises(ArcgisCatalogPagingOverrun):
        list(_driver(max_pages=3).harvest())


def test_an_error_payload_is_raised_rather_than_read_as_zero_rows(patched):
    """An empty answer and a refused request are different statements; reading
    an error document as "no scenes here" is how a country becomes ground
    nobody flew."""
    patched([{"error": {"code": 400, "message": "Unable to complete operation"}}])
    with pytest.raises(ArcgisCatalogError, match="error"):
        _driver().search((152.8, -27.7, 153.3, -27.3))


def test_the_harvested_tile_is_the_same_object_the_live_search_returns(patched):
    """One mapping path, not two. A cached tile that differed from a live one
    would ship a corpus that depends on which drew it."""
    patched([{"features": [BRISBANE], "exceededTransferLimit": False}])
    harvested = [i.tile for i in _driver().harvest()]
    patched([{"features": [BRISBANE]}])
    searched = _driver().search((152.8, -27.7, 153.3, -27.3))
    assert harvested == searched


def test_the_wgs84_bbox_kept_for_the_index_is_the_rows_own(patched):
    patched([{"features": [BRISBANE], "exceededTransferLimit": False}])
    item = next(iter(_driver().harvest()))
    assert item.bbox4326 == (152.8, -27.7, 153.3, -27.3)


# --- vintage -----------------------------------------------------------------
def test_a_scene_outside_the_requested_vintage_is_filtered_out(patched):
    patched([{"features": [BRISBANE]}])
    assert _driver().search((152.8, -27.7, 153.3, -27.3),
                            vintage=(2015, 2016)) == []


def test_a_scene_inside_the_requested_vintage_is_kept(patched):
    patched([{"features": [BRISBANE]}])
    assert _driver().search((152.8, -27.7, 153.3, -27.3), vintage=(2021, 2024))


def test_the_collection_names_the_mosaic_so_a_lock_can_identify_the_index():
    assert _driver().collection == "LatestStateProgram_AllUsers"


def test_the_request_is_json_serialisable_as_sent(patched):
    """`params` goes to requests as-is; a value it cannot encode would fail at
    the socket rather than here."""
    session = patched([{"features": [BRISBANE]}])
    _driver().search((152.8, -27.7, 153.3, -27.3))
    json.dumps(session.calls[0]["params"])
