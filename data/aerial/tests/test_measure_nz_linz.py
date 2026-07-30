"""Offline tests for the NZ LINZ nz-imagery probe harness. Network stubbed.

    python -m pytest data/aerial/tests/test_measure_nz_linz.py -v
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pytest

from data.aerial.acquisition import season_for
from data.aerial.probe import measure_nz_linz as m
from data.aerial.probe.checks import CheckResult, GATING_CHECKS
from data.aerial.probe.runner import ProbeStore
from data.aerial.types import NativeRead, Provenance, Radiometry, SourceTile

# The real EPSG:2193 extent of CB08_5000_0107, read live 2026-07-30.
BOUNDS = (1194400.0, 5042400.0, 1196800.0, 5046000.0)


def _tile():
    return SourceTile(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID,
                      tile_id="CB08_5000_0107",
                      bbox=(167.8843001, -44.6584171, 167.917278, -44.6247872),
                      tile_crs="EPSG:4326", native_gsd_m=0.25,
                      acquired_start=date(2023, 1, 6), acquired_end=date(2024, 4, 13),
                      acquired_precision="range",
                      href=("https://nz-imagery.s3-ap-southeast-2.amazonaws.com/southland/"
                            "southland_2023_0.25m/rgb/2193/CB08_5000_0107.tiff"))


def _read(bbox, bands=3, alpha_hole=False):
    """A read as `CogRaster` actually returns it for this product: the file's
    fourth band is alpha, `split_footprint` folds it into `valid` and drops it
    from `pixels`, so the pixels that come back are three colour bands."""
    rng = np.random.default_rng(5)
    px = rng.integers(40, 200, (64, 64, bands), dtype=np.uint8)
    valid = np.ones((64, 64), bool)
    if alpha_hole:
        valid[:8, :8] = False
    xmin, ymin, xmax, ymax = bbox
    prov = Provenance(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID, route_id="cog",
                      tile_id="t", native_window=(0, 0, 64, 64), level=None,
                      transform=((xmax - xmin) / 64, 0.0, xmin, 0.0, -(ymax - ymin) / 64, ymax),
                      crs="EPSG:2193", source_file_sha256=None, licence_ref="",
                      route_rendered=False, delivered_gsd_m=0.25)
    rad = Radiometry(dtype="uint8", bit_depth=8, nodata=None,
                     band_order=("R", "G", "B", "N")[:bands], colour_space="sRGB",
                     scale=(1.0,) * bands, offset=(0.0,) * bands, codec="webp")
    return NativeRead(pixels=px, valid=valid, radiometry=rad, provenance=prov)


def test_the_raster_driver_is_built_through_the_sanctioned_factory_as_rgb():
    """`raster_for_route` threads the PRODUCT's declared bands in. Reading this
    product through a driver built any other way would either eat the alpha
    band as a colour band or eat a colour band as a footprint mask."""
    raster = m.raster_driver()
    assert raster.name == m.RASTER_DRIVER
    assert raster.band_order == m.BANDS == ("R", "G", "B")


def test_the_window_is_snapped_to_the_pixel_grid_and_stays_inside_the_tile():
    for aoi, box in m.AOIS.items():
        win = m._aoi_window(BOUNDS, box, "EPSG:2193")
        assert BOUNDS[0] <= win[0] < win[2] <= BOUNDS[2], aoi
        assert BOUNDS[1] <= win[1] < win[3] <= BOUNDS[3], aoi
        for edge, origin in ((win[0], BOUNDS[0]), (win[3], BOUNDS[3])):
            steps = (edge - origin) / m.NATIVE_GSD_M
            assert abs(steps - round(steps)) < 1e-9, (aoi, edge)
        assert win[2] - win[0] == pytest.approx(2 * m.WINDOW_HALF_M)


def test_a_flying_season_range_yields_season_unknown_and_is_not_guessed():
    """Both probed collections span more than one austral season, so the only
    honest label is "unknown" - a range is never rounded into a season."""
    tile = _tile()
    assert season_for(tile.acquired_start, tile.acquired_end, tile.acquired_precision,
                      latitude=-44.64) == "unknown"
    # canterbury_2025_0.25m: 63 days, but Feb and Apr are different austral seasons.
    assert season_for(date(2025, 2, 4), date(2025, 4, 8), "range",
                      latitude=-42.04) == "unknown"


def test_the_season_check_records_unknown_for_every_aoi_without_inventing_one():
    check = m._season_check({"fiordland_cb08": _tile()})
    assert check.status == "skip"
    assert check.metrics["season_by_aoi"] == {"fiordland_cb08": "unknown"}
    assert check.detail == m.SEASON_UNKNOWN_NOTE


def test_licensor_check_fails_when_a_selected_collection_names_none():
    c = m._licensor_check({"https://x/southland/collection.json": []})
    assert c.status == "fail"
    assert "declare no providers[roles=licensor]" in c.detail


def test_licensor_check_fails_when_nothing_was_selected():
    c = m._licensor_check({})
    assert c.status == "fail" and "no collection was selected" in c.detail


def test_licensor_check_passes_and_reports_every_distinct_licensor():
    c = m._licensor_check({"https://x/southland/collection.json": ["Environment Southland"],
                           "https://x/canterbury/collection.json": ["Environment Canterbury"]})
    assert c.status == "pass"
    assert c.metrics["distinct_licensors"] == ["Environment Canterbury",
                                               "Environment Southland"]
    assert "LINZ" in c.detail          # names what must NOT be used


def test_reachability_says_an_unsigned_206_also_disproves_requester_pays():
    class T:
        def get(self, href, *, byte_range=None, timeout=60.0):
            return bytes.fromhex("49492a00") + b"\x00" * 1020
    c = m._reachability_check(T(), _tile().href)
    assert c.status == "pass" and "not requester-pays" in c.detail


def test_alpha_hole_reaches_the_valid_mask_rather_than_becoming_black_pixels(monkeypatch):
    monkeypatch.setattr(m, "_native_bounds",
                        lambda transport, href: (BOUNDS, "EPSG:2193", [2, 4, 8]))
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native,
                                                              alpha_hole=True))
    _, stats = m._native_checks_for_tile(object(), "fiordland_cb08", _tile())
    assert stats["valid_fraction"] == pytest.approx(1 - 64 / 4096)


def test_native_checks_expect_three_bands_because_band_four_is_alpha_not_a_colour(monkeypatch):
    """The file carries four bands; `split_footprint` returns three. A read
    that still handed back four would mean the alpha channel had been taken
    for a colour (or NIR) band, and that must fail loudly."""
    monkeypatch.setattr(m, "_native_bounds",
                        lambda transport, href: (BOUNDS, "EPSG:2193", [2]))
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native, bands=4))
    checks, _ = m._native_checks_for_tile(object(), "fiordland_cb08", _tile())
    by = {c.name: c for c in checks}
    assert by["native_read"].status == "fail"
    assert "declared 3 bands, decoded 4" in by["native_read"].detail


def test_record_carries_the_licensor_range_alpha_and_season_notes_verbatim():
    rec = m.build_record("run_x", [], {})
    names = {c.name: c for c in rec.checks}
    assert names["licensor_note"].detail == m.LICENSOR_NOTE
    assert "not LINZ alone" in m.LICENSOR_NOTE
    assert names["acquisition_precision_note"].detail == m.RANGE_PRECISION_NOTE
    assert "precision: range" in m.RANGE_PRECISION_NOTE
    assert names["alpha_band_note"].detail == m.ALPHA_BAND_NOTE
    assert "not NIR" in m.ALPHA_BAND_NOTE


def test_metadata_completeness_failing_does_not_block_route_probed():
    """It is not a gating check, and its failure is the honest record of a
    range-precision date - not something to paper over."""
    checks = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    checks.append(CheckResult(name="metadata_completeness", status="fail",
                              detail=m.RANGE_PRECISION_NOTE))
    assert m.build_record("r", checks, {}).route_probed is True


def test_pending_verification_can_never_reach_route_probed():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}, verification="pending").route_probed is False


def test_run_writes_a_record_and_signs_nothing(monkeypatch, tmp_path):
    seen: list[str] = []

    class T:
        def __init__(self, host_pin=None):
            self.host_pin = host_pin

        def get(self, href, *, byte_range=None, timeout=60.0):
            seen.append(href)
            return bytes.fromhex("49492a00") + b"\x00" * (1024 * 1024)

        def gdal_env(self):
            return {}

        def open_path(self, href):
            return href

    monkeypatch.setattr(m, "HttpsTransport", T)
    monkeypatch.setattr(m.StacStaticDiscovery, "search",
                        lambda self, aoi, *, vintage=None, limit=50: [_tile()])
    monkeypatch.setattr(
        m.StacStaticDiscovery, "selected_collections",
        lambda self, aoi: [("https://x/southland/collection.json",
                            {"providers": [{"name": "Environment Southland",
                                            "roles": ["licensor"]}]})])
    monkeypatch.setattr(m, "_native_bounds",
                        lambda transport, href: (BOUNDS, "EPSG:2193", [2, 4]))
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native))
    rec = m.run(ProbeStore(tmp_path))
    assert rec.route_probed is True
    assert seen and all("X-Amz-Signature" not in h and "AWSAccessKeyId" not in h
                        for h in seen)
    lic = next(c for c in rec.checks if c.name == "licensor_resolved")
    assert lic.status == "pass"


def test_run_bounds_the_walk_and_records_what_it_did_not_examine(monkeypatch, tmp_path):
    """A bounded walk that does not say what it dropped reads as complete
    coverage when it is not, so the driver's own walk stats go in the record."""
    stats = {"children_total": 2, "examined": 2, "matched": 1,
             "cap_reached": False, "unexamined": 0}

    def fake_selected(self, aoi):
        self.last_walk_stats = dict(stats)
        return [("https://x/southland/collection.json",
                 {"providers": [{"name": "Environment Southland", "roles": ["licensor"]}]})]

    class T:
        def __init__(self, host_pin=None):
            self.host_pin = host_pin

        def get(self, href, *, byte_range=None, timeout=60.0):
            return bytes.fromhex("49492a00") + b"\x00" * (1024 * 1024)

        def gdal_env(self):
            return {}

        def open_path(self, href):
            return href

    monkeypatch.setattr(m, "HttpsTransport", T)
    monkeypatch.setattr(m.StacStaticDiscovery, "search",
                        lambda self, aoi, *, vintage=None, limit=50: [_tile()])
    monkeypatch.setattr(m.StacStaticDiscovery, "selected_collections", fake_selected)
    monkeypatch.setattr(m, "_native_bounds",
                        lambda transport, href: (BOUNDS, "EPSG:2193", [2, 4]))
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native))
    rec = m.run(ProbeStore(tmp_path))
    disc = next(c for c in rec.checks if c.name == "discovery")
    assert disc.metrics["walk_stats_by_aoi"]["fiordland_cb08"] == stats
