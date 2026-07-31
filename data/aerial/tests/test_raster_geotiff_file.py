"""Offline tests for the whole-file GeoTIFF raster driver.

    python -m pytest data/aerial/tests/test_raster_geotiff_file.py -v
"""
from __future__ import annotations

from data.aerial.drivers import http_session

# The drivers reach the network through the process-wide pooled session
# (drivers/http_session.py). Stubbing module-level `requests` stopped
# intercepting when they were pooled, and these tests silently began
# making real network calls - so they patch the session itself.
_SESSION = http_session.session()

import hashlib

import numpy as np
import pytest
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

from data.aerial.drivers.raster.geotiff_file import GeoTiffFileRaster, build_post_body
from data.aerial.sources.schema import IMPLEMENTED_DRIVERS, RASTER_DRIVERS
from data.aerial.types import NativeRequest, SourceTile

BBOX = (434750.0, 100000.0, 437000.0, 103000.0)   # the real D0642 sheet extent
GSD = 0.5


def _sheet_bytes(*, bands=4, hole=False, nodata=0.0, crs="EPSG:3794"):
    """A miniature stand-in for the real sheet: same CRS, same origin, same
    0.5 m grid, same band layout (R, G, B, footprint), 64x48 instead of
    4500x6000."""
    w, h = 64, 48
    rng = np.random.default_rng(19)
    data = rng.integers(30, 220, (bands, h, w), dtype=np.uint8)
    if bands >= 4:
        data[3, :, :] = 255
        if hole:
            data[3, :6, :6] = 0
    profile = {"driver": "GTiff", "width": w, "height": h, "count": bands,
               "dtype": "uint8", "crs": crs,
               "transform": from_origin(BBOX[0], BBOX[3], GSD, GSD),
               "nodata": nodata, "tiled": True, "blockxsize": 16, "blockysize": 16}
    with MemoryFile() as mem:
        with mem.open(**profile) as dst:
            dst.write(data)
        return mem.read()


def _tile(tile_id="D0642", href="https://ipi.eprostor.gov.si/jv-api/v1/download-dof"):
    return SourceTile(source_id="si_dof", product_id="dof050", tile_id=tile_id,
                      bbox=BBOX, tile_crs="EPSG:3794", native_gsd_m=GSD,
                      acquired_start=None, acquired_end=None,
                      acquired_precision="year", href=href)


# The 64x48 stand-in keeps the real sheet's ORIGIN (BBOX[0], BBOX[3]), so it
# covers only the top-left 32 m x 24 m of the 2250 m x 3000 m extent. The
# default request window is that same corner; a window taken lower down the
# real extent would fall outside the miniature and a boundless read would
# return nothing but fill, which tests the fill path rather than the footprint.
_WINDOW = (BBOX[0], BBOX[3] - 24.0, BBOX[0] + 32.0, BBOX[3])


def _req(bbox=None):
    return NativeRequest(tile=_tile(), bbox_native=bbox or _WINDOW,
                         delivered_gsd_m=GSD, level=None)


class _Transport:
    def __init__(self, blob):
        self.blob = blob
        self.calls: list[str] = []

    def get(self, href, *, byte_range=None, timeout=60.0):
        self.calls.append(href)
        return self.blob

    def open_path(self, href):
        return href


def test_geotiff_is_now_an_implemented_raster_driver():
    assert "geotiff" in RASTER_DRIVERS
    assert "geotiff" in IMPLEMENTED_DRIVERS["raster"]


def test_get_driver_returns_a_real_geotiff_driver():
    from data.aerial.drivers.registry import get_driver
    d = get_driver("raster", "geotiff")
    assert isinstance(d, GeoTiffFileRaster)
    assert d.name == "geotiff"


def test_build_post_body_maps_json_keys_to_source_tile_attributes():
    body = build_post_body(_tile(), {"bbox": "bbox", "nomenkla": "tile_id"})
    assert body == {"bbox": [434750.0, 100000.0, 437000.0, 103000.0],
                    "nomenkla": "D0642"}
    assert isinstance(body["bbox"], list), "a tuple is not JSON-serialisable as an array"


def test_build_post_body_raises_on_an_attribute_the_tile_does_not_have():
    with pytest.raises(AttributeError, match="sheet_name"):
        build_post_body(_tile(), {"nomenkla": "sheet_name"})


def test_read_native_decodes_a_window_and_georeferences_it():
    t = _Transport(_sheet_bytes(bands=3))
    read = GeoTiffFileRaster(band_order=("R", "G", "B")).read_native(_req(), transport=t)
    assert read.pixels.shape == (48, 64, 3)
    assert read.provenance.crs == "EPSG:3794"
    assert read.provenance.transform[0] == pytest.approx(GSD)
    assert read.radiometry.band_order == ("R", "G", "B")


def test_a_trailing_footprint_band_becomes_the_valid_mask_not_a_colour_band():
    """Measured on the real D0642 sheet: 4 bands, colorinterp
    (red, green, blue, alpha), numpy.unique(band4) == [0, 255] with a
    7.7e-6 zero fraction. It is a data-footprint mask, not NIR and not a
    constant alpha."""
    t = _Transport(_sheet_bytes(bands=4, hole=True))
    read = GeoTiffFileRaster(band_order=("R", "G", "B")).read_native(_req(), transport=t)
    assert read.pixels.shape[2] == 3
    assert read.radiometry.band_order == ("R", "G", "B")
    assert read.valid.dtype == np.bool_
    assert read.valid[0, 0] is np.False_ or read.valid[0, 0] == False  # noqa: E712
    assert read.valid[-1, -1] == True                                  # noqa: E712
    assert read.valid.mean() == pytest.approx(1 - 36 / (64 * 48))


def test_a_band_count_matching_neither_declaration_is_refused_not_guessed():
    t = _Transport(_sheet_bytes(bands=6))
    with pytest.raises(ValueError, match="refusing to guess band identity"):
        GeoTiffFileRaster(band_order=("R", "G", "B")).read_native(_req(), transport=t)


def test_nodata_across_every_band_also_clears_the_valid_mask():
    blob = _sheet_bytes(bands=4)
    with MemoryFile(blob) as mem, mem.open() as src:
        arr = src.read()
        profile = src.profile
    arr[:3, :4, :4] = 0            # nodata is 0.0 on this product
    with MemoryFile() as mem:
        with mem.open(**profile) as dst:
            dst.write(arr)
        blob = mem.read()
    read = GeoTiffFileRaster(band_order=("R", "G", "B")).read_native(
        _req(), transport=_Transport(blob))
    assert read.valid[:4, :4].any() == False       # noqa: E712
    assert read.valid[-1, -1] == True             # noqa: E712


def test_source_file_sha256_is_recorded_because_the_whole_file_was_fetched():
    """A COG range read cannot know the file digest; a whole-file read can,
    and the re-fetch record (parent §6) wants it."""
    blob = _sheet_bytes(bands=4)
    read = GeoTiffFileRaster(band_order=("R", "G", "B")).read_native(
        _req(), transport=_Transport(blob))
    assert read.provenance.source_file_sha256 == hashlib.sha256(blob).hexdigest()


def test_last_fetch_records_bytes_and_timing_so_the_probe_need_not_refetch():
    blob = _sheet_bytes(bands=4)
    d = GeoTiffFileRaster(band_order=("R", "G", "B"))
    d.read_native(_req(), transport=_Transport(blob))
    assert d.last_fetch["bytes"] == len(blob)
    assert d.last_fetch["seconds"] >= 0.0
    assert d.last_fetch["sha256"] == hashlib.sha256(blob).hexdigest()
    assert d.last_fetch["href"].endswith("/download-dof")


def test_post_method_sends_a_json_body_built_from_the_tile(monkeypatch):
    blob = _sheet_bytes(bands=4)
    captured: dict = {}

    class _Resp:
        status_code = 200
        headers = {"Content-Type": "image/tiff"}

        def raise_for_status(self):
            return None

        def iter_content(self, chunk_size=1 << 20):
            yield blob

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_post(url, **kw):
        captured["url"] = url
        captured["json"] = kw.get("json")
        captured["verify"] = kw.get("verify")
        return _Resp()

    monkeypatch.setattr(_SESSION, "post", fake_post)
    d = GeoTiffFileRaster(band_order=("R", "G", "B"), http_method="POST",
                          post_body_keys={"bbox": "bbox", "nomenkla": "tile_id"})
    read = d.read_native(_req(), transport=_Transport(b""))
    assert captured["url"].endswith("/download-dof")
    assert captured["json"] == {"bbox": list(BBOX), "nomenkla": "D0642"}
    assert captured["verify"], "the CA bundle must be pinned explicitly (design §5.8)"
    assert read.pixels.shape[2] == 3


def test_a_payload_over_max_bytes_is_refused_rather_than_buffered(monkeypatch):
    class _Resp:
        status_code = 200
        headers = {"Content-Type": "image/tiff"}

        def raise_for_status(self):
            return None

        def iter_content(self, chunk_size=1 << 20):
            for _ in range(4):
                yield b"\x00" * 1024

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(_SESSION, "post",
                        lambda url, **kw: _Resp())
    d = GeoTiffFileRaster(band_order=("R", "G", "B"), http_method="POST",
                          post_body_keys={"nomenkla": "tile_id"}, max_bytes=2048)
    with pytest.raises(ValueError, match="exceeds max_bytes"):
        d.read_native(_req(), transport=_Transport(b""))


def test_route_rendered_is_false_because_this_is_the_native_file():
    read = GeoTiffFileRaster(band_order=("R", "G", "B")).read_native(
        _req(), transport=_Transport(_sheet_bytes(bands=4)))
    assert read.provenance.route_rendered is False
    assert read.provenance.route_id == "geotiff"
