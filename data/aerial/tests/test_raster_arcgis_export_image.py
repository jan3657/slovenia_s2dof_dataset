"""`ArcgisExportImageRaster`, offline.

The third of the licence filter's three enforcement points. On the pixel path
there is no catalogue row left to re-check, so the guard has to be on the
request - and these tests are what make removing it fail loudly.
"""
from __future__ import annotations

import io
import json
from urllib.parse import parse_qs, urlparse

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from data.aerial.drivers import arcgis_mosaic as am
from data.aerial.drivers.raster.arcgis_export_image import (
    ArcgisBlankExportError, ArcgisExportError, ArcgisExportImageRaster,
)
from data.aerial.types import NativeRequest, SourceTile

CRS = "EPSG:7856"
BBOX = (500000.0, 7000000.0, 500256.0, 7000256.0)   # 256 m at 0.4 m -> 640 px
GSD = 0.4

TILE = SourceTile(
    source_id="au_qld", product_id="qld_sisp",
    tile_id="Brisbane_LGA_2022_10cm_SISP__z56", bbox=BBOX, tile_crs=CRS,
    native_gsd_m=0.1, acquired_start=None, acquired_end=None,
    acquired_precision="day", href="https://example.test/svc/ImageServer")


def _tiff(width: int, height: int, *, constant: int | None = None) -> bytes:
    rng = np.random.default_rng(0)
    if constant is None:
        arr = rng.integers(0, 255, size=(3, height, width), dtype=np.uint8)
    else:
        arr = np.full((3, height, width), constant, dtype=np.uint8)
    buf = io.BytesIO()
    with rasterio.open(
            buf, "w", driver="GTiff", width=width, height=height, count=3,
            dtype="uint8", crs=CRS,
            transform=from_origin(BBOX[0], BBOX[3], GSD, GSD)) as dst:
        dst.write(arr)
    return buf.getvalue()


class FakeTransport:
    """Records every URL and answers with a synthetic GeoTIFF."""

    name = "https"

    def __init__(self, *, constant=None, size=None, blob=None):
        self.urls: list[str] = []
        self.constant = constant
        self.size = size
        self.blob = blob

    def get(self, href, *, byte_range=None, timeout=60.0):
        self.urls.append(href)
        if self.blob is not None:
            return self.blob
        params = parse_qs(urlparse(href).query)
        w, h = (int(v) for v in params["size"][0].split(","))
        if self.size is not None:
            w, h = self.size
        return _tiff(w, h, constant=self.constant)

    def open_path(self, href):
        return href

    @property
    def params(self) -> list[dict]:
        return [{k: v[0] for k, v in parse_qs(urlparse(u).query).items()}
                for u in self.urls]


def _req(bbox=BBOX):
    return NativeRequest(tile=TILE, bbox_native=bbox, delivered_gsd_m=GSD,
                         level=None)


def _raster(**kw):
    return ArcgisExportImageRaster(band_order=("R", "G", "B"), **kw)


# --- the filter, on the pixel path -------------------------------------------
def test_every_export_request_carries_the_open_aerial_mosaic_rule():
    t = FakeTransport()
    _raster().read_native(_req(), transport=t)
    assert t.params, "no request was issued"
    for p in t.params:
        rule = json.loads(p["mosaicRule"])
        assert rule["where"] == am.OPEN_AERIAL_WHERE


def test_every_sub_request_of_a_split_read_carries_it_too():
    """A tiled read multiplies the number of requests that would have to be
    trusted; the filter has to be on each one, not on the first."""
    t = FakeTransport()
    big = (BBOX[0], BBOX[1], BBOX[0] + 4096.0, BBOX[1] + 4096.0)  # 10240 px
    _raster(max_request_px=4100).read_native(_req(big), transport=t)
    assert len(t.params) > 1
    for p in t.params:
        assert json.loads(p["mosaicRule"])["where"] == am.OPEN_AERIAL_WHERE


def test_build_params_refuses_to_return_an_unfiltered_request(monkeypatch):
    """The guard is on the object about to be sent, not on the intention.

    Simulating the future change this is here to catch: the rule builder is
    replaced with one that returns a permissive clause. `build_params` must
    raise rather than hand back a request that would export Planet pixels.
    """
    monkeypatch.setattr(
        "data.aerial.drivers.raster.arcgis_export_image.open_aerial_mosaic_rule",
        lambda: json.dumps({"mosaicMethod": "esriMosaicNorthwest",
                            "where": "1=1"}))
    with pytest.raises(am.UnfilteredMosaicRequest):
        _raster().build_params(BBOX, 640, 640, CRS)


def test_a_read_whose_rule_was_weakened_never_reaches_the_network(monkeypatch):
    monkeypatch.setattr(
        "data.aerial.drivers.raster.arcgis_export_image.open_aerial_mosaic_rule",
        lambda: json.dumps({"mosaicMethod": "esriMosaicNorthwest",
                            "where": "acq_platform IN (1, 2)"}))
    t = FakeTransport()
    with pytest.raises(am.UnfilteredMosaicRequest):
        _raster().read_native(_req(), transport=t)
    assert t.urls == [], "a request was sent before the guard ran"


def test_the_constructor_offers_no_way_to_ask_for_a_different_mosaic_rule():
    import inspect

    params = inspect.signature(ArcgisExportImageRaster.__init__).parameters
    assert not {"mosaic_rule", "where", "mosaicRule"} & set(params)


# --- the blank response, which is what a refusal looks like ------------------
def test_a_constant_response_is_refused_rather_than_ingested_as_ground():
    """Filtered, over ground only the all-rights-reserved Planet mosaic
    covers, the service answers HTTP 200 with an all-zero raster. Measured
    live 2026-08-03 at Winton and Boulia: unfiltered mean 135.29 / 130.88,
    filtered 0.000."""
    t = FakeTransport(constant=0)
    with pytest.raises(ArcgisBlankExportError) as exc:
        _raster().read_native(_req(), transport=t)
    assert "Planet" in str(exc.value)


def test_a_constant_bright_response_is_refused_too():
    """The measured refusal is black, but a service that renders a refusal as
    any flat colour is the same refusal."""
    t = FakeTransport(constant=255)
    with pytest.raises(ArcgisBlankExportError):
        _raster().read_native(_req(), transport=t)


def test_real_imagery_is_not_mistaken_for_a_refusal():
    read = _raster().read_native(_req(), transport=FakeTransport())
    assert read.pixels.shape == (640, 640, 3)
    assert bool(read.valid.any())


def test_an_all_zero_pixel_inside_a_real_response_is_marked_invalid():
    """The partial case: a crop straddling the edge of a flown project area.
    The untouched part must be marked absent, not ingested as black ground."""
    rng = np.random.default_rng(1)
    arr = rng.integers(1, 255, size=(3, 64, 64), dtype=np.uint8)
    arr[:, :16, :] = 0
    buf = io.BytesIO()
    with rasterio.open(buf, "w", driver="GTiff", width=64, height=64, count=3,
                       dtype="uint8", crs=CRS,
                       transform=from_origin(BBOX[0], BBOX[3], GSD, GSD)) as dst:
        dst.write(arr)
    t = FakeTransport(blob=buf.getvalue())
    bbox = (BBOX[0], BBOX[3] - 64 * GSD, BBOX[0] + 64 * GSD, BBOX[3])
    read = _raster().read_native(_req(bbox), transport=t)
    assert not read.valid[:16, :].any()
    assert read.valid[16:, :].all()


def test_an_xml_service_exception_is_named_rather_than_handed_to_the_decoder():
    from data.aerial.drivers.raster.wms_getmap import WmsServiceExceptionError

    t = FakeTransport(blob=b'<?xml version="1.0"?><error>nope</error>')
    with pytest.raises(WmsServiceExceptionError):
        _raster().read_native(_req(), transport=t)


def test_a_response_of_the_wrong_size_is_refused():
    t = FakeTransport(size=(100, 100))
    with pytest.raises(ArcgisExportError, match="requested"):
        _raster().read_native(_req(), transport=t)


# --- the request ceiling -----------------------------------------------------
def test_no_ceiling_means_one_request_however_large():
    t = FakeTransport()
    big = (BBOX[0], BBOX[1], BBOX[0] + 4096.0, BBOX[1] + 4096.0)
    _raster().read_native(_req(big), transport=t)
    assert len(t.urls) == 1


def test_a_declared_ceiling_splits_and_no_sub_request_exceeds_it():
    t = FakeTransport()
    big = (BBOX[0], BBOX[1], BBOX[0] + 4096.0, BBOX[1] + 4096.0)
    read = _raster(max_request_px=4100).read_native(_req(big), transport=t)
    for p in t.params:
        w, h = (int(v) for v in p["size"].split(","))
        assert w <= 4100 and h <= 4100
    assert read.pixels.shape == (10240, 10240, 3)


def test_a_crop_at_the_registered_delivered_gsd_needs_no_split():
    """1024 m at 0.4 m is 2560 px, inside the 4100 the route declares."""
    t = FakeTransport()
    crop = (BBOX[0], BBOX[1], BBOX[0] + 1024.0, BBOX[1] + 1024.0)
    _raster(max_request_px=4100).read_native(_req(crop), transport=t)
    assert len(t.urls) == 1
    assert t.params[0]["size"] == "2560,2560"


# --- the request, in detail --------------------------------------------------
def test_the_request_asks_for_the_tiles_own_crs_on_both_axes():
    t = FakeTransport()
    _raster().read_native(_req(), transport=t)
    p = t.params[0]
    assert p["bboxSR"] == "7856" and p["imageSR"] == "7856"


def test_the_route_is_recorded_as_rendered_on_the_provenance():
    read = _raster().read_native(_req(), transport=FakeTransport())
    assert read.provenance.route_rendered is True
    assert read.provenance.route_id == "arcgis_export_image"
    assert read.radiometry.bit_depth == 8
