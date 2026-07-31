"""Static STAC catalog discovery, bounded (Phase 1 design §4).

`s3://nz-imagery` publishes no STAC API - just files. `catalog.json` at the
bucket root carries 823 `rel: child` links; each child is a
`collection.json` carrying up to ~2,100 `rel: item` links; each item is its
own JSON next to its .tiff. The bucket holds 1,409,008 objects, so an
unbounded walk is not an implementation detail, it is a denial of service
against ourselves.

Three facts measured live 2026-07-30 shape this driver:

1. The root catalog's child links carry a title, a checksum and a size, but
   **no bbox**. Geometric pruning therefore cannot happen at the link; the
   collection document must be read. What CAN happen at the link is a cheap
   textual prefix filter, because the href encodes region, survey and gsd
   (``./southland/southland_2023_0.25m/rgb/2193/collection.json``). So the
   walk is bounded three ways, cheapest first: `href_prefixes`, then the
   collection's own `extent.spatial.bbox`, then a hard `max_collections`.
2. Item ``properties`` carry no ``gsd``; the **collection** declares it
   (``"gsd": 0.25``). That value is promoted onto each of its items - a
   value the catalog states about exactly those items, not a guess.
3. Every href in the tree is **relative** (``./CB08_5000_0107.tiff``).
   `stac_item_to_tile` copies the asset href verbatim, so it must be made
   absolute against the item document's own URL first or the resulting
   `SourceTile.href` is unfetchable.

Item mapping itself is unchanged: every tile still comes out of
`stac_item_to_tile`.
"""
from __future__ import annotations

from urllib.parse import urljoin

import certifi
import requests

from data.aerial.drivers import http_session

from data.aerial.drivers.discovery.stac import promote_declared_epsg, stac_item_to_tile
from data.aerial.types import SourceTile


def bbox_intersects(a: tuple[float, float, float, float],
                    b: tuple[float, float, float, float]) -> bool:
    """Closed-interval intersection: touching edges count.

    An AOI that exactly abuts a survey edge does contain that survey's
    boundary pixels, and excluding it would silently drop ground.
    """
    return not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])


def resolve_href(base_url: str, href: str) -> str:
    return urljoin(base_url, href)


def collection_bboxes(collection: dict) -> list[tuple[float, float, float, float]]:
    """Every WGS84 bbox in the collection's spatial extent.

    STAC allows the first entry to be an overall bbox followed by finer
    ones; taking all of them and testing for ANY intersection is the
    conservative reading - it can only over-select, never drop ground.
    """
    spatial = (collection.get("extent") or {}).get("spatial") or {}
    return [tuple(b[:4]) for b in spatial.get("bbox", []) if len(b) >= 4]


def licensor_names(collection: dict) -> tuple[str, ...]:
    """Names of every provider carrying the ``licensor`` role.

    LINZ does not own the copyright in this imagery and explicitly requires
    attribution to name the per-survey licensor instead; across the rural
    0.25-1.0 m surveys there are 29 distinct ones. Returning an empty tuple
    when no provider claims the role is deliberate: a missing licensor is a
    compliance finding, not something to fill in with the host's name.
    """
    out = []
    for p in collection.get("providers", []) or []:
        if "licensor" in (p.get("roles") or []) and p.get("name"):
            out.append(p["name"])
    return tuple(out)


def promote_collection_gsd(item: dict, gsd_m: float) -> dict:
    """Copy the collection's declared ``gsd`` into a shallow copy of the
    item's ``properties``. The input item is never mutated."""
    props = dict(item.get("properties", {}))
    props["gsd"] = float(gsd_m)
    out = dict(item)
    out["properties"] = props
    return out


def absolutize_asset_href(item: dict, item_url: str, asset_key: str) -> dict:
    """Rewrite the named asset's href to an absolute URL, resolved against
    the item document's own URL. Only that asset is touched."""
    assets = dict(item.get("assets", {}))
    if asset_key not in assets:
        raise KeyError(f"STAC item {item.get('id')!r} has no asset {asset_key!r}")
    asset = dict(assets[asset_key])
    asset["href"] = resolve_href(item_url, asset["href"])
    assets[asset_key] = asset
    out = dict(item)
    out["assets"] = assets
    return out


class StacStaticDiscovery:
    name = "stac_static"

    def __init__(self, endpoint: str = "", source_id: str = "", product_id: str = "",
                 asset_key: str = "visual", href_prefixes: tuple[str, ...] = (),
                 collection_gsd_max_m: float | None = None,
                 tile_epsg: int | None = None,
                 max_collections: int = 40, max_items: int = 500) -> None:
        self.endpoint = endpoint
        self.source_id = source_id
        self.product_id = product_id
        self.asset_key = asset_key
        self.href_prefixes = tuple(href_prefixes)
        self.collection_gsd_max_m = collection_gsd_max_m
        # Caller-declared native EPSG, used only when the item declares none -
        # see stac.promote_declared_epsg. Measured 2026-07-30, no nz-imagery
        # item or asset carries proj:epsg, although every collection href
        # encodes it (``.../rgb/2193/collection.json``).
        self.tile_epsg = tile_epsg
        self.max_collections = max_collections
        # Items are the third unbounded axis, and the only one that was still
        # unbounded. `search` cannot prune before fetching - the item link
        # carries no bbox, so the bbox test costs one HTTP request per item -
        # and a collection holds ~2,100 of them at ~1.0 s each. Measured
        # 2026-07-30 during the first live corpus build: an AOI covering four
        # of a survey's item footprints, asked for six tiles, walked the whole
        # 2,105-item canterbury_2025 collection looking for the other two and
        # had not returned after 35 minutes. `max_collections` and `max_pages`
        # (stac_items) already bound their own axis for exactly this reason.
        # Truncation is REPORTED in `last_walk_stats`, never silent.
        self.max_items = max_items
        # Populated by selected_collections(); read by the probe harness and
        # the coverage report so a truncated walk is never mistaken for a
        # complete one.
        self.last_walk_stats: dict = {}
        # A static catalog is immutable for the life of a run, but
        # selected_collections re-walked it on every call: one search per AOI
        # cost ~620 collection fetches each time (~20 min, measured on
        # nz-imagery, which has 823 children). Memoise per instance.
        self._doc_cache: dict[str, dict] = {}
        self._child_url_cache: list[str] | None = None

    def _fetch_json(self, url: str) -> dict:
        resp = http_session.session().get(url, timeout=60, verify=certifi.where())
        resp.raise_for_status()
        return resp.json()

    def _get_json(self, url: str) -> dict:
        if url not in self._doc_cache:
            self._doc_cache[url] = self._fetch_json(url)
        return self._doc_cache[url]

    def _child_urls(self) -> list[str]:
        if self._child_url_cache is not None:
            return self._child_url_cache
        catalog = self._get_json(self.endpoint)
        urls = []
        for link in catalog.get("links", []):
            if link.get("rel") != "child" or not link.get("href"):
                continue
            href = link["href"]
            if self.href_prefixes and not any(p in href for p in self.href_prefixes):
                continue
            urls.append(resolve_href(self.endpoint, href))
        self._child_url_cache = urls
        return urls

    def selected_collections(self, aoi_wgs84) -> list[tuple[str, dict]]:
        """Collections surviving all three bounds, as (url, document) pairs.

        Public because the licensor attribution obligation is a property of
        the collection, not of any one tile, and the probe harness must be
        able to read it without re-walking the catalog.
        """
        urls = self._child_urls()
        out: list[tuple[str, dict]] = []
        examined = 0
        # The cap bounds how many MATCHING collections are taken, not how many
        # child links are looked at. Slicing the link list first made coverage
        # an accident of catalog ordering: nz-imagery has 823 children, so a
        # cap of 40 silently kept whichever 40 happened to be listed first and
        # bbox-filtered only those.
        for url in urls:
            if len(out) >= self.max_collections:
                break
            examined += 1
            coll = self._get_json(url)
            if self.collection_gsd_max_m is not None:
                gsd = coll.get("gsd")
                if gsd is None or float(gsd) > self.collection_gsd_max_m:
                    continue
            boxes = collection_bboxes(coll)
            if not boxes or not any(bbox_intersects(tuple(aoi_wgs84), b) for b in boxes):
                continue
            out.append((url, coll))
        # A bounded walk that does not say what it dropped reads as complete
        # coverage when it is not.
        self.last_walk_stats = {
            "children_total": len(urls),
            "examined": examined,
            "matched": len(out),
            "cap_reached": len(out) >= self.max_collections and examined < len(urls),
            "unexamined": len(urls) - examined,
        }
        return out

    def search(self, aoi_wgs84, *, vintage=None, limit: int = 50) -> list[SourceTile]:
        """Walk surviving collections' item links until `limit` tiles are
        collected.

        `vintage`, when given, is applied against the collection's temporal
        interval before any item is fetched - the items in this catalog all
        repeat their collection's interval, so filtering per item would cost
        one request each and decide nothing extra.

        At most `max_items` item documents are fetched across all surviving
        collections. Hitting that bound returns fewer tiles than `limit`, and
        says so in `last_walk_stats["items_cap_reached"]` - a short answer
        from a truncated walk must not read as an exhausted catalogue.
        """
        tiles: list[SourceTile] = []
        fetched = 0
        truncated = False
        for coll_url, coll in self.selected_collections(aoi_wgs84):
            if vintage and not self._vintage_matches(coll, vintage):
                continue
            gsd = coll.get("gsd")
            if gsd is None:
                raise KeyError(
                    f"STAC collection {coll_url!r} declares no 'gsd' and its items do "
                    f"not either; native_gsd_m must not be invented (design §9)")
            for link in coll.get("links", []):
                if len(tiles) >= limit:
                    self._record_item_walk(fetched, truncated)
                    return tiles
                if link.get("rel") != "item" or not link.get("href"):
                    continue
                if fetched >= self.max_items:
                    truncated = True
                    break
                item_url = resolve_href(coll_url, link["href"])
                item = self._get_json(item_url)
                fetched += 1
                if not bbox_intersects(tuple(aoi_wgs84), tuple(item["bbox"][:4])):
                    continue
                prepared = absolutize_asset_href(
                    promote_declared_epsg(promote_collection_gsd(item, gsd),
                                          self.tile_epsg),
                    item_url, self.asset_key)
                tiles.append(stac_item_to_tile(prepared, self.source_id,
                                               self.product_id, self.asset_key))
            if truncated:
                break
        self._record_item_walk(fetched, truncated)
        return tiles

    def _record_item_walk(self, fetched: int, truncated: bool) -> None:
        self.last_walk_stats = {**self.last_walk_stats,
                                "items_fetched": fetched,
                                "items_cap_reached": truncated,
                                "max_items": self.max_items}

    @staticmethod
    def _vintage_matches(collection: dict, vintage: tuple[int, int]) -> bool:
        interval = ((collection.get("extent") or {}).get("temporal") or {}).get("interval")
        if not interval or not interval[0]:
            return True
        start, end = (interval[0] + [None, None])[:2]
        start_year = int(start[:4]) if start else vintage[0]
        end_year = int(end[:4]) if end else vintage[1]
        return not (end_year < vintage[0] or start_year > vintage[1])
