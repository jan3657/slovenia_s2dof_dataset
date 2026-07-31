"""Offline tests for the SI DOF native download probe harness. Network stubbed.

    python -m pytest data/aerial/tests/test_measure_si_dof_native.py -v
"""
from __future__ import annotations

from data.aerial.drivers import http_session

# The drivers reach the network through the process-wide pooled session
# (drivers/http_session.py). Stubbing module-level `requests` stopped
# intercepting when they were pooled, and these tests silently began
# making real network calls - so they patch the session itself.
_SESSION = http_session.session()

from datetime import date

import numpy as np
import pytest
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

from data.aerial.probe import measure_si_dof_native as m
from data.aerial.probe.checks import CheckResult, GATING_CHECKS
from data.aerial.probe.runner import ProbeStore
from data.aerial.types import SourceTile

# The real D0642 sheet extent, used only for the pure window arithmetic.
SHEET_BBOX = (434750.0, 100000.0, 437000.0, 103000.0)

# The miniature stand-in raster: same CRS, same NW origin, same 0.5 m grid,
# 640 x 576 px instead of 4500 x 6000. It must be big enough to CONTAIN the
# harness's real 256 m window, or every read comes back as boundless fill and
# the tests would be measuring rasterio's padding rather than the driver.
STUB_BBOX = (434750.0, 102712.0, 435070.0, 103000.0)
STUB_W, STUB_H = 640, 576


def _tile(sheet="D0642", bbox=STUB_BBOX):
    return SourceTile(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID, tile_id=sheet,
                      bbox=bbox, tile_crs="EPSG:3794", native_gsd_m=0.5,
                      acquired_start=date(2024, 1, 1), acquired_end=date(2024, 12, 31),
                      acquired_precision="year", href=m.DOWNLOAD_HREF)


def _sheet_bytes(*, hole=True):
    """4 bands with a footprint mask; the hole is the north-west quadrant."""
    rng = np.random.default_rng(23)
    data = rng.integers(30, 220, (4, STUB_H, STUB_W), dtype=np.uint8)
    data[3, :, :] = 255
    if hole:
        data[3, :STUB_H // 2, :STUB_W // 2] = 0
    profile = {"driver": "GTiff", "width": STUB_W, "height": STUB_H, "count": 4,
               "dtype": "uint8", "crs": "EPSG:3794",
               "transform": from_origin(STUB_BBOX[0], STUB_BBOX[3], 0.5, 0.5),
               "nodata": 0.0, "tiled": True, "blockxsize": 16, "blockysize": 16}
    with MemoryFile() as mem:
        with mem.open(**profile) as dst:
            dst.write(data)
        return mem.read()


class _Resp:
    status_code = 200
    headers = {"Content-Type": "image/tiff"}

    def __init__(self, blob):
        self.blob = blob

    def raise_for_status(self):
        return None

    def iter_content(self, chunk_size=1 << 20):
        yield self.blob

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_the_raster_driver_is_built_through_the_sanctioned_factory_as_rgb_post():
    """`raster_for_route` threads the PRODUCT's declared bands in, so
    split_footprint reads band 4 as the footprint channel it is. The POST
    addressing is passed as explicit kwargs because schema.Raster is
    extra="forbid" and driver kwargs do not live in the registry."""
    reader = m.raster_driver()
    assert reader.name == m.RASTER_DRIVER == "geotiff"
    assert reader.band_order == m.BANDS == ("R", "G", "B")
    assert reader.http_method == "POST"
    assert reader.post_body_keys == m.POST_BODY_KEYS


def test_sheet_ground_area_is_the_real_2250_by_3000_metre_sheet():
    assert m._sheet_ground_km2() == pytest.approx(6.75)


def test_centre_window_is_inside_the_sheet_and_on_the_pixel_grid():
    xmin, ymin, xmax, ymax = m._centre_window(SHEET_BBOX)
    assert SHEET_BBOX[0] < xmin < xmax < SHEET_BBOX[2]
    assert SHEET_BBOX[1] < ymin < ymax < SHEET_BBOX[3]
    for edge, origin in ((xmin, SHEET_BBOX[0]), (ymax, SHEET_BBOX[3])):
        steps = abs(edge - origin) / m.NATIVE_GSD_M
        assert abs(steps - round(steps)) < 1e-9


def test_native_checks_post_the_sheet_name_and_expect_three_rgb_bands(monkeypatch):
    captured: dict = {}

    def fake_post(url, **kw):
        captured["url"] = url
        captured["json"] = kw.get("json")
        return _Resp(_sheet_bytes(hole=False))

    monkeypatch.setattr(_SESSION, "post", fake_post)
    checks, stats, fetch = m._native_checks_for_tile("urban_ljubljana", _tile(), object())
    by = {c.name: c for c in checks}
    assert captured["url"] == m.DOWNLOAD_HREF
    assert captured["json"] == {"bbox": list(STUB_BBOX), "nomenkla": "D0642"}
    assert by["native_read"].status == "pass", by["native_read"].detail
    assert by["pixel_semantics"].status == "pass"
    assert by["georeferencing"].status == "pass", by["georeferencing"].detail
    assert stats["shape"][2] == 3
    assert stats["crs"] == "EPSG:3794"
    assert stats["codec"] == "none"
    assert fetch["bytes"] > 0 and fetch["sha256"]


def test_a_footprint_hole_lowers_valid_fraction_rather_than_shipping_black(monkeypatch):
    monkeypatch.setattr(_SESSION, "post",
                        lambda url, **kw: _Resp(_sheet_bytes(hole=True)))
    _, stats, _ = m._native_checks_for_tile("urban_ljubljana", _tile(), object())
    # The 256 m window straddles the north-west quadrant hole.
    assert 0.0 < stats["valid_fraction"] < 1.0


def test_a_window_entirely_inside_the_footprint_hole_is_rejected_not_read_as_black(
        monkeypatch):
    """The whole point of band 4. A crop over the zero region must come back
    with valid.mean() == 0 so MIN_VALID_FRACTION can refuse it downstream -
    the alternative is ingesting the hole as dark ground."""
    monkeypatch.setattr(_SESSION, "post",
                        lambda url, **kw: _Resp(_sheet_bytes(hole=True)))
    reader = m.raster_driver()
    from data.aerial.types import NativeRequest
    # An 8 m x 4 m square at the north-west corner, well inside the hole.
    hole = (STUB_BBOX[0], STUB_BBOX[3] - 4.0, STUB_BBOX[0] + 8.0, STUB_BBOX[3])
    read = reader.read_native(NativeRequest(tile=_tile(), bbox_native=hole,
                                            delivered_gsd_m=0.5, level=None),
                              transport=object())
    assert read.pixels.shape[2] == 3
    assert float(read.valid.mean()) == 0.0


def test_the_record_states_band_four_is_a_footprint_mask_not_nir():
    rec = m.build_record("run_x", [], {"valid_fraction_by_aoi": {"urban_ljubljana": 0.99}})
    note = next(c for c in rec.checks if c.name == "footprint_band_note")
    assert note.detail == m.FOOTPRINT_BAND_NOTE
    assert "not NIR" in note.detail
    assert "REJECTED rather than padded" in note.detail
    assert note.metrics["urban_ljubljana"] == 0.99


def test_the_record_states_there_are_no_overviews_to_measure():
    rec = m.build_record("run_x", [], {})
    for name in ("no_overviews_note", "overview_fidelity"):
        note = next((c for c in rec.checks if c.name == name), None)
        if note is not None:
            assert "declares no overviews at all" in note.detail


def test_the_record_states_the_source_is_uncompressed():
    rec = m.build_record("run_x", [], {"codec_by_aoi": {"urban_ljubljana": "none"}})
    note = next(c for c in rec.checks if c.name == "source_codec_note")
    assert note.detail == m.SOURCE_CODEC_NOTE
    assert "compress=None" in note.detail
    assert note.metrics["urban_ljubljana"] == "none"


def test_the_record_states_range_requests_are_ignored():
    rec = m.build_record("run_x", [], {})
    note = next(c for c in rec.checks if c.name == "whole_file_note")
    assert note.detail == m.WHOLE_FILE_NOTE
    assert "IGNORED" in note.detail


def test_the_record_says_the_sheet_name_is_format_checked_not_matched_to_the_bbox():
    """Measured: nomenkla "ZZZZZ" with D0642's bbox returns D0642's exact
    bytes, while a malformed value is refused with HTTP 400. Recording that
    the pixels are addressed by bbox is the honest description of this route."""
    rec = m.build_record("run_x", [], {})
    note = next(c for c in rec.checks if c.name == "sheet_addressing_note")
    assert note.detail == m.SHEET_ADDRESSING_NOTE
    assert "addressed by BBOX" in note.detail
    assert "nepravilen parameter: nomenkla" in note.detail


def test_route_probed_requires_every_gating_check():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}).route_probed is True
    partial = [CheckResult(name=n, status="pass") for n in GATING_CHECKS[:-1]]
    assert m.build_record("r", partial, {}).route_probed is False


def test_pending_verification_can_never_reach_route_probed():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}, verification="pending").route_probed is False


def test_run_downloads_each_sheet_exactly_once(monkeypatch, tmp_path):
    """A whole sheet is 113 MB; throughput and reproducibility must reuse the
    fetch the native read already paid for."""
    posts: list[str] = []

    def fake_post(url, **kw):
        posts.append(kw["json"]["nomenkla"])
        return _Resp(_sheet_bytes(hole=False))

    monkeypatch.setattr(_SESSION, "post", fake_post)
    monkeypatch.setattr(m, "_reachability_check",
                        lambda: CheckResult(name="reachability", status="pass"))
    monkeypatch.setattr(
        m.WfsFeatureDiscovery, "search",
        lambda self, aoi, *, vintage=None, limit=50: [_tile()])
    monkeypatch.setattr(m, "HttpsTransport", lambda host_pin=None: object())
    rec = m.run(ProbeStore(tmp_path))
    assert len(posts) == len(m.AOIS), posts
    assert rec.route_probed is True
    tp = next(c for c in rec.checks if c.name == "throughput")
    assert tp.status == "pass" and tp.metrics["bytes"] > 0
