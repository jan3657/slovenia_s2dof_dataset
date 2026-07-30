"""Offline tests for the Spain PNOA probe harness. Network stubbed.

    python -m pytest data/aerial/tests/test_measure_es_pnoa.py -v
"""
from __future__ import annotations

import numpy as np
import pytest

from data.aerial.probe import measure_es_pnoa as m
from data.aerial.probe.checks import CheckResult, GATING_CHECKS
from data.aerial.probe.runner import ProbeStore
from data.aerial.types import NativeRead, Provenance, Radiometry

FEATURE_INFO_HTML = (
    "<html><body><b>Información PNOA</b><table>"
    "<tr><td>Fecha (año-mes)</td><td>2023-07</td></tr>"
    "<tr><td>Resolución (metros)</td><td>0.25</td></tr>"
    "<tr><td>Ortoimagen Verdadera</td><td>NO</td></tr>"
    "</table></body></html>")


def _read(bbox, crs="EPSG:25830", fill=None, near_blank=False):
    rng = np.random.default_rng(11)
    if near_blank:
        # A white tile carrying JPEG speckle: per-band std ~0.50, mean ~254.5.
        # Not perfectly constant, so check_pixel_semantics' 1e-6 rule passes it.
        px = rng.choice(np.array([254, 255], np.uint8), size=(64, 64, 3))
    elif fill is None:
        px = rng.integers(40, 200, (64, 64, 3), dtype=np.uint8)
    else:
        px = np.full((64, 64, 3), fill, np.uint8)
    xmin, ymin, xmax, ymax = bbox
    prov = Provenance(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID, route_id="wms_getmap",
                      tile_id="t", native_window=(0, 0, 64, 64), level=None,
                      transform=((xmax - xmin) / 64, 0.0, xmin, 0.0, -(ymax - ymin) / 64, ymax),
                      crs=crs, source_file_sha256=None, licence_ref="",
                      route_rendered=True, delivered_gsd_m=m.DELIVERED_GSD_M)
    rad = Radiometry(dtype="uint8", bit_depth=8, nodata=None, band_order=("R", "G", "B"),
                     colour_space="sRGB", scale=(1.0,) * 3, offset=(0.0,) * 3, codec="wms")
    return NativeRead(pixels=px, valid=np.ones((64, 64), bool), radiometry=rad,
                      provenance=prov)


# The shape PNOA actually publishes, measured 2026-07-30: every CRS sits on
# the single unnamed root <Layer> and the named layers declare NONE of their
# own, reaching them by WMS 1.3.0 inheritance.
CAPS_INHERITED = (
    '<?xml version="1.0"?><WMS_Capabilities xmlns="http://www.opengis.net/wms" '
    'version="1.3.0"><Capability><Layer><Title>PNOA</Title>'
    '<CRS>EPSG:25829</CRS><CRS>EPSG:25830</CRS><CRS>EPSG:25831</CRS>'
    '<Layer><Name>OI.OrthoimageCoverage</Name><Title>Ortoimagen</Title></Layer>'
    '<Layer><Name>OI.MosaicElement</Name><Title>Mosaico</Title></Layer>'
    '</Layer></Capability></WMS_Capabilities>')


def test_effective_layer_crs_resolves_wms_inheritance_from_the_parent_layer():
    """PNOA declares all 21 CRSs on the unnamed root <Layer> and none on the
    named ones. The shared parse_wms_capabilities reports only a layer's OWN
    <CRS> children - correct for Task 12's FVG check, where the narrow
    per-layer declaration is the finding - so this route resolves inheritance
    itself rather than changing shared driver behaviour underneath FVG."""
    from data.aerial.drivers.discovery.ogc_caps import parse_wms_capabilities
    own = parse_wms_capabilities(CAPS_INHERITED)["layers"]["OI.OrthoimageCoverage"]["crs"]
    assert own == []                      # nothing declared on the layer itself
    got = m.effective_layer_crs(CAPS_INHERITED, "OI.OrthoimageCoverage")
    assert got == ["EPSG:25829", "EPSG:25830", "EPSG:25831"]


def test_effective_layer_crs_returns_empty_for_a_layer_that_is_absent():
    """[] means 'no such layer', which the caller must treat as a failure -
    never as 'no restriction'."""
    assert m.effective_layer_crs(CAPS_INHERITED, "OI.NoSuchLayer") == []


def test_discovery_passes_on_the_real_inherited_crs_shape():
    class T:
        def get(self, href, *, byte_range=None, timeout=60.0):
            return CAPS_INHERITED.encode()

    check, _ = m._discovery_check(T(), CAPS_INHERITED.encode())
    assert check.status == "pass"
    assert check.metrics["crs_declared_on_layer_itself"] == []
    assert "EPSG:25830" in check.metrics["crs_effective_for_layer"]


def test_discovery_still_fails_when_a_requested_zone_is_genuinely_absent():
    """Inheritance resolution must not turn the CRS check into a rubber stamp."""
    narrowed = CAPS_INHERITED.replace("<CRS>EPSG:25831</CRS>", "")

    class T:
        def get(self, href, *, byte_range=None, timeout=60.0):
            return narrowed.encode()

    check, _ = m._discovery_check(T(), narrowed.encode())
    assert check.status == "fail"
    assert "EPSG:25831" in check.detail


def test_parse_mosaic_element_reads_date_resolution_and_true_ortho_flag():
    got = m.parse_mosaic_element(FEATURE_INFO_HTML)
    assert got == {"date": "2023-07", "resolution_m": 0.25, "true_ortho": False}


def test_parse_mosaic_element_returns_empty_rather_than_defaulting():
    """A point outside PNOA coverage is a real state. Returning {} lets the
    caller report 'no mosaic element' instead of inventing a date."""
    assert m.parse_mosaic_element("<html><body>Sin resultados</body></html>") == {}


def test_aois_span_at_least_four_communities_and_three_utm_zones():
    """Design §7.2 caps any administrative region at 20% of the block target,
    so a route proven only in one community does not evidence its capacity."""
    assert len(m.AOIS) >= 4
    assert len({epsg for _, _, epsg in m.AOIS.values()}) >= 3


def test_each_aoi_is_requested_in_its_own_utm_zone():
    for aoi, (lat, lon, epsg) in m.AOIS.items():
        assert m._aoi_crs(aoi) == f"EPSG:{epsg}"
        xmin, ymin, xmax, ymax = m._aoi_bbox_native(aoi)
        # ETRS89/UTM eastings sit in the 100 km-800 km band inside a zone; a
        # point transformed into the WRONG zone lands far outside it.
        assert 100_000 < xmin < 900_000, aoi
        assert xmax - xmin == pytest.approx(2 * m.WINDOW_HALF_M)


def test_blank_response_guard_rejects_the_axis_order_white_raster():
    ok, metrics = m.blank_response_guard(_read((0.0, 0.0, 32.0, 32.0), fill=255))
    assert ok is False
    assert metrics["band_std"] == [0.0, 0.0, 0.0]
    assert metrics["band_mean"] == [255.0, 255.0, 255.0]


def test_blank_response_guard_accepts_real_imagery():
    ok, _ = m.blank_response_guard(_read((0.0, 0.0, 32.0, 32.0)))
    assert ok is True


def test_a_blank_response_fails_the_GATING_pixel_semantics_check(monkeypatch):
    """The whole point: an HTTP 200 white raster must not reach
    route_probed. It has to fail a check that GATING_CHECKS contains."""
    monkeypatch.setattr(m, "_fetch_read",
                        lambda transport, aoi: _read(m._aoi_bbox_native(aoi), fill=255))
    checks, _ = m._native_checks_for_aoi(object(), "urban_madrid")
    by = {c.name: c for c in checks}
    assert by["pixel_semantics"].status == "fail"
    assert "pixel_semantics" in GATING_CHECKS
    assert "effectively blank" in by["pixel_semantics"].detail


def test_a_NEARLY_blank_response_also_fails_the_GATING_pixel_semantics_check(monkeypatch):
    """The case check_pixel_semantics' 1e-6 rule is too weak for, and the
    reason the guard exists at all. A white tile carrying JPEG speckle
    measures per-band std ~0.50 and mean ~254.5: check_pixel_semantics passes
    it outright, and only blank_response_guard's real thresholds stop it."""
    from data.aerial.probe.checks import check_pixel_semantics
    read = _read(m._aoi_bbox_native("urban_madrid"), near_blank=True)
    assert check_pixel_semantics(read, expect_band_order=("R", "G", "B")).status == "pass"
    monkeypatch.setattr(m, "_fetch_read", lambda transport, aoi: read)
    checks, _ = m._native_checks_for_aoi(object(), "urban_madrid")
    by = {c.name: c for c in checks}
    assert by["pixel_semantics"].status == "fail"
    assert "effectively blank" in by["pixel_semantics"].detail


def test_a_wrong_response_crs_fails_georeferencing(monkeypatch):
    """A server that quietly reprojects to Web Mercator would still return a
    plausible image; the CRS check is what catches it."""
    monkeypatch.setattr(m, "_fetch_read",
                        lambda transport, aoi: _read(m._aoi_bbox_native(aoi), crs="EPSG:3857"))
    checks, _ = m._native_checks_for_aoi(object(), "urban_madrid")
    by = {c.name: c for c in checks}
    assert by["georeferencing"].status == "fail"
    assert "DOES NOT MATCH" in by["georeferencing"].detail


def test_no_upsample_fails_when_the_mosaic_is_coarser_than_delivered(monkeypatch, tmp_path):
    rec = _run_with_stubs(monkeypatch, tmp_path, resolution_m=10.0)
    by = {c.name: c for c in rec.checks}
    assert by["no_upsample"].status == "fail"
    assert "UPSAMPLING" in by["no_upsample"].detail
    assert rec.route_probed is True   # no_upsample is not a GATING check


def test_no_upsample_passes_on_the_measured_resolutions(monkeypatch, tmp_path):
    rec = _run_with_stubs(monkeypatch, tmp_path, resolution_m=0.25)
    by = {c.name: c for c in rec.checks}
    assert by["no_upsample"].status == "pass"


def test_record_carries_the_three_measured_notes_verbatim():
    rec = m.build_record("run_x", [], {})
    names = {c.name: c for c in rec.checks}
    assert names["axis_order_trap_note"].detail == m.AXIS_ORDER_TRAP_NOTE
    assert "787,724 bytes" in m.AXIS_ORDER_TRAP_NOTE
    assert names["mixed_resolution_note"].detail == m.MIXED_RESOLUTION_NOTE
    assert "0.15, 0.25 and 0.50 m" in m.MIXED_RESOLUTION_NOTE
    assert names["satellite_fallback_note"].detail == m.SATELLITE_FALLBACK_NOTE


def test_route_probed_requires_every_gating_check():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}).route_probed is True
    partial = [CheckResult(name=n, status="pass") for n in GATING_CHECKS[:-1]]
    assert m.build_record("r", partial, {}).route_probed is False


def test_pending_verification_can_never_reach_route_probed():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}, verification="pending").route_probed is False


def _run_with_stubs(monkeypatch, tmp_path, *, resolution_m: float):
    caps = ('<?xml version="1.0"?><WMS_Capabilities xmlns="http://www.opengis.net/wms" '
            'version="1.3.0"><Capability><Layer><Layer><Name>OI.OrthoimageCoverage</Name>'
            '<Title>Ortoimagen</Title><CRS>EPSG:25829</CRS><CRS>EPSG:25830</CRS>'
            '<CRS>EPSG:25831</CRS></Layer><Layer><Name>OI.MosaicElement</Name>'
            '<Title>Mosaico</Title><CRS>EPSG:25830</CRS></Layer></Layer></Capability>'
            '</WMS_Capabilities>').encode()
    info = FEATURE_INFO_HTML.replace("0.25", str(resolution_m)).encode()

    class T:
        def __init__(self, host_pin=None):
            self.host_pin = host_pin

        def get(self, href, *, byte_range=None, timeout=60.0):
            if "GetCapabilities" in href:
                return caps
            if "GetFeatureInfo" in href:
                return info
            return b"\x00" * 4096

    monkeypatch.setattr(m, "HttpsTransport", T)
    monkeypatch.setattr(m, "_fetch_read",
                        lambda transport, aoi: _read(m._aoi_bbox_native(aoi),
                                                     crs=m._aoi_crs(aoi)))
    return m.run(ProbeStore(tmp_path))


def test_run_writes_a_record_with_no_credential_in_any_request(monkeypatch, tmp_path):
    seen: list[str] = []
    caps = ('<?xml version="1.0"?><WMS_Capabilities xmlns="http://www.opengis.net/wms" '
            'version="1.3.0"><Capability><Layer><Layer><Name>OI.OrthoimageCoverage</Name>'
            '<Title>Ortoimagen</Title><CRS>EPSG:25829</CRS><CRS>EPSG:25830</CRS>'
            '<CRS>EPSG:25831</CRS></Layer><Layer><Name>OI.MosaicElement</Name>'
            '<Title>Mosaico</Title><CRS>EPSG:25830</CRS></Layer></Layer></Capability>'
            '</WMS_Capabilities>').encode()

    class T:
        def __init__(self, host_pin=None):
            self.host_pin = host_pin

        def get(self, href, *, byte_range=None, timeout=60.0):
            seen.append(href)
            if "GetCapabilities" in href:
                return caps
            if "GetFeatureInfo" in href:
                return FEATURE_INFO_HTML.encode()
            return b"\x00" * 4096

    monkeypatch.setattr(m, "HttpsTransport", T)
    monkeypatch.setattr(m, "_fetch_read",
                        lambda transport, aoi: _read(m._aoi_bbox_native(aoi),
                                                     crs=m._aoi_crs(aoi)))
    rec = m.run(ProbeStore(tmp_path))
    assert rec.route_probed is True
    assert seen
    for href in seen:
        low = href.lower()
        assert "key=" not in low and "token=" not in low and "apikey" not in low
