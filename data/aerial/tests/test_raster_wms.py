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


# ── band identity (a 4th band is a footprint mask, never NIR) ─────────────────
def _footprint_geotiff_bytes(width=64, height=64, hole=True):
    """RGB + a 4th band that is a data-footprint mask taking only {0, 255},
    which is what SI GURS DOF actually returns for image/tiff."""
    with MemoryFile() as mem:
        with mem.open(driver="GTiff", height=height, width=width, count=4,
                      dtype="uint8", crs="EPSG:3794",
                      transform=from_origin(460000.0, 100032.0, 0.5, 0.5)) as dst:
            for b in (1, 2, 3):
                dst.write(np.full((height, width), 40 * b, np.uint8), b)
            mask = np.full((height, width), 255, np.uint8)
            if hole:
                mask[:16, :16] = 0
            dst.write(mask, 4)
        return mem.read()


class _FootprintTransport:
    name = "footprint"

    def __init__(self, hole=True):
        self.hole = hole

    def get(self, href, *, byte_range=None, timeout=60.0):
        return _footprint_geotiff_bytes(hole=self.hole)

    def open_path(self, href):
        return href


def _band_req(gsd=0.5, size_m=32.0):
    tile = SourceTile(source_id="si_dof", product_id="dof050", tile_id="t",
                      bbox=(460000.0, 100000.0, 460000.0 + size_m, 100000.0 + size_m),
                      tile_crs="EPSG:3794", native_gsd_m=0.5,
                      acquired_start=None, acquired_end=None,
                      acquired_precision="year", href=ENDPOINT)
    return NativeRequest(tile=tile, bbox_native=tile.bbox, delivered_gsd_m=gsd)


def test_extra_band_is_a_footprint_mask_not_nir():
    """A 4th band on an RGB product is an alpha/footprint channel. Labelling it
    'N' would put a coverage mask into a NIR slot in a project that has a real
    NIR branch - silent corpus poisoning. It must drive `valid` instead."""
    d = WmsGetMapRaster(layer="DOF5", band_order=("R", "G", "B"))
    read = d.read_native(_band_req(), transport=_FootprintTransport(hole=True))
    assert read.radiometry.band_order == ("R", "G", "B")
    assert read.pixels.shape[2] == 3
    assert read.valid[:16, :16].sum() == 0        # the footprint hole is invalid
    assert read.valid[32:, 32:].all()             # covered ground is valid


def test_declared_band_count_is_honoured_when_it_matches():
    d = WmsGetMapRaster(layer="DOF5", band_order=("R", "G", "B"))
    read = d.read_native(_band_req(), transport=_StubTransport())
    assert read.radiometry.band_order == ("R", "G", "B")
    assert read.valid.all()


def test_unexplained_band_count_is_refused():
    """Two extra bands is not a footprint mask and not something to guess at."""
    d = WmsGetMapRaster(layer="DOF5", band_order=("R",))
    with pytest.raises(ValueError, match="band count"):
        d.read_native(_band_req(), transport=_FootprintTransport(hole=False))


# --- in-band service exceptions (smoke build, 2026-07-30) -------------------
SERVICE_EXCEPTION = (
    b'<?xml version="1.0" encoding="UTF-8"?>'
    b'<ServiceExceptionReport version="1.3.0" xmlns="http://www.opengis.net/ogc">'
    b'<ServiceException>Image size limit exceeded: 5120x5120 &gt; 4096x4096'
    b'</ServiceException></ServiceExceptionReport>')


class _ServiceExceptionTransport:
    name = "svcexc"

    def get(self, href, *, byte_range=None, timeout=60.0):
        return SERVICE_EXCEPTION

    def open_path(self, href):
        return href


def test_a_service_exception_report_is_refused_by_name_not_as_a_corrupt_raster():
    """it_fvg answers an oversized GetMap with HTTP 200 and this XML. Handed
    to rasterio it became "not recognized as being in a supported file
    format", which ingest recorded as `read_failed` - losing both the fact
    that the SERVICE refused and the reason it gave."""
    from data.aerial.drivers.raster.wms_getmap import WmsServiceExceptionError

    with pytest.raises(WmsServiceExceptionError) as exc:
        WmsGetMapRaster(layer="L").read_native(_req(),
                                               transport=_ServiceExceptionTransport())
    assert "Image size limit exceeded" in str(exc.value)
    assert "5120x5120" in str(exc.value)


def test_a_real_image_response_is_not_mistaken_for_a_service_exception():
    read = WmsGetMapRaster(layer="L").read_native(_req(), transport=_StubTransport())
    assert read.pixels.shape == (128, 128, 3)
