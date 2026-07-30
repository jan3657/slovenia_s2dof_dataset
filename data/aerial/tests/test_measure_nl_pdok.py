"""Offline tests for the PDOK Luchtfoto probe harness. Network stubbed.

    python -m pytest data/aerial/tests/test_measure_nl_pdok.py -v
"""
from __future__ import annotations

import io

import numpy as np
import pytest
from PIL import Image

from data.aerial.probe import measure_nl_pdok as m
from data.aerial.probe.checks import CheckResult, GATING_CHECKS
from data.aerial.probe.runner import ProbeStore
from data.aerial.types import NativeRead, Provenance, Radiometry

CAPS = ('<?xml version="1.0" encoding="UTF-8"?>'
        '<Capabilities xmlns="http://www.opengis.net/wmts/1.0" '
        'xmlns:ows="http://www.opengis.net/ows/1.1" version="1.0.0">'
        '<Contents>'
        '<Layer><ows:Identifier>2024_ortho25</ows:Identifier>'
        '<Format>image/jpeg</Format>'
        '<TileMatrixSetLink><TileMatrixSet>EPSG:28992</TileMatrixSet></TileMatrixSetLink>'
        '<TileMatrixSetLink><TileMatrixSet>EPSG:3857</TileMatrixSet></TileMatrixSetLink>'
        '<ResourceURL format="image/jpeg" resourceType="tile" '
        'template="https://service.pdok.nl/hwh/luchtfotorgb/wmts/v1_0/2024_ortho25/'
        '{TileMatrixSet}/{TileMatrix}/{TileCol}/{TileRow}.jpeg"/></Layer>'
        '<TileMatrixSet><ows:Identifier>EPSG:28992</ows:Identifier>'
        '<ows:SupportedCRS>EPSG:28992</ows:SupportedCRS>'
        '<TileMatrix><ows:Identifier>13</ows:Identifier>'
        '<ScaleDenominator>1500.0</ScaleDenominator>'
        '<TopLeftCorner>-285401.92 903401.92</TopLeftCorner>'
        '<TileWidth>256</TileWidth><TileHeight>256</TileHeight>'
        '<MatrixWidth>8192</MatrixWidth><MatrixHeight>8192</MatrixHeight>'
        '</TileMatrix></TileMatrixSet>'
        '</Contents></Capabilities>').encode()


def _jpeg(value=None):
    arr = (np.random.default_rng(7).integers(40, 200, (256, 256, 3), dtype=np.uint8)
           if value is None else np.full((256, 256, 3), value, np.uint8))
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="JPEG", quality=95)
    return buf.getvalue()


class Transport:
    def __init__(self, host_pin=None, tile=None):
        self.host_pin = host_pin
        self.tile = tile if tile is not None else _jpeg()
        self.seen: list[str] = []

    def get(self, href, *, byte_range=None, timeout=60.0):
        self.seen.append(href)
        return CAPS if "GetCapabilities" in href or "request=GetCapabilities" in href \
            else self.tile


def _read(aoi="urban_amsterdam", crs=m.TMS_ID, res=None, fill=None):
    """A stub read whose geometry is the one the real driver would produce for
    `aoi`, so georeferencing passes unless a test deliberately breaks it."""
    res = res if res is not None else m.RD_MATRIX.resolution
    xmin, _, _, ymax = m._expected_read_bbox(m._tile_bbox_rd(*m._tile_indices(aoi)))
    n = 2 * m.RD_MATRIX.tile_size      # the grid-line bbox resolves to 2x2 tiles
    px = (np.random.default_rng(5).integers(40, 200, (n, n, 3), dtype=np.uint8)
          if fill is None else np.full((n, n, 3), fill, np.uint8))
    prov = Provenance(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID, route_id="wmts_z13",
                      tile_id="t", native_window=(0, 0, n, n), level=13,
                      transform=(res, 0.0, xmin, 0.0, -res, ymax), crs=crs,
                      source_file_sha256=None, licence_ref=m.LICENCE_REF,
                      route_rendered=True, delivered_gsd_m=m.DELIVERED_GSD_M)
    rad = Radiometry(dtype="uint8", bit_depth=8, nodata=None, band_order=("R", "G", "B"),
                     colour_space="sRGB", scale=(1.0,) * 3, offset=(0.0,) * 3, codec="jpeg")
    return NativeRead(pixels=px, valid=np.ones((n, n), bool), radiometry=rad,
                      provenance=prov)


def test_the_route_pins_a_dated_vintage_not_the_moving_actueel_alias():
    assert m.LAYER == "2024_ortho25"
    assert "Actueel" not in m.LAYER
    assert m.TEMPLATE.startswith(
        "https://service.pdok.nl/hwh/luchtfotorgb/wmts/v1_0/2024_ortho25/")


def test_the_route_uses_the_native_rd_matrix_at_a_level_that_never_upsamples():
    assert m.TMS_ID == "EPSG:28992"
    assert m.RD_MATRIX.crs == "EPSG:28992"
    assert m.RD_MATRIX.resolution == pytest.approx(0.42)
    assert m.DELIVERED_GSD_M >= m.NATIVE_GSD_M      # 0.42 from a 0.25 m source
    # level 14 would be 0.21 m, finer than native - the trap this avoids
    assert m.RD_MATRIX.resolution / 2 < m.NATIVE_GSD_M


def test_tile_indices_match_the_hand_computed_rd_grid():
    """Amsterdam (122096.8, 486744.9) at level 13: col 3789, row 3875 - the
    indices that returned a real 16,067-byte JPEG from the live service."""
    assert m._tile_indices("urban_amsterdam") == (3789, 3875)


def test_tile_bbox_is_the_tiles_own_footprint():
    col, row = m._tile_indices("urban_amsterdam")
    xmin, ymin, xmax, ymax = m._tile_bbox_rd(col, row)
    x, y = m.AOIS["urban_amsterdam"]
    assert xmin <= x <= xmax and ymin <= y <= ymax
    span = m.RD_MATRIX.tile_size * m.RD_MATRIX.resolution
    assert xmax - xmin == pytest.approx(span)


def test_expected_read_bbox_absorbs_the_grid_line_overfetch():
    """A bbox whose edges land exactly on grid lines resolves outward to an
    extra row and column - documented behaviour of tile_range_for_matrix.
    Georeferencing must be checked against what the driver will return, not
    against what was asked for, or it would report a phantom displacement."""
    col, row = m._tile_indices("urban_amsterdam")
    requested = m._tile_bbox_rd(col, row)
    expected = m._expected_read_bbox(requested)
    span = m.RD_MATRIX.tile_size * m.RD_MATRIX.resolution
    assert expected[0] == pytest.approx(requested[0])
    assert expected[3] == pytest.approx(requested[3])
    assert expected[2] - expected[0] == pytest.approx(2 * span)
    assert expected[3] - expected[1] == pytest.approx(2 * span)


def test_aois_span_four_provinces():
    """Design §7.2 caps any administrative region at 20% of the block target."""
    assert len(m.AOIS) >= 4


def test_matrix_read_from_live_capabilities_matches_the_harness_constants():
    live = m._matrix_from_live_capabilities(CAPS)
    assert live.crs == m.RD_MATRIX.crs
    assert live.origin_x == pytest.approx(m.RD_MATRIX.origin_x)
    assert live.origin_y == pytest.approx(m.RD_MATRIX.origin_y)
    assert live.resolution == pytest.approx(m.RD_MATRIX.resolution)
    assert live.tile_size == m.RD_MATRIX.tile_size


def test_a_drifted_live_matrix_fails_tile_matrix_agreement(monkeypatch, tmp_path):
    drifted = CAPS.replace(b"<ScaleDenominator>1500.0</ScaleDenominator>",
                           b"<ScaleDenominator>3000.0</ScaleDenominator>")

    class T(Transport):
        def get(self, href, *, byte_range=None, timeout=60.0):
            self.seen.append(href)
            return drifted if "GetCapabilities" in href else self.tile

    monkeypatch.setattr(m, "HttpsTransport", lambda host_pin=None: T(host_pin))
    monkeypatch.setattr(m, "_fetch_read",
                        lambda transport, aoi: (_read(aoi),
                                                m._tile_bbox_rd(*m._tile_indices(aoi))))
    rec = m.run(ProbeStore(tmp_path))
    by = {c.name: c for c in rec.checks}
    assert by["tile_matrix_agreement"].status == "fail"
    assert "DISAGREES" in by["tile_matrix_agreement"].detail


class _CapsOnly:
    """Transport that answers every request with one capabilities document."""

    def __init__(self, caps):
        self.caps = caps

    def get(self, href, *, byte_range=None, timeout=60.0):
        return self.caps


def test_discovery_fails_when_the_layer_does_not_link_the_native_matrix():
    """A silent fall back to EPSG:3857 would reproject an already-rendered
    mosaic a second time and stamp every crop with the wrong CRS."""
    mercator_only = CAPS.replace(
        b"<TileMatrixSetLink><TileMatrixSet>EPSG:28992</TileMatrixSet></TileMatrixSetLink>",
        b"")
    check, _ = m._discovery_check(_CapsOnly(mercator_only))
    assert check.status == "fail"
    assert "Web-Mercator-only route is a fidelity loss" in check.detail


def test_a_blank_tile_fails_the_GATING_pixel_semantics_check(monkeypatch):
    monkeypatch.setattr(m, "_fetch_read",
                        lambda transport, aoi: (_read(aoi, fill=255),
                                                m._tile_bbox_rd(*m._tile_indices(aoi))))
    checks, _ = m._native_checks_for_aoi(object(), "urban_amsterdam")
    by = {c.name: c for c in checks}
    assert by["pixel_semantics"].status == "fail"
    assert "pixel_semantics" in GATING_CHECKS
    assert "effectively blank" in by["pixel_semantics"].detail


def test_a_web_mercator_provenance_fails_georeferencing(monkeypatch):
    """The exact bug the driver change prevents: EPSG:28992 tiles stamped
    EPSG:3857."""
    monkeypatch.setattr(m, "_fetch_read",
                        lambda transport, aoi: (_read(aoi, crs="EPSG:3857"),
                                                m._tile_bbox_rd(*m._tile_indices(aoi))))
    checks, _ = m._native_checks_for_aoi(object(), "urban_amsterdam")
    by = {c.name: c for c in checks}
    assert by["georeferencing"].status == "fail"
    assert "DOES NOT MATCH" in by["georeferencing"].detail


def test_record_carries_the_three_measured_notes_verbatim():
    rec = m.build_record("run_x", [], {})
    names = {c.name: c for c in rec.checks}
    assert names["native_matrix_note"].detail == m.NATIVE_MATRIX_NOTE
    assert "seven tile matrix sets" in m.NATIVE_MATRIX_NOTE
    assert names["no_upsample_level_note"].detail == m.NO_UPSAMPLE_LEVEL_NOTE
    assert "level 14 is 0.21 m" in m.NO_UPSAMPLE_LEVEL_NOTE
    assert names["vintage_pinning_note"].detail == m.VINTAGE_PINNING_NOTE
    assert "Actueel is a moving alias" in m.VINTAGE_PINNING_NOTE


def test_route_probed_requires_every_gating_check():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}).route_probed is True
    partial = [CheckResult(name=n, status="pass") for n in GATING_CHECKS[:-1]]
    assert m.build_record("r", partial, {}).route_probed is False


def test_pending_verification_can_never_reach_route_probed():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}, verification="pending").route_probed is False


def test_run_writes_a_record_over_the_real_driver_with_no_credential(monkeypatch, tmp_path):
    """No _fetch_read stub here: the real WmtsTileRaster decodes the stubbed
    JPEG, so this exercises the matrix path end to end."""
    t = Transport()
    monkeypatch.setattr(m, "HttpsTransport", lambda host_pin=None: t)
    rec = m.run(ProbeStore(tmp_path))
    assert rec.route_probed is True
    by = {c.name: c for c in rec.checks}
    assert by["tile_matrix_agreement"].status == "pass"
    assert by["no_upsample"].status == "pass"
    tile_urls = [h for h in t.seen if h.endswith(".jpeg")]
    assert tile_urls
    assert all("EPSG:28992/13/" in h for h in tile_urls)
    for href in t.seen:
        low = href.lower()
        assert "key=" not in low and "token=" not in low and "apikey" not in low
