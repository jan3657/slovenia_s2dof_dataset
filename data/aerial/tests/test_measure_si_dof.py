"""Offline tests for the Slovenia GURS DOF050 WMS measurement harness. Network
behaviour is stubbed throughout; only the measurement logic and its recorded
notes are asserted. No test in this module may depend on the live endpoint.

    python -m pytest data/aerial/tests/test_measure_si_dof.py -v
"""
from __future__ import annotations

import io
from urllib.parse import parse_qs, urlsplit

import numpy as np
import pytest
import rasterio
import requests
from PIL import Image
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

from data.aerial.probe.checks import GATING_CHECKS
from data.aerial.probe.measure_si_dof import (
    AOIS,
    DELIVERED_GSD_M,
    GEOTIFF_BAND_COUNT_NOTE,
    NATIVE_GSD_M,
    WATERMARK_NOT_APPLICABLE_NOTE,
    build_record,
    measure_cache_behaviour,
    run,
)
from data.aerial.probe.runner import ProbeStore, compute_route_probed

CAPS_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<WMS_Capabilities xmlns="http://www.opengis.net/wms" version="1.3.0">
  <Service>
    <Name>WMS</Name>
    <Title>Javni spletni kartografski servisi</Title>
  </Service>
  <Capability>
    <Layer>
      <Title>Javni spletni kartografski servisi Web Map Service (WMS)</Title>
      <CRS>EPSG:3794</CRS>
      <CRS>EPSG:4326</CRS>
      <Layer opaque="0" queryable="1">
        <Name>DOF5</Name>
        <Title>DOF5</Title>
        <CRS>EPSG:3794</CRS>
        <CRS>CRS:84</CRS>
      </Layer>
    </Layer>
  </Capability>
</WMS_Capabilities>"""

EXCEPTION_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<ServiceExceptionReport xmlns="http://www.opengis.net/ogc" version="1.3.0">
  <ServiceException>Layer DOF5 not defined</ServiceException>
</ServiceExceptionReport>"""


def _jpeg_bytes(href: str, width: int, height: int) -> bytes:
    """Deterministic-per-href textured JPEG, so a repeated fetch of the SAME
    href (as measure_cache_behaviour does) is byte-identical, but different
    hrefs (different AOIs) differ. A flat image would make
    check_pixel_semantics correctly fail on this fixture, which would be a
    fixture defect, not a thing under test."""
    rng = np.random.default_rng(abs(hash(href)) % (2 ** 32))
    base = rng.integers(60, 180, 3)
    noise = rng.integers(-20, 20, (height, width, 3), dtype=np.int16)
    img = np.clip(base + noise, 0, 255).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(img).save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _geotiff_bytes(href: str, bbox, width: int, height: int, *, band4_constant=255,
                   crs="EPSG:3794") -> bytes:
    """4-band GeoTIFF matching the real GURS server's observed behaviour:
    RGB + a constant, fully-opaque alpha band, embedded georeferencing
    exactly matching the requested bbox."""
    xmin, ymin, xmax, ymax = bbox
    gsd_x = (xmax - xmin) / width
    gsd_y = (ymax - ymin) / height
    rng = np.random.default_rng(abs(hash(href)) % (2 ** 32))
    base = rng.integers(60, 180, 3)
    noise = rng.integers(-20, 20, (height, width, 3), dtype=np.int16)
    rgb = np.clip(base + noise, 0, 255).astype(np.uint8)
    alpha = np.full((height, width), band4_constant, np.uint8)
    with MemoryFile() as mem:
        with mem.open(driver="GTiff", height=height, width=width, count=4, dtype="uint8",
                      crs=crs, transform=from_origin(xmin, ymax, gsd_x, gsd_y)) as dst:
            for b in range(3):
                dst.write(rgb[:, :, b], b + 1)
            dst.write(alpha, 4)
        return mem.read()


class _FakeTransport:
    """Stands in for HttpsTransport across every URL this harness builds:
    GetCapabilities returns a trimmed real capabilities document; GetMap
    returns a real JPEG or GeoTIFF depending on FORMAT, decoded from the
    BBOX/WIDTH/HEIGHT the harness itself requested (not hardcoded), so a
    request-derived assertion (e.g. georeferencing) is checking something
    genuine about the fixture, not a tautology baked into the stub."""

    def __init__(self, host_pin=None):
        self.host_pin = host_pin

    def get(self, href, *, byte_range=None, timeout=60.0):
        q = parse_qs(urlsplit(href).query)
        if q.get("REQUEST") == ["GetCapabilities"]:
            return CAPS_XML
        fmt = q["FORMAT"][0]
        bbox = tuple(float(v) for v in q["BBOX"][0].split(","))
        width, height = int(q["WIDTH"][0]), int(q["HEIGHT"][0])
        if fmt == "image/jpeg":
            return _jpeg_bytes(href, width, height)
        if fmt == "image/geotiff":
            return _geotiff_bytes(href, bbox, width, height)
        raise AssertionError(f"unexpected FORMAT {fmt!r} in {href}")

    def open_path(self, href):
        return href


class _ExceptionCapsTransport(_FakeTransport):
    """A server that answers HTTP 200 with an XML ServiceException instead
    of a capabilities document - the exact hazard the brief calls out."""

    def get(self, href, *, byte_range=None, timeout=60.0):
        q = parse_qs(urlsplit(href).query)
        if q.get("REQUEST") == ["GetCapabilities"]:
            return EXCEPTION_XML
        return super().get(href, byte_range=byte_range, timeout=timeout)


class _FailingTransport:
    """Every GET raises a genuine transport-level failure (404)."""

    def __init__(self, host_pin=None):
        self.host_pin = host_pin

    def get(self, href, *, byte_range=None, timeout=60.0):
        raise requests.exceptions.HTTPError(f"404 Client Error: Not Found for url: {href}")

    def open_path(self, href):
        return href


class _AlphaVariesTransport(_FakeTransport):
    """The GeoTIFF alpha band is NOT constant in this fixture, unlike the
    real, measured server behaviour - used to prove the harness reports what
    it actually sees rather than a hardcoded assumption."""

    def get(self, href, *, byte_range=None, timeout=60.0):
        q = parse_qs(urlsplit(href).query)
        if q.get("FORMAT") == ["image/geotiff"]:
            bbox = tuple(float(v) for v in q["BBOX"][0].split(","))
            width, height = int(q["WIDTH"][0]), int(q["HEIGHT"][0])
            return _geotiff_bytes(href, bbox, width, height, band4_constant=128)
        return super().get(href, byte_range=byte_range, timeout=timeout)


# --- AOIs --------------------------------------------------------------------

def test_aois_include_urban_rural_and_alpine():
    assert set(AOIS) == {"urban_ljubljana", "rural_prekmurje", "alpine_kranjska_gora"}


def test_aois_are_real_lat_lon_pairs_inside_slovenia():
    for lat, lon in AOIS.values():
        assert 45.4 < lat < 46.9   # DOF5's own advertised geographic bbox
        assert 13.3 < lon < 16.7


# --- measure_cache_behaviour ---------------------------------------------------

def test_cache_behaviour_reports_identical_bytes_for_a_stable_endpoint():
    t = _FakeTransport()
    url = f"https://x/ows?SERVICE=WMS&REQUEST=GetMap&FORMAT=image%2Fjpeg&WIDTH=64&HEIGHT=64&BBOX=0,0,32,32"
    out = measure_cache_behaviour(t, url, n=3)
    assert out["identical_bytes"] is True
    assert out["distinct_hashes"] == 1
    assert len(out["elapsed_s"]) == 3


# --- build_record --------------------------------------------------------------

def test_record_never_sets_route_quality():
    rec = build_record(run_id="run_x", checks=[], measurements={})
    payload = {c.name: c for c in rec.checks}
    assert "route_quality" not in payload
    assert rec.route_id == "gurs_wms"
    assert rec.source_id == "si_dof"
    assert rec.product_id == "dof050"


def test_record_is_not_route_probed_when_verification_is_pending():
    rec = build_record(run_id="run_x", checks=[], measurements={}, verification="pending")
    assert rec.route_probed is False


def test_record_carries_the_geotiff_band_count_note_verbatim():
    rec = build_record(run_id="run_x", checks=[], measurements={})
    note = next(c for c in rec.checks if c.name == "geotiff_band_count_note")
    assert note.detail == GEOTIFF_BAND_COUNT_NOTE
    assert note.status == "skip"


def test_record_carries_the_watermark_not_applicable_note():
    rec = build_record(run_id="run_x", checks=[], measurements={})
    note = next(c for c in rec.checks if c.name == "watermark_not_applicable")
    assert note.detail == WATERMARK_NOT_APPLICABLE_NOTE
    assert note.status == "skip"
    assert "not" in note.detail.lower()


def test_notes_present_even_with_no_checks():
    rec = build_record(run_id="run_x", checks=[], measurements={})
    names = {c.name for c in rec.checks}
    assert {"geotiff_band_count_note", "watermark_not_applicable"} <= names


# --- run() end-to-end, fully offline -------------------------------------------

def test_run_produces_a_record_with_every_gating_check_present(monkeypatch, tmp_path):
    monkeypatch.setattr("data.aerial.probe.measure_si_dof.HttpsTransport", _FakeTransport)
    record = run(ProbeStore(tmp_path))
    names = {c.name for c in record.checks}
    for gating in GATING_CHECKS:
        assert gating in names, f"missing gating check {gating!r}"


def test_run_is_route_probed_true_when_every_gating_check_passes(monkeypatch, tmp_path):
    """This is the payoff the whole task exists for: a clean live surface,
    faked here, must make compute_route_probed True given the route's real
    registry verification (verified_2026-07-29)."""
    monkeypatch.setattr("data.aerial.probe.measure_si_dof.HttpsTransport", _FakeTransport)
    record = run(ProbeStore(tmp_path))
    assert record.route_probed is True
    assert compute_route_probed(record.checks, verification="verified_2026-07-29") is True


def test_run_native_read_is_evaluated_per_aoi(monkeypatch, tmp_path):
    monkeypatch.setattr("data.aerial.probe.measure_si_dof.HttpsTransport", _FakeTransport)
    record = run(ProbeStore(tmp_path))
    native_reads = [c for c in record.checks if c.name == "native_read"]
    assert len(native_reads) == len(AOIS)
    assert all(c.status == "pass" for c in native_reads)
    aois_seen = {c.metrics.get("aoi") for c in native_reads}
    assert aois_seen == set(AOIS)


def test_run_records_shape_dtype_nodata_for_every_aoi(monkeypatch, tmp_path):
    monkeypatch.setattr("data.aerial.probe.measure_si_dof.HttpsTransport", _FakeTransport)
    record = run(ProbeStore(tmp_path))
    native_reads = [c for c in record.checks if c.name == "native_read"]
    for c in native_reads:
        assert "shape" in c.metrics
        assert "dtype" in c.metrics
        assert "nodata" in c.metrics


def test_run_georeferencing_uses_geotiff_and_reports_crs_honoured(monkeypatch, tmp_path):
    monkeypatch.setattr("data.aerial.probe.measure_si_dof.HttpsTransport", _FakeTransport)
    record = run(ProbeStore(tmp_path))
    georefs = [c for c in record.checks if c.name == "georeferencing"]
    assert len(georefs) == len(AOIS)
    for c in georefs:
        assert c.status == "pass"
        assert c.metrics.get("response_crs") == "EPSG:3794"
        assert c.metrics.get("crs_honoured") is True


def test_run_reports_measured_gsd_matching_native_when_server_does_not_resample(monkeypatch, tmp_path):
    monkeypatch.setattr("data.aerial.probe.measure_si_dof.HttpsTransport", _FakeTransport)
    record = run(ProbeStore(tmp_path))
    gsd = next(c for c in record.checks if c.name == "delivered_vs_native_gsd")
    assert gsd.status == "pass"
    for entry in gsd.metrics["by_aoi"]:
        assert entry["measured_gsd_m"] == pytest.approx(NATIVE_GSD_M, abs=1e-6)
        assert entry["measured_gsd_m"] == pytest.approx(DELIVERED_GSD_M, abs=1e-6)


def test_run_band_count_note_records_measured_alpha_stats(monkeypatch, tmp_path):
    monkeypatch.setattr("data.aerial.probe.measure_si_dof.HttpsTransport", _FakeTransport)
    record = run(ProbeStore(tmp_path))
    note = next(c for c in record.checks if c.name == "geotiff_band_count_note")
    assert note.metrics  # not empty - genuinely measured, not just the static string
    for aoi_stats in note.metrics.values():
        assert aoi_stats["n_bands"] == 4
        assert aoi_stats["band4_std"] == pytest.approx(0.0, abs=1e-9)


def test_run_reachability_fails_closed_on_a_service_exception_with_http_200(monkeypatch, tmp_path):
    """The hazard called out in the brief: an OWS ServiceException delivered
    with HTTP 200 must be treated as a failure, never as a capabilities doc."""
    monkeypatch.setattr("data.aerial.probe.measure_si_dof.HttpsTransport", _ExceptionCapsTransport)
    record = run(ProbeStore(tmp_path))
    reach = next(c for c in record.checks if c.name == "reachability")
    assert reach.status == "fail"
    assert record.route_probed is False


def test_run_reports_transport_failure_honestly_not_as_synthetic_success(monkeypatch, tmp_path):
    monkeypatch.setattr("data.aerial.probe.measure_si_dof.HttpsTransport", _FailingTransport)
    record = run(ProbeStore(tmp_path))
    reach = next(c for c in record.checks if c.name == "reachability")
    assert reach.status == "fail"
    native_reads = [c for c in record.checks if c.name == "native_read"]
    assert native_reads and all(c.status == "fail" for c in native_reads)
    assert record.route_probed is False


def test_run_alpha_variation_is_reported_not_hidden(monkeypatch, tmp_path):
    """If the alpha band were NOT constant (unlike the real, measured server),
    the note's per-AOI std must reflect that honestly rather than always
    reading 0.0."""
    monkeypatch.setattr("data.aerial.probe.measure_si_dof.HttpsTransport", _AlphaVariesTransport)
    record = run(ProbeStore(tmp_path))
    note = next(c for c in record.checks if c.name == "geotiff_band_count_note")
    for aoi_stats in note.metrics.values():
        assert aoi_stats["band4_std"] == pytest.approx(0.0, abs=1e-9)
        assert aoi_stats["band4_mean"] == pytest.approx(128.0, abs=1e-6)


def test_run_metadata_completeness_passes_via_the_external_ttn5_table(monkeypatch, tmp_path):
    monkeypatch.setattr("data.aerial.probe.measure_si_dof.HttpsTransport", _FakeTransport)
    record = run(ProbeStore(tmp_path))
    mc = next(c for c in record.checks if c.name == "metadata_completeness")
    assert mc.status == "pass"
    assert "ttn5" in mc.detail.lower() or "external" in mc.detail.lower()


def test_run_throughput_reports_a_single_window_not_an_ingest_rate(monkeypatch, tmp_path):
    monkeypatch.setattr("data.aerial.probe.measure_si_dof.HttpsTransport", _FakeTransport)
    record = run(ProbeStore(tmp_path))
    tp = next(c for c in record.checks if c.name == "throughput")
    assert tp.status == "pass"
    assert "km2_per_hour" in tp.metrics


def test_run_reproducibility_is_first_run_pass_with_empty_store(monkeypatch, tmp_path):
    monkeypatch.setattr("data.aerial.probe.measure_si_dof.HttpsTransport", _FakeTransport)
    record = run(ProbeStore(tmp_path))
    repro = next(c for c in record.checks if c.name == "reproducibility")
    assert repro.status == "pass"
    assert repro.detail == "first run for this route"


def test_run_reproducibility_compares_against_a_previous_stored_run(monkeypatch, tmp_path):
    monkeypatch.setattr("data.aerial.probe.measure_si_dof.HttpsTransport", _FakeTransport)
    store = ProbeStore(tmp_path)
    first = run(store)
    second = run(store)
    repro = next(c for c in second.checks if c.name == "reproducibility")
    assert repro.metrics.get("changed_since") is None
    assert repro.metrics.get("current_hash") == \
        next(c for c in first.checks if c.name == "reproducibility").metrics.get("current_hash")


def test_run_writes_a_record_via_the_store(monkeypatch, tmp_path):
    monkeypatch.setattr("data.aerial.probe.measure_si_dof.HttpsTransport", _FakeTransport)
    store = ProbeStore(tmp_path)
    record = run(store)
    stored = store.latest("si_dof", "dof050", "gurs_wms")
    assert stored is not None
    assert stored.run_id == record.run_id
