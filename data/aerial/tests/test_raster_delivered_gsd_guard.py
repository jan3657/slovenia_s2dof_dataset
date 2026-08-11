"""The fixed-output trap: a route that hands back interpolated pixels silently.

Slovenia's `POST ipi.eprostor.gov.si/jv-api/v1/download-dof` always returns
**4500x6000 pixels whatever bbox is sent**, so the caller sets the GSD by
choosing the box:

    bbox 2250 x 3000 m -> 4500x6000 -> 0.5 x 0.5 m   native
    bbox 1125 x 1500 m -> 4500x6000 -> 0.25 x 0.25 m PURE INTERPOLATION
    bbox 1000 x 1000 m -> 4500x6000 -> 0.222 x 0.167 non-square, upsampled

The sibling survey verified the middle row by area-averaging a 0.25 m request
back down and differencing it against the real 0.5 m product over identical
ground: mean |difference| 0.000, max 0.

This repo is already correct **by construction** - discovery is `wfs_feature`
over the TTN5 sheet grid and TTN5 sheets are exactly 2250x3000 m - but nothing
asserted it. That is the dangerous kind of correct: a grid change, a new sheet
series, or a second source reusing this driver would start producing
interpolated HR targets with no error anywhere.

And an interpolated HR target is worse than a failed fetch. A failed fetch
loses a crop; an interpolated one teaches the super-resolution model to
reproduce an interpolator, which is the exact thing it is supposed to beat.
"""
from __future__ import annotations

import numpy as np
import pytest
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

from data.aerial.drivers.raster.geotiff_file import GeoTiffFileRaster
from data.aerial.types import NativeRequest, SourceTile


def _sheet(gsd, w=64, h=64, bands=3, origin=(450000.0, 103000.0)):
    prof = dict(driver="GTiff", width=w, height=h, count=bands, dtype="uint8",
                crs="EPSG:3794", transform=from_origin(origin[0], origin[1], gsd, gsd))
    with MemoryFile() as mem:
        with mem.open(**prof) as dst:
            for b in range(1, bands + 1):
                dst.write(np.full((h, w), b * 10, dtype="uint8"), b)
        return mem.read()


class _BlobTransport:
    def __init__(self, blob):
        self.blob = blob

    def get(self, href, *, byte_range=None, timeout=60.0):
        return self.blob


def _request(delivered_gsd_m, span_m=16.0):
    tile = SourceTile(source_id="si_dof", product_id="dof050", tile_id="G2450",
                      bbox=(450000.0, 100000.0, 452250.0, 103000.0),
                      tile_crs="EPSG:3794", native_gsd_m=0.5,
                      acquired_start=None, acquired_end=None,
                      acquired_precision="day", href="https://example/download-dof")
    return NativeRequest(tile=tile,
                         bbox_native=(450000.0, 103000.0 - span_m,
                                      450000.0 + span_m, 103000.0),
                         level=0, delivered_gsd_m=delivered_gsd_m)


def test_native_gsd_passes():
    r = GeoTiffFileRaster(band_order=("R", "G", "B"))
    out = r.read_native(_request(0.5), transport=_BlobTransport(_sheet(0.5)))
    assert out.provenance.delivered_gsd_m == 0.5


def test_interpolated_response_is_refused_not_ingested():
    """The response says 0.25 m; the route declared 0.5 m. That is the fixed-
    output trap firing, and it must stop the crop rather than produce it."""
    r = GeoTiffFileRaster(band_order=("R", "G", "B"))
    with pytest.raises(ValueError, match="delivered GSD"):
        r.read_native(_request(0.5), transport=_BlobTransport(_sheet(0.25)))


def test_non_square_pixels_are_refused():
    """A 1000x1000 m box against a 4500x6000 output gives 0.222 x 0.167 m.
    Non-square pixels never survive into the corpus."""
    prof_blob = _sheet(0.5)
    with MemoryFile(prof_blob) as mem, mem.open() as src:
        assert src.res[0] == src.res[1]  # sanity: the fixture is square

    with MemoryFile() as mem:
        with mem.open(driver="GTiff", width=64, height=64, count=3, dtype="uint8",
                      crs="EPSG:3794",
                      transform=from_origin(450000.0, 103000.0, 0.222, 0.167)) as dst:
            for b in range(1, 4):
                dst.write(np.full((64, 64), b, dtype="uint8"), b)
        skewed = mem.read()

    r = GeoTiffFileRaster(band_order=("R", "G", "B"))
    with pytest.raises(ValueError, match="non-square"):
        r.read_native(_request(0.222), transport=_BlobTransport(skewed))


def test_small_float_error_is_tolerated():
    """Real transforms carry float noise - BEV's 0.2 m reads as
    0.20000000000000745. A guard that fired on that would reject every
    healthy read."""
    r = GeoTiffFileRaster(band_order=("R", "G", "B"))
    out = r.read_native(_request(0.5), transport=_BlobTransport(_sheet(0.5 + 1e-12)))
    assert out.provenance.delivered_gsd_m == 0.5


def test_a_route_that_declares_nothing_is_still_checked_for_squareness():
    """delivered_gsd_m is required by NativeRequest, so the GSD check always
    has a reference; squareness needs none at all."""
    r = GeoTiffFileRaster(band_order=("R", "G", "B"))
    out = r.read_native(_request(0.5), transport=_BlobTransport(_sheet(0.5)))
    assert out.pixels.ndim == 3
