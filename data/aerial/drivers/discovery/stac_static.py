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

THE CATALOGUE INDEX (`catalog_index=True`, measured 2026-08-03)
---------------------------------------------------------------
The walk above is bounded, but it is still a WALK, and on this route the walk
IS the query: an item link carries no bbox, so answering "which item covers
this cell" costs one GET per item examined - 2,105 of them (~10.7 min) against
ONE of 823 collections. LINZ therefore resolved nothing at national scale and
was declared `index_unavailable` in `smoke_build.UNRESOLVABLE_INDEX_ROUTES`.

Fact 1 above said geometric pruning cannot happen at the child link because it
carries no bbox. That is true and it is not the whole truth: the link's HREF
carries region, survey slug, survey years, GSD and CRS, and the collection
document it points at carries the authoritative bbox, the temporal interval,
the licensor, and - in its item links - the Topo50 grid its tiles sit on. A
Topo50 id decodes to EPSG:2193 bounds by closed-form arithmetic
(`linz_tile_grid`), so once the collection is read, every one of its items has
a geometry for free.

So `catalog_index=True` answers a bbox query in **one GET of catalog.json plus
one GET per collection surviving the href gate, for the whole run** - and zero
thereafter, because a static catalogue is immutable while it is being read.
The count is bounded by COLLECTIONS and can never be bounded by items.

Measured on the live bucket 2026-08-03 with this product's own gate: 823 child
links in, 25 candidates out, so **26 HTTP requests index 24,990 items across
15 surveys and 10 regions, and answer any number of cells**.

The gate is a band and a grid, not just a ceiling (design §4, and
`crop_cells_covered`'s `MAX_TILES_PER_CROP`):

* `collection_leaf` keeps `/rgb/` and excludes the sibling `/rgbnir/`.
* `tile_epsg` excludes the one collection published in EPSG:3793 - `fetch`
  windows a crop by raw bbox arithmetic in one CRS and nothing reprojects.
* `collection_gsd_min_m`/`_max_m` is the product's OWN declared native GSD
  range, so a discovered tile can never contradict the registry.
* `collection_categories` reads `linz:geospatial_category`, which separates
  the modern rural/urban programmes from 375 historic film scans, 24 ancillary
  event surveys and 2 satellite mosaics without regexing titles.
* `min_tile_scale` refuses a survey whose Topo50 tiles are too small to fill a
  crop cell: 1:500 tiles are 240 x 360 m, so a 1024 m cell needs up to 24 of
  them against a cap of 9. Such a survey could only lose the cell - and worse,
  stack on top of a usable one and take the cell down with it.

Overlapping surveys are the trap that costs cells rather than wastes requests.
A point in New Zealand sits inside a median of 10 modern collections' bboxes
(measured over 300 samples), and `crop_cells_covered` counts every box it is
handed, so returning them all refuses the cell `too_many_source_tiles`.
`search` therefore RANKS the surviving collections and lets a lower-ranked one
contribute only over ground no better-ranked one already covers.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from urllib.parse import urljoin

import certifi
import requests

from data.aerial.drivers import http_session

from data.aerial.drivers.discovery import linz_tile_grid as grid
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


def _overlaps(a: tuple[float, float, float, float],
              b: tuple[float, float, float, float]) -> bool:
    """Open-interval overlap: shared ground, not a shared edge.

    The opposite convention to `bbox_intersects` on purpose. There, touching
    edges must count, because an AOI abutting a survey edge does contain that
    survey's boundary pixels. Here, two Topo50 tiles that share an edge share
    no pixels, and treating that as a clash would refuse every tile after the
    first.
    """
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


def _interval_matches(coll, vintage: tuple[int, int]) -> bool:
    """Does the collection's own interval reach into the requested years?"""
    start_year = coll.start.year if coll.start else vintage[0]
    end_year = coll.end.year if coll.end else vintage[1]
    return not (end_year < vintage[0] or start_year > vintage[1])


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


@dataclass(frozen=True)
class CollectionHref:
    """What a child link's href says before anything is fetched.

    Every field here is a CLAIM, not a fact: it is what the catalogue's own
    path naming asserts, and it is used only to decide which collections are
    worth one GET each. The collection document is what settles region, GSD,
    bbox and dates, and where the two disagree the file wins and the
    disagreement is recorded - see `StacStaticDiscovery.last_walk_stats`
    ['href_disagreements'].
    """
    region: str
    slug: str
    leaf: str
    epsg: int
    years: tuple[int, ...]
    gsd_m: float


def parse_collection_href(href: str) -> CollectionHref | None:
    """`{region}/{slug}/{leaf}/{epsg}/collection.json` -> `CollectionHref`.

    None, not an exception, for a path this shape does not fit: measured
    2026-08-03, 823 of 823 child links fit it, and the two that carry
    something other than a year in the years slot are 10 m satellite mosaics
    the gate would drop anyway. A future child in an unknown shape must be
    COUNTED as unparsed, not crash a national run.

    The slug's last two `_`-separated tokens are the survey window and the
    GSD, e.g. `southland_2023_0.25m`, `auckland-coast_2022-2023_0.05m`,
    `bay-of-plenty_sn8925_19880220_0.15m` (a scanned survey carrying a full
    date where a year is expected).
    """
    parts = (href or "").lstrip("./").split("/")
    if len(parts) != 5 or parts[4] != "collection.json":
        return None
    region, slug, leaf, epsg = parts[0], parts[1], parts[2], parts[3]
    if not epsg.isdigit():
        return None
    bits = slug.rsplit("_", 2)
    if len(bits) != 3 or not bits[2].endswith("m"):
        return None
    try:
        gsd_m = float(bits[2][:-1])
    except ValueError:
        return None
    years = tuple(int(y[:4]) for y in bits[1].split("-") if y[:4].isdigit())
    if not years:
        return None
    return CollectionHref(region=region, slug=slug, leaf=leaf, epsg=int(epsg),
                          years=years, gsd_m=gsd_m)


def collection_interval(collection: dict) -> tuple[date | None, date | None]:
    """`(start, end)` of the collection's temporal extent, as dates.

    The AUTHORITATIVE dates for every item in the collection: measured over
    two independent surveys 2026-07-30, an item's `properties.datetime` is
    null and its `start_datetime`/`end_datetime` repeat this interval
    verbatim, so reading it here decides what an item fetch would have.
    """
    interval = ((collection.get("extent") or {}).get("temporal") or {}).get("interval")
    if not interval or not interval[0]:
        return (None, None)
    out: list[date | None] = []
    for value in (interval[0] + [None, None])[:2]:
        if not value:
            out.append(None)
            continue
        out.append(datetime.fromisoformat(str(value).replace("Z", "+00:00")).date())
    return (out[0], out[1])


def interval_precision(start: date | None, end: date | None,
                       href_years: tuple[int, ...] = ()) -> str:
    """What precision this interval honestly supports: `day` or `range`.

    The blanket `range` this route carried is pessimistic. Measured live
    2026-08-03 over the 284 modern RGB collections at 1.0 m or finer, 45 open
    and close on the SAME CALENDAR DAY - a real day-precision claim, which §8
    season quotas can be filled from and `range` cannot.

    It is genuinely mixed, though, so this is derived per collection and never
    declared for the product: 163 of the 284 span more than a month and 33
    span more than a year.

    Two guards, both of which cost precision rather than buy it:

    * a two-day window is not a day. Only `start.date() == end.date()`
      qualifies; the tightest non-same-day interval seen is 2 days.
    * a same-day interval its own href CONTRADICTS stays `range`. Four
      collections declare a single instant while their slug says the survey
      ran across two years (`auckland_2010-2011_0.125m` claims one moment on
      2011-09-05). A date claim is never strengthened over a disagreement.
    """
    if start is None or end is None or start != end:
        return "range"
    if href_years and set(href_years) != {start.year}:
        return "range"
    return "day"


def collection_item_ids(collection: dict) -> tuple[str, ...]:
    """The ids of every item the collection lists, from its `rel: item` links.

    The link href is `./{item_id}.json` and the item's own visual asset is
    `./{item_id}.tiff` beside it - measured over every collection read on
    2026-08-03 - so this is the whole item inventory for zero further
    requests. It is the CATALOGUE's statement of which tiles exist, which is
    what the Topo50 arithmetic cannot know: a survey has edges and holes.
    """
    out = []
    for link in collection.get("links", []) or []:
        if link.get("rel") != "item" or not link.get("href"):
            continue
        name = link["href"].rsplit("/", 1)[-1]
        out.append(name[:-5] if name.endswith(".json") else name)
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


#: Why a child link never became a candidate. Every one is COUNTED in
#: `last_walk_stats['rejected']`; this project has closed six silent-starvation
#: bugs and a collection that vanishes without a reason is the seventh.
COLLECTION_REJECT_REASONS: dict[str, str] = {
    "href_unparsed": (
        "the child link's href is not "
        "`{region}/{slug}/{leaf}/{epsg}/collection.json` with a "
        "`{name}_{years}_{gsd}m` slug, so nothing can be claimed about it "
        "before it is fetched"),
    "leaf_not_selected": (
        "the href's leaf is not the one this product reads - `/rgbnir/` is a "
        "genuinely 4-colour-band product, not this RGB one"),
    "crs_not_native": (
        "the href declares a CRS other than the product's native one, and "
        "`fetch` windows a crop out of its tile by raw bbox arithmetic in ONE "
        "CRS (design D1, nothing reprojects)"),
    "gsd_out_of_band": (
        "the href's GSD is outside the native range the registry declares for "
        "this product; admitting it would ship crops whose `native_gsd_m` "
        "contradicts the manifest"),
    "category_excluded": (
        "`linz:geospatial_category` names a programme this product does not "
        "read - historic film scans, event-response ancillary flights and "
        "satellite mosaics all live in this catalogue"),
    "tile_grid_too_fine": (
        "the collection's Topo50 tiles are too small for a crop cell to be "
        "assembled from `MAX_TILES_PER_CROP` of them, so it could only ever "
        "lose the cell - and stack on a usable survey and lose it too"),
    "no_bbox": "the collection declares no spatial extent to test",
    "no_gsd": (
        "the collection declares no `gsd`; `native_gsd_m` must not be "
        "invented (design §9)"),
    "no_items": "the collection lists no items",
    "no_licensor": (
        "no provider carries the `licensor` role. Toitū Te Whenua does not "
        "own the copyright in all of this imagery and the licence's own "
        "attribution condition requires the per-survey licensor, so this is a "
        "compliance finding - not something to fill in with the host's name"),
}


@dataclass(frozen=True)
class _IndexedCollection:
    """One collection, distilled to what a bbox query needs.

    The whole document is NOT kept: 685 of them hold 620,000 item links and
    the driver lives for a whole national run.
    """
    url: str
    href: CollectionHref
    slug: str
    region: str
    gsd_m: float
    scale: int
    bboxes: tuple[tuple[float, float, float, float], ...]
    start: date | None
    end: date | None
    precision: str
    licensors: tuple[str, ...]
    item_ids: frozenset


class StacStaticDiscovery:
    name = "stac_static"

    def __init__(self, endpoint: str = "", source_id: str = "", product_id: str = "",
                 asset_key: str = "visual", href_prefixes: tuple[str, ...] = (),
                 collection_gsd_max_m: float | None = None,
                 tile_epsg: int | None = None,
                 max_collections: int = 40, max_items: int = 500,
                 catalog_index: bool = False,
                 collection_leaf: str | None = None,
                 collection_gsd_min_m: float | None = None,
                 collection_categories: tuple[str, ...] = (),
                 min_tile_scale: int | None = None,
                 tile_asset_suffix: str = ".tiff") -> None:
        #: Requests this driver has issued, the same field every other
        #: discovery driver reports so `driver_tile_resolver` can total them.
        self.http_requests = 0
        # --- the catalogue index (see the module header) -------------------
        # Off by default: the item walk is what the probe harness measures and
        # what every other caller of this driver has always had.
        self.catalog_index = bool(catalog_index)
        self.collection_leaf = collection_leaf
        self.collection_gsd_min_m = collection_gsd_min_m
        self.collection_categories = tuple(collection_categories)
        self.min_tile_scale = min_tile_scale
        self.tile_asset_suffix = tile_asset_suffix
        self._index: list[_IndexedCollection] | None = None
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
        # Counted here rather than at the call sites so the memo cannot make a
        # request invisible: `driver_tile_resolver` reports `http_requests` per
        # product, and a driver that answered 30,000 buckets while reporting
        # zero would be the very claim Task 16 has to prove.
        self.http_requests += 1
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

    # --- the catalogue index -----------------------------------------------

    def _href_candidates(self) -> tuple[list[tuple[str, CollectionHref]], dict]:
        """Which child links are worth one GET each, and why the rest are not.

        The ONLY place the walk is bounded, and it is bounded before any
        collection document is read. Measured live 2026-08-03 on nz-imagery:
        823 child links in, 25 candidates out under the 0.25 m gate - 670
        rejected on GSD, 127 as `/rgbnir/`, 1 as EPSG:3793.
        """
        catalog = self._get_json(self.endpoint)
        children = [l for l in catalog.get("links", [])
                    if l.get("rel") == "child" and l.get("href")]
        rejected: dict[str, int] = {}

        def reject(reason: str) -> None:
            rejected[reason] = rejected.get(reason, 0) + 1

        out: list[tuple[str, CollectionHref]] = []
        for link in children:
            ref = parse_collection_href(link["href"])
            if ref is None:
                reject("href_unparsed")
                continue
            if self.collection_leaf is not None and ref.leaf != self.collection_leaf:
                reject("leaf_not_selected")
                continue
            if self.tile_epsg is not None and ref.epsg != int(self.tile_epsg):
                reject("crs_not_native")
                continue
            if ((self.collection_gsd_min_m is not None
                 and ref.gsd_m < self.collection_gsd_min_m)
                    or (self.collection_gsd_max_m is not None
                        and ref.gsd_m > self.collection_gsd_max_m)):
                reject("gsd_out_of_band")
                continue
            out.append((resolve_href(self.endpoint, link["href"]), ref))
        return out, {"children_total": len(children), "rejected": rejected}

    def _build_index(self) -> list[_IndexedCollection]:
        """Fetch every candidate collection ONCE and keep what a query needs.

        This is the whole HTTP cost of the route: `1 + len(candidates)` GETs
        for the life of the driver, whatever the pool's size. A static
        catalogue does not change while it is being read, so the memo is not
        an optimisation - it is the property that makes the count bounded by
        collections rather than by queries.
        """
        candidates, stats = self._href_candidates()
        rejected = stats["rejected"]
        disagreements: dict[str, str] = {}
        index: list[_IndexedCollection] = []
        gets = 0

        def reject(reason: str) -> None:
            rejected[reason] = rejected.get(reason, 0) + 1

        for url, ref in candidates:
            coll = self._get_json(url)
            gets += 1
            category = coll.get("linz:geospatial_category")
            if self.collection_categories and category not in self.collection_categories:
                reject("category_excluded")
                continue
            gsd = coll.get("gsd")
            if gsd is None:
                reject("no_gsd")
                continue
            gsd = float(gsd)
            # The file wins over the href, so the BAND is re-applied to the
            # authoritative value. A slug that understated its own GSD would
            # otherwise smuggle a coarser survey past the gate.
            if ((self.collection_gsd_min_m is not None and gsd < self.collection_gsd_min_m)
                    or (self.collection_gsd_max_m is not None
                        and gsd > self.collection_gsd_max_m)):
                reject("gsd_out_of_band")
                continue
            item_ids = collection_item_ids(coll)
            if not item_ids:
                reject("no_items")
                continue
            try:
                scale = grid.parse_tile_id(item_ids[0])[1]
            except grid.LinzTileIdError:
                reject("href_unparsed")
                continue
            if self.min_tile_scale is not None and scale < self.min_tile_scale:
                reject("tile_grid_too_fine")
                continue
            boxes = collection_bboxes(coll)
            if not boxes:
                reject("no_bbox")
                continue
            names = licensor_names(coll)
            if not names:
                reject("no_licensor")
                continue
            slug = coll.get("linz:slug") or ref.slug
            region = coll.get("linz:region") or ref.region
            start, end = collection_interval(coll)
            # Where the href and the file disagree the file wins - and the
            # disagreement is worth reporting, not swallowing. Measured
            # 2026-08-03: 57 of 685 RGB collections' href years contradict
            # their own interval (5 of the 15 this product selects, including
            # `southland_2023_0.25m`, which flew into 2024), and 0 of 685
            # contradict on gsd, region or slug.
            for field, said, is_ in (("gsd", ref.gsd_m, gsd),
                                     ("region", ref.region, region),
                                     ("slug", ref.slug, slug)):
                if said != is_:
                    disagreements[ref.slug] = (
                        f"href {field} {said!r} vs collection {is_!r}")
            years = tuple(y for y in (start.year if start else None,
                                      end.year if end else None) if y)
            if years and set(ref.years) != set(years):
                disagreements[ref.slug] = (
                    f"href years {ref.years} vs collection interval "
                    f"{min(years)}-{max(years)}")
            index.append(_IndexedCollection(
                url=url, href=ref, slug=slug, region=region, gsd_m=gsd, scale=scale,
                bboxes=tuple(boxes), start=start, end=end,
                precision=interval_precision(start, end, ref.years),
                licensors=names, item_ids=frozenset(item_ids)))
        self.last_walk_stats = {
            "children_total": stats["children_total"],
            "candidates": len(candidates),
            "collection_gets": gets,
            "selected": len(index),
            "rejected": rejected,
            "href_disagreements": disagreements,
            "http_gets_total": 1 + gets,
            "items_indexed": sum(len(c.item_ids) for c in index),
        }
        return index

    def index(self) -> list[_IndexedCollection]:
        if self._index is None:
            self._index = self._build_index()
        return self._index

    def licensors_for(self, slug: str) -> tuple[str, ...]:
        """The per-survey licensors the attribution condition requires.

        Public for the same reason `selected_collections` is: attribution is a
        property of the SURVEY, not of any one tile, and naming LINZ instead
        would be wrong for 157 of the 436 surveys in this GSD band.
        """
        for coll in self.index():
            if coll.slug == slug:
                return coll.licensors
        return ()

    def _rank(self, coll: _IndexedCollection) -> tuple:
        """Which survey wins ground two surveys both cover.

        Finest native GSD first - design §4 is explicit that finer imagery
        downsamples to the 1 m grid carrying more information, not less - then
        the most recent flight, then the coarsest Topo50 grid (fewest tiles
        per crop), then the slug so the answer is the same on every run.
        """
        return (coll.gsd_m,
                -(coll.start.toordinal() if coll.start else 0),
                -coll.scale, coll.slug)

    def _search_index(self, aoi_wgs84, *, vintage=None, limit: int = 50
                      ) -> list[SourceTile]:
        """Answer a bbox query from the catalogue index. NO ITEM IS FETCHED.

        The AOI arrives in WGS84 (STAC's spec-mandated frame, and what the
        resolver hands every driver) and the Topo50 grid is metric, so the box
        is reprojected once into EPSG:2193 and every subsequent decision is
        local arithmetic.
        """
        from rasterio.warp import transform_bounds

        selected = [c for c in self.index()
                    if any(bbox_intersects(tuple(aoi_wgs84), b) for b in c.bboxes)
                    and (not vintage or _interval_matches(c, vintage))]
        if not selected:
            return []
        box = tuple(transform_bounds("EPSG:4326", grid.TILE_CRS, *aoi_wgs84))
        tiles: list[SourceTile] = []
        taken: list[tuple[float, float, float, float]] = []
        for coll in sorted(selected, key=self._rank):
            for tile_id in grid.tile_ids_in(box, coll.scale):
                if len(tiles) >= limit:
                    return tiles
                if tile_id not in coll.item_ids:
                    continue
                bounds = grid.tile_bounds(tile_id)
                # A lower-ranked survey contributes only over ground no
                # better-ranked one already covers. Same-scale surveys tile
                # identically so this is exact de-duplication; across scales
                # it is conservative, which costs a tile and never stacks one.
                if any(_overlaps(bounds, t) for t in taken):
                    continue
                taken.append(bounds)
                tiles.append(SourceTile(
                    source_id=self.source_id, product_id=self.product_id,
                    # `<region>|<id>`, the convention `attribution.py` already
                    # documents: the §7.2 survey cap is (product x region x
                    # year) and the region is the collection's `linz:region`,
                    # NOT the survey name - `waimakariri_2024_0.25m` is a
                    # district inside canterbury, and decoding the name would
                    # split one region's cap across several keys.
                    tile_id=f"{coll.region}|{coll.slug}/{tile_id}",
                    bbox=bounds, tile_crs=grid.TILE_CRS, native_gsd_m=coll.gsd_m,
                    acquired_start=coll.start, acquired_end=coll.end,
                    acquired_precision=coll.precision,
                    href=resolve_href(coll.url, f"./{tile_id}{self.tile_asset_suffix}")))
        return tiles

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

        With `catalog_index=True` no item document is fetched at all; see
        `_search_index`.
        """
        if self.catalog_index:
            return self._search_index(aoi_wgs84, vintage=vintage, limit=limit)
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
