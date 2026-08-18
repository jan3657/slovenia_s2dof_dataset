"""Planetary Computer data plane for the s2stack build: STAC search over
sentinel-2-l2a, candidate grouping (one candidate per solar day + orbit,
same-day neighbouring MGRS tiles mosaic into one frame), and pixel-aligned
windowed COG reads.

All frames of a crop share one UTM CRS: mixed-zone crops keep the
majority CRS and the dropped-minority count is recorded in the manifest.
Runs one crop per process — GDAL's /vsicurl layer wedges under sustained
many-threaded use in one interpreter (see scripts/build_enrichment.py).
"""
from __future__ import annotations

import datetime
import os
import time
from collections import Counter

import numpy as np

from data.sidecars.s2stack_core import (S2_EPOCH, SEARCH_HALF_WINDOW_DAYS)

STAC_URL = "https://planetarycomputer.microsoft.com/api/stac/v1"
COLLECTION = "sentinel-2-l2a"

GDAL_ENV = {
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "GDAL_HTTP_MAX_RETRY": "3",
    "GDAL_HTTP_RETRY_DELAY": "2",
    "GDAL_HTTP_TIMEOUT": "60",
    "GDAL_HTTP_CONNECTTIMEOUT": "20",
    "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif,.tiff",
    "VSI_CACHE": "TRUE",
    "VSI_CACHE_SIZE": "33554432",
}


def apply_gdal_env() -> None:
    for key, value in GDAL_ENV.items():
        os.environ.setdefault(key, value)


def search_range(ref_date: datetime.date
                 ) -> tuple[datetime.date, datetime.date]:
    """±270 d around the reference date unioned with the reference calendar
    year (anchor slots), capped to [S2 epoch, today − 7 d] — the cap bounds
    the search, it never moves the reference date itself (§5.4)."""
    half = datetime.timedelta(days=SEARCH_HALF_WINDOW_DAYS)
    start = min(ref_date - half, datetime.date(ref_date.year, 1, 1))
    end = max(ref_date + half, datetime.date(ref_date.year, 12, 31))
    start = max(start, S2_EPOCH)
    end = min(end, datetime.date.today() - datetime.timedelta(days=7))
    return start, end


def _is_rate_limit(error: Exception) -> bool:
    text = str(error).lower()
    return ("rate limit" in text or "429" in text
            or "does not resolve to a stac object" in text
            or "too many requests" in text)


def search_items(bbox_wgs84, ref_date: datetime.date,
                 attempts: int = 7) -> list:
    """STAC search with two retry regimes: rate-limit errors back off long
    (the 2026-08-18 full-array run lost 59k crops to unhandled 429s at 224
    workers — under throttle the build must slow down, not fail), and an
    empty page set is retried briefly (the API has been seen returning
    transient empties for windows that hold hundreds of scenes)."""
    import random

    import planetary_computer
    import pystac_client

    start, end = search_range(ref_date)
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            client = pystac_client.Client.open(
                STAC_URL, modifier=planetary_computer.sign_inplace)
            search = client.search(collections=[COLLECTION],
                                   bbox=list(bbox_wgs84),
                                   datetime=f"{start}/{end}", limit=250)
            items = list(search.items())
        except Exception as error:               # noqa: BLE001
            if not _is_rate_limit(error) or attempt == attempts - 1:
                raise
            last = error
            time.sleep(min(15.0 * 2 ** attempt, 240.0)
                       + random.uniform(0, 10))
            continue
        if items:
            return items
        _debug_empty_search(bbox_wgs84, start, end, attempt)
        time.sleep(3.0 * (attempt + 1))
    if last is not None:
        raise last
    return []


def _debug_empty_search(bbox, start, end, attempt) -> None:
    """Raw POST alongside an empty pystac-client page set, logged to
    stderr — an empty that the raw API contradicts is a client-side bug."""
    import sys

    import requests
    try:
        resp = requests.post(
            f"{STAC_URL}/search", timeout=30,
            json={"collections": [COLLECTION], "bbox": list(bbox),
                  "datetime": f"{start}T00:00:00Z/{end}T23:59:59Z",
                  "limit": 3})
        body = resp.json()
        n = len(body.get("features", []))
        print(f"[empty-search debug] attempt={attempt} raw_status="
              f"{resp.status_code} raw_features={n} bbox={list(bbox)} "
              f"dt={start}/{end}", file=sys.stderr, flush=True)
    except Exception as error:                       # noqa: BLE001
        print(f"[empty-search debug] attempt={attempt} raw probe failed: "
              f"{error!r}", file=sys.stderr, flush=True)


def _epsg(it) -> int:
    code = it.properties.get("proj:code")
    if code:
        return int(str(code).split(":")[-1])
    return int(it.properties["proj:epsg"])


def _choose_epsg(items: list, bbox_wgs84) -> int:
    """The CRS whose tiles actually cover the crop, not the one with the
    most items: at a UTM zone boundary the far zone's tiles can outnumber
    the near zone's while covering a sliver of the footprint (seen at
    lon 6.09°: zone 32 had 2 tiles/day at 41% coverage, zone 31 one tile
    at 100%). Union item footprints per CRS, score by covered fraction,
    tie-break by item count."""
    if bbox_wgs84 is None:
        return Counter(_epsg(it) for it in items).most_common(1)[0][0]
    from shapely.geometry import box, shape
    from shapely.ops import unary_union

    target = box(*bbox_wgs84)
    counts = Counter(_epsg(it) for it in items)
    best, best_key = None, None
    for epsg, count in sorted(counts.items()):
        geoms = [shape(it.geometry) for it in items
                 if _epsg(it) == epsg and getattr(it, "geometry", None)]
        frac = (unary_union(geoms).intersection(target).area / target.area
                if geoms else 0.0)
        key = (round(frac, 3), count, -epsg)
        if best_key is None or key > best_key:
            best, best_key = epsg, key
    return best


def group_candidates(items: list, bbox_wgs84=None
                     ) -> tuple[list[dict], int | None, int]:
    """(candidates, chosen_epsg, n_dropped_minority_crs).

    One candidate per (solar day, relative orbit); same-key items are the
    granule split across neighbouring MGRS tiles and mosaic into one frame.

    CRS is filtered per item, before grouping: at a UTM zone boundary the
    same day+orbit delivers tiles in two CRSs, and a mixed group cannot
    mosaic onto one grid. `dropped` counts minority-CRS items.
    """
    if not items:
        return [], None, 0
    chosen = _choose_epsg(items, bbox_wgs84)
    kept = [it for it in items if _epsg(it) == chosen]
    dropped = len(items) - len(kept)

    groups: dict[tuple[str, int], list] = {}
    for it in kept:
        key = (it.properties["datetime"][:10],
               int(it.properties["sat:relative_orbit"]))
        groups.setdefault(key, []).append(it)

    candidates = []
    for key in sorted(groups):
        members = sorted(groups[key], key=lambda i: i.id)
        first = members[0]
        candidates.append({
            "key": key,
            "date": datetime.date.fromisoformat(key[0]),
            "orbit": key[1],
            "items": members,
            "epsg": chosen,
            "datetime": first.properties["datetime"],
            "tile_ids": [m.properties.get("s2:mgrs_tile", "") for m in members],
            "baseline": first.properties.get("s2:processing_baseline", ""),
        })
    return candidates, chosen, dropped


def read_window(href: str, transform, width: int, height: int,
                dtype=np.uint16, attempts: int = 3) -> np.ndarray:
    """Pixel-aligned boundless window read (fill 0 outside the granule)."""
    import rasterio
    from rasterio.windows import from_bounds

    left = transform.c
    top = transform.f
    right = left + width * transform.a
    bottom = top + height * transform.e
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            with rasterio.open(href) as ds:
                window = from_bounds(left, bottom, right, top, ds.transform)
                data = ds.read(1, window=window, boundless=True, fill_value=0)
            return data.astype(dtype, copy=False)
        except Exception as error:          # noqa: BLE001 — retried, then raised
            last = error
            time.sleep(2.0 * (attempt + 1))
    raise last


def mosaic_window(items: list, asset: str, transform, width: int,
                  height: int, dtype=np.uint16) -> np.ndarray:
    """Read one asset across same-day tiles; later tiles fill the zeros of
    earlier ones (0 is Sentinel-2 nodata)."""
    out = np.zeros((height, width), dtype)
    for it in items:
        if asset not in it.assets:
            continue
        data = read_window(it.assets[asset].href, transform, width, height,
                           dtype)
        hole = out == 0
        out[hole] = data[hole]
        if not (out == 0).any():
            break
    return out
