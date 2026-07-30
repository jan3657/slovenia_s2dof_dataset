"""Single-crop ingest: read -> 1 m -> PNG -> re-fetch record.

Rasters are real GeoTIFFs written into tmp_path and read through CogRaster
with a stub transport, so nothing touches the network.

    python -m pytest data/aerial/tests/test_corpus_fetch.py -v
"""
from __future__ import annotations

import dataclasses
import threading
from datetime import date

import numpy as np
import pytest
import rasterio
from PIL import Image
from rasterio.transform import from_origin

from data.aerial.corpus.fetch import (
    CROP_PX, TARGET_GSD_M, IngestRecord, crop_png_path, fetch_crop, load_records,
    load_rgb, load_valid_mask, read_ingest_record, rgb_from, valid_mask_path,
)
from data.aerial.corpus.plan_pool import PoolEntry
from data.aerial.drivers.raster.cog import CogRaster
from data.aerial.sources.schema import (
    RIGHTS, AccessRoute, Licence, Product, Registry, Source,
)
from data.aerial.types import SourceTile

CRS = "EPSG:3794"
BBOX = (460_800.0, 100_352.0, 461_824.0, 101_376.0)   # crop cell ix=450, iy=98
CROP_ID = "dof050__epsg3794__450_98"


class _LocalTransport:
    """open_path returns a local file; CogRaster does the rest."""
    name = "local"

    def __init__(self):
        self.calls = 0

    def open_path(self, href):
        self.calls += 1
        return href

    def get(self, href, *, byte_range=None, timeout=60.0):
        raise AssertionError("fetch must not use byte-range GET for a COG route")


def _write_tif(path, array, *, gsd=0.5, nodata=None, dtype="uint8", origin=None):
    """A real GeoTIFF. `origin` is the (x, ymax) top-left ground corner; it
    defaults to BBOX's, and the pool tests pass their own so each sheet is
    georeferenced over the cell its entry actually asks for."""
    h, w, c = array.shape
    ox, oy = (BBOX[0], BBOX[3]) if origin is None else origin
    with rasterio.open(path, "w", driver="GTiff", height=h, width=w, count=c,
                       dtype=dtype, crs=CRS, nodata=nodata,
                       transform=from_origin(ox, oy, gsd, gsd)) as dst:
        for b in range(c):
            dst.write(array[:, :, b], b + 1)
    return str(path)


def _checkerboard(n=2048, bands=3):
    a = np.zeros((n, n, bands), np.uint8)
    a[0::2, 0::2, :] = 100
    a[1::2, 1::2, :] = 100
    return a


def _entry(href, *, tile_id="t000", declared_bands=("R", "G", "B"), native_gsd_m=0.5,
           delivered_gsd_m=0.5, block="si_neighbours"):
    tile = SourceTile(source_id="si_dof", product_id="dof050", tile_id=tile_id,
                      bbox=BBOX, tile_crs=CRS, native_gsd_m=native_gsd_m,
                      acquired_start=date(2023, 5, 4), acquired_end=date(2023, 5, 4),
                      acquired_precision="day", href=href)
    return PoolEntry(
        crop_id=CROP_ID, source_id="si_dof", product_id="dof050", route_id="gurs_cog",
        tile_id=tile_id, block=block, provider="GURS",
        survey_id="dof050:SI-osrednjeslovenska:2023",
        admin_region="SI-osrednjeslovenska", crs=CRS, bbox=BBOX,
        centroid_lonlat=(14.5, 46.05),
        spatial_cell_id="epsg3794_10000_46_10", split_block_id="epsg3794_20000_23_5",
        native_gsd_m=native_gsd_m, delivered_gsd_m=delivered_gsd_m,
        acquired_start=date(2023, 5, 4), acquired_end=date(2023, 5, 4),
        acquired_precision="day", licence_ref="si_gurs_ccby40@2026-07-29",
        route_rendered=False, geometry="ortho", declared_bands=declared_bands,
        href=href, tile=tile)


def _wms_registry():
    rights = {n: {"decision": "allow", "evidence": ["ev"], "reviewed_on": "2026-07-29"}
              for n in RIGHTS}
    rights["redistribute_model_outputs"] = {"decision": "unknown"}
    rights["redistribute_weights"] = {"decision": "unknown"}
    lic = Licence(id="lic", instrument="Test Licence", spdx=None,
                  snapshot_id="lic@2026-07-29", source_url="https://x",
                  text_sha256="a" * 64,
                  attribution={"required": True, "string": "(c) Test"}, rights=rights)
    route = AccessRoute(id="gurs_wms", rendered=True,
                        verification="verified_2026-07-29", delivered_gsd_m=0.5,
                        discovery={"driver": "ogc_wms_caps", "endpoint": "https://x"},
                        transport={"driver": "https", "auth": "none"},
                        raster={"driver": "wms_getmap"})
    prod = Product(id="dof050", geometry="ortho", native_gsd_m={"min": 0.5, "max": 0.5},
                   bands=["R", "G", "B", "N"], bit_depth=8,
                   compression={"codec": "jpeg", "quality": 90, "lossy": True},
                   licence="lic@2026-07-29",
                   acquisition={"level": "tile", "precision": "day",
                                "provenance": "ttn5_formula"},
                   training_suitability={"rating": "preferred", "reasons": ["x"]},
                   access_routes=[route])
    return Registry(licences={"lic": lic},
                    sources=[Source(id="si_dof", name="GURS", block="si_neighbours",
                                    countries=["SI"], products=[prod])])


def test_png_path_is_scoped_by_block_and_split_block():
    e = _entry("x")
    assert crop_png_path(e) == (
        "crops/si_neighbours/epsg3794_20000_23_5/dof050__epsg3794__450_98.png")


def test_rgb_from_selects_the_declared_channels():
    px = np.zeros((2, 2, 4), np.uint8)
    px[..., 0], px[..., 1], px[..., 2], px[..., 3] = 1, 2, 3, 4
    out = rgb_from(px, ("R", "G", "B", "N"))
    assert out.shape == (2, 2, 3)
    assert (out[..., 0] == 1).all() and (out[..., 2] == 3).all()


def test_fetch_writes_a_1024_square_png_at_one_metre(tmp_path):
    href = _write_tif(tmp_path / "src.tif", _checkerboard())
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=tmp_path / "corpus")
    assert out.status == "written", out.reason
    png = tmp_path / "corpus" / out.record.png_path
    with Image.open(png) as im:
        assert im.size == (CROP_PX, CROP_PX)
        assert im.mode == "RGB"
        assert im.format == "PNG"
    assert out.record.valid_fraction == 1.0


def test_fetch_area_averages_rather_than_subsampling(tmp_path):
    """0.5 m checkerboard of 0 and 100 must become a flat 50 at 1.0 m. A
    nearest-neighbour resample would give 0 or 100 (parent §4)."""
    href = _write_tif(tmp_path / "src.tif", _checkerboard())
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=tmp_path / "corpus")
    arr = np.asarray(Image.open(tmp_path / "corpus" / out.record.png_path))
    assert abs(int(arr[512, 512, 0]) - 50) <= 1
    assert arr.std() < 2.0


def test_fetch_records_the_full_refetch_record(tmp_path):
    href = _write_tif(tmp_path / "src.tif", _checkerboard())
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=tmp_path / "corpus")
    p = out.record.provenance
    assert p.source_id == "si_dof" and p.product_id == "dof050"
    assert p.route_id == "gurs_cog" and p.tile_id == "t000"
    assert p.licence_ref == "si_gurs_ccby40@2026-07-29"
    assert p.route_rendered is False
    assert p.crs == CRS
    assert len(p.native_window) == 4 and len(p.transform) == 6
    assert p.delivered_gsd_m == 0.5


def test_fetch_records_both_identity_hashes(tmp_path):
    href = _write_tif(tmp_path / "src.tif", _checkerboard())
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=tmp_path / "corpus")
    assert len(out.record.canonical_crop_hash) == 64
    assert len(out.record.geo_identity) == 64


def test_a_crop_below_the_valid_fraction_minimum_is_rejected_with_a_reason(tmp_path):
    a = _checkerboard()
    a[:1500, :, :] = 0                    # 73% of the frame is nodata
    href = _write_tif(tmp_path / "src.tif", a, nodata=0)
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=tmp_path / "corpus")
    assert out.status == "rejected"
    assert out.reason == "valid_fraction_below_minimum"
    assert out.record is None


def test_a_rejected_crop_is_never_padded_onto_disk(tmp_path):
    a = _checkerboard()
    a[:1500, :, :] = 0
    href = _write_tif(tmp_path / "src.tif", a, nodata=0)
    root = tmp_path / "corpus"
    fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
               out_root=root)
    assert not (root / crop_png_path(_entry(href))).exists()
    reject = (root / crop_png_path(_entry(href))).with_name(
        f"{CROP_ID}.reject.json")
    assert reject.exists()


def test_a_footprint_band_drives_valid_and_is_not_read_as_nir(tmp_path):
    a = np.zeros((2048, 2048, 4), np.uint8)
    a[..., :3] = 100
    a[..., 3] = 255
    a[:256, :, 3] = 0                     # 12.5% off-footprint
    href = _write_tif(tmp_path / "src.tif", a)
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=tmp_path / "corpus")
    assert out.status == "written", out.reason
    assert 0.85 < out.record.valid_fraction < 0.90


def test_a_non_eight_bit_product_is_rejected_not_rescaled(tmp_path):
    """Parent §5 forbids dataset-level radiometric harmonisation; silently
    rescaling 16-bit into 8-bit would be exactly that."""
    a = (np.ones((2048, 2048, 3), np.uint16) * 1000)
    href = _write_tif(tmp_path / "src16.tif", a, dtype="uint16")
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=tmp_path / "corpus")
    assert out.status == "rejected" and out.reason == "unsupported_bit_depth"


def test_fetch_is_resumable_and_does_not_re_read(tmp_path):
    href = _write_tif(tmp_path / "src.tif", _checkerboard())
    t = _LocalTransport()
    root = tmp_path / "corpus"
    first = fetch_crop(_entry(href), raster=CogRaster(), transport=t, out_root=root)
    calls_after_first = t.calls
    second = fetch_crop(_entry(href), raster=CogRaster(), transport=t, out_root=root)
    assert first.status == "written" and second.status == "skipped"
    assert t.calls == calls_after_first
    assert second.record == first.record


def test_a_rejection_is_also_resumable(tmp_path):
    a = _checkerboard()
    a[:1500, :, :] = 0
    href = _write_tif(tmp_path / "src.tif", a, nodata=0)
    t = _LocalTransport()
    root = tmp_path / "corpus"
    fetch_crop(_entry(href), raster=CogRaster(), transport=t, out_root=root)
    calls = t.calls
    again = fetch_crop(_entry(href), raster=CogRaster(), transport=t, out_root=root)
    assert again.status == "skipped" and again.reason == "valid_fraction_below_minimum"
    assert t.calls == calls


def test_the_sidecar_round_trips(tmp_path):
    href = _write_tif(tmp_path / "src.tif", _checkerboard())
    root = tmp_path / "corpus"
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=root)
    sidecar = (root / out.record.png_path).with_suffix(".json")
    assert read_ingest_record(sidecar) == out.record
    assert load_records(root) == (out.record,)


def test_ingest_record_becomes_a_candidate_once_qc_and_dedup_have_run(tmp_path):
    href = _write_tif(tmp_path / "src.tif", _checkerboard())
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=tmp_path / "corpus")
    c = out.record.to_candidate(qc_status="pass", qc_reasons=(), quality_score=0.7,
                                dedup_group="g", dedup_survivor=True)
    assert c.crop_id == CROP_ID and c.qc_status == "pass"
    assert c.provenance == out.record.provenance
    assert c.bbox == BBOX and c.crs == CRS


def test_a_driver_failure_is_recorded_not_raised(tmp_path):
    class _Boom:
        name = "boom"

        def read_native(self, req, *, transport):
            raise OSError("connection reset")

    out = fetch_crop(_entry("nowhere.tif"), raster=_Boom(),
                     transport=_LocalTransport(), out_root=tmp_path / "corpus")
    assert out.status == "rejected" and out.reason == "read_failed"
    assert "connection reset" in out.detail


def test_a_fully_valid_crop_writes_no_mask_sidecar(tmp_path):
    href = _write_tif(tmp_path / "src.tif", _checkerboard())
    root = tmp_path / "corpus"
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=root)
    assert not (root / valid_mask_path(out.record)).exists()
    assert load_valid_mask(root, out.record).all()


def test_a_partly_covered_crop_round_trips_its_valid_mask(tmp_path):
    """QC's missing-pixel and source-border checks need the mask, and an RGB
    PNG cannot carry it."""
    a = np.zeros((2048, 2048, 4), np.uint8)
    a[..., :3] = 100
    a[..., 3] = 255
    a[:256, :, 3] = 0
    href = _write_tif(tmp_path / "src.tif", a)
    root = tmp_path / "corpus"
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=root)
    mask = load_valid_mask(root, out.record)
    assert mask.shape == (CROP_PX, CROP_PX)
    assert not mask[:120, :].any()
    assert mask[200:, :].all()
    assert abs(float(mask.mean()) - out.record.valid_fraction) < 1e-6


def test_load_rgb_returns_the_written_pixels(tmp_path):
    href = _write_tif(tmp_path / "src.tif", _checkerboard())
    root = tmp_path / "corpus"
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=root)
    arr = load_rgb(root, out.record)
    assert arr.shape == (CROP_PX, CROP_PX, 3) and arr.dtype == np.uint8


def test_target_grid_constants_are_the_operating_point():
    assert TARGET_GSD_M == 1.0 and CROP_PX == 1024


# ── the pool driver ───────────────────────────────────────────────────────────
from data.aerial.corpus.fetch import (  # noqa: E402
    DEFAULT_WORKERS, FetchReport, fetch_pool, registry_driver_factory,
)


def _cell_tifs(tmp_path, n, array_fn=_checkerboard, **kw):
    """`n` sheets, sheet i georeferenced over crop cell 450+i.

    Each entry in `_entries_for` sits on its own lattice cell, so its sheet
    must be georeferenced there too - a sheet written at BBOX would answer a
    read for cell 451 with boundless padding and an all-invalid mask, and the
    crop would be (correctly) rejected rather than written.
    """
    return [_write_tif(tmp_path / f"s{i}.tif", array_fn(),
                       origin=(BBOX[0] + i * 1024.0, BBOX[3]), **kw)
            for i in range(n)]


def _entries_for(hrefs):
    """One entry per href, each on its own lattice cell so ids differ."""
    out = []
    for i, href in enumerate(hrefs):
        e = _entry(href, tile_id=f"t{i:03d}")
        bbox = (BBOX[0] + i * 1024.0, BBOX[1], BBOX[2] + i * 1024.0, BBOX[3])
        out.append(dataclasses.replace(
            e, crop_id=f"dof050__epsg3794__{450 + i}_98", bbox=bbox,
            tile=dataclasses.replace(e.tile, bbox=bbox)))
    return out


def test_default_worker_count_is_the_measured_knee():
    assert DEFAULT_WORKERS == 8


def test_fetch_pool_writes_every_crop_and_reports_counts(tmp_path):
    entries = _entries_for(_cell_tifs(tmp_path, 3))
    report = fetch_pool(entries,
                        driver_for=lambda e: (CogRaster(), _LocalTransport()),
                        out_root=tmp_path / "corpus", workers=2)
    assert isinstance(report, FetchReport)
    assert report.written == 3 and report.rejected == 0 and report.skipped == 0
    assert len(report.records) == 3


def test_fetch_pool_is_resumable(tmp_path):
    entries = _entries_for(_cell_tifs(tmp_path, 2))
    root = tmp_path / "corpus"
    kw = dict(driver_for=lambda e: (CogRaster(), _LocalTransport()),
              out_root=root, workers=2)
    first = fetch_pool(entries, **kw)
    second = fetch_pool(entries, **kw)
    assert first.written == 2 and second.written == 0 and second.skipped == 2
    assert len(second.records) == 2


def test_fetch_pool_counts_every_rejection_by_reason(tmp_path):
    good = _write_tif(tmp_path / "good.tif", _checkerboard())
    holed = _checkerboard()
    holed[:1500, :, :] = 0
    bad = _write_tif(tmp_path / "bad.tif", holed, nodata=0,
                     origin=(BBOX[0] + 1024.0, BBOX[3]))
    entries = _entries_for([good, bad])
    report = fetch_pool(entries,
                        driver_for=lambda e: (CogRaster(), _LocalTransport()),
                        out_root=tmp_path / "corpus", workers=2)
    assert report.written == 1 and report.rejected == 1
    assert report.rejections["valid_fraction_below_minimum"] == 1


def test_fetch_pool_returns_outcomes_in_crop_id_order(tmp_path):
    entries = _entries_for(_cell_tifs(tmp_path, 3))
    report = fetch_pool(entries,
                        driver_for=lambda e: (CogRaster(), _LocalTransport()),
                        out_root=tmp_path / "corpus", workers=4)
    ids = [o.crop_id for o in report.outcomes]
    assert ids == sorted(ids)


def test_registry_driver_factory_builds_the_routes_declared_drivers():
    from data.aerial.drivers.raster.wms_getmap import WmsGetMapRaster
    from data.aerial.drivers.transport.https import HttpsTransport

    reg = _wms_registry()
    factory = registry_driver_factory(reg)
    entry = dataclasses.replace(_entry("x"), route_id="gurs_wms")
    raster, transport = factory(entry)
    assert isinstance(raster, WmsGetMapRaster)
    assert isinstance(transport, HttpsTransport)


def test_registry_driver_factory_threads_the_products_declared_bands():
    """Built through `registry.raster_for_route`, never `get_driver` directly:
    `split_footprint` consumes exactly one band beyond the declared list, so a
    driver built with the default ("R","G","B") would eat this product's real
    N band as a footprint mask."""
    factory = registry_driver_factory(_wms_registry())
    raster, _ = factory(dataclasses.replace(_entry("x"), route_id="gurs_wms"))
    assert raster.band_order == ("R", "G", "B", "N")


def test_registry_driver_factory_refuses_an_unknown_route():
    reg = _wms_registry()
    factory = registry_driver_factory(reg)
    entry = dataclasses.replace(_entry("x"), route_id="not_a_route")
    with pytest.raises(KeyError, match="not_a_route"):
        factory(entry)


# ── whole-file tiles are read once per tile, not once per crop ────────────────
from data.aerial.corpus.tile_cache import NativeReadCache  # noqa: E402


class _CountingWholeFileRaster:
    """Stands in for GeoTiffFileRaster: ignores the requested window and
    returns the WHOLE tile every time, counting each download."""
    name = "geotiff"

    def __init__(self):
        self.reads = 0

    def read_native(self, req, *, transport):
        self.reads += 1
        whole = dataclasses.replace(req, bbox_native=req.tile.bbox)
        return CogRaster().read_native(whole, transport=transport)


class _CountingCog(CogRaster):
    name = "cog"

    def __init__(self):
        super().__init__()
        self.reads = 0

    def read_native(self, req, *, transport):
        self.reads += 1
        return super().read_native(req, transport=transport)


def _four_crops_over_one_tile(tif_href):
    """Four crop cells inside one 4096x1024 m tile."""
    tile_bbox = (BBOX[0], BBOX[1], BBOX[0] + 4 * 1024.0, BBOX[3])
    base = _entry(tif_href)
    tile = dataclasses.replace(base.tile, bbox=tile_bbox)
    out = []
    for i in range(4):
        bbox = (BBOX[0] + i * 1024.0, BBOX[1], BBOX[0] + (i + 1) * 1024.0, BBOX[3])
        out.append(dataclasses.replace(
            base, crop_id=f"dof050__epsg3794__{450 + i}_98", bbox=bbox, tile=tile))
    return out


def _wide_tif(path):
    """One 4096 x 1024 m sheet at 0.5 m: 8192 x 2048 native pixels."""
    a = np.zeros((2048, 8192, 3), np.uint8)
    a[0::2, 0::2, :] = 100
    a[1::2, 1::2, :] = 100
    return _write_tif(path, a, gsd=0.5)


def test_four_crops_over_one_whole_file_tile_cause_exactly_one_fetch(tmp_path):
    href = _wide_tif(tmp_path / "sheet.tif")
    raster = _CountingWholeFileRaster()
    report = fetch_pool(_four_crops_over_one_tile(href),
                        driver_for=lambda e: (raster, _LocalTransport()),
                        out_root=tmp_path / "corpus", workers=4)
    assert report.written == 4, report.rejections
    assert raster.reads == 1


def test_a_range_read_route_is_not_routed_through_the_whole_file_cache(tmp_path):
    """cog already fetches only the window; forcing a whole-sheet read on it
    would make transfer worse, not better."""
    href = _wide_tif(tmp_path / "sheet.tif")
    raster = _CountingCog()
    report = fetch_pool(_four_crops_over_one_tile(href),
                        driver_for=lambda e: (raster, _LocalTransport()),
                        out_root=tmp_path / "corpus", workers=4)
    assert report.written == 4, report.rejections
    assert raster.reads == 4


def test_fetch_pool_reports_cache_statistics(tmp_path):
    href = _wide_tif(tmp_path / "sheet.tif")
    raster = _CountingWholeFileRaster()
    report = fetch_pool(_four_crops_over_one_tile(href),
                        driver_for=lambda e: (raster, _LocalTransport()),
                        out_root=tmp_path / "corpus", workers=2)
    assert report.cache_stats.misses == 1
    assert report.cache_stats.hits == 3
    assert report.cache_stats.bytes_held == 0      # discarded after the group


def test_a_shared_cache_survives_between_calls(tmp_path):
    href = _wide_tif(tmp_path / "sheet.tif")
    raster = _CountingWholeFileRaster()
    cache = NativeReadCache()
    entries = _four_crops_over_one_tile(href)
    fetch_pool(entries[:2], driver_for=lambda e: (raster, _LocalTransport()),
               out_root=tmp_path / "corpus", workers=1, tile_cache=cache,
               discard_after_group=False)
    fetch_pool(entries[2:], driver_for=lambda e: (raster, _LocalTransport()),
               out_root=tmp_path / "corpus", workers=1, tile_cache=cache,
               discard_after_group=False)
    assert raster.reads == 1


def test_a_crop_outside_its_tile_is_rejected_with_a_reason(tmp_path):
    href = _wide_tif(tmp_path / "sheet.tif")
    raster = _CountingWholeFileRaster()
    stray = dataclasses.replace(
        _four_crops_over_one_tile(href)[0],
        crop_id="dof050__epsg3794__900_98",
        bbox=(921_600.0, 100_352.0, 922_624.0, 101_376.0))
    report = fetch_pool([stray], driver_for=lambda e: (raster, _LocalTransport()),
                        out_root=tmp_path / "corpus", workers=1)
    assert report.rejected == 1
    assert report.rejections["tile_window_error"] == 1


def test_the_crops_of_one_tile_are_dispatched_as_one_work_item(tmp_path):
    """Grouping, not cache luck, is what guarantees one fetch per tile: every
    crop of a tile must be cut inside a single work item, so a cold cache and
    N workers still cost one read."""
    href = _wide_tif(tmp_path / "sheet.tif")
    raster = _CountingWholeFileRaster()
    entries = _four_crops_over_one_tile(href)
    threads = set()

    def driver_for(entry):
        threads.add(threading.current_thread().name)
        return raster, _LocalTransport()

    report = fetch_pool(entries, driver_for=driver_for,
                        out_root=tmp_path / "corpus", workers=4)
    assert report.written == 4, report.rejections
    # one driver pair built for the whole group, on one thread
    assert len(threads) == 1


def test_two_tiles_are_fetched_once_each(tmp_path):
    """The guarantee is per tile, not per pool: distinct tiles still pay for
    their own read."""
    a = _write_tif(tmp_path / "a.tif", _checkerboard())
    b = _write_tif(tmp_path / "b.tif", _checkerboard(),
                   origin=(BBOX[0] + 1024.0, BBOX[3]))
    entries = _entries_for([a, b])
    raster = _CountingWholeFileRaster()
    report = fetch_pool(entries, driver_for=lambda e: (raster, _LocalTransport()),
                        out_root=tmp_path / "corpus", workers=2)
    assert report.written == 2, report.rejections
    assert raster.reads == 2


def test_a_whole_file_crop_records_the_window_it_was_cut_from(tmp_path):
    """The re-fetch record must describe the CROP's pixels, not the sheet's -
    otherwise a re-fetch of crop 3 would return crop 0."""
    href = _wide_tif(tmp_path / "sheet.tif")
    raster = _CountingWholeFileRaster()
    report = fetch_pool(_four_crops_over_one_tile(href),
                        driver_for=lambda e: (raster, _LocalTransport()),
                        out_root=tmp_path / "corpus", workers=1)
    windows = {r.crop_id: r.provenance.native_window for r in report.records}
    assert windows["dof050__epsg3794__450_98"] == (0, 0, 2048, 2048)
    assert windows["dof050__epsg3794__453_98"] == (6144, 0, 2048, 2048)
    origins = {r.crop_id: r.provenance.transform[2] for r in report.records}
    assert origins["dof050__epsg3794__453_98"] == BBOX[0] + 3 * 1024.0
