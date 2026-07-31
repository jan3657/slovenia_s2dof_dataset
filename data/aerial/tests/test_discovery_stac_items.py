"""Offline tests for the paged STAC /items discovery driver.

    python -m pytest data/aerial/tests/test_discovery_stac_items.py -v
"""
from __future__ import annotations

from data.aerial.drivers import http_session

# The drivers reach the network through the process-wide pooled session
# (drivers/http_session.py). Stubbing module-level `requests` stopped
# intercepting when they were pooled, and these tests silently began
# making real network calls - so they patch the session itself.
_SESSION = http_session.session()

from datetime import date

import pytest

from data.aerial.drivers.discovery.stac_items import (
    StacItemsDiscovery, next_link, promote_asset_gsd, promote_property_gsd,
    select_asset_by_gsd,
)
from data.aerial.sources.schema import DISCOVERY_DRIVERS, IMPLEMENTED_DRIVERS

# Shape measured live from data.geo.admin.ch 2026-07-30: properties carry
# no gsd and no proj:epsg; both live on the asset, and the asset key embeds
# the tile id and the gsd so no fixed key string can address it.
SWISS_ITEM = {
    "id": "swissimage-dop10_2019_2680-1246",
    "bbox": [8.4976126, 47.3598693, 8.5110292, 47.3689848],
    "properties": {"datetime": "2019-01-01T00:00:00Z",
                   "created": "2021-02-17T17:45:28.929753Z"},
    "assets": {
        "swissimage-dop10_2019_2680-1246_0.1_2056.tif": {
            "href": "https://data.geo.admin.ch/a/x_0.1_2056.tif",
            "proj:epsg": 2056, "eo:gsd": 0.1},
        "swissimage-dop10_2019_2680-1246_2_2056.tif": {
            "href": "https://data.geo.admin.ch/a/x_2_2056.tif",
            "proj:epsg": 2056, "eo:gsd": 2.0},
    },
}

# Shape measured live from dop.stac.lgln.niedersachsen.de 2026-07-30:
# no gsd, no proj:epsg, and a bodenpixelgroesse in CENTIMETRES.
NDS_ITEM = {
    "id": "dop20rgbi_32_550_5804_2_ni_2025-03-06",
    "bbox": [9.7346334, 52.3837859, 9.7643265, 52.4019514],
    "properties": {"datetime": "2025-03-06T00:00:00Z", "bodenpixelgroesse": 20},
    "assets": {"dop20_rgb": {"href": "https://dop20-rgb.example/x.tif",
                             "roles": ["data"]}},
}


def test_stac_items_is_a_legal_and_implemented_discovery_driver():
    assert "stac_items" in DISCOVERY_DRIVERS
    assert "stac_items" in IMPLEMENTED_DRIVERS["discovery"]


def test_select_asset_by_gsd_picks_the_asset_that_declares_that_gsd():
    assert select_asset_by_gsd(SWISS_ITEM, 0.1) == \
        "swissimage-dop10_2019_2680-1246_0.1_2056.tif"
    assert select_asset_by_gsd(SWISS_ITEM, 2.0) == \
        "swissimage-dop10_2019_2680-1246_2_2056.tif"


def test_select_asset_by_gsd_raises_when_no_asset_declares_it():
    with pytest.raises(KeyError, match="no asset with eo:gsd"):
        select_asset_by_gsd(SWISS_ITEM, 0.25)


def test_select_asset_by_gsd_refuses_an_ambiguous_choice():
    item = dict(SWISS_ITEM)
    item["assets"] = dict(SWISS_ITEM["assets"])
    item["assets"]["duplicate_0.1.tif"] = {"href": "https://x/y.tif", "eo:gsd": 0.1}
    with pytest.raises(KeyError, match="the choice would be arbitrary"):
        select_asset_by_gsd(item, 0.1)


def test_promote_asset_gsd_copies_the_assets_own_values_and_does_not_mutate():
    key = "swissimage-dop10_2019_2680-1246_0.1_2056.tif"
    out = promote_asset_gsd(SWISS_ITEM, key)
    assert out["properties"]["gsd"] == 0.1
    assert out["properties"]["proj:epsg"] == 2056
    assert "gsd" not in SWISS_ITEM["properties"], "input item must not be mutated"


def test_promote_asset_gsd_raises_rather_than_defaulting_when_the_asset_has_none():
    item = {"id": "x", "properties": {}, "assets": {"a": {"href": "h"}}}
    with pytest.raises(KeyError, match="must not be invented"):
        promote_asset_gsd(item, "a")


def test_promote_property_gsd_converts_centimetres_to_metres():
    out = promote_property_gsd(NDS_ITEM, "bodenpixelgroesse", 0.01)
    assert out["properties"]["gsd"] == pytest.approx(0.2)
    assert "gsd" not in NDS_ITEM["properties"]


def test_promote_property_gsd_accepts_the_value_as_a_string_too():
    """The service returns bodenpixelgroesse as int 20 on some responses and
    as the string "20" on others; both were observed live on 2026-07-30."""
    item = {"id": "x", "properties": {"bodenpixelgroesse": "20"}, "assets": {}}
    assert promote_property_gsd(item, "bodenpixelgroesse", 0.01)["properties"]["gsd"] \
        == pytest.approx(0.2)


def test_promote_property_gsd_raises_when_the_property_is_absent():
    with pytest.raises(KeyError, match="must not be invented"):
        promote_property_gsd({"id": "x", "properties": {}, "assets": {}},
                             "bodenpixelgroesse", 0.01)


def test_next_link_returns_the_next_href_or_none():
    assert next_link({"links": [{"rel": "self", "href": "a"},
                                {"rel": "next", "href": "b"}]}) == "b"
    assert next_link({"links": [{"rel": "self", "href": "a"}]}) is None
    assert next_link({}) is None


def test_constructor_refuses_an_underspecified_gsd_source():
    with pytest.raises(ValueError, match="exactly one"):
        StacItemsDiscovery(endpoint="https://x", collection="c",
                           source_id="s", product_id="p")
    with pytest.raises(ValueError, match="exactly one"):
        StacItemsDiscovery(endpoint="https://x", collection="c", source_id="s",
                           product_id="p", asset_gsd_m=0.1,
                           asset_key="a", gsd_property="b")


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def test_search_follows_next_links_until_limit_is_reached(monkeypatch):
    pages = {
        "P1": {"features": [SWISS_ITEM], "links": [{"rel": "next", "href": "P2"}]},
        "P2": {"features": [dict(SWISS_ITEM, id="second")], "links": []},
    }
    seen: list[str] = []

    def fake_get(url, **kw):
        seen.append(url)
        return _Resp(pages["P1"] if url not in pages else pages[url])

    monkeypatch.setattr(_SESSION, "get", fake_get)
    d = StacItemsDiscovery(endpoint="https://data.geo.admin.ch/api/stac/v0.9",
                           collection="ch.swisstopo.swissimage-dop10",
                           source_id="ch_swisstopo", product_id="swissimage_dop10",
                           asset_gsd_m=0.1)
    tiles = d.search((8.5, 47.36, 8.56, 47.40), limit=2)
    assert [t.tile_id for t in tiles] == ["swissimage-dop10_2019_2680-1246", "second"]
    assert seen[1] == "P2"
    assert tiles[0].native_gsd_m == 0.1
    assert tiles[0].tile_crs == "EPSG:2056"
    assert tiles[0].acquired_start == date(2019, 1, 1)


def test_search_stops_at_limit_without_fetching_another_page(monkeypatch):
    calls: list[str] = []

    def fake_get(url, **kw):
        calls.append(url)
        return _Resp({"features": [SWISS_ITEM, dict(SWISS_ITEM, id="b")],
                      "links": [{"rel": "next", "href": "P2"}]})

    monkeypatch.setattr(_SESSION, "get", fake_get)
    d = StacItemsDiscovery(endpoint="https://x", collection="c", source_id="s",
                           product_id="p", asset_gsd_m=0.1)
    assert len(d.search((0, 0, 1, 1), limit=1)) == 1
    assert len(calls) == 1


def test_search_respects_max_pages_so_a_cursor_loop_cannot_run_forever(monkeypatch):
    def fake_get(url, **kw):
        return _Resp({"features": [SWISS_ITEM], "links": [{"rel": "next", "href": "SAME"}]})

    monkeypatch.setattr(_SESSION, "get", fake_get)
    d = StacItemsDiscovery(endpoint="https://x", collection="c", source_id="s",
                           product_id="p", asset_gsd_m=0.1, max_pages=3)
    assert len(d.search((0, 0, 1, 1), limit=1000)) == 3


def test_search_maps_a_property_gsd_source_and_keeps_the_fixed_asset_key(monkeypatch):
    monkeypatch.setattr(_SESSION, "get",
                        lambda url, **kw: _Resp({"features": [NDS_ITEM], "links": []}))
    d = StacItemsDiscovery(endpoint="https://dop.stac.lgln.niedersachsen.de",
                           collection="DOP", source_id="de_niedersachsen",
                           product_id="dop20", asset_key="dop20_rgb",
                           gsd_property="bodenpixelgroesse", gsd_property_scale=0.01)
    t = d.search((9.70, 52.35, 9.76, 52.40), limit=1)[0]
    assert t.native_gsd_m == pytest.approx(0.2)
    assert t.href == "https://dop20-rgb.example/x.tif"
    assert t.acquired_start == date(2025, 3, 6)
    # No proj:epsg anywhere in the item, so bbox and tile_crs stay a
    # self-consistent WGS84 pair rather than a relabelled degree bbox.
    assert t.tile_crs == "EPSG:4326"


def test_get_driver_returns_a_real_stac_items_driver():
    from data.aerial.drivers.registry import get_driver
    d = get_driver("discovery", "stac_items", endpoint="https://x", collection="c",
                   source_id="s", product_id="p", asset_gsd_m=0.1)
    assert isinstance(d, StacItemsDiscovery)
    assert d.name == "stac_items"


# --- caller-declared native EPSG (smoke build, 2026-07-30) -------------------
def test_a_declared_tile_epsg_projects_an_item_that_carries_none(monkeypatch):
    """Niedersachsen publishes no proj:epsg, so without this the whole product
    is refused by plan_pool as `tile_crs_not_projected` and pools zero crops."""
    monkeypatch.setattr(_SESSION, "get",
                        lambda url, **kw: _Resp({"features": [NDS_ITEM], "links": []}))
    d = StacItemsDiscovery(endpoint="https://dop.stac.lgln.niedersachsen.de",
                           collection="DOP", source_id="de_niedersachsen",
                           product_id="dop20", asset_key="dop20_rgb",
                           gsd_property="bodenpixelgroesse", gsd_property_scale=0.01,
                           tile_epsg=25832)
    t = d.search((9.70, 52.35, 9.76, 52.40), limit=1)[0]
    assert t.tile_crs == "EPSG:25832"
    # The bbox travelled with the CRS: metres, not relabelled degrees.
    assert t.bbox[2] - t.bbox[0] > 100.0


def test_an_items_own_proj_epsg_beats_the_declared_one(monkeypatch):
    """The declared value only ever fills a gap; it never overrides the item."""
    item = dict(NDS_ITEM)
    item["properties"] = {**NDS_ITEM["properties"], "proj:epsg": 25833}
    monkeypatch.setattr(_SESSION, "get",
                        lambda url, **kw: _Resp({"features": [item], "links": []}))
    d = StacItemsDiscovery(endpoint="https://x", collection="DOP", source_id="s",
                           product_id="p", asset_key="dop20_rgb",
                           gsd_property="bodenpixelgroesse", gsd_property_scale=0.01,
                           tile_epsg=25832)
    assert d.search((9.70, 52.35, 9.76, 52.40), limit=1)[0].tile_crs == "EPSG:25833"
