"""Paged STAC `/items` discovery, with gsd promotion (Phase 1 design §4).

Two facts about real STAC services force this driver to exist alongside
``StacDiscovery``:

1. ``StacDiscovery`` issues ONE ``POST /search`` and returns exactly one
   page; it never follows ``rel: next``. swisstopo's swissimage-dop10
   collection covers Switzerland at 1 km per item, so a single page is not
   a search result, it is a truncation.
2. Neither swisstopo nor Niedersachsen puts ``gsd`` in item
   ``properties``. Measured 2026-07-30:

   - swisstopo item properties are ``{datetime, created, updated}``. The
     gsd lives on each asset as ``eo:gsd`` (0.1 and 2.0), together with
     ``proj:epsg``, and the asset KEY embeds the tile id and the gsd
     (``swissimage-dop10_2019_2680-1246_0.1_2056.tif``), so no fixed
     ``asset_key`` string can address it.
   - Niedersachsen item properties carry ``bodenpixelgroesse`` = 20, in
     CENTIMETRES, delivered sometimes as an int and sometimes as a string.

``stac_item_to_tile`` refuses to invent a gsd (Phase 0 design §9), and it
is right to. This driver therefore PROMOTES a value the item itself
declares into ``properties.gsd`` before mapping. Promotion is relabelling,
plus a caller-supplied unit scale. It is never a default and never a
registry constant pushed onto an item that does not state one - an item
with nothing to promote raises.

The item mapping itself is unchanged: every tile still comes out of
``stac_item_to_tile``.
"""
from __future__ import annotations

import certifi
import requests

from data.aerial.drivers import http_session

from data.aerial.drivers.discovery.stac import promote_declared_epsg, stac_item_to_tile
from data.aerial.types import SourceTile


def select_asset_by_gsd(item: dict, gsd_m: float, *, tol: float = 1e-9) -> str:
    """Key of the single asset whose own declared ``eo:gsd`` equals `gsd_m`.

    Selection is by the value the asset declares, never by parsing the key -
    the key happens to embed the gsd for swisstopo, but that is a naming
    convention, not a contract. An ambiguous match raises rather than
    picking one arbitrarily.
    """
    assets = item.get("assets", {})
    matches = [k for k, a in assets.items()
               if a.get("eo:gsd") is not None and abs(float(a["eo:gsd"]) - gsd_m) <= tol]
    if not matches:
        declared = sorted(str(a.get("eo:gsd")) for a in assets.values())
        raise KeyError(
            f"STAC item {item.get('id')!r} has no asset with eo:gsd == {gsd_m}; "
            f"its assets declare {declared}")
    if len(matches) > 1:
        raise KeyError(
            f"STAC item {item.get('id')!r} has {len(matches)} assets with "
            f"eo:gsd == {gsd_m} ({sorted(matches)}); the choice would be arbitrary")
    return matches[0]


def promote_asset_gsd(item: dict, asset_key: str) -> dict:
    """Copy the named asset's own ``eo:gsd`` (and ``proj:epsg`` when it has
    one) into a shallow copy of the item's ``properties``.

    The input item is never mutated, so the same item may be mapped against
    two different assets. An existing ``properties.proj:epsg`` wins, because
    an item-level declaration is the more authoritative of the two.
    """
    assets = item.get("assets", {})
    if asset_key not in assets:
        raise KeyError(f"STAC item {item.get('id')!r} has no asset {asset_key!r}")
    asset = assets[asset_key]
    if asset.get("eo:gsd") is None:
        raise KeyError(
            f"STAC item {item.get('id')!r} asset {asset_key!r} declares no 'eo:gsd'; "
            f"native_gsd_m must not be invented (design §9)")
    props = dict(item.get("properties", {}))
    props["gsd"] = float(asset["eo:gsd"])
    if props.get("proj:epsg") is None and asset.get("proj:epsg") is not None:
        props["proj:epsg"] = int(asset["proj:epsg"])
    out = dict(item)
    out["properties"] = props
    return out


def promote_property_gsd(item: dict, prop: str, scale: float) -> dict:
    """Copy a differently-named, differently-scaled item property into
    ``properties.gsd``.

    Multiplying by a caller-supplied `scale` is a unit conversion of a value
    the item states (Niedersachsen's ``bodenpixelgroesse`` is in
    centimetres), not a guess about a value it omits.
    """
    props = dict(item.get("properties", {}))
    raw = props.get(prop)
    if raw is None:
        raise KeyError(
            f"STAC item {item.get('id')!r} has no property {prop!r} to promote to "
            f"'gsd'; native_gsd_m must not be invented (design §9)")
    props["gsd"] = float(raw) * scale
    out = dict(item)
    out["properties"] = props
    return out


def next_link(page: dict) -> str | None:
    for link in page.get("links", []):
        if link.get("rel") == "next" and link.get("href"):
            return link["href"]
    return None


class StacItemsDiscovery:
    name = "stac_items"

    def __init__(self, endpoint: str = "", collection: str = "",
                 source_id: str = "", product_id: str = "",
                 asset_key: str | None = None, asset_gsd_m: float | None = None,
                 gsd_property: str | None = None, gsd_property_scale: float = 1.0,
                 tile_epsg: int | None = None,
                 page_size: int = 100, max_pages: int = 50,
                 harvest_page_size: int | None = None,
                 max_harvest_pages: int = 20_000) -> None:
        by_asset = asset_gsd_m is not None
        by_property = asset_key is not None and gsd_property is not None
        if by_asset == by_property:
            raise ValueError(
                "StacItemsDiscovery needs exactly one gsd source: either "
                "asset_gsd_m (select the asset declaring that eo:gsd) or both "
                "asset_key and gsd_property (fixed asset, gsd from an item "
                "property). Got asset_gsd_m=%r, asset_key=%r, gsd_property=%r"
                % (asset_gsd_m, asset_key, gsd_property))
        self.endpoint = endpoint
        self.collection = collection
        self.source_id = source_id
        self.product_id = product_id
        self.asset_key = asset_key
        self.asset_gsd_m = asset_gsd_m
        self.gsd_property = gsd_property
        self.gsd_property_scale = gsd_property_scale
        # Caller-declared native EPSG, used only when the item declares none -
        # see stac.promote_declared_epsg for why this exists and what it may
        # not be used for. Niedersachsen's DOP20 needs it; swisstopo does not
        # (its assets carry proj:epsg).
        self.tile_epsg = tile_epsg
        self.page_size = page_size
        self.max_pages = max_pages
        # A per-bucket search asks for tens of items; a harvest reads the whole
        # collection once and asks for as many as the service will give.
        # Measured 2026-08-03: Niedersachsen answers limit=1000 (93,513 items
        # in 94 requests, 142 s), swisstopo caps every page at 100 whatever is
        # asked for. Asking for 1000 costs nothing where it is refused.
        self.harvest_page_size = (1000 if harvest_page_size is None
                                  else int(harvest_page_size))
        self.max_harvest_pages = int(max_harvest_pages)
        #: Requests this driver has issued; zero for a cached index.
        self.http_requests = 0

    def _first_url(self, aoi_wgs84, vintage, limit: int) -> str:
        bbox = ",".join(f"{v}" for v in aoi_wgs84)
        url = (f"{self.endpoint.rstrip('/')}/collections/{self.collection}/items"
               f"?bbox={bbox}&limit={min(limit, self.page_size)}")
        if vintage:
            url += (f"&datetime={vintage[0]}-01-01T00:00:00Z/"
                    f"{vintage[1]}-12-31T23:59:59Z")
        return url

    def _map_one(self, item: dict) -> SourceTile:
        if self.asset_gsd_m is not None:
            key = select_asset_by_gsd(item, self.asset_gsd_m)
            promoted = promote_asset_gsd(item, key)
        else:
            key = self.asset_key
            promoted = promote_property_gsd(item, self.gsd_property,
                                            self.gsd_property_scale)
        promoted = promote_declared_epsg(promoted, self.tile_epsg)
        return stac_item_to_tile(promoted, self.source_id, self.product_id, key)

    def harvest(self, *, vintage=None, bbox=None, page_size: int | None = None,
                on_page=None):
        """Every item in the collection, paged to exhaustion, ONCE.

        The fetch half of `drivers.discovery.item_index`; see
        `StacDiscovery.harvest` for why. Each item goes through this driver's
        own ``_map_one``, so the gsd and epsg promotions a cached tile carries
        are exactly the ones a live one would.
        """
        from data.aerial.drivers.discovery.item_index import (
            IndexedItem, ItemIndexHarvestOverrun,
        )

        size = self.harvest_page_size if page_size is None else int(page_size)
        url = f"{self.endpoint.rstrip('/')}/collections/{self.collection}/items?limit={size}"
        if bbox is not None:
            url += "&bbox=" + ",".join(f"{v}" for v in bbox)
        if vintage:
            url += (f"&datetime={vintage[0]}-01-01T00:00:00Z/"
                    f"{vintage[1]}-12-31T23:59:59Z")
        self.http_requests = 0
        pages = 0
        while True:
            if pages >= self.max_harvest_pages:
                raise ItemIndexHarvestOverrun(
                    f"{self.endpoint} kept offering a 'next' link after "
                    f"{pages} pages; refusing to page further")
            resp = http_session.session().get(url, timeout=180,
                                              verify=certifi.where())
            resp.raise_for_status()
            self.http_requests += 1
            pages += 1
            page = resp.json()
            features = page.get("features", [])
            for item in features:
                yield IndexedItem(tile=self._map_one(item),
                                  bbox4326=tuple(float(v)
                                                 for v in item["bbox"][:4]))
            if on_page is not None:
                on_page(pages, self.http_requests)
            nxt = next_link(page)
            if not features or not nxt:
                return
            url = nxt

    def search(self, aoi_wgs84, *, vintage=None, limit: int = 50) -> list[SourceTile]:
        """Follow ``rel: next`` until `limit` tiles are collected.

        ``max_pages`` is a hard stop, not an optimisation: a service that
        returns a self-referential ``next`` link (or one that never
        terminates) must not be able to hang the harness. The CA bundle is
        pinned explicitly per design §5.8 - this environment's default
        Python trust store fails where curl succeeds.
        """
        url = self._first_url(aoi_wgs84, vintage, limit)
        tiles: list[SourceTile] = []
        pages = 0
        while url and pages < self.max_pages and len(tiles) < limit:
            resp = http_session.session().get(url, timeout=60, verify=certifi.where())
            self.http_requests += 1
            resp.raise_for_status()
            page = resp.json()
            for item in page.get("features", []):
                if len(tiles) >= limit:
                    break
                tiles.append(self._map_one(item))
            pages += 1
            url = next_link(page)
        return tiles
