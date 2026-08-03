"""A published GeoJSON tile manifest, read as an item index (Task 18).

Some programmes publish their whole tiling as ONE static document: a
FeatureCollection whose every feature carries the sheet's footprint and the
direct download URL of each format it is offered in. That is the cheapest
discovery shape on the shortlist - one GET, then a local point-in-polygon -
and it is what IDEuy publishes for Uruguay.

Measured live 2026-08-03:
`catalogodatos.gub.uy/.../grilla_ortoimagen_nacional.geojson` is 8,586,739 B,
CRS84, **6,597 features**, each with properties:

    Nombre       "C17A6"                              the sheet name
    Remesa       "09"                                 the delivery batch
    RGBI_16bit   .../01_RGBI_16bits/C17A6_RGBI_16_Remesa_09.tif
    RGBI_8bits   .../02_RGBI_8bits/C17A6_RGBI_8_Remesa_09.tif
    RGB_JPG      .../03_RGB_8bits/C17A6_RGB_8_Remesa_09.jpg
    RGB_JGW      .../03_RGB_8bits/C17A6_RGB_8_Remesa_09.jgw
    Metadato_g   a GeoNetwork record link

WHICH ASSET, AND WHY IT IS NOT THE 16-BIT ONE
----------------------------------------------
The manifest offers the same photography four ways and the caller names one.
The Uruguayan product registers `RGBI_8bits`, NOT `RGBI_16bit`, and the reason
is recorded here because it is a real constraint rather than a preference:
`corpus.fetch` refuses any read whose `bit_depth` is not 8 and drops the crop
under `unsupported_bit_depth`, because rescaling 16-bit to 8-bit would be
dataset-level radiometric harmonisation (parent section 5) done silently, per
crop, by a driver. So the 16-bit variant is rejected LOUDLY today, which is the
correct behaviour and is what makes registering it dishonest: every crop would
be dropped.

Both files were opened over `/vsicurl` on 2026-08-03 and are the same raster
twice: EPSG:5383, 19014 x 17068, 0.32 m, 4 bands, `colorinterp` red/green/blue/
UNDEFINED (so band 4 is NIR, not an alpha mask - the trap Slovenia's DOF has),
tiled 512, no overviews, no nodata, uncompressed. Only the dtype differs.
`asset_property` is therefore the one knob, and the registry names it.

THE GEOMETRY IS THE FEATURE'S OWN
----------------------------------
`bbox` comes from the feature's rings, in WGS84, and is reprojected into the
caller's `tile_epsg` - here EPSG:5383, SIRGAS-ROU98 / UTM 22S, which is the
frame the files themselves are written in, so nothing reprojects at read time
(design D1). The WGS84 box is kept alongside it for the item index, for the
same reason `item_index` keeps two: a query answered against a reprojected
envelope is not the query the manifest would have answered.
"""
from __future__ import annotations

from typing import Iterable

import certifi

from data.aerial.drivers import http_session
from data.aerial.types import SourceTile


class StaticManifestError(RuntimeError):
    """The manifest answered, but not with features this driver can use."""


def _feature_bounds(geometry) -> tuple[float, float, float, float] | None:
    """WGS84 bbox of a GeoJSON Polygon/MultiPolygon, from its coordinates."""
    if not geometry:
        return None
    xs: list[float] = []
    ys: list[float] = []

    def walk(coords) -> None:
        if coords and isinstance(coords[0], (int, float)):
            xs.append(float(coords[0]))
            ys.append(float(coords[1]))
            return
        for part in coords or ():
            walk(part)

    walk(geometry.get("coordinates"))
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def _overlaps(a, b) -> bool:
    return not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])


class StaticManifestDiscovery:
    name = "static_manifest"

    def __init__(self, endpoint: str = "", source_id: str = "",
                 product_id: str = "", asset_property: str = "",
                 name_property: str = "", tile_epsg: int | None = None,
                 native_gsd_m: float = 0.0,
                 acquired_precision: str = "range",
                 acquired_start=None, acquired_end=None,
                 timeout: float = 600.0) -> None:
        """`asset_property` and `tile_epsg` are REQUIRED and not defaulted.

        A manifest feature carries several asset URLs at several bit depths and
        several codecs; guessing which one a product means is how a route ends
        up reading a JPEG where the registry promised a lossless GeoTIFF. The
        CRS is likewise the file's own and is not derivable from the manifest,
        which is published in CRS84.
        """
        if not asset_property:
            raise ValueError(
                "StaticManifestDiscovery needs asset_property: a manifest "
                "feature offers the same sheet in several formats and bit "
                "depths, and which one the product means is a registry "
                "decision, not a default")
        if tile_epsg is None:
            raise ValueError(
                "StaticManifestDiscovery needs tile_epsg: the manifest is "
                "published in CRS84 and the files are not, so the frame a crop "
                "is cut in cannot be read from the manifest")
        self.endpoint = endpoint
        self.source_id = source_id
        self.product_id = product_id
        self.asset_property = asset_property
        #: What this index HOLDS, in the vocabulary `fetch_item_indexes` and
        #: `item_index.IndexLock` use. A manifest has no collections, but it
        #: does have four assets per feature, and an index built for the 8-bit
        #: one cannot answer a question about the 16-bit one - which is exactly
        #: the identity `collection` exists to record.
        self.collection = asset_property
        self.name_property = name_property or "Nombre"
        self.tile_epsg = int(tile_epsg)
        self.native_gsd_m = float(native_gsd_m)
        self.acquired_precision = acquired_precision
        self.acquired_start = acquired_start
        self.acquired_end = acquired_end
        self.timeout = float(timeout)
        self.http_requests = 0
        self._features: list[dict] | None = None

    # --- the one request -----------------------------------------------------
    def features(self) -> list[dict]:
        """The manifest, fetched at most once per driver instance."""
        if self._features is None:
            resp = http_session.session().get(
                self.endpoint, timeout=self.timeout, verify=certifi.where())
            resp.raise_for_status()
            self.http_requests += 1
            payload = resp.json()
            features = payload.get("features")
            if not features:
                raise StaticManifestError(
                    f"{self.endpoint} returned no features. An empty manifest "
                    f"would answer every bucket 'no covering item', which is "
                    f"indistinguishable from a country with no imagery, so it "
                    f"is refused rather than cached.")
            self._features = list(features)
        return self._features

    # --- mapping -------------------------------------------------------------
    def tile_for_feature(self, feature: dict) -> tuple[SourceTile, tuple]:
        """`(tile, wgs84_bbox)` for one manifest feature.

        Refuses a feature with no asset URL rather than emitting a tile with an
        empty href: a pool entry that cannot be fetched, kept, is the silent
        starvation this workstream has closed six times.
        """
        from pyproj import Transformer

        props = dict(feature.get("properties") or {})
        name = props.get(self.name_property)
        href = props.get(self.asset_property)
        if not name:
            raise StaticManifestError(
                f"manifest feature carries no {self.name_property!r} property, "
                f"so the sheet has no id; properties present: {sorted(props)}")
        if not href:
            raise StaticManifestError(
                f"manifest feature {name!r} carries no {self.asset_property!r} "
                f"URL, so nothing could ever be fetched for it; properties "
                f"present: {sorted(props)}")

        bounds = _feature_bounds(feature.get("geometry"))
        if bounds is None:
            raise StaticManifestError(
                f"manifest feature {name!r} carries no geometry, so the ground "
                f"it covers is unknown")

        tr = Transformer.from_crs("EPSG:4326", f"EPSG:{self.tile_epsg}",
                                  always_xy=True)
        xs, ys = tr.transform([bounds[0], bounds[2], bounds[0], bounds[2]],
                              [bounds[1], bounds[1], bounds[3], bounds[3]])
        tile = SourceTile(
            source_id=self.source_id, product_id=self.product_id,
            tile_id=str(name), bbox=(min(xs), min(ys), max(xs), max(ys)),
            tile_crs=f"EPSG:{self.tile_epsg}", native_gsd_m=self.native_gsd_m,
            acquired_start=self.acquired_start, acquired_end=self.acquired_end,
            acquired_precision=self.acquired_precision, href=str(href))
        return tile, bounds

    # --- the two entry points ------------------------------------------------
    def search(self, aoi_wgs84, *, vintage=None, limit: int = 50
               ) -> list[SourceTile]:
        aoi = tuple(float(v) for v in aoi_wgs84)
        out: list[SourceTile] = []
        for feature in self.features():
            bounds = _feature_bounds(feature.get("geometry"))
            if bounds is None:
                # NOT `continue`. "This sheet is somewhere else" and "this
                # sheet says nowhere at all" are different statements, and
                # skipping the second silently removes ground from the pool
                # while reporting a healthy manifest. `tile_for_feature`
                # raises with the sheet named.
                self.tile_for_feature(feature)
            if not _overlaps(bounds, aoi):
                continue
            tile, _ = self.tile_for_feature(feature)
            if vintage is not None and not _in_vintage(tile, vintage):
                continue
            out.append(tile)
            if len(out) >= limit:
                break
        return out

    def harvest(self, *, vintage=None, on_page=None) -> Iterable:
        """Every sheet in the manifest, from the ONE GET, once.

        The fetch half of `drivers.discovery.item_index`. Uruguay's national
        grid is 6,597 features in a single 8.6 MB document, so the whole index
        costs one request - which is what makes caching it obviously right
        rather than a judgement call.
        """
        from data.aerial.drivers.discovery.item_index import IndexedItem

        self.http_requests = 0
        self._features = None
        features = self.features()
        for feature in features:
            tile, bounds = self.tile_for_feature(feature)
            if vintage is not None and not _in_vintage(tile, vintage):
                continue
            yield IndexedItem(tile=tile, bbox4326=bounds)
        if on_page is not None:
            on_page(1, self.http_requests)


def _in_vintage(tile: SourceTile, vintage) -> bool:
    """Any overlap between the sheet's dates and the requested years; a sheet
    with no dates is kept, for the same reason `item_index._in_vintage` keeps
    one - a filter the manifest never applied must not be invented here."""
    lo, hi = int(vintage[0]), int(vintage[1])
    start, end = tile.acquired_start, tile.acquired_end
    if start is None and end is None:
        return True
    first = (start or end).year
    last = (end or start).year
    return not (last < lo or first > hi)
