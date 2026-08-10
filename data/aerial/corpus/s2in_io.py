"""Reading S2IN-v1 stacks: STAC discovery, admissibility, band reads.

`s2in_v1.py` decides *which* frames a stack holds; this module fetches them.
The split is deliberate - selection is pure and fully tested offline, and
everything that can fail because a network is involved lives here behind
functions that return honest failures rather than raising into a batch job.

**Registration is geolocation-only** (`spec_s2in_v1.md` §6). Every read is a
`WarpedVRT` from the scene's own CRS onto the crop's CRS using geolocation
metadata alone. No HR image, HR gradient or HR-derived tie point is consulted
anywhere in this file - that is the rule the sibling `sgen` stack breaks, and
it is the reason its stacks may not stand in for these.

**The window.** A stack is read into a 128x128 grid of 10 m pixels centred on
the crop, i.e. 1280 m over a 1024 m crop. Two reasons, recorded in
DECISIONS.md (D-019): 1024 m is 102.4 native S2 pixels, so a crop-exact
window is not expressible on the 10 m lattice at all; and a small context
margin is what a real 10 m request would carry around the region it is asked
to upscale. 128 also matches the sibling corpus's stack shape, so downstream
tensor code needs no new convention.

**Admissibility** is measured over that window from raw SCL, never read off
the tile-level `eo:cloud_cover` metadata: a 60%-cloudy granule is frequently
clear over one 1.3 km crop and vice versa. Cloud fraction is taken over
*observed* pixels so that a footprint falling off the edge of a granule is
recorded as low validity rather than as cloud, and SCL 11 (snow/ice) is
explicitly not cloud - counting it as cloud would make the winter anchor
inadmissible in exactly the crops where snow is the fact worth measuring.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime
from typing import Iterable, Mapping, Sequence

import numpy as np

from data.aerial.corpus.s2in_v1 import (
    ASSET_KEYS, BANDS, SCL_CLOUD, SCL_NODATA, Scene,
)

S2_GRID_PX = 128
S2_GRID_GSD_M = 10.0
CROP_SPAN_M = 1024.0

STAC_ENDPOINT = os.environ.get(
    "S2IN_STAC_ENDPOINT", "https://earth-search.aws.element84.com/v1/search")
STAC_COLLECTION = "sentinel-2-l2a"
STAC_PAGE_LIMIT = 100
STAC_TIMEOUT_S = 90

# 20 m bands are resampled onto the 10 m grid; the method ships in the
# manifest so a later change is visible rather than silent.
BAND_RESAMPLING = "bilinear"
SCL_RESAMPLING = "nearest"

REFLECTANCE_SCALE = 10000.0

GDAL_ENV = {
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif",
    "GDAL_HTTP_TIMEOUT": "60",
    "GDAL_HTTP_CONNECTTIMEOUT": "20",
    "GDAL_HTTP_MAX_RETRY": "4",
    "GDAL_HTTP_RETRY_DELAY": "2",
    "GDAL_HTTP_MULTIPLEX": "YES",
    # abort a transfer that has stalled rather than let the proxy hold the
    # socket open forever: without these a single wedged read blocks a
    # worker indefinitely and a 20-worker run goes quiet with no error
    "GDAL_HTTP_LOW_SPEED_TIME": "45",
    "GDAL_HTTP_LOW_SPEED_LIMIT": "1000",
    "VSI_CACHE": "TRUE",
    "VSI_CACHE_SIZE": "33554432",
    "GDAL_CACHEMAX": "512",
}


def apply_gdal_env() -> None:
    """Set the /vsicurl tuning every worker needs. Reads go through a
    high-latency proxy; without these each COG open costs extra round trips
    and a stalled read waits forever."""
    for key, value in GDAL_ENV.items():
        os.environ.setdefault(key, value)


@dataclass(frozen=True)
class Window:
    crs: str
    transform: object
    width: int
    height: int


def crop_window(crop_meta: Mapping) -> Window:
    """The 10 m grid a stack is read into, in the crop's own CRS."""
    from rasterio.transform import from_origin

    bbox = crop_meta.get("bbox")
    if not bbox or len(bbox) != 4:
        raise ValueError(f"crop {crop_meta.get('crop_id')!r} has no usable "
                         f"bbox; a window cannot be guessed from a centroid "
                         f"alone without inventing a CRS-dependent extent")
    left, bottom, right, top = (float(v) for v in bbox)
    cx, cy = (left + right) / 2.0, (bottom + top) / 2.0
    span = S2_GRID_PX * S2_GRID_GSD_M
    return Window(crs=crop_meta.get("crs"),
                  transform=from_origin(cx - span / 2, cy + span / 2,
                                        S2_GRID_GSD_M, S2_GRID_GSD_M),
                  width=S2_GRID_PX, height=S2_GRID_PX)


def admissibility_from_scl(scl: np.ndarray) -> dict | None:
    """Cloud and validity over the crop window, or `None` for "nothing was
    observed here"."""
    if scl.size == 0:
        return None
    nodata = np.isin(scl, list(SCL_NODATA))
    observed = int((~nodata).sum())
    if observed == 0:
        return None
    cloud = int(np.isin(scl, list(SCL_CLOUD)).sum())
    return {"cloud_fraction": cloud / observed,
            "valid_fraction": (observed - cloud) / scl.size}


# ---------------------------------------------------------------------------
# STAC discovery
# ---------------------------------------------------------------------------
def _post(url: str, body: dict) -> dict:
    request = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Accept": "application/geo+json"})
    with urllib.request.urlopen(request, timeout=STAC_TIMEOUT_S) as response:
        return json.load(response)


def search_scenes(bbox_lonlat: Sequence[float], start, end, *,
                  limit: int = STAC_PAGE_LIMIT,
                  max_pages: int = 40) -> list[Scene]:
    """Every L2A scene intersecting `bbox_lonlat` in `[start, end)`.

    The tile-level cloud figure is carried through as `metadata_cloud` for
    ordering hints only; admissibility is always decided from SCL over the
    crop window.
    """
    start = start.isoformat() if hasattr(start, "isoformat") else str(start)
    end = end.isoformat() if hasattr(end, "isoformat") else str(end)
    body = {"collections": [STAC_COLLECTION], "bbox": list(bbox_lonlat),
            "datetime": f"{start}T00:00:00Z/{end}T00:00:00Z", "limit": limit}
    out: list[Scene] = []
    seen: set[str] = set()
    url = STAC_ENDPOINT
    for _ in range(max_pages):
        payload = _post(url, body)
        for feature in payload.get("features", []):
            scene = _scene_from_feature(feature)
            if scene is not None and scene.scene_id not in seen:
                seen.add(scene.scene_id)
                out.append(scene)
        following = _next_body(payload, body)
        if following is None:
            break
        body = following
    return sorted(out, key=lambda s: (s.datetime, s.scene_id))


def _next_body(payload: Mapping, body: Mapping) -> dict | None:
    """The POST body of the `next` link.

    Earth Search returns the whole next-page body with `merge: false` and
    carries its cursor in a `next` key - not a `token` one. Reading the key
    by name was a silent 100-item truncation: the first page of a two-year
    window is one narrow slice of it, so every stack built that way had its
    four seasonal anchors masked and a near-date burst 200+ days from the
    reference. Copying the server's own body is both correct and immune to
    the next cursor rename.
    """
    for link in payload.get("links", []) or []:
        if link.get("rel") != "next":
            continue
        following = link.get("body")
        if not isinstance(following, Mapping):
            return None
        return dict(following) if not link.get("merge") \
            else dict(body, **following)
    return None


def _scene_from_feature(feature: Mapping) -> Scene | None:
    properties = feature.get("properties") or {}
    stamp = properties.get("datetime")
    if not stamp:
        return None
    try:
        when = datetime.fromisoformat(stamp.replace("Z", "+00:00")).date()
    except ValueError:
        return None
    assets = {name: (asset or {}).get("href")
              for name, asset in (feature.get("assets") or {}).items()}
    return Scene(scene_id=feature.get("id"), datetime=when,
                 tile=properties.get("grid:code")
                 or properties.get("s2:mgrs_tile"),
                 orbit=properties.get("sat:relative_orbit"),
                 metadata_cloud=properties.get("eo:cloud_cover"),
                 assets=assets)


# ---------------------------------------------------------------------------
# reads
# ---------------------------------------------------------------------------
class ReadFailed(RuntimeError):
    """A COG read did not complete. Carried, not raised into a batch job."""


READ_ATTEMPTS = 3


def frame_is_complete(failures) -> bool:
    """A frame is a frame only if every band and the SCL plane read.

    A failed read ships as zeros, and zeros are not a measurement: NDVI over
    a zeroed B08 is -1 everywhere and reads as open water. S2IN-v1 §1 says a
    missing frame is explicit and never imputed, so a partial frame is
    masked rather than averaged into the trajectories.
    """
    return not failures


def read_asset(href: str, window: Window, *, resampling: str,
               dtype=None) -> np.ndarray:
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.vrt import WarpedVRT

    method = getattr(Resampling, resampling)
    last = None
    for _ in range(READ_ATTEMPTS):
        try:
            with rasterio.open(href) as src:
                with WarpedVRT(src, crs=window.crs,
                               transform=window.transform,
                               width=window.width, height=window.height,
                               resampling=method) as vrt:
                    array = vrt.read(1)
            return array.astype(dtype) if dtype is not None else array
        except Exception as error:                   # rasterio raises broadly
            last = error
    raise ReadFailed(f"{href}: {type(last).__name__}: {last}") from last


def make_probe(window: Window, cache: dict | None = None):
    """An admissibility probe for `select_frames`: one SCL read per scene,
    memoised, and a read failure means "not admissible" rather than an
    exception that would abandon the crop."""
    cache = cache if cache is not None else {}

    def probe(scene: Scene) -> dict | None:
        if scene.scene_id in cache:
            return cache[scene.scene_id]
        href = (scene.assets or {}).get(ASSET_KEYS["SCL"])
        result = None
        if href:
            try:
                result = admissibility_from_scl(
                    read_asset(href, window, resampling=SCL_RESAMPLING))
            except ReadFailed:
                result = None
        cache[scene.scene_id] = result
        return result

    return probe


def read_frame_bands(scene_assets: Mapping[str, str],
                     window: Window) -> tuple[np.ndarray, np.ndarray, list]:
    """The 10-band cube and the raw SCL plane for one frame.

    Returns `(bands[10, H, W] uint16, scl[H, W] uint8, failures)`. A band that
    cannot be read ships as zeros and is named in `failures`, so a partial
    frame is visible in the manifest instead of silently averaging into the
    trajectories.
    """
    cube = np.zeros((len(BANDS), window.height, window.width), dtype=np.uint16)
    failures: list[str] = []
    for index, band in enumerate(BANDS):
        href = scene_assets.get(ASSET_KEYS[band])
        if not href:
            failures.append(band)
            continue
        try:
            cube[index] = read_asset(href, window,
                                     resampling=BAND_RESAMPLING).astype(
                                         np.uint16)
        except ReadFailed as error:
            failures.append(f"{band}: {error}")
    scl = np.zeros((window.height, window.width), dtype=np.uint8)
    href = scene_assets.get(ASSET_KEYS["SCL"])
    if href:
        try:
            scl = read_asset(href, window,
                             resampling=SCL_RESAMPLING).astype(np.uint8)
        except ReadFailed as error:
            failures.append(f"SCL: {error}")
    else:
        failures.append("SCL")
    return cube, scl, failures


def search_window_for(reference: date, *, back_days: int, forward_days: int
                      ) -> tuple[date, date]:
    """The archive window a crop's candidate scenes are drawn from, clamped
    to the S2 epoch so a pre-2015 crop asks for nothing."""
    from data.aerial.corpus.s2in_v1 import S2_EPOCH_START

    start = date.fromordinal(max(reference.toordinal() - back_days,
                                 S2_EPOCH_START.toordinal()))
    end = date.fromordinal(reference.toordinal() + forward_days)
    return start, end


def lonlat_bbox(crop_meta: Mapping) -> tuple[float, float, float, float]:
    """The crop's own bbox in lon/lat, widened by the context margin so the
    STAC search cannot miss a granule that covers only the window edge."""
    from pyproj import Transformer

    window = crop_window(crop_meta)
    left = window.transform.c
    top = window.transform.f
    right = left + window.width * S2_GRID_GSD_M
    bottom = top - window.height * S2_GRID_GSD_M
    transformer = Transformer.from_crs(window.crs, "EPSG:4326",
                                       always_xy=True)
    xs, ys = transformer.transform([left, right, left, right],
                                   [bottom, bottom, top, top])
    return (min(xs), min(ys), max(xs), max(ys))
