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
from data.aerial.drivers.raster.affine_window import window_from_bounds

from data.aerial.drivers.raster.footprint import split_footprint
from data.aerial.types import NativeRead, NativeRequest, Provenance, Radiometry


class CogRaster:
    name = "cog"

    # Verdicts from the overview_fidelity probe that permit reading an
    # overview. ONLY a measured verdict qualifies: "unknown" means the probe
    # has not run, and absence of evidence is not evidence of fidelity.
    # "unusable" is a measured NO - swissimage_dop10 carries it, which is why
    # the largest saving available anywhere in the corpus is also the one this
    # may not take.
    OVERVIEWS_TRUSTED = frozenset({"lossy"})

    def __init__(self, max_range_bytes: int | None = None,
                 band_order: tuple[str, ...] = ("R", "G", "B"),
                 overview_fidelity: str | None = None) -> None:
        """`band_order` is the product's DECLARED band order, from the registry.

        Band identity is never inferred from position or band count. This
        driver used to slice a fixed ("R","G","B","N","B5","B6") tuple by the
        file's band count, so a 4-band file was labelled as carrying NIR
        whatever its 4th band actually held. One extra band beyond the
        declared order is now read as the footprint/alpha channel it is and
        drives `valid`; any other mismatch is refused rather than guessed at
        (see `drivers/raster/footprint.split_footprint`).
        """
        self.max_range_bytes = max_range_bytes
        self.band_order = tuple(band_order)
        self.overview_fidelity = overview_fidelity

    def choose_overview_level(
        self, native_gsd_m: float, target_gsd_m: float, overview_gsds: Sequence[float]
    ) -> int | None:
        """Index of the coarsest overview still at or finer than the target."""
        eligible = [(i, g) for i, g in enumerate(overview_gsds) if g <= target_gsd_m * 1.001]
        if not eligible:
            return None
        return max(eligible, key=lambda t: t[1])[0]

    def _level_for(self, src, req: NativeRequest) -> int | None:
        """Which overview to read, or None for full resolution.

        Four things must all hold, and each has cost the corpus something when
        it did not: the route's overviews must be MEASURED trustworthy, the
        caller must have said what it is targeting, the file must actually
        carry overviews, and at least one of them must be no coarser than the
        target - because upsampling a too-coarse overview back to the target is
        the one thing this module refuses outright.
        """
        if req.level is not None:
            return req.level
        if self.overview_fidelity not in self.OVERVIEWS_TRUSTED:
            return None
        if not req.target_gsd_m:
            return None
        factors = src.overviews(1)
        if not factors:
            return None
        native = abs(src.transform.a)
        return self.choose_overview_level(
            native, req.target_gsd_m, [native * f for f in factors])

    def read_native(self, req: NativeRequest, *, transport) -> NativeRead:
        path = transport.open_path(req.tile.href)
        env_kw = transport.gdal_env() if hasattr(transport, "gdal_env") else {}
        with rasterio.Env(**env_kw):
            # Opened twice on purpose: the overview list is only knowable from
            # the file, and `overview_level` is fixed at open. Both opens read
            # headers only, which is a few KB against the megapixels saved.
            with rasterio.open(path) as probe:
                level = self._level_for(probe, req)
            with rasterio.open(path, overview_level=level) as src:
                # Orientation-agnostic: AT BEV's rasters are stored south-up
                # and rasterio's from_bounds refuses them outright.
                window = window_from_bounds(req.bbox_native, src.transform)
                arr = src.read(window=window, boundless=True, fill_value=0)
                pixels = np.transpose(arr, (1, 2, 0))
                pixels, valid = split_footprint(pixels, self.band_order)
                # A COG's internal mask is authoritative about absent data even
                # when no band value encodes it; reading pixels without it
                # silently ingests padding at tile edges as real ground. It is
                # per-dataset, unlike read_masks, and boundless=True is what
                # makes it cover the same padded window the pixels came from.
                window_mask = src.dataset_mask(window=window, boundless=True)
                if window_mask is not None:
                    valid &= window_mask.astype(bool)
                nodata = src.nodata
                if nodata is not None:
                    valid &= ~np.all(pixels == nodata, axis=2)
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
                    nodata=nodata, band_order=self.band_order,
                    colour_space="sRGB", scale=(1.0,) * len(self.band_order),
                    offset=(0.0,) * len(self.band_order),
                    codec=str(src.profile.get("compress", "none")))
        return NativeRead(pixels=pixels, valid=valid, radiometry=rad, provenance=prov)
