"""Offline tests for the swisstopo SWISSIMAGE probe harness. Network stubbed.

    python -m pytest data/aerial/tests/test_measure_swisstopo.py -v
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pytest

from data.aerial.probe import measure_swisstopo as m
from data.aerial.probe.checks import CheckResult, GATING_CHECKS
from data.aerial.probe.runner import ProbeStore
from data.aerial.types import NativeRead, Provenance, Radiometry, SourceTile

BOUNDS = (2683000.0, 1247000.0, 2684000.0, 1248000.0)   # the real 1 km item extent

# Shaped exactly like a live item, read 2026-07-30. Properties really are only
# {datetime, created, updated}; the gsd and the CRS live on the assets.
LIVE_ITEM = {
    "id": "swissimage-dop10_2019_2683-1247",
    "bbox": [8.5375049, 47.3684871, 8.5509303, 47.3776072],
    "properties": {"datetime": "2019-01-01T00:00:00Z",
                   "created": "2021-02-17T20:43:36.099742Z",
                   "updated": "2025-01-17T02:01:18.503216Z"},
    "assets": {
        "swissimage-dop10_2019_2683-1247_0.1_2056.tif": {
            "href": "https://data.geo.admin.ch/a/x_0.1_2056.tif",
            "proj:epsg": 2056, "eo:gsd": 0.1},
        "swissimage-dop10_2019_2683-1247_2_2056.tif": {
            "href": "https://data.geo.admin.ch/a/x_2_2056.tif",
            "proj:epsg": 2056, "eo:gsd": 2.0},
    },
}


def _disc():
    from data.aerial.drivers.discovery.stac_items import StacItemsDiscovery
    return StacItemsDiscovery(endpoint=m.ENDPOINT, collection=m.COLLECTION,
                              source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID,
                              asset_gsd_m=m.ASSET_GSD_M)


def _tile():
    return SourceTile(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID,
                      tile_id="swissimage-dop10_2019_2683-1247",
                      bbox=BOUNDS, tile_crs="EPSG:2056", native_gsd_m=0.1,
                      acquired_start=date(2019, 1, 1), acquired_end=date(2019, 12, 31),
                      acquired_precision="year",
                      href="https://data.geo.admin.ch/a/x_0.1_2056.tif")


def _read(bbox, bands=3, codec="jpeg"):
    rng = np.random.default_rng(11)
    px = rng.integers(40, 200, (64, 64, bands), dtype=np.uint8)
    xmin, ymin, xmax, ymax = bbox
    prov = Provenance(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID, route_id="cog",
                      tile_id="t", native_window=(0, 0, 64, 64), level=None,
                      transform=((xmax - xmin) / 64, 0.0, xmin, 0.0, -(ymax - ymin) / 64, ymax),
                      crs="EPSG:2056", source_file_sha256=None, licence_ref="",
                      route_rendered=False, delivered_gsd_m=0.1)
    rad = Radiometry(dtype="uint8", bit_depth=8, nodata=None,
                     band_order=("R", "G", "B", "N")[:bands], colour_space="sRGB",
                     scale=(1.0,) * bands, offset=(0.0,) * bands, codec=codec)
    return NativeRead(pixels=px, valid=np.ones((64, 64), bool), radiometry=rad,
                      provenance=prov)


def test_the_raster_driver_is_built_from_the_registry_with_the_declared_bands():
    """`split_footprint` consumes exactly one band beyond the declared list, so
    a bare `CogRaster()` mislabels by construction. The reader must come from
    `raster_for_route`, which threads the registry product's own `bands` in."""
    raster = m.raster_driver()
    assert isinstance(raster, m.CogRaster)
    assert raster.band_order == ("R", "G", "B")


def test_the_raster_driver_refuses_a_registry_that_disagrees_with_the_harness(tmp_path):
    import yaml
    doc = yaml.safe_load(m.DEFAULT_REGISTRY_PATH.read_text())
    ch = next(s for s in doc["sources"] if s["id"] == "ch_swisstopo")
    prod = next(p for p in ch["products"] if p["id"] == "swissimage_dop10")
    prod["bands"] = ["R", "G", "B", "N"]
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump(doc, allow_unicode=True))
    with pytest.raises(ValueError, match="bands"):
        m.raster_driver(path)


def test_a_live_shaped_item_comes_back_at_year_precision_not_day():
    """THE date rule for this source. Every item's datetime is the year-start
    sentinel YYYY-01-01T00:00:00Z (600/600 sampled). `stac_item_to_tile` runs
    it through the trust layer, which downgrades the whole tile to `year`
    spanning the real calendar year - so nothing downstream can read 1 January
    as a flight day, and the tile can never claim a winter season."""
    tile = _disc()._map_one(LIVE_ITEM)
    assert tile.acquired_precision == "year"
    assert tile.acquired_start == date(2019, 1, 1)
    assert tile.acquired_end == date(2019, 12, 31)


def test_a_year_precision_swisstopo_tile_has_no_season_not_winter():
    """Parent §8 counts seasons; a 1-January sentinel read literally would
    label 41,291 km2 of Swiss summer photography as winter."""
    from data.aerial.acquisition import season_for
    tile = _disc()._map_one(LIVE_ITEM)
    season = season_for(tile.acquired_start, tile.acquired_end,
                        tile.acquired_precision, latitude=46.8)
    assert season == "unknown"


def test_the_asset_is_selected_by_its_own_declared_gsd_not_by_its_key():
    """The same item carries a 2.0 m asset; the key happens to embed the gsd,
    but that is a naming convention, not a contract."""
    tile = _disc()._map_one(LIVE_ITEM)
    assert tile.native_gsd_m == pytest.approx(0.1)
    assert tile.href.endswith("_0.1_2056.tif")
    # proj:epsg is promoted off the asset, so bbox and tile_crs are a
    # self-consistent projected pair rather than degrees labelled as metres.
    assert tile.tile_crs == "EPSG:2056"
    assert tile.bbox[0] > 2_000_000.0


def test_an_item_with_no_matching_gsd_asset_raises_rather_than_guessing():
    item = {**LIVE_ITEM, "assets": {
        "only_2m.tif": {"href": "https://data.geo.admin.ch/a/y.tif", "eo:gsd": 2.0}}}
    with pytest.raises(KeyError, match="eo:gsd"):
        _disc()._map_one(item)


def test_centre_window_is_inside_the_native_bounds():
    xmin, ymin, xmax, ymax = m._centre_window(BOUNDS, half_m=100.0)
    assert BOUNDS[0] < xmin < xmax < BOUNDS[2]
    assert BOUNDS[1] < ymin < ymax < BOUNDS[3]
    assert xmax - xmin == pytest.approx(200.0)


def test_the_overview_window_is_snapped_onto_the_overview_pixel_grid():
    """An unsnapped window is rounded in two different pixel grids by the
    full-resolution and overview reads, so comparing them measures
    registration error rather than overview fidelity (Task 1 measured 27.28 dB
    unsnapped against 44.47 dB snapped on the same file)."""
    ox, oy, step = 2683000.0, 1248000.0, 0.2
    requested = (2683244.07, 1247244.07, 2683756.07, 1247756.07)
    xmin, ymin, xmax, ymax = m._snap_bbox_to_grid(requested, ox, oy, step)
    assert (xmin - ox) / step == pytest.approx(round((xmin - ox) / step))
    assert (oy - ymax) / step == pytest.approx(round((oy - ymax) / step))
    assert (xmax - xmin) / step == pytest.approx(round((xmax - xmin) / step))
    assert xmax - xmin == pytest.approx(ymax - ymin)
    assert abs(xmin - requested[0]) <= step
    assert abs((xmax - xmin) - (requested[2] - requested[0])) <= step / 2


def test_native_checks_pass_on_a_three_band_lv95_read(monkeypatch):
    monkeypatch.setattr(m, "_native_bounds",
                        lambda transport, href: (BOUNDS, "EPSG:2056", [2, 4, 8, 16, 32]))
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native))
    checks, stats = m._native_checks_for_tile(object(), "urban_zurich", _tile())
    by = {c.name: c for c in checks}
    assert by["native_read"].status == "pass"
    assert by["pixel_semantics"].status == "pass"
    assert by["georeferencing"].status == "pass"
    assert stats["crs"] == "EPSG:2056"
    assert stats["overviews"] == [2, 4, 8, 16, 32]


def test_a_two_metre_asset_read_fails_rather_than_being_accepted(monkeypatch):
    """The same item carries a 2.0 m asset. Selecting it by mistake yields a
    coarser grid; the georeferencing check must notice, not wave it through."""
    monkeypatch.setattr(m, "_native_bounds",
                        lambda transport, href: (BOUNDS, "EPSG:2056", [2]))

    def coarse(self, req, *, transport):
        r = _read(req.bbox_native)
        bad = Provenance(**{**r.provenance.__dict__,
                            "transform": (2.0, 0.0, BOUNDS[0] - 5000.0, 0.0, -2.0,
                                          BOUNDS[3] + 5000.0)})
        return NativeRead(pixels=r.pixels, valid=r.valid, radiometry=r.radiometry,
                          provenance=bad)

    monkeypatch.setattr(m.CogRaster, "read_native", coarse)
    checks, _ = m._native_checks_for_tile(object(), "urban_zurich", _tile())
    by = {c.name: c for c in checks}
    assert by["georeferencing"].status == "fail"


def test_a_four_band_response_fails_native_read_rather_than_being_relabelled(monkeypatch):
    monkeypatch.setattr(m, "_native_bounds",
                        lambda transport, href: (BOUNDS, "EPSG:2056", [2]))
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native, bands=4))
    checks, _ = m._native_checks_for_tile(object(), "urban_zurich", _tile())
    by = {c.name: c for c in checks}
    assert by["native_read"].status == "fail"
    assert "declared 3 bands, decoded 4" in by["native_read"].detail


def test_reachability_rejects_a_non_tiff_payload():
    class T:
        def get(self, href, *, byte_range=None, timeout=60.0):
            return b"<html>not a tiff</html>"
    c = m._reachability_check(T(), "https://data.geo.admin.ch/a/x.tif")
    assert c.status == "fail" and "TIFF magic" in c.detail


def test_route_probed_requires_every_gating_check():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}).route_probed is True
    partial = [CheckResult(name=n, status="pass") for n in GATING_CHECKS[:-1]]
    assert m.build_record("r", partial, {}).route_probed is False


def test_pending_verification_can_never_reach_route_probed():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}, verification="pending").route_probed is False


def test_run_writes_a_record_with_no_credential_in_any_request(monkeypatch, tmp_path):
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
    monkeypatch.setattr(m.StacItemsDiscovery, "search",
                        lambda self, aoi, *, vintage=None, limit=50: [_tile()])
    monkeypatch.setattr(m, "_native_bounds",
                        lambda transport, href: (BOUNDS, "EPSG:2056", [2, 4]))
    monkeypatch.setattr(m, "_source_grid",
                        lambda transport, href: (BOUNDS[0], BOUNDS[3], 0.1))
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native))
    rec = m.run(ProbeStore(tmp_path))
    assert rec.route_probed is True
    assert seen and all("key=" not in h and "token=" not in h for h in seen)


def test_record_carries_the_licence_identity_correction_verbatim():
    rec = m.build_record("run_x", [], {})
    note = next(c for c in rec.checks if c.name == "licence_identity_note")
    assert note.detail == m.LICENCE_IDENTITY_NOTE
    assert "metadata artefact" in note.detail
    assert "NOT Creative Commons" in note.detail
    assert note.metrics["stac_license_field"] == "proprietary"


def test_record_states_that_the_date_is_a_year_start_sentinel():
    rec = m.build_record("run_x", [], {"datetime_by_aoi": {"urban_zurich": "2019-01-01"}})
    note = next(c for c in rec.checks if c.name == "acquisition_precision_note")
    assert note.detail == m.DATE_SENTINEL_NOTE
    assert "cannot fill parent §8 season quota cells" in note.detail
    assert note.metrics["urban_zurich"] == "2019-01-01"


def test_the_date_note_does_not_claim_day_precision_survives_the_trust_layer():
    """Guards the correction: an earlier draft of this note asserted that
    stac_item_to_tile reports the sentinel at `day` precision. It does not -
    trust_date downgrades it to `year` - and a probe record must not carry a
    statement its own code contradicts."""
    assert "year" in m.DATE_SENTINEL_NOTE
    assert "trust" in m.DATE_SENTINEL_NOTE.lower()
    tile = _disc()._map_one(LIVE_ITEM)
    assert tile.acquired_precision == "year"


def test_record_states_what_the_catalogue_survey_actually_found():
    rec = m.build_record("run_x", [], {})
    note = next(c for c in rec.checks if c.name == "catalogue_survey_note")
    assert note.detail == m.CATALOGUE_SURVEY_NOTE
    assert "502 collections" in note.detail
    # The survey found THREE aerial collections and a 0.25 among
    # spezialbefliegungen's declared gsds; the note must say so rather than
    # repeat the plan's "no 0.25 m asset anywhere" claim.
    assert "spezialbefliegungen" in note.detail
    assert "national" in note.detail.lower()
