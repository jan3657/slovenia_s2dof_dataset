"""WMTS tile mosaic raster driver.

Used for basemap.at, whose orthophoto is a rendered EPSG:3857 pyramid. Every
read is flagged route_rendered so those crops stay ablatable; the flag is
metadata and does not by itself demote the route (design §8.5).
"""
from __future__ import annotations

import io
import math

import numpy as np
from PIL import Image

from data.aerial.types import NativeRead, NativeRequest, Provenance, Radiometry

EARTH_CIRCUMFERENCE = 2 * math.pi * 6378137.0
ORIGIN = EARTH_CIRCUMFERENCE / 2.0  # 20037508.342789244


def webmercator_tile_xy(lat: float, lon: float, z: int) -> tuple[int, int]:
    n = 2 ** z
    x = (lon + 180.0) / 360.0 * n
    lat_rad = math.radians(lat)
    y = (1.0 - math.log(math.tan(lat_rad) + 1.0 / math.cos(lat_rad)) / math.pi) / 2.0 * n
    return int(x), int(y)


def webmercator_ground_res(lat: float, z: int, tile_size: int = 256) -> float:
    """True ground metres per pixel at `lat` — projected units scaled by cos(lat)."""
    return (EARTH_CIRCUMFERENCE / (tile_size * 2 ** z)) * math.cos(math.radians(lat))


def tile_range_for_bbox(
    bbox_3857: tuple[float, float, float, float], z: int, tile_size: int = 256
) -> tuple[int, int, int, int]:
    # Known property, not a bug: when a bbox edge lands exactly on a tile grid
    # line, floor() on that edge resolves to the next tile index, so a bbox
    # that is conceptually exactly N tiles wide/tall can return an N+1 range.
    # This errs toward over-fetch, never toward dropping coverage.
    xmin, ymin, xmax, ymax = bbox_3857
    span = EARTH_CIRCUMFERENCE / 2 ** z
    x0 = int((xmin + ORIGIN) / span)
    x1 = int((xmax + ORIGIN) / span)
    y0 = int((ORIGIN - ymax) / span)
    y1 = int((ORIGIN - ymin) / span)
    return x0, y0, x1, y1


class WmtsTileRaster:
    name = "wmts_tile"

    def __init__(self, template: str = "", level: int = 19, tile_size: int = 256,
                 style: str = "normal", tms: str = "google3857",
                 licence_ref: str = "",
                 band_order: tuple[str, ...] = ("R", "G", "B")) -> None:
        # band_order is the PRODUCT's declared band list, threaded in by
        # drivers.registry.raster_for_route. A rendered tile cache is RGB in
        # practice, but hard-coding that here is the same positional-inference
        # mistake that made a 4-band WMS response report near-infrared.
        # licence_ref default "" means "not recorded" for this route — callers
        # must not read an empty value as evidence of a valid licence ref.
        self.band_order = tuple(band_order)
        self.template = template
        self.level = level
        self.tile_size = tile_size
        self.style = style
        self.tms = tms
        self.licence_ref = licence_ref

    def _url(self, x: int, y: int) -> str:
        return (self.template
                .replace("{Style}", self.style)
                .replace("{TileMatrixSet}", self.tms)
                .replace("{TileMatrix}", str(self.level))
                .replace("{TileRow}", str(y))
                .replace("{TileCol}", str(x)))

    def read_native(self, req: NativeRequest, *, transport) -> NativeRead:
        z = req.level if req.level is not None else self.level
        x0, y0, x1, y1 = tile_range_for_bbox(req.bbox_native, z, self.tile_size)
        cols, rows = x1 - x0 + 1, y1 - y0 + 1
        canvas = np.zeros((rows * self.tile_size, cols * self.tile_size, 3), np.uint8)
        valid = np.zeros(canvas.shape[:2], bool)

        for j, y in enumerate(range(y0, y1 + 1)):
            for i, x in enumerate(range(x0, x1 + 1)):
                blob = transport.get(self._url(x, y))
                img = np.asarray(Image.open(io.BytesIO(blob)).convert("RGB"))
                ys, xs = j * self.tile_size, i * self.tile_size
                canvas[ys:ys + self.tile_size, xs:xs + self.tile_size] = img
                valid[ys:ys + self.tile_size, xs:xs + self.tile_size] = True

        span = EARTH_CIRCUMFERENCE / 2 ** z
        res = span / self.tile_size
        origin_x = x0 * span - ORIGIN
        origin_y = ORIGIN - y0 * span
        # native_window is pixel geometry (col_off, row_off, width_px, height_px)
        # at the tile grid's native resolution, matching every sibling driver's
        # contract (Task 10's rasterio Window, Task 14's fixture) — NOT tile
        # indices/counts. Tile indices divide back out via self.tile_size.
        prov = Provenance(
            source_id=req.tile.source_id, product_id=req.tile.product_id,
            route_id=f"wmts_z{z}", tile_id=f"{z}/{x0}-{x1}/{y0}-{y1}",
            native_window=(x0 * self.tile_size, y0 * self.tile_size,
                           cols * self.tile_size, rows * self.tile_size),
            level=z,
            transform=(res, 0.0, origin_x, 0.0, -res, origin_y),
            crs="EPSG:3857", source_file_sha256=None, licence_ref=self.licence_ref,
            route_rendered=True, delivered_gsd_m=req.delivered_gsd_m)
        rad = Radiometry(dtype="uint8", bit_depth=8, nodata=None,
                         band_order=self.band_order, colour_space="sRGB",
                         scale=(1.0, 1.0, 1.0), offset=(0.0, 0.0, 0.0), codec="jpeg")
        return NativeRead(pixels=canvas, valid=valid, radiometry=rad, provenance=prov)
