"""An ArcGIS ImageServer's mosaic catalogue, read as an item index (Task 18).

An ImageServer with the `Catalog` capability publishes the footprint table of
the mosaic it composes: one row per contributing scene, with its name, its
capture window, its native pixel size and - on Queensland's service - the
acquisition PLATFORM that says which rights regime the scene belongs to.

That table is a genuine item index, so this route is not a blind rendered
mosaic like `es_pnoa` or `nl_pdok`. It has three consequences worth naming:

  * A drawn cell resolves to a real scene rather than to a lattice window, so
    ground the programme has not flown drops `no_covering_item` and is counted
    instead of being fetched as blank.
  * `capturestart`/`captureend` are per-scene epoch-milliseconds, so this
    product carries DAY-precision acquisition dates - which neither LINZ nor
    swisstopo can, and which is what lets `southern` fill season-quota cells.
  * The licence filter is applied HERE, at the row, as well as on the request.
    See `drivers.arcgis_mosaic`: this mosaic mixes State-of-Queensland aerial
    photography with a Planet Labs satellite scene that is all rights
    reserved, and nothing in a pixel response tells them apart.

WHY A SCENE IS EMITTED ONCE PER UTM ZONE IT TOUCHES
---------------------------------------------------
The pixels on this route arrive through `exportImage`, which renders into
whatever `imageSR` is asked for. So a scene's CRS is a CHOICE, not a property
of the data - unlike a COG, which arrives in the frame it was written in.

Queensland spans MGA zones 54, 55 and 56. Pinning one of them would put Cairns
7 degrees off zone 56's central meridian, a transverse-Mercator scale error of
~0.8% - 8 m across a 1024 m crop - and pinning EPSG:3857 instead would misstate
every ground distance by 1/cos(latitude), 1.13x at Brisbane. Neither is
acceptable for a crop the corpus advertises a GSD for.

So `national_plans` splits Queensland into one plan per MGA zone (the same
`utm_zone_epsg_base` machinery NAIP uses), and this driver emits a scene once
per zone its footprint reaches, each with that zone's CRS and the footprint
CLIPPED to that zone's band. `match_cells_to_tiles` then keeps only the tiles
whose `tile_crs` is the plan's. The zones partition the ground - the bands are
half-open in the east - so no cell can be served twice and none is missed.

Clipping before reprojection is not tidiness. Reprojecting a Cairns footprint
into zone 56 without clipping yields a box whose corners are hundreds of metres
wrong and which claims ground the zone plan would then draw over.

PAGING
------
`/query` answers `exceededTransferLimit: true` when it has more rows than it
will return at once, so a harvest pages on `resultOffset` until the flag
clears. The paging is bounded: a service that keeps setting the flag forever
raises rather than looping, the same rule `StacItemsDiscovery.harvest` follows.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone

import certifi

from data.aerial.drivers import http_session
from data.aerial.drivers.arcgis_mosaic import assert_open_aerial, combine_where
from data.aerial.types import SourceTile

#: Fields the catalogue must return for a row to be usable. `acq_platform` and
#: `lowps` are the licence filter's own two fields and are requested EXPLICITLY
#: rather than through `outFields=*`: a service that quietly stopped returning
#: them would make `assert_open_aerial` refuse every row, which is the correct
#: direction to fail.
OUT_FIELDS = ("objectid", "name", "year", "res_value", "acq_platform",
              "product_type", "lowps", "highps", "capturestart", "captureend")

#: How many rows to ask for per page. The service's own transfer limit is
#: lower than this and it says so with `exceededTransferLimit`; asking for more
#: than it will give costs nothing and removes a round trip where it will.
PAGE_SIZE = 1000

#: Hard stop on paging. Queensland's whole mosaic is 483 rows, so this is three
#: orders of magnitude of headroom and exists only so a service answering with
#: a permanently-set `exceededTransferLimit` cannot hang a national run.
MAX_PAGES = 500


class ArcgisCatalogError(RuntimeError):
    """The catalogue answered, but not with rows this driver can use."""


class ArcgisCatalogPagingOverrun(ArcgisCatalogError):
    """`exceededTransferLimit` never cleared inside the page budget."""


def _epoch_ms_to_date(value) -> date | None:
    """ArcGIS epoch milliseconds -> a UTC date, or None.

    UTC explicitly: `capturestart` is milliseconds since the epoch and reading
    it in the host's local zone would shift an Australian flight day by one
    either side of midnight depending on where the pipeline happens to run.
    """
    if value in (None, ""):
        return None
    return datetime.fromtimestamp(float(value) / 1000.0,
                                  tz=timezone.utc).date()


def _rings_bounds(geometry) -> tuple[float, float, float, float] | None:
    """WGS84 bbox of an esriGeometryPolygon's rings."""
    if not geometry:
        return None
    rings = geometry.get("rings")
    if not rings:
        return None
    xs = [p[0] for ring in rings for p in ring]
    ys = [p[1] for ring in rings for p in ring]
    if not xs or not ys:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def _overlaps(a, b) -> bool:
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


class ArcgisImageCatalogDiscovery:
    name = "arcgis_image_catalog"

    def __init__(self, endpoint: str = "", source_id: str = "",
                 product_id: str = "", utm_zone_epsg_base: int | None = None,
                 zones: tuple[int, ...] = (), href: str = "",
                 collection: str = "",
                 page_size: int = PAGE_SIZE, max_pages: int = MAX_PAGES,
                 timeout: float = 180.0) -> None:
        """`zones` are the MGA/UTM zones the product's ground reaches.

        Declared by the caller rather than derived from every row, because the
        set has to agree EXACTLY with the zones `national_plans` splits the
        footprint into; deriving it here from whatever the catalogue happens to
        return would let the two disagree silently, and a zone with plans but
        no tiles resolves nothing while reporting no error.

        There is deliberately no `where=` parameter. The open-aerial licence
        filter is not optional on this service and a keyword that could relax
        it is a keyword that eventually will - see `drivers.arcgis_mosaic`.
        """
        if not zones or utm_zone_epsg_base is None:
            raise ValueError(
                "ArcgisImageCatalogDiscovery needs utm_zone_epsg_base and the "
                "zones its ground reaches: this route's pixels arrive through "
                "exportImage, which renders into whatever imageSR is asked "
                "for, so a scene's CRS is a choice and somebody has to make it "
                "the same choice the national plans make.")
        self.endpoint = endpoint.rstrip("/")
        #: The mosaic this index holds, in the vocabulary `fetch_item_indexes`
        #: and `item_index.IndexLock` use. An ImageServer serves exactly one
        #: mosaic, so it defaults to the service name in the endpoint path.
        self.collection = collection or self.endpoint.rstrip("/").split("/")[-2]
        self.source_id = source_id
        self.product_id = product_id
        self.utm_zone_epsg_base = int(utm_zone_epsg_base)
        self.zones = tuple(sorted(int(z) for z in zones))
        #: Every tile's href is the SERVICE, not a per-item file: `exportImage`
        #: is windowed by bbox, so the same URL serves every crop. Recorded on
        #: the tile anyway, so a pool entry is fetchable without consulting the
        #: registry a second time.
        self.href = href or self.endpoint
        self.page_size = int(page_size)
        self.max_pages = int(max_pages)
        self.timeout = float(timeout)
        self.http_requests = 0

    # --- the request ---------------------------------------------------------
    def _query_params(self, *, geometry=None, offset: int = 0,
                      limit: int | None = None, return_geometry: bool = True
                      ) -> dict:
        """Parameters for one `/query`. ALWAYS carries the licence filter.

        `combine_where(None)` rather than a literal, so there is one spelling
        of the clause in the process and a test can assert that every request
        this method builds contains it.
        """
        params: dict = {
            "where": combine_where(None),
            "outFields": ",".join(OUT_FIELDS),
            "returnGeometry": "true" if return_geometry else "false",
            # WGS84 in and out. The zone arithmetic below is done here, in
            # longitude, rather than asked of the service per zone: it is the
            # same partition `smoke_build.utm_zone_for_lon` uses for the
            # footprints, and one implementation cannot disagree with itself.
            "outSR": 4326,
            "f": "json",
        }
        if geometry is not None:
            params.update({
                "geometry": ",".join(f"{v}" for v in geometry),
                "geometryType": "esriGeometryEnvelope",
                "inSR": 4326,
                "spatialRel": "esriSpatialRelIntersects",
            })
        if limit is not None:
            params["resultRecordCount"] = int(limit)
        if offset:
            params["resultOffset"] = int(offset)
        return params

    def _query(self, params: dict) -> dict:
        resp = http_session.session().get(
            f"{self.endpoint}/query", params=params, timeout=self.timeout,
            verify=certifi.where())
        resp.raise_for_status()
        self.http_requests += 1
        payload = resp.json()
        if "error" in payload:
            raise ArcgisCatalogError(
                f"{self.endpoint}/query answered with an error rather than "
                f"rows: {json.dumps(payload['error'])[:400]}")
        return payload

    # --- mapping -------------------------------------------------------------
    def _zone_band(self, zone: int) -> tuple[float, float]:
        west = -180.0 + 6.0 * (zone - 1)
        return (west, west + 6.0)

    def tiles_for_feature(self, feature: dict) -> list[SourceTile]:
        """A catalogue row -> one `SourceTile` per zone its footprint reaches.

        The licence guard runs FIRST and on every row, before any geometry is
        looked at, so a scene this route may not publish can never become a
        tile even if the request that returned it had lost its `where`.
        """
        attrs = dict(feature.get("attributes") or {})
        assert_open_aerial(attrs)

        bounds = _rings_bounds(feature.get("geometry"))
        if bounds is None:
            raise ArcgisCatalogError(
                f"catalogue row {attrs.get('objectid')} "
                f"({attrs.get('name')!r}) carries no geometry, so the ground it "
                f"covers is unknown; a tile without a footprint would claim "
                f"whatever ground it was matched against")

        start = _epoch_ms_to_date(attrs.get("capturestart"))
        end = _epoch_ms_to_date(attrs.get("captureend"))
        # `lowps` is the finest pixel size the scene contributes and is what
        # the licence filter is applied to, so it is also what the tile
        # declares. `res_value` is centimetres and is a label, not a measure.
        gsd = float(attrs.get("lowps"))
        name = str(attrs.get("name"))
        precision = "day" if start is not None else "range"

        from pyproj import Transformer

        out: list[SourceTile] = []
        for zone in self.zones:
            band = self._zone_band(zone)
            if not _overlaps(bounds, (band[0], -90.0, band[1], 90.0)):
                continue
            # Clip to the band BEFORE reprojecting. An unclipped footprint
            # reprojected into a zone it only partly reaches lands hundreds of
            # metres from the truth and claims ground the zone plan draws over.
            west = max(bounds[0], band[0])
            east = min(bounds[2], band[1])
            if east <= west:
                continue
            epsg = self.utm_zone_epsg_base + zone
            tr = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}",
                                      always_xy=True)
            xs, ys = tr.transform([west, east, west, east],
                                  [bounds[1], bounds[1], bounds[3], bounds[3]])
            out.append(SourceTile(
                source_id=self.source_id, product_id=self.product_id,
                tile_id=f"{name}__z{zone}",
                bbox=(min(xs), min(ys), max(xs), max(ys)),
                tile_crs=f"EPSG:{epsg}", native_gsd_m=gsd,
                acquired_start=start, acquired_end=end,
                acquired_precision=precision, href=self.href))
        return out

    # --- the two entry points ------------------------------------------------
    def search(self, aoi_wgs84, *, vintage=None, limit: int = 50
               ) -> list[SourceTile]:
        payload = self._query(self._query_params(
            geometry=tuple(aoi_wgs84), limit=self.page_size))
        tiles: list[SourceTile] = []
        for feature in payload.get("features", []):
            for tile in self.tiles_for_feature(feature):
                if vintage is not None and not _in_vintage(tile, vintage):
                    continue
                tiles.append(tile)
                if len(tiles) >= limit:
                    return tiles
        return tiles

    def harvest(self, *, vintage=None, on_page=None):
        """Every admissible scene in the mosaic, paged to exhaustion, ONCE.

        The fetch half of `drivers.discovery.item_index`. The whole Queensland
        catalogue is 483 rows of which 481 pass the filter, so this is one or
        two requests - which is precisely why it belongs in the cache rather
        than being asked once per 20 km bucket.
        """
        from data.aerial.drivers.discovery.item_index import IndexedItem

        self.http_requests = 0
        offset, pages = 0, 0
        while True:
            if pages >= self.max_pages:
                raise ArcgisCatalogPagingOverrun(
                    f"{self.endpoint}/query kept setting exceededTransferLimit "
                    f"after {pages} pages; refusing to page further")
            payload = self._query(self._query_params(offset=offset,
                                                     limit=self.page_size))
            pages += 1
            features = payload.get("features", [])
            for feature in features:
                bounds = _rings_bounds(feature.get("geometry"))
                for tile in self.tiles_for_feature(feature):
                    if vintage is not None and not _in_vintage(tile, vintage):
                        continue
                    yield IndexedItem(tile=tile, bbox4326=bounds)
            if on_page is not None:
                on_page(pages, self.http_requests)
            if not features or not payload.get("exceededTransferLimit"):
                return
            offset += len(features)


def _in_vintage(tile: SourceTile, vintage) -> bool:
    """Any overlap between the scene's capture window and the requested years.

    A scene with no dates is KEPT, for the same reason `item_index._in_vintage`
    keeps one: a filter the service never applied must not become a filter this
    driver invents.
    """
    lo, hi = int(vintage[0]), int(vintage[1])
    start, end = tile.acquired_start, tile.acquired_end
    if start is None and end is None:
        return True
    first = (start or end).year
    last = (end or start).year
    return not (last < lo or first > hi)
