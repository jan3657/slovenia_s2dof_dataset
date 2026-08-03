"""WFS 2.0 GetFeature discovery over a sheet index (Phase 1 design §4).

Some national programmes publish their tiling as a vector feature type
rather than as a STAC catalogue. Slovenia's DOF sheet grid is one:
``SI.GURS.DTS:PS_LIST5`` on ``https://ipi.eprostor.gov.si/wfs-si-gurs/wfs``
returns 3,264 sheets, each a 2,250 x 3,000 m polygon carrying ``NOMENKLA``
(the sheet name the download API keys on) and ``LETO_SNEMANJA`` (the survey
year). Measured 2026-07-30, anonymous, HTTP 200.

That second property matters beyond convenience: it makes the discovery
driver itself the source of acquisition dates for this route, at year
precision, so `check_metadata_completeness` passes on what the service
declares rather than on an external table.

`DiscoveryDriver.search` takes a WGS84 AOI by protocol, but this service
indexes in a projected CRS. The AOI is therefore reprojected into
`srs_name` before the request - sending degrees would silently select
nothing. Reprojection here is of a bounding box, not of pixels;
grid/resample.py remains the only module that resamples imagery.
"""
from __future__ import annotations

import re
from datetime import date
from urllib.parse import urlencode

import certifi
import requests

from data.aerial.drivers import http_session
from rasterio.warp import transform_bounds

from data.aerial.types import SourceTile

_YEAR_RE = re.compile(r"^\d{4}$")


def feature_bbox(feature: dict) -> tuple[float, float, float, float]:
    """The feature's own bbox, or the envelope of its geometry.

    GeoServer emits a top-level ``bbox`` per feature in the requested
    ``srsName``; the geometry fallback exists so a server that omits it is
    still usable, and raises rather than defaulting when neither is present.
    """
    bbox = feature.get("bbox")
    if bbox and len(bbox) >= 4:
        return (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
    geom = feature.get("geometry") or {}
    coords = geom.get("coordinates")
    if not coords:
        raise ValueError(
            f"WFS feature {feature.get('id')!r} has no bbox and no usable geometry")
    xs: list[float] = []
    ys: list[float] = []

    def walk(node):
        if isinstance(node, (list, tuple)):
            if node and isinstance(node[0], (int, float)):
                xs.append(float(node[0]))
                ys.append(float(node[1]))
            else:
                for child in node:
                    walk(child)

    walk(coords)
    if not xs:
        raise ValueError(
            f"WFS feature {feature.get('id')!r} has no bbox and no usable geometry")
    return (min(xs), min(ys), max(xs), max(ys))


def wfs_feature_to_tile(feature: dict, *, source_id: str, product_id: str,
                        tile_crs: str, tile_id_property: str,
                        year_property: str | None, native_gsd_m: float,
                        href: str) -> SourceTile:
    """Map one WFS feature to a SourceTile.

    The survey year becomes a whole-year acquisition span at ``year``
    precision - the true span of what the service asserts. A null year
    records absence (``range`` precision, no dates); a non-null value this
    driver cannot read as a year raises, because silently dropping it would
    turn a data-quality problem into a missing date.
    """
    props = feature.get("properties") or {}
    if not props.get(tile_id_property):
        raise KeyError(
            f"WFS feature {feature.get('id')!r} has no {tile_id_property!r} property; "
            f"it cannot be addressed without one")
    start = end = None
    precision = "range"
    if year_property is not None:
        raw = props.get(year_property)
        if raw is not None and str(raw).strip():
            text = str(raw).strip()
            if not _YEAR_RE.match(text):
                raise ValueError(
                    f"WFS feature {feature.get('id')!r} property {year_property!r} value "
                    f"{text!r} is not a four-digit year; an acquisition date must not be "
                    f"guessed (design §9)")
            year = int(text)
            start, end, precision = date(year, 1, 1), date(year, 12, 31), "year"
    return SourceTile(source_id=source_id, product_id=product_id,
                      tile_id=str(props[tile_id_property]),
                      bbox=feature_bbox(feature), tile_crs=tile_crs,
                      native_gsd_m=native_gsd_m, acquired_start=start,
                      acquired_end=end, acquired_precision=precision, href=href)


def build_getfeature_url(endpoint: str, type_names: str,
                         bbox: tuple[float, float, float, float], srs_name: str,
                         count: int, extra_params: dict | None = None) -> str:
    params = {
        "service": "WFS", "version": "2.0.0", "request": "GetFeature",
        "typeNames": type_names, "outputFormat": "application/json",
        "srsName": srs_name, "count": str(count),
        # The fifth bbox element is the CRS URI. WFS 2.0 permits it, and
        # without it the server interprets the numbers in its own default
        # CRS - which is how a projected query silently returns nothing.
        "bbox": f"{bbox[0]},{bbox[1]},{bbox[2]},{bbox[3]},{srs_name}",
    }
    params.update(extra_params or {})
    sep = "&" if "?" in endpoint else "?"
    return f"{endpoint}{sep}{urlencode(params)}"


class WfsFeatureDiscovery:
    name = "wfs_feature"

    def __init__(self, endpoint: str = "", type_names: str = "", source_id: str = "",
                 product_id: str = "", tile_id_property: str = "",
                 year_property: str | None = None, native_gsd_m: float = 0.0,
                 href: str = "", srs_name: str = "EPSG:4326",
                 extra_params: dict | None = None) -> None:
        self.endpoint = endpoint
        self.type_names = type_names
        self.source_id = source_id
        self.product_id = product_id
        self.tile_id_property = tile_id_property
        self.year_property = year_property
        self.native_gsd_m = native_gsd_m
        self.href = href
        self.srs_name = srs_name
        self.extra_params = dict(extra_params or {})
        #: Requests this driver has issued, the same field every other
        #: discovery driver reports so `driver_tile_resolver` can total them.
        self.http_requests = 0

    def search(self, aoi_wgs84, *, vintage=None, limit: int = 50) -> list[SourceTile]:
        bbox = tuple(aoi_wgs84)
        if self.srs_name != "EPSG:4326":
            bbox = tuple(transform_bounds("EPSG:4326", self.srs_name, *aoi_wgs84))
        url = build_getfeature_url(self.endpoint, self.type_names, bbox, self.srs_name,
                                   limit, self.extra_params)
        resp = http_session.session().get(url, timeout=60, verify=certifi.where())
        self.http_requests += 1
        resp.raise_for_status()
        tiles: list[SourceTile] = []
        for feature in resp.json().get("features", []):
            if len(tiles) >= limit:
                break
            tile = wfs_feature_to_tile(
                feature, source_id=self.source_id, product_id=self.product_id,
                tile_crs=self.srs_name, tile_id_property=self.tile_id_property,
                year_property=self.year_property, native_gsd_m=self.native_gsd_m,
                href=self.href)
            if vintage and tile.acquired_start is not None:
                if not (vintage[0] <= tile.acquired_start.year <= vintage[1]):
                    continue
            tiles.append(tile)
        return tiles
