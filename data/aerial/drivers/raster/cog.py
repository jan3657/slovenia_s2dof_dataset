"""Windowed COG reads with overview-level selection.

Reading a coarser overview instead of full resolution saves 4-16x bandwidth,
but only when the overviews were built with an averaging kernel and a
near-lossless codec. That is measured per route by the overview_fidelity
probe, never assumed here (design §8.2).
"""
from __future__ import annotations

from typing import Sequence

import numpy as np
import rasterio
from rasterio.windows import from_bounds

from data.aerial.types import NativeRead, NativeRequest, Provenance, Radiometry

_BAND_NAMES = ("R", "G", "B", "N", "B5", "B6")


class CogRaster:
    name = "cog"

    def __init__(self, max_range_bytes: int | None = None) -> None:
        self.max_range_bytes = max_range_bytes

    def choose_overview_level(
        self, native_gsd_m: float, target_gsd_m: float, overview_gsds: Sequence[float]
    ) -> int | None:
        """Index of the coarsest overview still at or finer than the target."""
        eligible = [(i, g) for i, g in enumerate(overview_gsds) if g <= target_gsd_m * 1.001]
        if not eligible:
            return None
        return max(eligible, key=lambda t: t[1])[0]

    def read_native(self, req: NativeRequest, *, transport) -> NativeRead:
        path = transport.open_path(req.tile.href)
        env_kw = transport.gdal_env() if hasattr(transport, "gdal_env") else {}
        with rasterio.Env(**env_kw):
            with rasterio.open(path, overview_level=req.level) as src:
                window = from_bounds(*req.bbox_native, transform=src.transform)
                arr = src.read(window=window, boundless=True, fill_value=0)
                mask = src.read_masks(1, window=window, boundless=True)
                pixels = np.transpose(arr, (1, 2, 0))
                valid = mask.astype(bool)
                win_transform = src.window_transform(window)
                prov = Provenance(
                    source_id=req.tile.source_id, product_id=req.tile.product_id,
                    route_id="cog", tile_id=req.tile.tile_id,
                    native_window=(int(window.col_off), int(window.row_off),
                                   int(round(window.width)), int(round(window.height))),
                    level=req.level,
                    transform=(win_transform.a, win_transform.b, win_transform.c,
                               win_transform.d, win_transform.e, win_transform.f),
                    crs=str(src.crs), source_file_sha256=None,
                    licence_ref="", route_rendered=False,
                    delivered_gsd_m=req.delivered_gsd_m)
                rad = Radiometry(
                    dtype=str(pixels.dtype), bit_depth=8 * pixels.dtype.itemsize,
                    nodata=src.nodata, band_order=_BAND_NAMES[:pixels.shape[2]],
                    colour_space="sRGB", scale=(1.0,) * pixels.shape[2],
                    offset=(0.0,) * pixels.shape[2],
                    codec=str(src.profile.get("compress", "none")))
        return NativeRead(pixels=pixels, valid=valid, radiometry=rad, provenance=prov)
