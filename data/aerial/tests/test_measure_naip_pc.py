"""Offline tests for the NAIP Planetary Computer probe harness. Network is
stubbed throughout; no test here may depend on the live endpoint.

    python -m pytest data/aerial/tests/test_measure_naip_pc.py -v
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pytest

from data.aerial.probe import measure_naip_pc as m
from data.aerial.probe.checks import CheckResult, GATING_CHECKS
from data.aerial.probe.runner import ProbeStore, compute_route_probed
from data.aerial.types import NativeRead, Provenance, Radiometry, SourceTile


def _tile(aoi="ca_fresno"):
    return SourceTile(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID,
                      tile_id=f"m_{aoi}", bbox=(254088.0, 4063374.0, 260274.0, 4070868.0),
                      tile_crs="EPSG:26911", native_gsd_m=0.6,
                      acquired_start=date(2022, 7, 2), acquired_end=date(2022, 7, 2),
                      acquired_precision="day",
                      href="https://naipeuwest.blob.core.windows.net/naip/x.tif")


def _read(bbox, bands=4):
    rng = np.random.default_rng(7)
    px = rng.integers(40, 200, (64, 64, bands), dtype=np.uint8)
    xmin, ymin, xmax, ymax = bbox
    prov = Provenance(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID, route_id="cog",
                      tile_id="t", native_window=(0, 0, 64, 64), level=None,
                      transform=((xmax - xmin) / 64, 0.0, xmin, 0.0, -(ymax - ymin) / 64, ymax),
                      crs="EPSG:26911", source_file_sha256=None, licence_ref="",
                      route_rendered=False, delivered_gsd_m=0.6)
    rad = Radiometry(dtype="uint8", bit_depth=8, nodata=None,
                     band_order=("R", "G", "B", "N")[:bands], colour_space="sRGB",
                     scale=(1.0,) * bands, offset=(0.0,) * bands, codec="deflate")
    return NativeRead(pixels=px, valid=np.ones((64, 64), bool), radiometry=rad,
                      provenance=prov)


def test_the_raster_driver_is_built_with_the_products_four_declared_bands():
    """`split_footprint` folds exactly one band beyond the declared list into
    `valid`, so a 4-band NAIP COG read through CogRaster's default
    ("R","G","B") would have its real N band eaten as a footprint mask and
    still look like a clean 3-band read. The driver must therefore come from
    `raster_for_route`, which threads the registry product's own `bands` in."""
    raster = m.raster_driver()
    assert isinstance(raster, m.CogRaster)
    assert raster.band_order == ("R", "G", "B", "N")


def test_the_raster_driver_refuses_a_registry_that_disagrees_with_the_harness(tmp_path):
    """A registry edit that changes this product's band list must fail loudly
    rather than be reflected into a probe record as if it had been measured."""
    import yaml
    doc = yaml.safe_load(m.DEFAULT_REGISTRY_PATH.read_text())
    naip = next(s for s in doc["sources"] if s["id"] == "us_naip")
    pc = next(p for p in naip["products"] if p["id"] == "naip_pc")
    pc["bands"] = ["R", "G", "B"]
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump(doc))
    with pytest.raises(ValueError, match="bands"):
        m.raster_driver(path)


def test_window_is_centred_on_the_tile_not_on_the_wgs84_aoi():
    """A window derived from the AOI could straddle the quarter-quad edge and
    make check_georeferencing measure boundless fill rather than pixels."""
    t = _tile()
    xmin, ymin, xmax, ymax = m._window_bbox_native(t, half_m=100.0)
    assert (xmin + xmax) / 2 == pytest.approx((t.bbox[0] + t.bbox[2]) / 2)
    assert (ymin + ymax) / 2 == pytest.approx((t.bbox[1] + t.bbox[3]) / 2)
    assert xmax - xmin == pytest.approx(200.0)


def test_the_overview_window_is_snapped_onto_the_overview_pixel_grid():
    """A bbox whose corners fall between pixels is read boundlessly, and the
    full-resolution and overview reads then round it in two different pixel
    grids - so an unsnapped comparison measures registration error, not
    overview fidelity. Measured live on 2026-07-30, the unsnapped comparison
    scored 27.28 dB ("unusable") where the snapped comparison of the very same
    file scored 44.47 dB."""
    ox, oy, step = 248502.0, 4071030.0, 1.2
    requested = (251339.2076, 4067280.7912, 251851.2076, 4067792.7912)
    xmin, ymin, xmax, ymax = m._snap_bbox_to_grid(requested, ox, oy, step)
    assert (xmin - ox) / step == pytest.approx(round((xmin - ox) / step))
    assert (oy - ymax) / step == pytest.approx(round((oy - ymax) / step))
    assert (xmax - xmin) / step == pytest.approx(round((xmax - xmin) / step))
    assert xmax - xmin == pytest.approx(ymax - ymin)
    # never moves the extent by more than half an overview pixel
    assert abs(xmin - requested[0]) <= step
    assert abs((xmax - xmin) - (requested[2] - requested[0])) <= step / 2


def test_reachability_rejects_a_payload_that_is_not_a_tiff():
    class T:
        def get(self, href, *, byte_range=None, timeout=60.0):
            return b"<html>404</html>"
    c = m._reachability_check(T(), "https://naipeuwest.blob.core.windows.net/x.tif")
    assert c.status == "fail" and "TIFF magic" in c.detail


def test_reachability_passes_on_little_endian_tiff_magic():
    class T:
        def get(self, href, *, byte_range=None, timeout=60.0):
            return bytes.fromhex("49492a00") + b"\x00" * 1020
    c = m._reachability_check(T(), "https://naipeuwest.blob.core.windows.net/x.tif")
    assert c.status == "pass" and "49492a00" in c.detail


def test_native_checks_expect_four_bands_and_rgbn_order(monkeypatch):
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native))
    checks, stats = m._native_checks_for_tile(object(), "ca_fresno", _tile())
    by = {c.name: c for c in checks}
    assert by["native_read"].status == "pass"
    assert by["pixel_semantics"].status == "pass"
    assert by["georeferencing"].status == "pass"
    assert stats["codec"] == "deflate"
    assert stats["band_order"] == ["R", "G", "B", "N"]


def test_a_three_band_response_fails_native_read_rather_than_being_relabelled(monkeypatch):
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native, bands=3))
    checks, _ = m._native_checks_for_tile(object(), "ca_fresno", _tile())
    by = {c.name: c for c in checks}
    assert by["native_read"].status == "fail"
    assert "declared 4 bands, decoded 3" in by["native_read"].detail


def test_record_carries_the_attribution_correction_verbatim():
    rec = m.build_record("run_x", [], {})
    note = next(c for c in rec.checks if c.name == "attribution_note")
    assert note.detail == m.ATTRIBUTION_NOTE
    assert "NAIP on AWS" in note.detail          # named as the string NOT used
    assert "USDA Farm Service Agency" in note.detail


def test_record_carries_the_measured_season_skew():
    rec = m.build_record("run_x", [], {})
    note = next(c for c in rec.checks if c.name == "season_skew_note")
    assert note.detail == m.SEASON_SKEW_NOTE
    assert "61%" in note.detail
    assert "525 items" in note.detail


def test_route_probed_is_false_when_a_gating_check_fails():
    checks = [CheckResult(name=n, status="pass") for n in GATING_CHECKS[:-1]]
    checks.append(CheckResult(name=GATING_CHECKS[-1], status="fail"))
    rec = m.build_record("run_x", checks, {})
    assert rec.route_probed is False


def test_route_probed_is_false_for_a_pending_verification_however_good_the_checks():
    checks = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    rec = m.build_record("run_x", checks, {}, verification="pending")
    assert rec.route_probed is False


def test_run_writes_a_record_and_never_calls_the_sas_endpoint(monkeypatch, tmp_path):
    calls: list[str] = []

    class T:
        def __init__(self, host_pin=None):
            self.host_pin = host_pin

        def get(self, href, *, byte_range=None, timeout=60.0):
            calls.append(href)
            return bytes.fromhex("49492a00") + b"\x00" * (8 * 1024 * 1024)

        def gdal_env(self):
            return {}

    monkeypatch.setattr(m, "HttpsTransport", T)
    monkeypatch.setattr(m, "_source_grid", lambda transport, tile: (254088.0, 4070868.0, 0.6))
    monkeypatch.setattr(m.StacDiscovery, "search",
                        lambda self, aoi, *, vintage=None, limit=50: [_tile()])
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native))
    store = ProbeStore(tmp_path)
    rec = m.run(store)
    assert store.latest(m.SOURCE_ID, m.PRODUCT_ID, m.ROUTE_ID) is not None
    assert not any("/api/sas/" in c for c in calls), calls
    assert rec.route_probed is compute_route_probed(rec.checks,
                                                    verification="verified_2026-07-30")
