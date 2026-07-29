"""WMS GetMap driver tests. URL construction is asserted exactly; the response
is a real GeoTIFF built in-memory, so no network is touched.

    python -m pytest data/aerial/tests/test_raster_wms.py -v
"""
from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import numpy as np
import pytest
import rasterio
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

from data.aerial.drivers.raster.wms_getmap import WmsGetMapRaster
from data.aerial.types import NativeRequest, SourceTile

ENDPOINT = "https://storitve.eprostor.gov.si/ows-pub-wms/SI.GURS.ZPDZ/ows"


def _geotiff_bytes(width=128, height=128, bands=3, origin=(460000.0, 100064.0), gsd=0.5,
                    crs="EPSG:3794", nodata=None):
    with MemoryFile() as mem:
        with mem.open(driver="GTiff", height=height, width=width, count=bands,
                      dtype="uint8", crs=crs, nodata=nodata,
                      transform=from_origin(origin[0], origin[1], gsd, gsd)) as dst:
            for b in range(1, bands + 1):
                dst.write(np.full((height, width), 40 * b, np.uint8), b)
        return mem.read()


def _geotiff_bytes_no_georef(width=128, height=128, bands=3):
    with MemoryFile() as mem:
        with mem.open(driver="GTiff", height=height, width=width, count=bands,
                      dtype="uint8") as dst:
            for b in range(1, bands + 1):
                dst.write(np.full((height, width), 40 * b, np.uint8), b)
        return mem.read()


class _StubTransport:
    name = "stub"

    def __init__(self):
        self.last_url = None

    def get(self, href, *, byte_range=None, timeout=60.0):
        self.last_url = href
        return _geotiff_bytes()

    def open_path(self, href):
        return href


class _OffsetTransformTransport:
    """Response georeferencing deliberately differs from the request-derived
    transform, so a caller that trusted the request instead of the response
    would be wrong."""
    name = "offset"

    def get(self, href, *, byte_range=None, timeout=60.0):
        return _geotiff_bytes(origin=(460100.0, 100200.0))

    def open_path(self, href):
        return href


class _NoGeorefTransport:
    """Response carries no CRS/transform at all - the driver must fall back
    to the request-derived transform rather than record a bogus one."""
    name = "no_georef"

    def get(self, href, *, byte_range=None, timeout=60.0):
        return _geotiff_bytes_no_georef()

    def open_path(self, href):
        return href


def _geotiff_bytes_with_nodata_region(width=128, height=128, bands=3):
    """A response with a real nodata value and a block of pixels set to it in
    every band, so the ``pixels == nodata`` masking branch is actually
    exercised rather than merely reachable."""
    with MemoryFile() as mem:
        with mem.open(driver="GTiff", height=height, width=width, count=bands,
                      dtype="uint8", crs="EPSG:3794", nodata=0,
                      transform=from_origin(460000.0, 100064.0, 0.5, 0.5)) as dst:
            for b in range(1, bands + 1):
                band = np.full((height, width), 40 * b, np.uint8)
                band[:32, :] = 0  # nodata block, all bands
                dst.write(band, b)
        return mem.read()


class _NodataTransport:
    name = "nodata"

    def get(self, href, *, byte_range=None, timeout=60.0):
        return _geotiff_bytes_with_nodata_region()

    def open_path(self, href):
        return href


def _req():
    tile = SourceTile(source_id="si_dof", product_id="dof050", tile_id="D0510",
                      bbox=(460000.0, 100000.0, 460064.0, 100064.0), tile_crs="EPSG:3794",
                      native_gsd_m=0.5, acquired_start=None, acquired_end=None,
                      acquired_precision="day", href=ENDPOINT)
    return NativeRequest(tile=tile, bbox_native=(460000.0, 100000.0, 460064.0, 100064.0),
                         delivered_gsd_m=0.5, level=None)


def test_getmap_url_carries_the_required_wms_parameters():
    url = WmsGetMapRaster(layer="SI.GURS.ZPDZ:DOF050").build_getmap_url(
        ENDPOINT, "SI.GURS.ZPDZ:DOF050", (460000.0, 100000.0, 460064.0, 100064.0),
        128, 128, "EPSG:3794", "1.3.0", "image/tiff")
    q = parse_qs(urlsplit(url).query)
    assert q["SERVICE"] == ["WMS"]
    assert q["REQUEST"] == ["GetMap"]
    assert q["VERSION"] == ["1.3.0"]
    assert q["LAYERS"] == ["SI.GURS.ZPDZ:DOF050"]
    assert q["WIDTH"] == ["128"] and q["HEIGHT"] == ["128"]
    assert q["FORMAT"] == ["image/tiff"]


def test_getmap_url_uses_crs_parameter_for_wms_130():
    url = WmsGetMapRaster().build_getmap_url(
        ENDPOINT, "L", (0, 0, 1, 1), 8, 8, "EPSG:3794", "1.3.0", "image/tiff")
    q = parse_qs(urlsplit(url).query)
    assert "CRS" in q and "SRS" not in q


def test_getmap_url_uses_srs_parameter_for_wms_111():
    url = WmsGetMapRaster().build_getmap_url(
        ENDPOINT, "L", (0, 0, 1, 1), 8, 8, "EPSG:3794", "1.1.1", "image/tiff")
    q = parse_qs(urlsplit(url).query)
    assert "SRS" in q and "CRS" not in q


def test_read_native_decodes_the_response_into_pixels():
    t = _StubTransport()
    read = WmsGetMapRaster(layer="SI.GURS.ZPDZ:DOF050").read_native(_req(), transport=t)
    assert read.pixels.shape == (128, 128, 3)
    assert read.pixels[0, 0, 0] == 40


def test_read_native_marks_the_route_as_rendered():
    """WMS output is server-rendered; the flag must reach the crop metadata."""
    read = WmsGetMapRaster(layer="L").read_native(_req(), transport=_StubTransport())
    assert read.provenance.route_rendered is True


def test_read_native_requests_the_size_implied_by_delivered_gsd():
    t = _StubTransport()
    WmsGetMapRaster(layer="L").read_native(_req(), transport=t)
    q = parse_qs(urlsplit(t.last_url).query)
    assert q["WIDTH"] == ["128"]  # 64 m at 0.5 m


def test_getmap_url_keeps_easting_first_bbox_for_130_projected_crs():
    """Pins current behaviour is unchanged: EPSG:3794 is projected, so 1.3.0
    does not swap BBOX axis order."""
    url = WmsGetMapRaster().build_getmap_url(
        ENDPOINT, "L", (460000.0, 100000.0, 460064.0, 100064.0), 8, 8,
        "EPSG:3794", "1.3.0", "image/tiff")
    q = parse_qs(urlsplit(url).query)
    assert q["BBOX"] == ["460000.000000,100000.000000,460064.000000,100064.000000"]


def test_getmap_url_swaps_bbox_axis_order_for_130_geographic_crs():
    """WMS 1.3.0 mandates authority axis order; EPSG:4326 is lat,lon so the
    BBOX must be northing,easting - the request's xmin/ymin/xmax/ymax
    (lon_min, lat_min, lon_max, lat_max) become (lat_min, lon_min, lat_max,
    lon_max)."""
    url = WmsGetMapRaster().build_getmap_url(
        ENDPOINT, "L", (14.0, 46.0, 14.1, 46.1), 8, 8, "EPSG:4326", "1.3.0", "image/tiff")
    q = parse_qs(urlsplit(url).query)
    assert q["BBOX"] == ["46.000000,14.000000,46.100000,14.100000"]


def test_getmap_url_keeps_easting_first_bbox_for_111_geographic_crs():
    """WMS 1.1.1 is always easting,northing (lon,lat) regardless of CRS."""
    url = WmsGetMapRaster().build_getmap_url(
        ENDPOINT, "L", (14.0, 46.0, 14.1, 46.1), 8, 8, "EPSG:4326", "1.1.1", "image/tiff")
    q = parse_qs(urlsplit(url).query)
    assert q["BBOX"] == ["14.000000,46.000000,14.100000,46.100000"]


def test_read_native_prefers_the_responses_own_transform_when_georeferenced():
    """The response's transform differs from the request-derived one (offset
    origin) - the recorded provenance must be the response's, not a value
    synthesized purely from the request."""
    read = WmsGetMapRaster(layer="L").read_native(_req(), transport=_OffsetTransformTransport())
    assert read.provenance.transform == (0.5, 0.0, 460100.0, 0.0, -0.5, 100200.0)
    assert read.provenance.transform != (0.5, 0.0, 460000.0, 0.0, -0.5, 100064.0)


@pytest.mark.filterwarnings("ignore::rasterio.errors.NotGeoreferencedWarning")
def test_read_native_falls_back_to_request_derived_transform_when_response_has_no_crs():
    read = WmsGetMapRaster(layer="L").read_native(_req(), transport=_NoGeorefTransport())
    assert read.provenance.transform == (0.5, 0.0, 460000.0, 0.0, -0.5, 100064.0)
    assert read.provenance.crs == "EPSG:3794"  # falls back to the tile's CRS too


def test_read_native_marks_response_nodata_pixels_invalid():
    read = WmsGetMapRaster(layer="L").read_native(_req(), transport=_NodataTransport())
    assert not read.valid[:32, :].any()
    assert read.valid[32:, :].all()
