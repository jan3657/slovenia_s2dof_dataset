"""WMTS tile mosaic raster driver.

Two tile grids are supported. The default is the Web Mercator pyramid
basemap.at serves, whose geometry is derivable from the level alone. The
second is any tile matrix set the service publishes explicitly - PDOK's
EPSG:28992 (Amersfoort / RD New) set, for instance - passed in as a
`TileMatrix` read from the capabilities document. The Mercator path is the
matrix path with a particular origin and resolution, and a test asserts the
two agree, so adding the second grid did not fork the first.

Every read is flagged route_rendered so those crops stay ablatable; the flag
is metadata and does not by itself demote the route (design §8.5).
"""
from __future__ import annotations

import io
import math
from dataclasses import dataclass

import numpy as np
from PIL import Image

from data.aerial.types import NativeRead, NativeRequest, Provenance, Radiometry

EARTH_CIRCUMFERENCE = 2 * math.pi * 6378137.0
ORIGIN = EARTH_CIRCUMFERENCE / 2.0  # 20037508.342789244

# OGC 07-057r7 §6.1 fixes the standardised rendering pixel at 0.28 mm. It is
# the only thing that turns a capabilities scaleDenominator into metres per
# pixel, so it is named rather than folded into a magic constant.
OGC_PIXEL_SIZE_M = 0.00028


@dataclass(frozen=True)
class TileMatrix:
    """One level of a WMTS TileMatrixSet, exactly as the capabilities declare it.

    `origin_x`/`origin_y` are the level's TopLeftCorner in the matrix set's
    own CRS (x east, y north), and `resolution` is CRS units per pixel.
    """
    crs: str
    origin_x: float
    origin_y: float
    resolution: float
    tile_size: int = 256


def matrix_from_scale_denominator(crs: str, origin_x: float, origin_y: float,
                                  scale_denominator: float,
                                  tile_size: int = 256) -> TileMatrix:
    return TileMatrix(crs=crs, origin_x=origin_x, origin_y=origin_y,
                      resolution=scale_denominator * OGC_PIXEL_SIZE_M,
                      tile_size=tile_size)


def tile_range_for_matrix(
    bbox: tuple[float, float, float, float], matrix: TileMatrix
) -> tuple[int, int, int, int]:
    # Known property, not a bug: when a bbox edge lands exactly on a tile grid
    # line, floor() on that edge resolves to the next tile index, so a bbox
    # that is conceptually exactly N tiles wide/tall can return an N+1 range.
    # This errs toward over-fetch, never toward dropping coverage.
    xmin, ymin, xmax, ymax = bbox
    span = matrix.tile_size * matrix.resolution
    x0 = int((xmin - matrix.origin_x) / span)
    x1 = int((xmax - matrix.origin_x) / span)
    y0 = int((matrix.origin_y - ymax) / span)
    y1 = int((matrix.origin_y - ymin) / span)
    return x0, y0, x1, y1


def webmercator_matrix(z: int, tile_size: int = 256) -> TileMatrix:
    span = EARTH_CIRCUMFERENCE / 2 ** z
    return TileMatrix(crs="EPSG:3857", origin_x=-ORIGIN, origin_y=ORIGIN,
                      resolution=span / tile_size, tile_size=tile_size)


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
    """Web Mercator tile range. Kept as the module's public entry point for
    the Mercator pyramid (measure_austria.py imports it by name); the maths
    now lives in tile_range_for_matrix so there is exactly one
    implementation."""
    return tile_range_for_matrix(bbox_3857, webmercator_matrix(z, tile_size))


class WmtsTileRaster:
    name = "wmts_tile"

    def __init__(self, template: str = "", level: int = 19, tile_size: int = 256,
                 style: str = "normal", tms: str = "google3857",
                 licence_ref: str = "",
                 band_order: tuple[str, ...] = ("R", "G", "B"),
                 matrix: TileMatrix | None = None) -> None:
        # band_order is the PRODUCT's declared band list, threaded in by
        # drivers.registry.raster_for_route. A rendered tile cache is RGB in
        # practice, but hard-coding that here is the same positional-inference
        # mistake that made a 4-band WMS response report near-infrared.
        # licence_ref default "" means "not recorded" for this route — callers
        # must not read an empty value as evidence of a valid licence ref.
        # matrix=None keeps the Web Mercator pyramid basemap.at uses, whose
        # geometry is derivable from the level alone. A non-Mercator matrix
        # set is not derivable, so it is passed in from the capabilities.
        self.band_order = tuple(band_order)
        self.template = template
        self.level = level
        self.tile_size = tile_size
        self.style = style
        self.tms = tms
        self.licence_ref = licence_ref
        self.matrix = matrix

    def _url(self, x: int, y: int) -> str:
        return (self.template
                .replace("{Style}", self.style)
                .replace("{TileMatrixSet}", self.tms)
                .replace("{TileMatrix}", str(self.level))
                .replace("{TileRow}", str(y))
                .replace("{TileCol}", str(x)))

    def read_native(self, req: NativeRequest, *, transport) -> NativeRead:
        if self.matrix is not None:
            if req.level is not None and req.level != self.level:
                raise ValueError(
                    f"matrix is pinned to level {self.level} at "
                    f"{self.matrix.resolution} {self.matrix.crs} units/px; a request for "
                    f"level {req.level} would fetch that level's tiles and georeference "
                    f"them with this level's resolution")
            z = self.level
            matrix = self.matrix
        else:
            z = req.level if req.level is not None else self.level
            matrix = webmercator_matrix(z, self.tile_size)

        x0, y0, x1, y1 = tile_range_for_matrix(req.bbox_native, matrix)
        cols, rows = x1 - x0 + 1, y1 - y0 + 1
        canvas = np.zeros((rows * matrix.tile_size, cols * matrix.tile_size, 3), np.uint8)
        valid = np.zeros(canvas.shape[:2], bool)

        for j, y in enumerate(range(y0, y1 + 1)):
            for i, x in enumerate(range(x0, x1 + 1)):
                blob = transport.get(self._url(x, y))
                img = np.asarray(Image.open(io.BytesIO(blob)).convert("RGB"))
                ys, xs = j * matrix.tile_size, i * matrix.tile_size
                canvas[ys:ys + matrix.tile_size, xs:xs + matrix.tile_size] = img
                valid[ys:ys + matrix.tile_size, xs:xs + matrix.tile_size] = True

        span = matrix.tile_size * matrix.resolution
        res = matrix.resolution
        origin_x = matrix.origin_x + x0 * span
        origin_y = matrix.origin_y - y0 * span
        # native_window is pixel geometry (col_off, row_off, width_px, height_px)
        # at the tile grid's native resolution, matching every sibling driver's
        # contract (Task 10's rasterio Window, Task 14's fixture) — NOT tile
        # indices/counts. Tile indices divide back out via matrix.tile_size.
        prov = Provenance(
            source_id=req.tile.source_id, product_id=req.tile.product_id,
            route_id=f"wmts_z{z}", tile_id=f"{z}/{x0}-{x1}/{y0}-{y1}",
            native_window=(x0 * matrix.tile_size, y0 * matrix.tile_size,
                           cols * matrix.tile_size, rows * matrix.tile_size),
            level=z,
            transform=(res, 0.0, origin_x, 0.0, -res, origin_y),
            crs=matrix.crs, source_file_sha256=None, licence_ref=self.licence_ref,
            route_rendered=True, delivered_gsd_m=req.delivered_gsd_m)
        rad = Radiometry(dtype="uint8", bit_depth=8, nodata=None,
                         band_order=self.band_order, colour_space="sRGB",
                         scale=(1.0, 1.0, 1.0), offset=(0.0, 0.0, 0.0), codec="jpeg")
        return NativeRead(pixels=canvas, valid=valid, radiometry=rad, provenance=prov)
