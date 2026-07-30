"""Offline tests for the Niedersachsen DOP20 probe harness. Network stubbed.

    python -m pytest data/aerial/tests/test_measure_niedersachsen.py -v
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pytest

from data.aerial.probe import measure_niedersachsen as m
from data.aerial.probe.checks import CheckResult, GATING_CHECKS
from data.aerial.probe.runner import ProbeStore
from data.aerial.types import NativeRead, Provenance, Radiometry, SourceTile

BOUNDS = (550000.0, 5802000.0, 552000.0, 5804000.0)   # the real 2 km item extent


def _tile():
    return SourceTile(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID,
                      tile_id="dop20rgbi_32_550_5802_2_ni_2025-03-06",
                      bbox=(9.7343351, 52.3658067, 9.7640159, 52.3839721),
                      tile_crs="EPSG:4326", native_gsd_m=0.2,
                      acquired_start=date(2025, 3, 6), acquired_end=date(2025, 3, 6),
                      acquired_precision="day",
                      href="https://dop20-rgb.example/x.tif")


def _read(bbox, bands=3, codec="jpeg"):
    rng = np.random.default_rng(3)
    px = rng.integers(40, 200, (64, 64, bands), dtype=np.uint8)
    xmin, ymin, xmax, ymax = bbox
    prov = Provenance(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID, route_id="cog",
                      tile_id="t", native_window=(0, 0, 64, 64), level=None,
                      transform=((xmax - xmin) / 64, 0.0, xmin, 0.0, -(ymax - ymin) / 64, ymax),
                      crs="EPSG:25832", source_file_sha256=None, licence_ref="",
                      route_rendered=False, delivered_gsd_m=0.2)
    rad = Radiometry(dtype="uint8", bit_depth=8, nodata=None,
                     band_order=("R", "G", "B", "N")[:bands], colour_space="sRGB",
                     scale=(1.0,) * bands, offset=(0.0,) * bands, codec=codec)
    return NativeRead(pixels=px, valid=np.ones((64, 64), bool), radiometry=rad,
                      provenance=prov)


def test_the_raster_driver_is_built_from_the_registry_with_the_declared_bands():
    """`split_footprint` consumes exactly one band beyond the declared list, so
    a driver constructed as a bare `CogRaster()` mislabels by construction. The
    reader must come from `raster_for_route`, which threads the registry
    product's own `bands` in."""
    raster = m.raster_driver()
    assert isinstance(raster, m.CogRaster)
    assert raster.band_order == ("R", "G", "B")


def test_the_raster_driver_refuses_a_registry_that_disagrees_with_the_harness(tmp_path):
    """A registry edit diverging from what this harness measured must fail
    loudly rather than be reflected into a probe record as measurement."""
    import yaml
    doc = yaml.safe_load(m.DEFAULT_REGISTRY_PATH.read_text())
    ni = next(s for s in doc["sources"] if s["id"] == "de_niedersachsen")
    prod = next(p for p in ni["products"] if p["id"] == "dop20")
    prod["bands"] = ["R", "G", "B", "N"]
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump(doc, allow_unicode=True))
    with pytest.raises(ValueError, match="bands"):
        m.raster_driver(path)


def test_centre_window_is_inside_the_native_bounds():
    xmin, ymin, xmax, ymax = m._centre_window(BOUNDS, half_m=100.0)
    assert BOUNDS[0] < xmin < xmax < BOUNDS[2]
    assert BOUNDS[1] < ymin < ymax < BOUNDS[3]
    assert xmax - xmin == pytest.approx(200.0)


def test_the_overview_window_is_snapped_onto_the_overview_pixel_grid():
    """An unsnapped comparison window makes the full-resolution and overview
    reads round the same bbox in two different pixel grids, so what gets
    measured is registration error, not overview fidelity. Task 1 measured
    27.28 dB unsnapped against 44.47 dB snapped on the same NAIP file; this
    source is JPEG at 0.2 m and has the same trap."""
    ox, oy, step = 550000.0, 5804000.0, 0.4
    requested = (550744.13, 5802744.13, 551256.13, 5803256.13)
    xmin, ymin, xmax, ymax = m._snap_bbox_to_grid(requested, ox, oy, step)
    assert (xmin - ox) / step == pytest.approx(round((xmin - ox) / step))
    assert (oy - ymax) / step == pytest.approx(round((oy - ymax) / step))
    assert (xmax - xmin) / step == pytest.approx(round((xmax - xmin) / step))
    assert xmax - xmin == pytest.approx(ymax - ymin)
    assert abs(xmin - requested[0]) <= step
    assert abs((xmax - xmin) - (requested[2] - requested[0])) <= step / 2


def test_a_live_shaped_item_promotes_bodenpixelgroesse_to_a_02_m_day_tile():
    """The service states the ground pixel size only as `bodenpixelgroesse`,
    in CENTIMETRES, sometimes as the string "20". Promotion is a relabel plus
    a declared unit scale, never a default. The datetime here is real
    (2025-03-06, repeated by the item id) so precision stays `day`."""
    from data.aerial.drivers.discovery.stac_items import StacItemsDiscovery
    item = {
        "id": "dop20rgbi_32_550_5802_2_ni_2025-03-06",
        "bbox": [9.7343351, 52.3658067, 9.7640159, 52.3839721],
        "properties": {"datetime": "2025-03-06T00:00:00Z", "bodenpixelgroesse": "20"},
        "assets": {m.ASSET_KEY: {"href": "https://dop20-rgb.example/x.tif"}},
    }
    disc = StacItemsDiscovery(endpoint=m.ENDPOINT, collection=m.COLLECTION,
                              source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID,
                              asset_key=m.ASSET_KEY, gsd_property=m.GSD_PROPERTY,
                              gsd_property_scale=m.GSD_PROPERTY_SCALE)
    tile = disc._map_one(item)
    assert tile.native_gsd_m == pytest.approx(0.2)
    assert tile.acquired_precision == "day"
    assert tile.acquired_start == date(2025, 3, 6)
    # No proj:epsg is declared anywhere on the item, so bbox and tile_crs stay
    # a self-consistent WGS84 pair rather than degrees mislabelled as metres.
    assert tile.tile_crs == "EPSG:4326"


def test_an_item_without_the_declared_property_raises_rather_than_defaulting():
    from data.aerial.drivers.discovery.stac_items import StacItemsDiscovery
    item = {"id": "x", "bbox": [9.0, 52.0, 9.1, 52.1],
            "properties": {"datetime": "2025-03-06T00:00:00Z"},
            "assets": {m.ASSET_KEY: {"href": "https://dop20-rgb.example/x.tif"}}}
    disc = StacItemsDiscovery(endpoint=m.ENDPOINT, collection=m.COLLECTION,
                              source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID,
                              asset_key=m.ASSET_KEY, gsd_property=m.GSD_PROPERTY,
                              gsd_property_scale=m.GSD_PROPERTY_SCALE)
    with pytest.raises(KeyError, match="bodenpixelgroesse"):
        disc._map_one(item)


def test_native_checks_use_the_rasters_own_bounds_not_the_wgs84_tile_bbox(monkeypatch):
    """The tile bbox is in degrees (no proj:epsg on the item), so a window
    derived from it would be nonsense in EPSG:25832."""
    monkeypatch.setattr(m, "_native_bounds",
                        lambda transport, href: (BOUNDS, "EPSG:25832", [2, 4, 8]))
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native))
    checks, stats = m._native_checks_for_tile(object(), "urban_hannover", _tile())
    by = {c.name: c for c in checks}
    assert by["native_read"].status == "pass"
    assert by["pixel_semantics"].status == "pass"
    assert by["georeferencing"].status == "pass"
    assert BOUNDS[0] < stats["window"][0] < BOUNDS[2]
    assert stats["crs"] == "EPSG:25832"
    assert stats["band_order"] == ["R", "G", "B"]


def test_a_four_band_response_fails_native_read_rather_than_being_relabelled(monkeypatch):
    """dop20_rgbi exists on the same item; fetching it by mistake must fail
    loudly, not silently ship a NIR band parent §13 excludes."""
    monkeypatch.setattr(m, "_native_bounds",
                        lambda transport, href: (BOUNDS, "EPSG:25832", [2]))
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native, bands=4))
    checks, _ = m._native_checks_for_tile(object(), "urban_hannover", _tile())
    by = {c.name: c for c in checks}
    assert by["native_read"].status == "fail"
    assert "declared 3 bands, decoded 4" in by["native_read"].detail


def test_reachability_rejects_a_non_tiff_payload():
    class T:
        def get(self, href, *, byte_range=None, timeout=60.0):
            return b"<Error>NoSuchKey</Error>"
    c = m._reachability_check(T(), "https://dop20-rgb.example/x.tif")
    assert c.status == "fail" and "TIFF magic" in c.detail


def test_record_carries_the_gsd_promotion_and_lossy_source_notes_verbatim():
    rec = m.build_record("run_x", [], {})
    names = {c.name: c for c in rec.checks}
    assert names["gsd_promotion_note"].detail == m.GSD_PROMOTION_NOTE
    assert "bodenpixelgroesse" in m.GSD_PROMOTION_NOTE
    assert "CENTIMETRES" in m.GSD_PROMOTION_NOTE
    assert names["lossy_source_note"].detail == m.LOSSY_SOURCE_NOTE
    assert "compress=jpeg" in m.LOSSY_SOURCE_NOTE


def test_route_probed_requires_every_gating_check():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}).route_probed is True
    partial = [CheckResult(name=n, status="pass") for n in GATING_CHECKS[:-1]]
    assert m.build_record("r", partial, {}).route_probed is False


def test_pending_verification_can_never_reach_route_probed():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}, verification="pending").route_probed is False


def test_run_writes_a_record_with_no_credential_in_any_request(monkeypatch, tmp_path):
    seen: list[dict] = []

    class T:
        def __init__(self, host_pin=None):
            self.host_pin = host_pin

        def get(self, href, *, byte_range=None, timeout=60.0):
            seen.append({"href": href, "range": byte_range})
            return bytes.fromhex("49492a00") + b"\x00" * (1024 * 1024)

        def gdal_env(self):
            return {}

        def open_path(self, href):
            return href

    monkeypatch.setattr(m, "HttpsTransport", T)
    monkeypatch.setattr(m.StacItemsDiscovery, "search",
                        lambda self, aoi, *, vintage=None, limit=50: [_tile()])
    monkeypatch.setattr(m, "_native_bounds",
                        lambda transport, href: (BOUNDS, "EPSG:25832", [2, 4]))
    monkeypatch.setattr(m, "_source_grid",
                        lambda transport, href: (BOUNDS[0], BOUNDS[3], 0.2))
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native))
    rec = m.run(ProbeStore(tmp_path))
    assert rec.route_probed is True
    assert seen and all("key=" not in s["href"] and "token=" not in s["href"] for s in seen)
