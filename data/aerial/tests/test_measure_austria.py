"""Offline tests for the Austria measurement harness. Network behaviour is
stubbed; only the measurement logic and its recorded caveats are asserted.

    python -m pytest data/aerial/tests/test_measure_austria.py -v
"""
from __future__ import annotations

import io

import numpy as np
import pytest
import requests
from PIL import Image

from data.aerial.probe.checks import GATING_CHECKS
from data.aerial.probe.measure_austria import (
    AOIS,
    FIDELITY_CAVEAT,
    _classify_psnr,
    _fidelity_check,
    _tile_ground_km2,
    build_record,
    compare_levels,
    measure_cache_behaviour,
    run,
)
from data.aerial.probe.runner import ProbeStore, compute_route_probed


class _StableTransport:
    def __init__(self, jitter=False):
        self.jitter = jitter
        self.calls = 0

    def get(self, href, *, byte_range=None, timeout=60.0):
        self.calls += 1
        val = 128 + (self.calls if self.jitter else 0)
        buf = io.BytesIO()
        Image.fromarray(np.full((256, 256, 3), val, np.uint8)).save(buf, format="PNG")
        return buf.getvalue()

    def open_path(self, href):
        return href


def test_aois_include_urban_rural_and_alpine():
    assert set(AOIS) == {"urban_vienna", "rural_burgenland", "alpine_innsbruck"}


def test_cache_behaviour_reports_identical_bytes_for_a_stable_endpoint():
    out = measure_cache_behaviour(_StableTransport(), "https://x/1.jpeg", n=3)
    assert out["identical_bytes"] is True
    assert out["distinct_hashes"] == 1
    assert len(out["elapsed_s"]) == 3


def test_cache_behaviour_detects_a_varying_endpoint():
    out = measure_cache_behaviour(_StableTransport(jitter=True), "https://x/1.jpeg", n=3)
    assert out["identical_bytes"] is False
    assert out["distinct_hashes"] == 3


def test_record_never_sets_route_quality():
    """Global constraint: measurement here does not promote the route."""
    rec = build_record(run_id="run_x", checks=[], measurements={})
    payload = {c.name: c for c in rec.checks}
    assert "route_quality" not in payload
    assert rec.route_id == "wmts_z19"


def test_record_is_not_route_probed_while_registry_says_pending():
    rec = build_record(run_id="run_x", checks=[], measurements={}, verification="pending")
    assert rec.route_probed is False


def test_record_carries_the_fidelity_caveat_verbatim():
    """The comparison is z19-vs-z17, both rendered from the same source; it
    cannot establish fidelity against the original imagery."""
    rec = build_record(run_id="run_x", checks=[],
                       measurements={"psnr_z19_vs_z17_db": 38.0})
    caveat = next(c for c in rec.checks if c.name == "fidelity_caveat")
    assert caveat.detail == FIDELITY_CAVEAT
    assert caveat.status == "skip"


def test_caveat_is_present_even_when_no_measurements_were_taken():
    rec = build_record(run_id="run_x", checks=[], measurements={})
    assert any(c.name == "fidelity_caveat" for c in rec.checks)


# --- Fix round 1 (review findings) ------------------------------------------
#
# Everything below was added in response to Task 16's review: both Criticals
# lived in code the brief's 7 tests never exercised (compare_levels, run,
# _fidelity_check), so this section adds offline coverage for all of it.
# Every fixture here is a monkeypatched HttpsTransport or a synthetic dict -
# none of this touches the network.

_WMTS_CAPS_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<Capabilities xmlns="http://www.opengis.net/wmts/1.0"
             xmlns:ows="http://www.opengis.net/ows/1.1">
  <Contents>
    <TileMatrixSet>
      <ows:Identifier>google3857</ows:Identifier>
      <TileMatrix><ows:Identifier>0</ows:Identifier></TileMatrix>
      <TileMatrix><ows:Identifier>1</ows:Identifier></TileMatrix>
    </TileMatrixSet>
  </Contents>
</Capabilities>"""


def _level_from_url(href: str) -> str:
    parts = href.split("/")
    return parts[parts.index("google3857") + 1]


class _FakeTransport:
    """Stands in for HttpsTransport: WMTS capabilities XML for the discovery
    endpoint, a textured (not flat) PNG for tile URLs - a flat constant
    image would make check_pixel_semantics/check_radiometry correctly fail
    on this fixture, which is a fixture defect, not a thing under test.
    Deterministic per href (seeded from its hash), so repeated fetches of
    the SAME href - as measure_cache_behaviour does - still produce
    byte-identical PNGs; different hrefs (different tiles/levels) differ.
    Monkeypatched onto `measure_austria.HttpsTransport`, so every internal
    `HttpsTransport(...)` construction - including the ones inside
    `compare_levels` and `OgcCapsDiscovery` - resolves to this class."""

    def __init__(self, host_pin=None):
        self.host_pin = host_pin

    def get(self, href, *, byte_range=None, timeout=60.0):
        if "WMTSCapabilities" in href:
            return _WMTS_CAPS_XML
        base = {"17": 90, "19": 120, "20": 150}.get(_level_from_url(href), 110)
        rng = np.random.default_rng(abs(hash(href)) % (2 ** 32))
        noise = rng.integers(-15, 15, (256, 256, 3), dtype=np.int16)
        img = np.clip(base + noise, 0, 255).astype(np.uint8)
        buf = io.BytesIO()
        Image.fromarray(img).save(buf, format="PNG")
        return buf.getvalue()

    def open_path(self, href):
        return href


class _FailingTransport:
    """A transport whose every GET raises a real requests exception - stands
    in for a genuine network failure (404, timeout, ...)."""

    def __init__(self, host_pin=None):
        self.host_pin = host_pin

    def get(self, href, *, byte_range=None, timeout=60.0):
        raise requests.exceptions.HTTPError(f"404 Client Error: Not Found for url: {href}")

    def open_path(self, href):
        return href


# --- compare_levels ----------------------------------------------------------

def test_compare_levels_reports_ok_true_with_finite_metrics_on_success(monkeypatch):
    monkeypatch.setattr("data.aerial.probe.measure_austria.HttpsTransport", _FakeTransport)
    out = compare_levels(19, 17, "urban_vienna")
    assert out["ok"] is True
    assert "error" not in out
    assert isinstance(out["psnr_db"], float)
    assert -1.0 - 1e-9 <= out["ssim"] <= 1.0 + 1e-9


def test_compare_levels_reports_ok_false_with_transport_error_kind_on_http_failure(monkeypatch):
    monkeypatch.setattr("data.aerial.probe.measure_austria.HttpsTransport", _FailingTransport)
    out = compare_levels(20, 19, "alpine_innsbruck")
    assert out["ok"] is False
    assert out["error_kind"] == "transport"
    # No metric keys at all for a failed comparison - unavailability must
    # never be misread as a (bad) measured score.
    assert "psnr_db" not in out
    assert "ssim" not in out


def test_compare_levels_reports_ok_false_with_harness_error_kind_on_a_bug(monkeypatch):
    """A degenerate target grid (not a network problem) must be filed under
    a different error_kind than a genuine transport failure."""
    monkeypatch.setattr("data.aerial.probe.measure_austria.HttpsTransport", _FakeTransport)
    out = compare_levels(19, 17, "urban_vienna", target_gsd_m=1e7)
    assert out["ok"] is False
    assert out["error_kind"] == "harness"


# --- _classify_psnr / _fidelity_check (Critical 2) ---------------------------

def test_classify_psnr_boundaries():
    assert _classify_psnr(45.0) == ("safe", "pass")
    assert _classify_psnr(44.99) == ("lossy", "pass")
    assert _classify_psnr(30.0) == ("lossy", "pass")
    assert _classify_psnr(29.99) == ("unusable", "fail")


def test_fidelity_check_fails_when_the_worst_aoi_is_unusable():
    """Regression for Critical 2: a mean PSNR that clears the lossy floor
    only by averaging away one bad AOI must not report status pass. These
    are the actual figures from the live run that triggered the finding."""
    by_aoi = {
        "urban_vienna": {"ok": True, "psnr_db": 32.97, "ssim": 0.988},
        "rural_burgenland": {"ok": True, "psnr_db": 33.68, "ssim": 0.993},
        "alpine_innsbruck": {"ok": True, "psnr_db": 23.91, "ssim": 0.932},
    }
    c = _fidelity_check("fidelity_z19_vs_z17", by_aoi)
    assert c.status == "fail"
    assert c.metrics["classification"] == "unusable"
    assert c.metrics["per_aoi_classification"]["alpine_innsbruck"] == "unusable"


def test_fidelity_check_passes_safe_when_every_aoi_clears_the_safe_floor():
    by_aoi = {"a": {"ok": True, "psnr_db": 46.0, "ssim": 0.999},
             "b": {"ok": True, "psnr_db": 50.0, "ssim": 0.999}}
    c = _fidelity_check("x", by_aoi)
    assert c.status == "pass"
    assert c.metrics["classification"] == "safe"


def test_fidelity_check_passes_lossy_when_worst_aoi_is_lossy_not_unusable():
    by_aoi = {"a": {"ok": True, "psnr_db": 46.0, "ssim": 0.999},
             "b": {"ok": True, "psnr_db": 31.0, "ssim": 0.9}}
    c = _fidelity_check("x", by_aoi)
    assert c.status == "pass"
    assert c.metrics["classification"] == "lossy"


def test_fidelity_check_fails_with_no_successful_comparisons():
    c = _fidelity_check("x", {"a": {"ok": False, "error": "boom"}})
    assert c.status == "fail"
    assert "no successful comparison" in c.detail


# --- _tile_ground_km2 (Critical 1) -------------------------------------------

def test_tile_ground_km2_is_cos_lat_corrected_not_the_raw_projected_span():
    """Regression for Critical 1: the raw EPSG:3857 span overstates ground
    area away from the equator; the corrected figure must be smaller, and
    must match webmercator_ground_res's own cos(lat) scaling exactly."""
    from data.aerial.drivers.raster.wmts_tile import EARTH_CIRCUMFERENCE, webmercator_ground_res

    naive_km2 = (EARTH_CIRCUMFERENCE / 2 ** 19) ** 2 / 1e6
    corrected = _tile_ground_km2(48.2082, 19)
    expected = (webmercator_ground_res(48.2082, 19) * 256) ** 2 / 1e6

    assert corrected < naive_km2
    assert corrected == pytest.approx(expected, rel=1e-9)


# --- run() end-to-end, fully offline (Important 6, 7) ------------------------

def test_run_produces_a_record_with_every_gating_check_present(monkeypatch, tmp_path):
    """Regression for Important 6: previously reachability/discovery/
    georeferencing were absent, so no record from this harness could ever
    satisfy compute_route_probed even once verified."""
    monkeypatch.setattr("data.aerial.probe.measure_austria.HttpsTransport", _FakeTransport)
    record = run(ProbeStore(tmp_path))

    names = {c.name for c in record.checks}
    for gating in GATING_CHECKS:
        assert gating in names, f"missing gating check {gating!r}"
    assert record.route_probed is False  # verification stays "pending", always
    assert compute_route_probed(record.checks, verification="verified_2026-07-29") is True


def test_run_records_the_watermark_verdict_as_void(monkeypatch, tmp_path):
    """Regression for Important 3/4: the verdict a skimming or programmatic
    reader sees first (watermark_by_level.detail) must say VOID and must not
    be citable in either direction - not the earlier, softer "may reflect
    terrain" wording."""
    monkeypatch.setattr("data.aerial.probe.measure_austria.HttpsTransport", _FakeTransport)
    record = run(ProbeStore(tmp_path))

    wm = next(c for c in record.checks if c.name == "watermark_by_level")
    assert wm.detail.startswith("VOID")
    assert "MUST NOT be cited" in wm.detail

    note = next(c for c in record.checks if c.name == "watermark_provisional_note")
    assert note.detail.startswith("VOID")


def test_run_records_design_doc_claim_status(monkeypatch, tmp_path):
    """Regression for Important 5: the unmet purpose (replacing design
    §5.7's circular citation) must be recorded durably in the record
    itself, not only in a task report."""
    monkeypatch.setattr("data.aerial.probe.measure_austria.HttpsTransport", _FakeTransport)
    record = run(ProbeStore(tmp_path))
    claim = next(c for c in record.checks if c.name == "design_doc_claim_status")
    assert "did NOT" in claim.detail


def test_run_fidelity_checks_carry_a_classification_metric(monkeypatch, tmp_path):
    monkeypatch.setattr("data.aerial.probe.measure_austria.HttpsTransport", _FakeTransport)
    record = run(ProbeStore(tmp_path))
    for name in ("fidelity_z19_vs_z17", "fidelity_z19_vs_z20"):
        c = next(cc for cc in record.checks if cc.name == name)
        assert "classification" in c.metrics


def test_run_throughput_detail_flags_cache_warm_and_disclaims_ingest_rate(monkeypatch, tmp_path):
    """Regression for Critical 1's `detail` requirement: a reader must be
    told this is a refetched single tile, not an ingest-rate measurement."""
    monkeypatch.setattr("data.aerial.probe.measure_austria.HttpsTransport", _FakeTransport)
    record = run(ProbeStore(tmp_path))
    tp = next(c for c in record.checks if c.name == "throughput")
    assert "cache-warm" in tp.detail
    assert "NOT a multi-tile ingest rate" in tp.detail


def test_run_never_sets_route_quality_and_stays_pending(monkeypatch, tmp_path):
    monkeypatch.setattr("data.aerial.probe.measure_austria.HttpsTransport", _FakeTransport)
    record = run(ProbeStore(tmp_path))
    payload = {c.name: c for c in record.checks}
    assert "route_quality" not in payload
    promo = payload["promotion_decision"]
    assert "route_quality remains unset" in promo.detail
