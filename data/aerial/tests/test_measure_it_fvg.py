"""Offline tests for the FVG true-ortho probe harness. Network stubbed.

    python -m pytest data/aerial/tests/test_measure_it_fvg.py -v
"""
from __future__ import annotations

import numpy as np
import pytest

from data.aerial.probe import measure_it_fvg as m
from data.aerial.probe.checks import CheckResult, GATING_CHECKS
from data.aerial.probe.runner import ProbeStore
from data.aerial.types import NativeRead, Provenance, Radiometry

CAPS = ('<?xml version="1.0" encoding="UTF-8"?>'
        '<WMS_Capabilities xmlns="http://www.opengis.net/wms" version="1.3.0">'
        '<Capability><Layer><Title>GeoServer Web Map Service IRDAT FVG</Title>'
        '<Layer queryable="1"><Name>trueorto_FVG_1720</Name>'
        '<Title>TrueOrtofoto FVG 2020</Title>'
        '<CRS>EPSG:3045</CRS><CRS>CRS:84</CRS>'
        '</Layer></Layer></Capability></WMS_Capabilities>').encode()


def _read(bbox, crs=m.REQUEST_CRS, fill=None, nodata=0.0, bands=3):
    """A stub read at the harness's real pixel geometry.

    n is WINDOW_PX, not an arbitrary 64: `_native_checks_for_aoi` compares the
    read's transform against the full AOI window, and `delivered_vs_native_gsd`
    reads transform[0] as the measured pixel size. A stub with fewer pixels
    over the same window would report a fabricated GSD (128 m / 64 px = 2.0 m)
    and make both checks fail for a reason that has nothing to do with the
    route.
    """
    n = m.WINDOW_PX
    px = (np.random.default_rng(13).integers(40, 200, (n, n, bands), dtype=np.uint8)
          if fill is None else np.full((n, n, bands), fill, np.uint8))
    xmin, ymin, xmax, ymax = bbox
    prov = Provenance(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID, route_id="wms_getmap",
                      tile_id="t", native_window=(0, 0, n, n), level=None,
                      transform=((xmax - xmin) / n, 0.0, xmin, 0.0, -(ymax - ymin) / n, ymax),
                      crs=crs, source_file_sha256=None, licence_ref="",
                      route_rendered=True, delivered_gsd_m=m.DELIVERED_GSD_M)
    rad = Radiometry(dtype="uint8", bit_depth=8, nodata=nodata,
                     band_order=("R", "G", "B", "A")[:bands], colour_space="sRGB",
                     scale=(1.0,) * bands, offset=(0.0,) * bands, codec="wms")
    return NativeRead(pixels=px, valid=np.ones((n, n), bool), radiometry=rad,
                      provenance=prov)


class _Caps:
    def __init__(self, caps=CAPS):
        self.caps = caps
        self.seen: list[str] = []

    def get(self, href, *, byte_range=None, timeout=60.0):
        self.seen.append(href)
        return self.caps


def test_the_route_pins_the_easting_first_crs_not_the_declared_one():
    assert m.REQUEST_CRS == "EPSG:32633"
    assert "EPSG:3045" in m.DECLARED_LAYER_CRS
    assert m.REQUEST_CRS not in m.DECLARED_LAYER_CRS


def test_aois_cover_all_four_fvg_provinces_and_sit_inside_the_layer_extent():
    """Design §7.2's administrative-region cap is per province for Italy."""
    assert len(m.AOIS) == 4
    for aoi, (lat, lon) in m.AOIS.items():
        assert 12.292988 <= lon <= 13.927388, aoi
        assert 45.554110 <= lat <= 46.668384, aoi


def test_window_is_a_square_of_the_declared_size_in_projected_metres():
    xmin, ymin, xmax, ymax = m._aoi_bbox_native("urban_trieste")
    assert xmax - xmin == pytest.approx(2 * m.WINDOW_HALF_M)
    assert ymax - ymin == pytest.approx(2 * m.WINDOW_HALF_M)
    # UTM 33N eastings over FVG sit in the 300-410 km band
    assert 250_000 < xmin < 450_000


def test_blank_response_guard_rejects_the_axis_order_white_raster():
    ok, metrics = m.blank_response_guard(_read((0.0, 0.0, 12.8, 12.8), fill=255))
    assert ok is False
    assert metrics["band_std"] == [0.0, 0.0, 0.0]
    assert metrics["band_mean"] == [255.0, 255.0, 255.0]


def test_blank_response_guard_accepts_real_imagery():
    ok, _ = m.blank_response_guard(_read((0.0, 0.0, 12.8, 12.8)))
    assert ok is True


def test_the_white_axis_order_response_fails_the_GATING_pixel_semantics_check(monkeypatch):
    """The exact shape of the trap: after split_footprint folds the opaque
    alpha channel away, the blank response is a well-formed 3-band uint8
    raster with nodata 0.0 and correct georeferencing. native_read passes.
    Only the pixel statistics stop it."""
    monkeypatch.setattr(m, "_fetch_read",
                        lambda transport, aoi: _read(m._aoi_bbox_native(aoi), fill=255))
    checks, _ = m._native_checks_for_aoi(object(), "urban_trieste")
    by = {c.name: c for c in checks}
    assert by["native_read"].status == "pass"        # nothing wrong with the shape
    assert by["georeferencing"].status == "pass"     # nothing wrong with the geometry
    assert by["pixel_semantics"].status == "fail"    # only this catches it
    assert "pixel_semantics" in GATING_CHECKS
    assert "effectively blank" in by["pixel_semantics"].detail


def test_a_wrong_response_crs_fails_georeferencing(monkeypatch):
    monkeypatch.setattr(m, "_fetch_read",
                        lambda transport, aoi: _read(m._aoi_bbox_native(aoi),
                                                     crs="EPSG:3045"))
    checks, _ = m._native_checks_for_aoi(object(), "urban_trieste")
    by = {c.name: c for c in checks}
    assert by["georeferencing"].status == "fail"
    assert "DOES NOT MATCH" in by["georeferencing"].detail


def test_native_read_expects_the_servers_own_nodata_of_zero(monkeypatch):
    monkeypatch.setattr(m, "_fetch_read",
                        lambda transport, aoi: _read(m._aoi_bbox_native(aoi), nodata=None))
    checks, _ = m._native_checks_for_aoi(object(), "urban_trieste")
    by = {c.name: c for c in checks}
    assert by["native_read"].status == "fail"
    assert "nodata" in by["native_read"].detail


def test_discovery_passes_despite_the_narrow_declared_crs_list():
    """The layer advertises only EPSG:3045 and CRS:84 yet serves EPSG:32633
    correctly. Asserting the requested CRS is in the declared list would fail
    against a server that demonstrably works."""
    check, layers = m._discovery_check(_Caps())
    assert check.status == "pass"
    assert check.metrics["crs_declared_for_layer"] == ["EPSG:3045", "CRS:84"]
    assert check.metrics["crs_requested"] == "EPSG:32633"
    assert "NARROWER" in check.detail


def test_discovery_fails_when_the_layer_is_absent():
    renamed = CAPS.replace(b"trueorto_FVG_1720", b"trueorto_FVG_2126")
    check, _ = m._discovery_check(_Caps(renamed))
    assert check.status == "fail"
    assert "not found" in check.detail


def test_record_carries_the_three_measured_notes_verbatim():
    rec = m.build_record("run_x", [], {})
    names = {c.name: c for c in rec.checks}
    assert names["axis_order_trap_note"].detail == m.AXIS_ORDER_TRAP_NOTE
    assert "26,216,072 bytes" in m.AXIS_ORDER_TRAP_NOTE
    assert "FOUR bands" in m.AXIS_ORDER_TRAP_NOTE
    assert names["narrow_crs_declaration_note"].detail == m.NARROW_CRS_DECLARATION_NOTE
    assert names["acquisition_precision_note"].detail == m.ACQUISITION_RANGE_NOTE
    assert "ZERO feature types" in m.ACQUISITION_RANGE_NOTE


def test_route_probed_requires_every_gating_check():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}).route_probed is True
    partial = [CheckResult(name=n, status="pass") for n in GATING_CHECKS[:-1]]
    assert m.build_record("r", partial, {}).route_probed is False


def test_pending_verification_can_never_reach_route_probed():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}, verification="pending").route_probed is False


def test_run_writes_a_record_with_no_credential_in_any_request(monkeypatch, tmp_path):
    t = _Caps()
    monkeypatch.setattr(m, "HttpsTransport", lambda host_pin=None: t)
    monkeypatch.setattr(m, "_fetch_read",
                        lambda transport, aoi: _read(m._aoi_bbox_native(aoi)))
    rec = m.run(ProbeStore(tmp_path))
    assert rec.route_probed is True
    by = {c.name: c for c in rec.checks}
    assert by["delivered_vs_native_gsd"].status == "pass"
    assert t.seen
    for href in t.seen:
        low = href.lower()
        assert "key=" not in low and "token=" not in low and "apikey" not in low
    # Every GetMap this harness issues must name the pinned CRS, never the
    # northing-first code the layer advertises.
    getmaps = [h for h in t.seen if "GetMap" in h]
    assert getmaps
    assert all("EPSG%3A32633" in h or "EPSG:32633" in h for h in getmaps)
    assert not any("3045" in h for h in getmaps)
