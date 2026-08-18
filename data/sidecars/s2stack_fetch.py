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


def search_items(bbox_wgs84, ref_date: datetime.date) -> list:
    import planetary_computer
    import pystac_client

    client = pystac_client.Client.open(
        STAC_URL, modifier=planetary_computer.sign_inplace)
    start, end = search_range(ref_date)
    search = client.search(collections=[COLLECTION], bbox=list(bbox_wgs84),
                           datetime=f"{start}/{end}", limit=250)
    return list(search.items())


def _epsg(it) -> int:
    code = it.properties.get("proj:code")
    if code:
        return int(str(code).split(":")[-1])
    return int(it.properties["proj:epsg"])


def group_candidates(items: list) -> tuple[list[dict], int | None, int]:
    """(candidates, chosen_epsg, n_dropped_minority_crs).

    One candidate per (solar day, relative orbit); same-key items are the
    granule split across neighbouring MGRS tiles and mosaic into one frame.
    """
    groups: dict[tuple[str, int], list] = {}
    for it in items:
        key = (it.properties["datetime"][:10],
               int(it.properties["sat:relative_orbit"]))
        groups.setdefault(key, []).append(it)
    if not groups:
        return [], None, 0

    votes = Counter(_epsg(members[0]) for members in groups.values())
    chosen = votes.most_common(1)[0][0]
    candidates, dropped = [], 0
    for key in sorted(groups):
        members = sorted(groups[key], key=lambda i: i.id)
        if _epsg(members[0]) != chosen:
            dropped += 1
            continue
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
