"""Offline tests for the static-catalog STAC discovery driver.

    python -m pytest data/aerial/tests/test_discovery_stac_static.py -v
"""
from __future__ import annotations

from datetime import date

import pytest

from data.aerial.drivers.discovery.stac_static import (
    StacStaticDiscovery, absolutize_asset_href, bbox_intersects, collection_bboxes,
    licensor_names, promote_collection_gsd, resolve_href,
)
from data.aerial.sources.schema import DISCOVERY_DRIVERS, IMPLEMENTED_DRIVERS

ROOT_URL = "https://nz-imagery.s3-ap-southeast-2.amazonaws.com/catalog.json"

# Shapes measured live 2026-07-30.
CATALOG = {
    "stac_version": "1.0.0", "type": "Catalog", "id": "nz-imagery",
    "links": [
        {"rel": "child", "href": "./southland/southland_2023_0.25m/rgb/2193/collection.json",
         "title": "Southland 0.25m Rural Aerial Photos (2023-2024)"},
        {"rel": "child", "href": "./auckland/auckland-central_2023_0.06m/rgb/2193/collection.json",
         "title": "Auckland Central 0.06m Urban Aerial Photos (2023)"},
        {"rel": "child", "href": "./canterbury/canterbury_2020_rgbnir/rgb/2193/collection.json",
         "title": "Canterbury Near-Infrared (2020)"},
    ],
}

COLLECTION = {
    "type": "Collection", "stac_version": "1.0.0", "id": "01H9F13JBT50ZHDNRQ0HGNA45S",
    "title": "Southland 0.25m Rural Aerial Photos (2023-2024)",
    "license": "CC-BY-4.0", "gsd": 0.25,
    "linz:region": "southland", "linz:geospatial_category": "rural-aerial-photos",
    "providers": [
        {"name": "Landpro", "roles": ["producer"]},
        {"name": "Environment Southland", "roles": ["licensor"]},
        {"name": "Toitū Te Whenua Land Information New Zealand",
         "roles": ["host", "processor"]},
    ],
    "extent": {"spatial": {"bbox": [[167.2876352, -46.6863264, 169.3028879, -44.6247872]]},
               "temporal": {"interval": [["2023-01-06T11:00:00Z", "2024-04-13T12:00:00Z"]]}},
    "links": [
        {"rel": "item", "href": "./CB08_5000_0107.json"},
        {"rel": "item", "href": "./CB08_5000_0108.json"},
    ],
}

ITEM = {
    "id": "CB08_5000_0107", "bbox": [167.8843001, -44.6584171, 167.917278, -44.6247872],
    "properties": {"created": "2023-09-09T00:00:00Z", "datetime": None,
                   "start_datetime": "2023-01-06T11:00:00Z",
                   "end_datetime": "2024-04-13T12:00:00Z"},
    "assets": {"visual": {"href": "./CB08_5000_0107.tiff",
                          "type": "image/tiff; application=geotiff; profile=cloud-optimized"}},
}


def test_stac_static_is_a_legal_and_implemented_discovery_driver():
    assert "stac_static" in DISCOVERY_DRIVERS
    assert "stac_static" in IMPLEMENTED_DRIVERS["discovery"]


def test_bbox_intersects_is_true_on_overlap_and_false_on_disjoint():
    assert bbox_intersects((0, 0, 2, 2), (1, 1, 3, 3))
    assert bbox_intersects((0, 0, 2, 2), (2, 2, 3, 3)), "touching edges count as intersecting"
    assert not bbox_intersects((0, 0, 1, 1), (2, 2, 3, 3))
    assert not bbox_intersects((0, 0, 1, 1), (0.5, 2, 0.6, 3))


def test_resolve_href_makes_a_relative_href_absolute():
    base = ("https://nz-imagery.s3-ap-southeast-2.amazonaws.com/southland/"
            "southland_2023_0.25m/rgb/2193/collection.json")
    assert resolve_href(base, "./CB08_5000_0107.json") == (
        "https://nz-imagery.s3-ap-southeast-2.amazonaws.com/southland/"
        "southland_2023_0.25m/rgb/2193/CB08_5000_0107.json")
    assert resolve_href(base, "https://elsewhere/x.json") == "https://elsewhere/x.json"


def test_collection_bboxes_reads_the_spatial_extent():
    assert collection_bboxes(COLLECTION) == [
        (167.2876352, -46.6863264, 169.3028879, -44.6247872)]


def test_licensor_names_returns_only_the_licensor_role():
    assert licensor_names(COLLECTION) == ("Environment Southland",)


def test_licensor_names_is_empty_rather_than_guessing_when_no_role_says_licensor():
    assert licensor_names({"providers": [{"name": "X", "roles": ["host"]}]}) == ()
    assert licensor_names({}) == ()


def test_promote_collection_gsd_copies_the_collections_declared_gsd():
    out = promote_collection_gsd(ITEM, 0.25)
    assert out["properties"]["gsd"] == 0.25
    assert "gsd" not in ITEM["properties"], "input item must not be mutated"


def test_absolutize_asset_href_rewrites_only_the_named_asset():
    item_url = ("https://nz-imagery.s3-ap-southeast-2.amazonaws.com/southland/"
                "southland_2023_0.25m/rgb/2193/CB08_5000_0107.json")
    out = absolutize_asset_href(ITEM, item_url, "visual")
    assert out["assets"]["visual"]["href"].endswith("/CB08_5000_0107.tiff")
    assert out["assets"]["visual"]["href"].startswith("https://")
    assert ITEM["assets"]["visual"]["href"] == "./CB08_5000_0107.tiff"


def test_absolutize_asset_href_raises_on_a_missing_asset():
    with pytest.raises(KeyError, match="visual"):
        absolutize_asset_href({"id": "x", "assets": {}}, "https://x/i.json", "visual")


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def _fake_get_factory(fetched):
    item_url_suffixes = ("CB08_5000_0107.json", "CB08_5000_0108.json")

    def fake_get(url, **kw):
        fetched.append(url)
        if url.endswith("catalog.json"):
            return _Resp(CATALOG)
        if url.endswith("collection.json"):
            return _Resp(COLLECTION)
        if url.endswith(item_url_suffixes):
            return _Resp(ITEM)
        raise AssertionError(f"unexpected fetch: {url}")

    return fake_get


def test_search_prunes_by_href_prefix_before_fetching_any_collection(monkeypatch):
    """The bucket is 1.4M objects. The href prefix filter is the first and
    cheapest bound: it must reject a collection without a network call."""
    fetched: list[str] = []
    monkeypatch.setattr("data.aerial.drivers.discovery.stac_static.requests.get",
                        _fake_get_factory(fetched))
    d = StacStaticDiscovery(endpoint=ROOT_URL, source_id="nz_linz",
                            product_id="nz_imagery", asset_key="visual",
                            href_prefixes=("/southland/",))
    d.search((167.89, -44.65, 167.91, -44.63), limit=1)
    assert not any("auckland" in u for u in fetched)
    assert not any("canterbury" in u for u in fetched)


def test_search_prunes_by_collection_bbox_before_fetching_any_item(monkeypatch):
    fetched: list[str] = []
    monkeypatch.setattr("data.aerial.drivers.discovery.stac_static.requests.get",
                        _fake_get_factory(fetched))
    d = StacStaticDiscovery(endpoint=ROOT_URL, source_id="nz_linz",
                            product_id="nz_imagery", asset_key="visual",
                            href_prefixes=("/southland/",))
    # An AOI in the North Sea: the collection is fetched (its bbox is only
    # knowable from the document) but no item is.
    assert d.search((4.0, 54.0, 4.1, 54.1), limit=5) == []
    assert any("collection.json" in u for u in fetched)
    assert not any(u.endswith("CB08_5000_0107.json") for u in fetched)


def test_search_maps_items_with_absolute_hrefs_and_the_collection_gsd(monkeypatch):
    fetched: list[str] = []
    monkeypatch.setattr("data.aerial.drivers.discovery.stac_static.requests.get",
                        _fake_get_factory(fetched))
    d = StacStaticDiscovery(endpoint=ROOT_URL, source_id="nz_linz",
                            product_id="nz_imagery", asset_key="visual",
                            href_prefixes=("/southland/",))
    tiles = d.search((167.89, -44.65, 167.91, -44.63), limit=1)
    assert len(tiles) == 1
    t = tiles[0]
    assert t.tile_id == "CB08_5000_0107"
    assert t.native_gsd_m == 0.25
    assert t.href.startswith("https://nz-imagery.s3-ap-southeast-2.amazonaws.com/")
    assert t.href.endswith("/CB08_5000_0107.tiff")
    # datetime is null; start/end is the collection's whole flying season, so
    # precision is genuinely `range`, not a fabricated day.
    assert t.acquired_precision == "range"
    assert t.acquired_start == date(2023, 1, 6)
    assert t.acquired_end == date(2024, 4, 13)


def test_search_respects_max_collections_as_a_hard_bound(monkeypatch):
    fetched: list[str] = []
    monkeypatch.setattr("data.aerial.drivers.discovery.stac_static.requests.get",
                        _fake_get_factory(fetched))
    d = StacStaticDiscovery(endpoint=ROOT_URL, source_id="nz_linz",
                            product_id="nz_imagery", asset_key="visual",
                            max_collections=0)
    assert d.search((167.89, -44.65, 167.91, -44.63), limit=5) == []
    assert [u for u in fetched] == [ROOT_URL]


def test_search_filters_by_collection_gsd_when_a_maximum_is_set(monkeypatch):
    monkeypatch.setattr("data.aerial.drivers.discovery.stac_static.requests.get",
                        _fake_get_factory([]))
    d = StacStaticDiscovery(endpoint=ROOT_URL, source_id="nz_linz",
                            product_id="nz_imagery", asset_key="visual",
                            href_prefixes=("/southland/",), collection_gsd_max_m=0.1)
    assert d.search((167.89, -44.65, 167.91, -44.63), limit=5) == []


def test_selected_collections_exposes_the_licensor_for_attribution(monkeypatch):
    monkeypatch.setattr("data.aerial.drivers.discovery.stac_static.requests.get",
                        _fake_get_factory([]))
    d = StacStaticDiscovery(endpoint=ROOT_URL, source_id="nz_linz",
                            product_id="nz_imagery", asset_key="visual",
                            href_prefixes=("/southland/",))
    sel = d.selected_collections((167.89, -44.65, 167.91, -44.63))
    assert len(sel) == 1
    url, coll = sel[0]
    assert url.endswith("/southland/southland_2023_0.25m/rgb/2193/collection.json")
    assert licensor_names(coll) == ("Environment Southland",)


def test_get_driver_returns_a_real_stac_static_driver():
    from data.aerial.drivers.registry import get_driver
    d = get_driver("discovery", "stac_static", endpoint=ROOT_URL, source_id="s",
                   product_id="p", asset_key="visual")
    assert isinstance(d, StacStaticDiscovery)
    assert d.name == "stac_static"


# --- caller-declared native EPSG (smoke build, 2026-07-30) -------------------
def test_a_declared_tile_epsg_projects_linz_items_that_carry_none(monkeypatch):
    """No nz-imagery item or asset declares proj:epsg, so without this every
    LINZ tile stays in EPSG:4326 and plan_pool refuses the whole product."""
    monkeypatch.setattr("data.aerial.drivers.discovery.stac_static.requests.get",
                        _fake_get_factory([]))
    d = StacStaticDiscovery(endpoint=ROOT_URL, source_id="nz_linz",
                            product_id="nz_imagery", asset_key="visual",
                            href_prefixes=("/southland/",), tile_epsg=2193)
    tiles = d.search((167.89, -44.65, 167.91, -44.63), limit=5)
    assert tiles and all(t.tile_crs == "EPSG:2193" for t in tiles)
    assert tiles[0].bbox[2] - tiles[0].bbox[0] > 100.0


def test_without_a_declared_tile_epsg_linz_items_stay_in_wgs84(monkeypatch):
    monkeypatch.setattr("data.aerial.drivers.discovery.stac_static.requests.get",
                        _fake_get_factory([]))
    d = StacStaticDiscovery(endpoint=ROOT_URL, source_id="nz_linz",
                            product_id="nz_imagery", asset_key="visual",
                            href_prefixes=("/southland/",))
    assert all(t.tile_crs == "EPSG:4326"
               for t in d.search((167.89, -44.65, 167.91, -44.63), limit=5))


# --- the item walk is bounded too (smoke build, 2026-07-30) -----------------
def test_the_item_walk_stops_at_max_items_and_says_it_was_truncated(monkeypatch):
    """The item link carries no bbox, so the bbox test costs one HTTP request
    per item and a collection holds ~2,100 of them. An AOI that matches fewer
    items than `limit` asks for used to walk every remaining one."""
    monkeypatch.setattr("data.aerial.drivers.discovery.stac_static.requests.get",
                        _fake_get_factory([]))
    d = StacStaticDiscovery(endpoint=ROOT_URL, source_id="nz_linz",
                            product_id="nz_imagery", asset_key="visual",
                            href_prefixes=("/southland/",), max_items=1)
    # limit=50 is never reached, so only the bound can stop the walk.
    d.search((167.89, -44.65, 167.91, -44.63), limit=50)
    assert d.last_walk_stats["items_fetched"] == 1
    assert d.last_walk_stats["items_cap_reached"] is True


def test_an_untruncated_item_walk_reports_that_it_was_not_truncated(monkeypatch):
    monkeypatch.setattr("data.aerial.drivers.discovery.stac_static.requests.get",
                        _fake_get_factory([]))
    d = StacStaticDiscovery(endpoint=ROOT_URL, source_id="nz_linz",
                            product_id="nz_imagery", asset_key="visual",
                            href_prefixes=("/southland/",))
    tiles = d.search((167.89, -44.65, 167.91, -44.63), limit=5)
    assert tiles
    assert d.last_walk_stats["items_cap_reached"] is False
