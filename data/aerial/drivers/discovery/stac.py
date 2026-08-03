"""STAC discovery. STAC answers 'which assets cover this AOI, when' — it says
nothing about transport or decoding (design §5.2)."""
from __future__ import annotations

import calendar
import re
from datetime import date, datetime, timezone
from functools import lru_cache

import certifi
import requests
from pyproj import Transformer

from data.aerial.drivers import http_session

from data.aerial.acquisition import is_sentinel_datetime, trust_date
from data.aerial.types import SourceTile

_YEAR_RE = re.compile(r"^\d{4}$")
_YEAR_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")


def _was_sentinel(s: str | None) -> bool:
    """True when a STAC date string is the 1-January-midnight placeholder.
    Parsed separately from _parse_date_field so that function keeps its
    (start, end, precision) contract for every other caller."""
    if not s or _YEAR_RE.match(s) or _YEAR_MONTH_RE.match(s):
        return False
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return False
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc)
    return is_sentinel_datetime(dt)


def _parse_date_field(s: str | None, *, item_id, field_name: str
                       ) -> tuple[date, date, str] | None:
    """Parse one STAC date/datetime-ish field into (start, end, precision).

    Handles a full RFC3339 timestamp (day precision; the instant is
    normalized to UTC before being truncated to a date, because a bare
    timezone offset can otherwise shift the recorded calendar day - design
    §9) and STAC's own truncated 'YYYY' / 'YYYY-MM' forms (year/month
    precision, spanning that period's true first and last day rather than
    fabricating a single day). Returns None if the field is absent or null.

    Raises ValueError for a string this cannot interpret, rather than
    letting the stdlib's own opaque ValueError propagate. Deliberately does
    NOT guess a 'season' precision: no STAC field expresses one, and
    inventing that mapping would be exactly the fabrication design §9
    forbids.
    """
    if not s:
        return None
    if _YEAR_RE.match(s):
        y = int(s)
        return date(y, 1, 1), date(y, 12, 31), "year"
    if _YEAR_MONTH_RE.match(s):
        y, m = int(s[:4]), int(s[5:7])
        last_day = calendar.monthrange(y, m)[1]
        return date(y, m, 1), date(y, m, last_day), "month"
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError as e:
        raise ValueError(
            f"STAC item {item_id!r} field {field_name!r} value {s!r} is not a "
            f"recognised timestamp, 'YYYY' or 'YYYY-MM' form (design §9)") from e
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc)
    d = dt.date()
    return d, d, "day"


def _native_gsd_m(props: dict, item_id) -> float:
    """native_gsd_m drives admission (parent §4 V1.3: 1.0 m or finer); a STAC
    item that does not state its own gsd must not have one invented for it."""
    gsd = props.get("gsd")
    if gsd is None:
        raise KeyError(
            f"STAC item {item_id!r} properties have no 'gsd'; native_gsd_m "
            f"must not be invented (design §9)")
    return float(gsd)


def _bbox_in_tile_crs(bbox_wgs84: tuple[float, float, float, float], epsg
                       ) -> tuple[tuple[float, float, float, float], str]:
    """STAC's top-level ``bbox`` is spec-mandated WGS84 (EPSG:4326), but
    SourceTile.bbox must agree with SourceTile.tile_crs: identity.geo_identity
    snaps bbox coordinates by a *metre*-scaled ``snap_m`` (default 1.0), so a
    WGS84-degree bbox paired with a projected tile_crs silently collapses the
    cross-provider dedup / split-leak key that parent §10 depends on. When
    the item declares proj:epsg, reproject the bbox into that CRS so the pair
    is self-consistent; otherwise both stay in EPSG:4326.

    THE TRANSFORMER IS MEMOISED, and that is not a micro-optimisation.
    ``rasterio.warp.transform_bounds`` builds a fresh PROJ pipeline on every
    call: measured 2026-08-03 on this host, **10.99 ms** per NAIP item
    (EPSG:4326 -> EPSG:26911), whether the CRSs are handed in as strings or as
    ``rasterio.crs.CRS`` objects. That is invisible when a bucket query returns
    fifty items and it is the entire cost when a whole catalogue is read once:
    340,712 NAIP items x 10.99 ms is **63 minutes of pure CPU**, which is what
    the first Task 16 harvest sat in, at 100% of one core and 24 KB/s of
    network. The same pipeline reused through ``pyproj`` costs **0.019 ms**,
    577x less, and returns BIT-IDENTICAL bounds - pinned by
    ``test_the_memoised_transform_is_bit_identical_to_rasterios``, over four
    CRSs, because a bbox that differed in the last place would move a tile's
    dedup identity (parent S10) rather than merely round it.
    """
    if not epsg:
        return bbox_wgs84, "EPSG:4326"
    crs = f"EPSG:{epsg}"
    bbox = _wgs84_to(crs).transform_bounds(*bbox_wgs84)
    return tuple(bbox), crs


@lru_cache(maxsize=128)
def _wgs84_to(crs: str) -> Transformer:
    """One PROJ pipeline per target CRS, for the life of the process.

    `always_xy=True` because every bbox in this codebase is (x, y) / (lon,
    lat) ordered, and `transform_bounds` densifies each edge by the same 21
    points `rasterio.warp.transform_bounds` uses, which is why the two agree
    exactly rather than nearly.
    """
    return Transformer.from_crs("EPSG:4326", crs, always_xy=True)


def promote_declared_epsg(item: dict, epsg: int | None) -> dict:
    """Copy a CALLER-DECLARED native EPSG into ``properties['proj:epsg']``,
    but only when the item itself declares none.

    This is the one promotion in this package whose value does NOT come off
    the item, so it is the one that has to justify itself.

    ``_bbox_in_tile_crs`` leaves a tile in EPSG:4326 when no ``proj:epsg`` is
    found, and ``corpus.plan_pool`` then refuses that whole product with
    ``tile_crs_not_projected`` - the crop lattice is metric and cannot be laid
    on degrees. Measured live 2026-07-30, two release-ready Wave A products
    publish no ``proj:epsg`` anywhere in item or asset: Niedersachsen's DOP20
    (the registry's own notes record it) and every LINZ nz-imagery item. Both
    would therefore pool ZERO crops while looking perfectly healthy, because
    discovery succeeds and the refusal is charged to the tile CRS.

    Unlike ``gsd``, a wrong value here cannot fabricate resolution: the bbox
    is reprojected from the item's own spec-mandated WGS84 bbox, so a wrong
    EPSG produces coordinates that do not contain the tile's ground at all
    and every crop from it is rejected loudly at read time. It is still a
    caller assertion, so it follows the precedent already set by
    ``S3PrefixDiscovery.native_gsd_m``: a registry-declared constant, passed
    in explicitly, never a default. ``epsg=None`` (the default) keeps the
    previous behaviour exactly.

    An item's own declaration always wins - this only ever fills a gap.
    """
    if epsg is None:
        return item
    props = dict(item.get("properties", {}))
    if props.get("proj:epsg") is not None:
        return item
    props["proj:epsg"] = int(epsg)
    out = dict(item)
    out["properties"] = props
    return out


def stac_item_to_tile(item: dict, source_id: str, product_id: str,
                      asset_key: str) -> SourceTile:
    props = item.get("properties", {})
    assets = item.get("assets", {})
    item_id = item.get("id")
    if asset_key not in assets:
        raise KeyError(f"STAC item {item_id!r} has no asset {asset_key!r}")

    single = _parse_date_field(props.get("datetime"), item_id=item_id, field_name="datetime")
    if single is not None:
        start, end, precision = single
    else:
        start_field = _parse_date_field(props.get("start_datetime"), item_id=item_id,
                                        field_name="start_datetime")
        end_field = _parse_date_field(props.get("end_datetime"), item_id=item_id,
                                      field_name="end_datetime")
        start = start_field[0] if start_field else None
        end = end_field[1] if end_field else None
        precision = "range"

    # A sentinel can arrive either as `datetime` or as a start/end pair; both
    # must be caught, or the pair form fabricates a 1-January winter.
    sentinel = _was_sentinel(props.get("datetime")) or (
        _was_sentinel(props.get("start_datetime"))
        and _was_sentinel(props.get("end_datetime")))
    start, end, precision = trust_date(start, end, precision,
                                       was_midnight_jan1=sentinel)

    epsg = props.get("proj:epsg")
    bbox_wgs84 = tuple(item["bbox"][:4])
    bbox, crs = _bbox_in_tile_crs(bbox_wgs84, epsg)
    return SourceTile(source_id=source_id, product_id=product_id, tile_id=str(item_id),
                      bbox=bbox, tile_crs=crs,
                      native_gsd_m=_native_gsd_m(props, item_id),
                      acquired_start=start, acquired_end=end, acquired_precision=precision,
                      href=assets[asset_key]["href"])


#: Items per page when the WHOLE collection is being read, once, into a cache.
#: A per-bucket `search` asks for tens; a harvest asks for as many as the
#: service will give, because the request count is the cost being removed.
#: Measured 2026-08-03 on the Planetary Computer: 1,000 items per POST, ~0.5 s
#: per page, 1,697 bytes per item.
HARVEST_PAGE_SIZE = 1000

#: A hard stop on paging, not an optimisation - the same argument
#: ``StacItemsDiscovery.max_pages`` makes for a live search. A service that
#: returns a self-referential ``next`` link must not be able to run an
#: unattended fetch forever. 20,000 pages is 20 million items at the page size
#: above, against a measured 340,712 for the largest index here.
MAX_HARVEST_PAGES = 20_000


def _next_link(page: dict) -> dict | None:
    for link in page.get("links", []):
        if link.get("rel") == "next":
            return link
    return None


class StacDiscovery:
    name = "stac"

    def __init__(self, endpoint: str = "", collections: list[str] | None = None,
                 source_id: str = "", product_id: str = "", asset_key: str = "image",
                 max_harvest_pages: int = MAX_HARVEST_PAGES) -> None:
        self.endpoint = endpoint
        self.collections = collections or []
        self.source_id = source_id
        self.product_id = product_id
        self.asset_key = asset_key
        self.max_harvest_pages = max_harvest_pages
        #: Requests this driver has issued. Zero for a cached index, which is
        #: the number `driver_tile_resolver` reports.
        self.http_requests = 0

    def harvest(self, *, vintage=None, bbox=None,
                page_size: int = HARVEST_PAGE_SIZE, on_page=None):
        """Every item in the collection, paged to exhaustion, ONCE.

        This is the fetch half of `drivers.discovery.item_index`: the cost of
        answering a bucket is a network round trip (~1.1 s here), and a
        national footprint is ~20,000 buckets over four draw rounds. Reading
        the whole index instead is bounded by ITEMS/`page_size`, which for NAIP
        2021-2024 measured 340,712 items in 341 requests.

        Each item is mapped by `stac_item_to_tile` - the SAME call `search`
        makes - so a cached tile and a live tile are the same object. Its own
        spec-mandated WGS84 bbox is carried alongside, because that is the
        frame a bbox query is answered in.
        """
        from data.aerial.drivers.discovery.item_index import (
            IndexedItem, ItemIndexHarvestOverrun,
        )

        body: dict = {"limit": int(page_size)}
        if self.collections:
            body["collections"] = self.collections
        if bbox is not None:
            body["bbox"] = list(bbox)
        if vintage:
            body["datetime"] = (f"{vintage[0]}-01-01T00:00:00Z/"
                                f"{vintage[1]}-12-31T23:59:59Z")
        url = f"{self.endpoint.rstrip('/')}/search"
        self.http_requests = 0
        pages = 0
        while True:
            if pages >= self.max_harvest_pages:
                raise ItemIndexHarvestOverrun(
                    f"{self.endpoint} kept offering a 'next' link after "
                    f"{pages} pages; refusing to page further")
            resp = http_session.session().post(url, json=body, timeout=180,
                                               verify=certifi.where())
            resp.raise_for_status()
            self.http_requests += 1
            pages += 1
            page = resp.json()
            features = page.get("features", [])
            for feature in features:
                yield IndexedItem(
                    tile=stac_item_to_tile(feature, self.source_id,
                                           self.product_id, self.asset_key),
                    bbox4326=tuple(float(v) for v in feature["bbox"][:4]))
            if on_page is not None:
                on_page(pages, self.http_requests)
            link = _next_link(page)
            if not features or link is None:
                return
            url = link.get("href") or url
            body = link.get("body") or body

    def search(self, aoi_wgs84, *, vintage=None, limit: int = 50) -> list[SourceTile]:
        """POST /search against a STAC API. HttpsTransport (Task 9) is GET-only
        and cannot carry a JSON search body, so this issues its own request —
        but still pins the CA bundle explicitly, per design §5.8."""
        body: dict = {"bbox": list(aoi_wgs84), "limit": limit}
        if self.collections:
            body["collections"] = self.collections
        if vintage:
            body["datetime"] = f"{vintage[0]}-01-01T00:00:00Z/{vintage[1]}-12-31T23:59:59Z"
        resp = http_session.session().post(f"{self.endpoint.rstrip('/')}/search", json=body,
                             timeout=60, verify=certifi.where())
        self.http_requests += 1
        resp.raise_for_status()
        return [stac_item_to_tile(f, self.source_id, self.product_id, self.asset_key)
                for f in resp.json().get("features", [])]
