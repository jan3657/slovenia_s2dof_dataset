"""Offline tests for the Austria measurement harness. Network behaviour is
stubbed; only the measurement logic and its recorded caveats are asserted.

    python -m pytest data/aerial/tests/test_measure_austria.py -v
"""
from __future__ import annotations

import io

import numpy as np
from PIL import Image

from data.aerial.probe.measure_austria import (
    AOIS, FIDELITY_CAVEAT, build_record, measure_cache_behaviour,
)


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
