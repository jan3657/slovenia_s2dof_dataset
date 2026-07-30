"""COG raster driver tests. A real COG is written to tmp_path with rasterio,
so the read path is exercised without any network.

    python -m pytest data/aerial/tests/test_raster_cog.py -v
"""
from __future__ import annotations

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from data.aerial.drivers.raster.cog import CogRaster
from data.aerial.types import NativeRequest, SourceTile


class _LocalTransport:
    name = "local"

    def open_path(self, href: str) -> str:
        return href

    def get(self, href, *, byte_range=None, timeout=60.0):
        return open(href, "rb").read()


@pytest.fixture()
def cog_path(tmp_path):
    path = tmp_path / "t.tif"
    data = np.tile(np.arange(256, dtype=np.uint8), (256, 1))
    with rasterio.open(
        path, "w", driver="GTiff", height=256, width=256, count=3, dtype="uint8",
        crs="EPSG:3794", transform=from_origin(500000.0, 101024.0, 0.5, 0.5),
        tiled=True, blockxsize=64, blockysize=64,
    ) as dst:
        for b in range(1, 4):
            dst.write(data, b)
        dst.build_overviews([2, 4], rasterio.enums.Resampling.average)
    return path


def _tile(href):
    return SourceTile(source_id="s", product_id="p", tile_id="t",
                      bbox=(500000.0, 100896.0, 500128.0, 101024.0), tile_crs="EPSG:3794",
                      native_gsd_m=0.5, acquired_start=None, acquired_end=None,
                      acquired_precision="range", href=str(href))


def test_choose_overview_picks_coarsest_level_at_or_below_target():
    # native 0.25, overviews at 0.5 and 1.0, target 1.0 -> the 1.0 overview
    assert CogRaster().choose_overview_level(0.25, 1.0, [0.5, 1.0]) == 1


def test_choose_overview_returns_none_when_no_overview_is_fine_enough():
    assert CogRaster().choose_overview_level(0.5, 0.6, [1.0, 2.0]) is None


def test_choose_overview_returns_none_when_native_already_matches():
    assert CogRaster().choose_overview_level(1.0, 1.0, []) is None


def test_choose_overview_never_picks_a_coarser_than_target_level():
    assert CogRaster().choose_overview_level(0.25, 0.5, [0.5, 1.0, 2.0]) == 0


def test_read_native_returns_requested_shape(cog_path):
    req = NativeRequest(tile=_tile(cog_path),
                        bbox_native=(500000.0, 100896.0, 500064.0, 101024.0),
                        delivered_gsd_m=0.5, level=None)
    read = CogRaster().read_native(req, transport=_LocalTransport())
    assert read.pixels.shape == (256, 128, 3)
    assert read.valid.shape == (256, 128)
    assert read.provenance.level is None


def test_read_native_applies_the_requested_overview_level(cog_path):
    # overview 0 is the [2] overview (1.0 m GSD): same bbox reads at half the pixels.
    req = NativeRequest(tile=_tile(cog_path),
                        bbox_native=(500000.0, 100896.0, 500064.0, 101024.0),
                        delivered_gsd_m=1.0, level=0)
    read = CogRaster().read_native(req, transport=_LocalTransport())
    assert read.pixels.shape == (128, 64, 3)
    assert read.valid.shape == (128, 64)
    assert read.provenance.level == 0


def test_read_native_records_provenance_window_and_crs(cog_path):
    req = NativeRequest(tile=_tile(cog_path),
                        bbox_native=(500000.0, 100896.0, 500064.0, 101024.0),
                        delivered_gsd_m=0.5, level=None)
    read = CogRaster().read_native(req, transport=_LocalTransport())
    assert read.provenance.crs == "EPSG:3794"
    assert read.provenance.native_window[2] == 128
    assert read.provenance.delivered_gsd_m == 0.5


def test_read_native_declares_band_order_matching_pixels(cog_path):
    req = NativeRequest(tile=_tile(cog_path),
                        bbox_native=(500000.0, 100896.0, 500064.0, 101024.0),
                        delivered_gsd_m=0.5, level=None)
    read = CogRaster().read_native(req, transport=_LocalTransport())
    assert len(read.radiometry.band_order) == read.pixels.shape[2]


def test_read_native_marks_nodata_pixels_invalid(tmp_path):
    path = tmp_path / "nd.tif"
    data = np.full((64, 64), 5, np.uint8)
    data[:32, :] = 0  # nodata half
    with rasterio.open(path, "w", driver="GTiff", height=64, width=64, count=1,
                       dtype="uint8", crs="EPSG:3794", nodata=0,
                       transform=from_origin(500000.0, 101024.0, 0.5, 0.5)) as dst:
        dst.write(data, 1)
    tile = SourceTile(source_id="s", product_id="p", tile_id="t",
                      bbox=(500000.0, 100992.0, 500032.0, 101024.0), tile_crs="EPSG:3794",
                      native_gsd_m=0.5, acquired_start=None, acquired_end=None,
                      acquired_precision="range", href=str(path))
    req = NativeRequest(tile=tile, bbox_native=(500000.0, 100992.0, 500032.0, 101024.0),
                        delivered_gsd_m=0.5, level=None)
    # This is a one-band product, so it declares a one-band order. The driver
    # no longer names bands by position, so the declared order must be given
    # rather than inferred from the file's band count.
    read = CogRaster(band_order=("R",)).read_native(req, transport=_LocalTransport())
    assert not read.valid[:32, :].any()
    assert read.valid[32:, :].all()
