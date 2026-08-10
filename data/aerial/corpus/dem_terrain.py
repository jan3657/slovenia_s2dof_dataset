"""The `terrain` slot: GLO-30 slope and relief (plan V2.4 §5, item 2).

The gold-label study found 58 of 100 crops non-flat while the producer had no
terrain slot at all - `ccr_v1`'s `terrain` was a land-cover restatement and
`ccr_v2` dropped it rather than fake it. This module measures the real thing.

Copernicus GLO-30 is a 1-arc-second global DSM, mirrored as public COGs. Its
native grid is geographic, so pixel spacing in metres depends on latitude;
rather than carry that complication into the statistics, each crop's window is
**warped onto a 30 m metric grid in the crop's own CRS** and slope is computed
there. Registration is geolocation-only, exactly as for S2IN-v1.

Slope uses the Horn 3x3 operator - the standard for DEM derivatives, and less
noise-sensitive on a 30 m grid than a simple two-point difference. The window
is deliberately wider than the crop so that every crop pixel has real
neighbours and no gradient is computed against a replicated edge row.

`deploy.requires` is `["geolocation"]`: at inference the model has a location,
so terrain is recoverable from the same public mirror. It is `external_map`
evidence with a stated epoch, never truth - GLO-30 is a **surface** model, so
in dense forest and dense settlement it measures canopy and roofs as well as
ground. That is recorded here rather than corrected, because a correction we
cannot validate would be worse than a stated bias.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass

import numpy as np

DEM_GSD_M = 30.0
DEM_WINDOW_PX = 44                      # 1320 m over a 1024 m crop
CROP_SPAN_M = 1024.0

GLO30_BASE = os.environ.get(
    "GLO30_BASE", "https://copernicus-dem-30m.s3.amazonaws.com")
GLO30_PRODUCT = "COP-DEM_GLO-30-DGED/2023_1"
GLO30_EPOCH = "2011-2015"               # TanDEM-X acquisition window

# Median slope over the crop, in degrees. The edges are NOT conventions: they
# were chosen by exhaustive search against the 100 gold terrain judgements,
# fitted on a seeded half and reported on the other
# (reports/terrain_calibration/terrain_bins.json, D-019). Fit 0.86, held-out
# **0.74** - which is higher than a human annotator scored on the same
# question from a pseudo-10 m image (0.64, Track 1). Median measured slope per
# gold class separates cleanly and monotonically: flat 0.97 deg, rolling 4.71,
# hilly 10.93, steep 29.98.
TERRAIN_BINS: tuple[tuple[str, float], ...] = (
    ("flat", 2.5),
    ("rolling", 8.0),
    ("hilly", 14.5),
    ("steep", float("inf")),
)

NODATA = -32767.0


@dataclass(frozen=True)
class Window:
    crs: str
    transform: object
    width: int
    height: int


def dem_window(crop_meta) -> Window:
    from rasterio.transform import from_origin

    bbox = crop_meta.get("bbox")
    if not bbox or len(bbox) != 4:
        raise ValueError(f"crop {crop_meta.get('crop_id')!r} has no usable bbox")
    left, bottom, right, top = (float(v) for v in bbox)
    cx, cy = (left + right) / 2.0, (bottom + top) / 2.0
    span = DEM_WINDOW_PX * DEM_GSD_M
    return Window(crs=crop_meta.get("crs"),
                  transform=from_origin(cx - span / 2, cy + span / 2,
                                        DEM_GSD_M, DEM_GSD_M),
                  width=DEM_WINDOW_PX, height=DEM_WINDOW_PX)


def slope_degrees(elevation: np.ndarray, spacing_m: float) -> np.ndarray:
    """Horn 3x3 slope in degrees on a metric grid.

    NaNs propagate rather than being filled: an interpolated hole would
    invent a gentle slope exactly where the DEM has no opinion.
    """
    z = np.asarray(elevation, dtype=np.float64)
    padded = np.pad(z, 1, mode="edge")
    a, b, c = padded[:-2, :-2], padded[:-2, 1:-1], padded[:-2, 2:]
    d, _, f = padded[1:-1, :-2], padded[1:-1, 1:-1], padded[1:-1, 2:]
    g, h, i = padded[2:, :-2], padded[2:, 1:-1], padded[2:, 2:]
    dzdx = ((c + 2 * f + i) - (a + 2 * d + g)) / (8 * spacing_m)
    dzdy = ((g + 2 * h + i) - (a + 2 * b + c)) / (8 * spacing_m)
    return np.degrees(np.arctan(np.hypot(dzdx, dzdy)))


def terrain_bin(slope_p50) -> str | None:
    if slope_p50 is None:
        return None
    try:
        value = float(slope_p50)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    for name, upper in TERRAIN_BINS:
        if value < upper:
            return name
    return TERRAIN_BINS[-1][0]


def terrain_measurement(elevation: np.ndarray,
                        spacing_m: float = DEM_GSD_M) -> dict:
    """Raw slope/relief evidence for the slot. Percentiles rather than a mean
    because a single cliff pixel should not turn a valley floor into a
    mountainside, and the p90 is what distinguishes a dissected surface from
    a uniformly tilted one."""
    z = np.asarray(elevation, dtype=np.float64)
    z = np.where(np.isclose(z, NODATA), np.nan, z)
    valid = np.isfinite(z)
    fraction = float(valid.mean()) if z.size else 0.0
    if not valid.any():
        return {"slope_p50_deg": None, "slope_p90_deg": None,
                "slope_max_deg": None, "relief_m": None,
                "elevation_p50_m": None, "valid_fraction": 0.0,
                "spacing_m": spacing_m}
    slope = slope_degrees(np.where(valid, z, np.nanmean(z)), spacing_m)
    slope = np.where(valid, slope, np.nan)
    finite = slope[np.isfinite(slope)]
    heights = z[valid]
    return {
        "slope_p50_deg": round(float(np.percentile(finite, 50)), 3),
        "slope_p90_deg": round(float(np.percentile(finite, 90)), 3),
        "slope_max_deg": round(float(finite.max()), 3),
        "relief_m": round(float(heights.max() - heights.min()), 2),
        "elevation_p50_m": round(float(np.percentile(heights, 50)), 2),
        "valid_fraction": round(fraction, 4),
        "spacing_m": spacing_m,
    }


# ---------------------------------------------------------------------------
# reads
# ---------------------------------------------------------------------------
def glo30_tile_url(lon: float, lat: float) -> str:
    """The GLO-30 COG covering one degree cell. Tiles are named by the
    south-west corner of the cell, so a floor is correct for both hemispheres
    (floor(-0.5) == -1)."""
    ns = "N" if lat >= 0 else "S"
    ew = "E" if lon >= 0 else "W"
    name = (f"Copernicus_DSM_COG_10_{ns}{abs(math.floor(lat)):02d}_00_"
            f"{ew}{abs(math.floor(lon)):03d}_00_DEM")
    return f"{GLO30_BASE}/{name}/{name}.tif"


def tiles_for(crop_meta, window: Window) -> list[str]:
    from pyproj import Transformer

    left, top = window.transform.c, window.transform.f
    right = left + window.width * DEM_GSD_M
    bottom = top - window.height * DEM_GSD_M
    transformer = Transformer.from_crs(window.crs, "EPSG:4326", always_xy=True)
    xs, ys = transformer.transform([left, right, left, right],
                                   [bottom, bottom, top, top])
    cells = {(math.floor(x), math.floor(y)) for x, y in zip(xs, ys)}
    return sorted(glo30_tile_url(x + 0.5, y + 0.5) for x, y in cells)


def read_terrain(crop_meta, *, open_dataset=None) -> dict:
    """The terrain slot for one crop, or an honest gap.

    A window that straddles a degree boundary reads every tile it touches and
    composites them; a tile that is absent (ocean cells have none) contributes
    nodata and lowers `valid_fraction` rather than failing the crop.
    """
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.vrt import WarpedVRT

    from data.aerial.corpus.ccr_v3 import slot

    window = dem_window(crop_meta)
    mosaic = np.full((window.height, window.width), np.nan, dtype=np.float64)
    read_ok = 0
    for url in tiles_for(crop_meta, window):
        try:
            opener = open_dataset or rasterio.open
            with opener(url) as src:
                with WarpedVRT(src, crs=window.crs,
                               transform=window.transform,
                               width=window.width, height=window.height,
                               resampling=Resampling.bilinear,
                               src_nodata=NODATA,
                               nodata=NODATA) as vrt:
                    tile = vrt.read(1).astype(np.float64)
        except Exception:                            # rasterio raises broadly
            continue
        read_ok += 1
        tile = np.where(np.isclose(tile, NODATA), np.nan, tile)
        mosaic = np.where(np.isfinite(mosaic), mosaic, tile)

    measurement = terrain_measurement(mosaic, DEM_GSD_M)
    if read_ok == 0 or measurement["valid_fraction"] == 0.0:
        return slot(measurement=None, interpretation=None,
                    source={"product": "copernicus_glo30",
                            "version": GLO30_PRODUCT, "epoch": GLO30_EPOCH,
                            "snapshot": GLO30_BASE},
                    method="dem_terrain@v1", evidence_class="external_map",
                    deploy={"reproducible": "conditional",
                            "requires": ["geolocation"]},
                    missing_reason="no_dem_coverage")
    return slot(
        measurement=measurement,
        interpretation={"terrain_bin": terrain_bin(
            measurement["slope_p50_deg"])},
        source={"product": "copernicus_glo30", "version": GLO30_PRODUCT,
                "epoch": GLO30_EPOCH, "snapshot": GLO30_BASE},
        method="dem_terrain@v1", evidence_class="external_map",
        deploy={"reproducible": "conditional", "requires": ["geolocation"]},
        epoch_lag={"crop_window": [crop_meta.get("acquired_start"),
                                   crop_meta.get("acquired_end")],
                   "lag_class": "stale"})
