"""Single-crop ingest: read -> 1 m -> PNG -> re-fetch record.

Rasters are real GeoTIFFs written into tmp_path and read through CogRaster
with a stub transport, so nothing touches the network.

    python -m pytest data/aerial/tests/test_corpus_fetch.py -v
"""
from __future__ import annotations

import dataclasses
import socket
import threading
import time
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
from data.aerial.drivers.transport.resolver import (
    ResolveTimeout, install_bounded_resolver, is_resolve_timeout,
)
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
            # A fault of the FILE, deliberately: this test is about a driver
            # raising being recorded rather than aborting the run, and its
            # original "connection reset" message now classifies - correctly -
            # as a host fault, which is not persisted. See
            # `is_connect_failure`.
            raise OSError("unsupported compression scheme 34925")

    out = fetch_crop(_entry("nowhere.tif"), raster=_Boom(),
                     transport=_LocalTransport(), out_root=tmp_path / "corpus")
    assert out.status == "rejected" and out.reason == "read_failed"
    assert "unsupported compression" in out.detail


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


# With EQUAL group counts per host (e.g. 12/12/12) and workers=4,
# `threads = min(workers * hosts, total) = 12` - round-robin dispatch then
# puts EXACTLY 4 groups per host in the pool's entire thread budget, so a
# `peak <= workers` assertion would hold even with the per-host semaphore
# deleted outright: there is never a window wide enough to exceed it. One
# host is DELIBERATELY given far more groups than the other two (28 against
# 4 and 4): after round-robin drains the two small hosts in the first pass,
# the queue is ALL the big host, so an unconstrained pool has every idle
# thread free to pile onto it at once - only a real semaphore stops that.
# Verified directly (see task-2-report.md, fix round 2): with these counts,
# neutering the semaphore or hoisting `driver_for` out of it makes the
# corresponding test below fail; with the real code, both pass.
_SKEWED_HOST_COUNTS = {"a.example": 28, "b.example": 4, "c.example": 4}


def _skewed_host_entries(tile_prefix=""):
    entries = []
    for h, n in _SKEWED_HOST_COUNTS.items():
        for i in range(n):
            e = _entry(href=f"https://{h}/x/{i}.tif", tile_id=f"{tile_prefix}{h}-{i}")
            entries.append(dataclasses.replace(e, crop_id=f"{tile_prefix}{h}-{i}"))
    return entries


def test_no_host_exceeds_its_limit_while_hosts_run_concurrently(tmp_path):
    """The per-host cap holds even when one host has far more work queued
    than the other two combined - see `_SKEWED_HOST_COUNTS` for why counts
    are skewed rather than equal (an equal split makes this assertion pass
    on thread-budget alone, whether or not the semaphore does anything).

    Records enter/exit around every read and asserts two things at once: no
    host ever exceeds `workers` in flight, and ALL THREE hosts are in flight
    at the same moment - not just two. The 4-4-4 first round-robin pass (see
    `_SKEWED_HOST_COUNTS`) puts one group of every host in the pool's initial
    dispatch window, so all three should reach concurrency together, not
    merely overlap by chance. `>= 3` (there are only three hosts, so this is
    `== 3`) pins that rather than the weaker `>= 2`, which a queue-boundary
    artefact could satisfy with zero margin even while one host was still
    starved: with the OLD host-clustered dispatch order, a thread that blocks
    on a full semaphore keeps its task instead of returning it to the queue,
    so the pool's first `threads` workers can land entirely on one host and
    only that host's tail end ever reaches a second one.

    The fake raster raises after recording its window rather than returning a
    real `NativeRead`: `fetch_crop` treats any read failure as an ordinary
    rejection (`read_failed`), so the pool still runs every group to
    completion without needing pixel data this test does not care about.
    """
    from data.aerial.corpus.fetch import fetch_pool, host_of

    live: dict[str, int] = {}
    peak: dict[str, int] = {}
    hosts_together = [0]
    lock = threading.Lock()

    class _Raster:
        def __init__(self, host):
            self.host = host

        def read_native(self, req, *, transport):
            with lock:
                live[self.host] = live.get(self.host, 0) + 1
                peak[self.host] = max(peak.get(self.host, 0), live[self.host])
                hosts_together[0] = max(hosts_together[0],
                                        sum(1 for v in live.values() if v > 0))
            time.sleep(0.02)
            with lock:
                live[self.host] -= 1
            raise RuntimeError("fake host - no real read")

    entries = _skewed_host_entries()

    fetch_pool(entries, driver_for=lambda e: (_Raster(host_of(e)), _LocalTransport()),
               out_root=tmp_path, workers=4)

    assert max(peak.values()) <= 4, f"a host exceeded its limit: {peak}"
    assert hosts_together[0] >= 3, (
        f"not every host reached concurrency at once (host-clustered dispatch "
        f"artefact): {hosts_together[0]} of 3")


def test_the_semaphore_covers_driver_construction_not_just_the_reads(tmp_path):
    """`driver_for` opens the HTTP session, which is already contact with the
    host - `one_group` calls it INSIDE `with semaphore_for(...)`, not before.
    A regression that hoisted `driver_for` out of that block would leave
    every read still obeying the cap while driver construction itself ran
    unconstrained, and the read-only test above cannot see that: it would
    stay green. This records concurrency around `driver_for` itself, the same
    way the test above does around `read_native` - and uses the same skewed
    counts (`_SKEWED_HOST_COUNTS`) for the same reason: an equal split lets
    the thread budget alone satisfy `peak <= workers`, hoist or no hoist.
    """
    from data.aerial.corpus.fetch import fetch_pool, host_of

    live: dict[str, int] = {}
    peak: dict[str, int] = {}
    lock = threading.Lock()

    class _Raster:
        name = "counting"

        def read_native(self, req, *, transport):
            raise RuntimeError("fake host - no real read")

    def driver_for(entry):
        host = host_of(entry)
        with lock:
            live[host] = live.get(host, 0) + 1
            peak[host] = max(peak.get(host, 0), live[host])
        time.sleep(0.02)
        with lock:
            live[host] -= 1
        return _Raster(), _LocalTransport()

    entries = _skewed_host_entries(tile_prefix="driver-")

    fetch_pool(entries, driver_for=driver_for, out_root=tmp_path, workers=4)

    assert max(peak.values()) <= 4, (
        f"driver construction exceeded its host limit - the semaphore does "
        f"not cover it: {peak}")


def test_default_cache_budget_scales_with_pool_width():
    """`DEFAULT_CACHE_BYTES` was sized for `workers` whole-tile reads against
    ONE host. `workers` is now a per-host limit, so a multi-host run can have
    up to `workers x len(hosts)` groups live at once - an unscaled cache
    would start evicting tiles a still-running group needs, and every
    eviction is a re-read: an extra request to the host this task exists to
    protect."""
    from data.aerial.corpus.fetch import DEFAULT_CACHE_BYTES, _cache_bytes_for

    # single host: max_in_flight == workers, no scaling - identical to before.
    assert _cache_bytes_for(DEFAULT_CACHE_BYTES, 8, 8) == DEFAULT_CACHE_BYTES
    # eight hosts at the default width: the cache widens by the same 8x.
    assert _cache_bytes_for(DEFAULT_CACHE_BYTES, 64, 8) == DEFAULT_CACHE_BYTES * 8
    # a caller's explicit (non-default) budget is a deliberate choice, kept as-is.
    assert _cache_bytes_for(123, 64, 8) == 123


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


def test_a_read_with_a_zero_pixel_axis_is_rejected_not_raised(tmp_path):
    """A degenerate read must retire ITS crop, never the run.

    `bbox_overlap` refuses a window of zero AREA, but a sliver can still round
    to zero COLUMNS in the driver. That read reaches `reproject`, which raises
    a GDAL `CPLE_AppDefinedError` - not a `ResampleError` - so it escapes
    `fetch_crop`, escapes `run_group`, and `pool.map` re-raises it and kills
    the whole pool. Measured 2026-08-04: one such crop aborted a 2,001-crop
    run at 1,978 written, which is what a 74,439-crop run cannot afford.
    """
    class _ZeroWidthRaster:
        name = "zero-width"

        def read_native(self, req, *, transport):
            from data.aerial.types import NativeRead, Provenance, Radiometry
            px = np.zeros((1707, 0, 3), np.uint8)      # 0 columns: the fault
            return NativeRead(
                pixels=px, valid=np.zeros((1707, 0), bool),
                radiometry=Radiometry(dtype="uint8", bit_depth=8, nodata=None,
                                      band_order=("R", "G", "B"),
                                      colour_space="sRGB", scale=(1.0,),
                                      offset=(0.0,), codec="deflate"),
                provenance=Provenance(
                    source_id="si_dof", product_id="dof050", route_id="cog",
                    tile_id=req.tile.tile_id, native_window=(0, 0, 0, 1707),
                    level=None, transform=(0.5, 0.0, BBOX[0], 0.0, -0.5, BBOX[3]),
                    crs=CRS, source_file_sha256=None, licence_ref="",
                    route_rendered=False, delivered_gsd_m=0.5))

    report = fetch_pool([_entry("x")],
                        driver_for=lambda e: (_ZeroWidthRaster(), _LocalTransport()),
                        out_root=tmp_path / "corpus", workers=1)
    assert report.rejected == 1, "the crop must be rejected, not raised"
    assert report.rejections["tile_window_error"] == 1, report.rejections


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


# ── a crop cell assembled from several source tiles ───────────────────────────
# BBOX is crop cell (450, 98). These sheets are 1 km squares on a grid offset
# from the 1024 m lattice - the swisstopo shape - so no sheet holds the cell
# and it can only be cut by mosaicking four of them.
from data.aerial.corpus.lattice import (  # noqa: E402
    MAX_TILES_PER_CROP, cell_bbox, crop_cells_covered, crop_id,
)

MOSAIC_X0, MOSAIC_Y0, KM = 460_300.0, 99_900.0, 1000.0
SEAM_COL = int(MOSAIC_X0 + KM - BBOX[0])          # 500: the north-south seam
SEAM_ROW = int(BBOX[3] - (MOSAIC_Y0 + KM))        # 476: the east-west seam
QUADRANT_VALUE = {(0, 0): 110, (1, 0): 160, (0, 1): 10, (1, 1): 60}


def _km_tiles(tmp_path, nx, ny, *, value_fn=None, gsd=0.5):
    """`nx` x `ny` abutting 1 km sheets, each a real single-valued GeoTIFF."""
    tiles = []
    for i in range(nx):
        for j in range(ny):
            v = (10 + 25 * len(tiles)) if value_fn is None else value_fn(i, j)
            n = int(round(KM / gsd))
            href = _write_tif(tmp_path / f"km{i}_{j}.tif",
                              np.full((n, n, 3), v, np.uint8), gsd=gsd,
                              origin=(MOSAIC_X0 + i * KM, MOSAIC_Y0 + (j + 1) * KM))
            tiles.append(SourceTile(
                source_id="si_dof", product_id="dof050", tile_id=f"km{i}_{j}",
                bbox=(MOSAIC_X0 + i * KM, MOSAIC_Y0 + j * KM,
                      MOSAIC_X0 + (i + 1) * KM, MOSAIC_Y0 + (j + 1) * KM),
                tile_crs=CRS, native_gsd_m=gsd,
                acquired_start=date(2023, 5, 4), acquired_end=date(2023, 5, 4),
                acquired_precision="day", href=href))
    return tiles


def _mosaic_entries(tiles):
    """Entries for every cell these tiles cover, built through the pool's own
    geometry rather than hand-placed, so the fetch tests exercise what
    `build_pool` actually emits."""
    covers, refused = crop_cells_covered(CRS, [t.bbox for t in tiles])
    assert refused == ()
    out = []
    for cover in covers:
        chosen = [tiles[i] for i in cover.tile_indices]
        base = _entry(chosen[0].href, tile_id=chosen[0].tile_id)
        out.append(dataclasses.replace(
            base, crop_id=crop_id("dof050", cover.cell),
            bbox=cell_bbox(cover.cell), tile=chosen[0],
            extra_tiles=tuple(chosen[1:]), href=chosen[0].href))
    return out


def test_a_1024_m_cell_assembles_from_a_two_by_two_set_of_one_km_tiles(tmp_path):
    """The blocker in full: 1 km items, a 1024 m cell. Four sheets, one crop,
    and the seam pixels must carry each sheet's own value - no blend, no black
    line, no shifted quadrant."""
    tiles = _km_tiles(tmp_path, 2, 2, value_fn=lambda i, j: QUADRANT_VALUE[(i, j)])
    entries = _mosaic_entries(tiles)
    assert len(entries) == 1 and len(entries[0].tiles) == 4
    out = fetch_crop(entries[0], raster=CogRaster(), transport=_LocalTransport(),
                     out_root=tmp_path / "corpus")
    assert out.status == "written", (out.reason, out.detail)
    assert out.record.valid_fraction == 1.0
    arr = load_rgb(tmp_path / "corpus", out.record)
    assert arr.shape == (CROP_PX, CROP_PX, 3)
    r, c = SEAM_ROW, SEAM_COL
    assert (arr[:r, :c] == 10).all()          # NW sheet
    assert (arr[:r, c:] == 60).all()          # NE
    assert (arr[r:, :c] == 110).all()         # SW
    assert (arr[r:, c:] == 160).all()         # SE
    # the four pixels that meet at the seam, each from its own sheet
    assert [int(arr[r - 1, c - 1, 0]), int(arr[r - 1, c, 0]),
            int(arr[r, c - 1, 0]), int(arr[r, c, 0])] == [10, 60, 110, 160]


def test_a_mosaicked_crop_records_every_contributing_tile(tmp_path):
    """Parent §6: the re-fetch record must be enough to reconstruct the crop.
    One tile id out of four is not."""
    tiles = _km_tiles(tmp_path, 2, 2)
    entry = _mosaic_entries(tiles)[0]
    root = tmp_path / "corpus"
    out = fetch_crop(entry, raster=CogRaster(), transport=_LocalTransport(),
                     out_root=root)
    assert out.status == "written", out.reason
    rec = out.record
    assert len(rec.provenances) == 4
    assert {p.tile_id for p in rec.provenances} == {t.tile_id for t in entry.tiles}
    assert rec.provenance == rec.provenances[0]         # the primary tile
    assert rec.provenance.tile_id == entry.tile_id
    # each names the window IT was cut from, or a re-fetch could not rebuild it
    assert len({p.native_window for p in rec.provenances}) > 1
    assert len({p.transform for p in rec.provenances}) == 4
    for p in rec.provenances:
        assert p.licence_ref == "si_gurs_ccby40@2026-07-29"
        assert p.source_id == "si_dof" and p.crs == CRS
    assert read_ingest_record((root / rec.png_path).with_suffix(".json")) == rec


def test_a_mosaicked_crop_the_tiles_do_not_cover_is_rejected_not_padded(tmp_path):
    """Half the sheets missing is 48.8% coverage - below the minimum, so the
    crop is rejected. Partial coverage at a survey edge must never be filled
    in from the neighbours it does have."""
    tiles = _km_tiles(tmp_path, 2, 2)
    entry = _mosaic_entries(tiles)[0]
    west = [t for t in entry.tiles if t.bbox[0] == MOSAIC_X0]
    assert len(west) == 2
    partial = dataclasses.replace(entry, tile=west[0], extra_tiles=(west[1],),
                                  href=west[0].href)
    root = tmp_path / "corpus"
    out = fetch_crop(partial, raster=CogRaster(), transport=_LocalTransport(),
                     out_root=root)
    assert out.status == "rejected"
    assert out.reason == "valid_fraction_below_minimum"
    assert "0.48" in out.detail
    assert not (root / crop_png_path(partial)).exists()


def test_a_crop_over_the_source_tile_cap_is_rejected_with_a_reason(tmp_path):
    """Fetch is the last line: silent truncation to the first nine tiles would
    ship a crop with a hole in it."""
    tiles = _km_tiles(tmp_path, 2, 2)
    entry = _mosaic_entries(tiles)[0]
    too_many = dataclasses.replace(
        entry, extra_tiles=tuple(entry.tiles[1:]) * 5)      # 1 + 15
    out = fetch_crop(too_many, raster=CogRaster(), transport=_LocalTransport(),
                     out_root=tmp_path / "corpus")
    assert out.status == "rejected" and out.reason == "too_many_source_tiles"
    assert str(MAX_TILES_PER_CROP) in out.detail and "16" in out.detail


def test_a_mosaicked_crop_of_one_tile_set_costs_one_fetch_per_tile(tmp_path):
    """The counting stub reports per TILE, so four tiles must read four times -
    it is structurally able to report more than one."""
    tiles = _km_tiles(tmp_path, 2, 2)
    raster = _CountingWholeFileRaster()
    report = fetch_pool(_mosaic_entries(tiles),
                        driver_for=lambda e: (raster, _LocalTransport()),
                        out_root=tmp_path / "corpus", workers=2)
    assert report.written == 1, report.rejections
    assert raster.reads == 4


def test_overlapping_mosaic_crops_still_fetch_each_tile_exactly_once(tmp_path):
    """The one-fetch-per-tile guarantee under mosaicking. A 3 x 3 km block
    yields four crops that SHARE tiles - the centre sheet is needed by all
    four - so grouping by tile alone cannot hold any more. Nine sheets, nine
    reads: a tile is dropped only when the last work item needing it is done.
    """
    tiles = _km_tiles(tmp_path, 3, 3)
    entries = _mosaic_entries(tiles)
    assert len(entries) == 4
    centre = [e for e in entries if any(t.tile_id == "km1_1" for t in e.tiles)]
    assert len(centre) == 4                      # every crop needs the centre
    raster = _CountingWholeFileRaster()
    report = fetch_pool(entries, driver_for=lambda e: (raster, _LocalTransport()),
                        out_root=tmp_path / "corpus", workers=4)
    assert report.written == 4, report.rejections
    assert raster.reads == 9
    assert report.cache_stats.bytes_held == 0    # every sheet released at the end


def test_a_mosaicked_crop_still_writes_one_png_and_one_sidecar(tmp_path):
    tiles = _km_tiles(tmp_path, 2, 2)
    entry = _mosaic_entries(tiles)[0]
    root = tmp_path / "corpus"
    first = fetch_crop(entry, raster=CogRaster(), transport=_LocalTransport(),
                       out_root=root)
    second = fetch_crop(entry, raster=CogRaster(), transport=_LocalTransport(),
                        out_root=root)
    assert first.status == "written" and second.status == "skipped"
    assert second.record == first.record
    assert load_records(root) == (first.record,)


# ── liveness: no single host may stall the pool ───────────────────────────────
# The fault these tests exist for, measured: verification runs stalled at 51,
# 66, 83 and 108 crops, one of them for 10h31m, with every thread in the
# byte-identical frame across dumps 200 s apart. Three unbounded network waits
# (`socket.getaddrinfo`, `rasterio.open`, `src.read`), none of them
# interruptible from Python, and the rest of the pool queued on the per-host
# semaphore behind them. It is NOT the proxy (a 1->64 concurrency ramp through
# it had zero failures) and NOT concurrency (it reproduces at `workers=1`), so
# the guard has to live in the pool: a group gets a wall-clock budget, a host
# that keeps exceeding it is taken out of the schedule, and neither costs the
# other hosts anything.
#
# NOTHING HERE TOUCHES THE NETWORK. The hang is built from a `threading.Event`
# that is never set, which is a truer model of the real wedge than a sleep
# would be: it is genuinely uninterruptible from the pool's side, exactly like
# a read parked in libcurl.


def _run_bounded(fn, *, seconds):
    """`fn()`, required to return inside `seconds`.

    A liveness assertion must be able to FAIL. Calling `fetch_pool` straight
    from the test body would simply hang forever if the guard were removed,
    and a test that hangs proves nothing and blocks the suite - which is the
    precise trap a liveness test has to avoid. Running it on a daemon thread
    and joining with a deadline turns "wedged" into a red assertion and lets
    the interpreter exit regardless.
    """
    box = {}

    def body():
        try:
            box["value"] = fn()
        except BaseException as exc:               # noqa: BLE001 - re-raised below
            box["error"] = exc

    thread = threading.Thread(target=body, daemon=True, name="bounded-call")
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), (
        f"call did not return within {seconds}s - the pool is wedged, which is "
        f"the whole fault this guard exists to prevent")
    if "error" in box:
        raise box["error"]
    return box["value"]


class _HangingRaster:
    """A read that never returns until the test releases it.

    `fetch_crop` cannot rescue this: the block is inside the read, below every
    `except`. Only abandoning the group can.
    """
    name = "hanging"

    def __init__(self, gate, attempts=None, lock=None):
        self.gate, self.attempts, self.lock = gate, attempts, lock

    def read_native(self, req, *, transport):
        if self.attempts is not None:
            with self.lock:
                self.attempts.append(req.tile.tile_id)
        self.gate.wait()
        raise RuntimeError("released by the test, never by the host")


def _hosted_entries(tmp_path, host, n):
    """`n` single-crop groups whose `href` names `host`, each over a real
    sheet so a healthy host's crops are genuinely written, not faked.

    Only `PoolEntry.href` carries the host - `tile.href` stays the local
    sheet, which is what `_LocalTransport` opens. Tile ids are namespaced by
    host as well: `crop_group_key` is built from them, so two hosts sharing an
    id would be dispatched as ONE group and the test would silently stop
    testing two hosts.
    """
    (tmp_path / host).mkdir(parents=True, exist_ok=True)
    out = []
    for i, e in enumerate(_entries_for(_cell_tifs(tmp_path / host, n))):
        tile_id = f"{host}-{i}"
        out.append(dataclasses.replace(
            e, href=f"https://{host}/{i}.tif", tile_id=tile_id,
            crop_id=f"{e.crop_id}__{host}",
            tile=dataclasses.replace(e.tile, tile_id=tile_id)))
    return out


def test_one_hung_host_does_not_stall_the_other_hosts(tmp_path):
    """The headline requirement. One host never answers; the other two must
    still finish every crop, and the pool must return."""
    from data.aerial.corpus.fetch import fetch_pool, host_of

    gate = threading.Event()
    healthy = (_hosted_entries(tmp_path, "a.example", 2)
               + _hosted_entries(tmp_path, "b.example", 2))
    dead = _hosted_entries(tmp_path, "dead.example", 2)

    def driver_for(entry):
        if host_of(entry) == "dead.example":
            return _HangingRaster(gate), _LocalTransport()
        return CogRaster(), _LocalTransport()

    try:
        report = _run_bounded(
            # 6 s is well past a healthy group here (a real 2048 px sheet
            # resampled and PNG-written measures a few tenths of a second) and
            # is what the dead host costs the run, once, in wall clock.
            lambda: fetch_pool(healthy + dead, driver_for=driver_for,
                               out_root=tmp_path / "corpus", workers=2,
                               group_timeout_s=6.0, host_failure_limit=1),
            seconds=120)
    finally:
        gate.set()

    assert report.written == 4, report.rejections
    assert report.rejected == 2
    stalled = report.rejections.get("fetch_timeout", 0)
    shed = report.rejections.get("host_circuit_open", 0)
    assert stalled + shed == 2, report.rejections
    assert stalled >= 1, "the hung group must be recorded as timed out"
    # requirement 4: the stall is IN THE REPORT, not only in a watchdog dump
    assert report.host_timeouts == {"dead.example": stalled}
    assert report.breaker_trips == {"dead.example": "consecutive_timeouts"}


def test_a_timed_out_group_is_not_written_to_disk_so_a_rerun_retries_it(tmp_path):
    """A timeout is a fact about the endpoint, not about the crop. Persisting
    it as a `.reject.json` would make the crop permanently done - a dead host
    would quietly retire tens of thousands of crops from a 250k run, and no
    resumed pass could ever recover them."""
    from data.aerial.corpus.fetch import fetch_pool

    gate = threading.Event()
    dead = _hosted_entries(tmp_path, "dead.example", 1)
    root = tmp_path / "corpus"
    try:
        report = _run_bounded(
            lambda: fetch_pool(dead,
                               driver_for=lambda e: (_HangingRaster(gate),
                                                     _LocalTransport()),
                               out_root=root, workers=1, group_timeout_s=0.3),
            seconds=60)
        # Asserted INSIDE the try, before the gate is released: once the body
        # thread is let go it finishes its group and would write its own
        # sidecars, which is a race against the "nothing on disk" assertion.
        assert report.rejections == {"fetch_timeout": 1}
        assert list(root.rglob("*.reject.json")) == []
    finally:
        gate.set()


def test_the_breaker_stops_scheduling_a_host_that_keeps_timing_out(tmp_path):
    """Requirement 2. One dead endpoint must not be able to spend the whole
    run's thread budget: after `host_failure_limit` consecutive timeouts the
    host is dropped from the schedule and its remaining groups are shed
    without ever being attempted.

    `max_in_flight=1` runs the six groups strictly one at a time, which is
    what makes the count exact rather than a race: groups 1 and 2 each hang
    out their budget, the second trip opens the breaker, and 3 to 6 are shed
    untouched. `workers=4` leaves the host's semaphore with spare permits
    throughout, so it is unambiguously the BREAKER shedding them and not the
    permits retired by the two timeouts.
    """
    from data.aerial.corpus.fetch import fetch_pool

    gate = threading.Event()
    attempts, lock = [], threading.Lock()
    dead = _hosted_entries(tmp_path, "dead.example", 6)

    try:
        report = _run_bounded(
            lambda: fetch_pool(dead,
                               driver_for=lambda e: (
                                   _HangingRaster(gate, attempts, lock),
                                   _LocalTransport()),
                               out_root=tmp_path / "corpus", workers=4,
                               max_in_flight=1,
                               group_timeout_s=0.3, host_failure_limit=2,
                               breaker_cooldown_s=0.0),
            seconds=60)
    finally:
        gate.set()

    # 2 to trip, then exactly ONE trial group from the deferred phase - which
    # also hangs, so the remaining 3 are shed. The trial is the whole cost of
    # recovery on a host that never comes back; see `reopen_if_cooled`.
    assert len(attempts) == 3, f"the breaker let more groups through: {attempts}"
    assert report.rejections == {"fetch_timeout": 3, "host_circuit_open": 3}
    assert report.breaker_trips == {"dead.example": "consecutive_timeouts"}
    # Tied to the abandoned-group count rather than a literal. Every group the
    # pool abandons charges the host exactly one timeout, and that identity is
    # the property; the absolute number also depends on whether a body reached
    # the raster before its 0.3 s budget expired, which is a race the test
    # should not be asserting on.
    assert report.host_timeouts == {
        "dead.example": report.rejections["fetch_timeout"]}
    # Same identity: one abandoned group retires exactly one permit.
    assert report.host_permits_retired == {
        "dead.example": report.rejections["fetch_timeout"]}


def test_a_timed_out_group_retires_its_host_slot_rather_than_pretending_to_cancel(
        tmp_path):
    """The honest half of requirement 1. A read parked in libcurl CANNOT be
    cancelled from Python, so the guard does not pretend to: the abandoned
    thread keeps the host slot it holds. The slot is retired with it, which is
    what stops the pool scheduling more work behind a wedge.

    The slot is REPLACED while the thread is written off, so a wedged read
    costs a thread rather than the source - tying the two together shed 6,604
    crops on 4 timeouts on 2026-08-12. What the pool must still guarantee is
    that the work queued behind wedges is BOUNDED: `max_retired` is that
    bound, and past it the host is written off and nothing further is spent
    on it.

    Two workers, six groups, one host, `max_retired=2`, and
    `host_failure_limit` far above the group count so the CONSECUTIVE-timeout
    rule cannot fire. Exactly `workers + max_retired` = 4 groups are
    attempted, which is the documented bound on how many bodies one host can
    ever hold; the remaining two are shed at once rather than queued.
    """
    from data.aerial.corpus.fetch import fetch_pool

    gate = threading.Event()
    attempts, lock = [], threading.Lock()
    dead = _hosted_entries(tmp_path, "dead.example", 6)

    try:
        report = _run_bounded(
            lambda: fetch_pool(dead,
                               driver_for=lambda e: (
                                   _HangingRaster(gate, attempts, lock),
                                   _LocalTransport()),
                               out_root=tmp_path / "corpus", workers=2,
                               group_timeout_s=0.3, host_failure_limit=99,
                               max_retired=2),
            seconds=60)
    finally:
        gate.set()

    # workers + max_retired: the bound the module documents, stated as an
    # arithmetic expression rather than a literal so the two cannot drift.
    assert len(attempts) == 2 + 2, (
        f"work behind a wedged read is not bounded by max_retired: {attempts}")
    assert report.rejections == {"fetch_timeout": 4, "host_circuit_open": 2}
    # `permits_exhausted`, NOT `consecutive_timeouts`: the failure limit was
    # never reached. An operator has to be able to tell "this endpoint is
    # dead" from "we abandoned enough groups here that the host has no width
    # left", because the second can happen to a host that still works.
    assert report.breaker_trips == {"dead.example": "permits_exhausted"}
    assert report.host_timeouts == {"dead.example": 4}
    assert report.host_permits_retired == {"dead.example": 4}


def test_a_group_queueing_behind_healthy_work_is_never_charged_to_the_breaker(
        tmp_path):
    """A group WAITING for a busy host is not a group that timed out.

    `max_in_flight` defaults to `workers x len(hosts)` while each host's
    semaphore holds only `workers` permits, so at the skewed tail of a run
    (see `_SKEWED_HOST_COUNTS`) every supervisor can legitimately pile onto
    one host and the last waiter queues for several group-durations. Charging
    that wait to the breaker would trip it on a host that is merely busy and
    shed the whole of that source's remaining backlog untried.

    Three groups, ONE permit, and a group's own work comfortably inside the
    budget - but the third group's WAIT is not. It must still run, and the
    host must end the run with a clean sheet.
    """
    from data.aerial.corpus.fetch import fetch_pool

    class _SlowButHealthy:
        """Takes real time, then fails the read - `fetch_crop` records that as
        an ordinary `read_failed`, which is all this test needs to see that
        the group RAN rather than being shed."""
        name = "slow"

        def read_native(self, req, *, transport):
            time.sleep(0.5)
            raise RuntimeError("read reached the host and failed on its own terms")

    entries = _hosted_entries(tmp_path, "busy.example", 3)
    report = _run_bounded(
        # one permit, three supervisors: group 3 waits ~2 x 0.5 s for a slot,
        # which is over the 0.8 s a single group is allowed to take.
        lambda: fetch_pool(entries,
                           driver_for=lambda e: (_SlowButHealthy(),
                                                 _LocalTransport()),
                           out_root=tmp_path / "corpus", workers=1,
                           max_in_flight=3, group_timeout_s=0.8),
        seconds=60)

    assert report.rejections == {"read_failed": 3}, (
        f"a group was shed for queueing behind healthy work: "
        f"{report.rejections}")
    assert report.host_timeouts == {}
    assert report.host_permits_retired == {}
    assert report.breaker_trips == {}


class _ResolveTimeoutRaster:
    """A read whose name lookup never came back - through the REAL transport.

    It would be far easier to `raise ResolveTimeout(...)` here, and that is
    exactly the mistake this class exists to avoid. `requests` and `urllib3`
    do not let a `gaierror` out: a raise from `socket.getaddrinfo` arrives at
    `fetch_crop` as `requests.exceptions.ProxyError` (proxied) or
    `ConnectionError` (direct), three or four wrappers up and not a `gaierror`
    at all. A fake that raises the exception itself pins the mechanism and
    says nothing about whether anything can ever deliver it - so this drives
    `HttpsTransport.get` and lets the real stack do the wrapping.

    No network: `socket.getaddrinfo` is patched to raise, so no socket is ever
    opened.
    """
    name = "unresolvable"

    def __init__(self, attempts=None, lock=None):
        self.attempts, self.lock = attempts, lock

    def read_native(self, req, *, transport):
        if self.attempts is not None:
            with self.lock:
                self.attempts.append(req.tile.tile_id)
        transport.get("https://unresolvable.example/sheet.tif", timeout=5)
        raise AssertionError("the patched resolver should have stopped this")


@pytest.fixture
def unresolvable_names(monkeypatch):
    """Every name lookup in the process gives up, as the bounded resolver
    makes them do. Installed OVER the bounded resolver (which `fetch_pool`
    installs, idempotently) so the patch is what `urllib3` reaches whatever
    ran before this test."""
    install_bounded_resolver()

    def gave_up(*args, **kwargs):
        raise ResolveTimeout(socket.EAI_AGAIN, "no answer within the deadline")

    monkeypatch.setattr(socket, "getaddrinfo", gave_up)


def test_the_real_transport_stack_still_delivers_a_resolve_timeout(
        unresolvable_names):
    """The reachability of the classification, pinned on its own.

    `except ResolveTimeout` was dead code on every production path: nothing
    `requests` raises is one. What arrives is a wrapper, and the only way to
    recognise it is to look at what CAUSED it.
    """
    from data.aerial.drivers.transport.https import HttpsTransport

    with pytest.raises(Exception) as caught:
        HttpsTransport().get("https://unresolvable.example/sheet.tif", timeout=5)

    assert not isinstance(caught.value, ResolveTimeout), (
        "if requests ever starts letting these through, the chain walk is "
        "still correct - but this test's premise needs revisiting")
    assert is_resolve_timeout(caught.value), (
        f"the lookup that gave up is unreachable from "
        f"{type(caught.value).__name__}, so fetch cannot classify it")


def test_a_host_whose_names_never_resolve_is_shed_not_ground_through(
        tmp_path, unresolvable_names):
    """The bounded resolver turns a parked thread into a prompt failure, and
    that must not become its own kind of stall: if a resolve timeout counted
    as an ordinary `read_failed`, the breaker would see a SUCCESSFUL group,
    never trip, and the run would grind through the host's whole backlog at
    one deadline per crop - persisting a `.reject.json` for every one of them,
    so no rerun could recover the crops either. It is a host fault: it counts
    against the host and it is not written to disk."""
    from data.aerial.corpus.fetch import fetch_pool

    attempts, lock = [], threading.Lock()
    entries = _hosted_entries(tmp_path, "unresolvable.example", 5)
    root = tmp_path / "corpus"
    from data.aerial.drivers.transport.https import HttpsTransport

    report = _run_bounded(
        lambda: fetch_pool(entries,
                           driver_for=lambda e: (
                               _ResolveTimeoutRaster(attempts, lock),
                               HttpsTransport()),
                           out_root=root, workers=1, max_in_flight=1,
                           group_timeout_s=30.0, host_failure_limit=2,
                           breaker_cooldown_s=0.0),
        seconds=60)

    # 2 to trip plus one trial group, never the backlog: 3 attempts, not 5.
    assert len(attempts) == 3, f"the host was ground through, not shed: {attempts}"
    assert report.rejections == {"resolve_timeout": 3, "host_circuit_open": 2}
    assert report.host_timeouts == {"unresolvable.example": 3}
    assert report.breaker_trips == {"unresolvable.example": "consecutive_timeouts"}
    # a name that never resolved cost the host no WIDTH: the thread came back.
    assert report.host_permits_retired == {}
    assert list(root.rglob("*.reject.json")) == []


class _RefusedConnectionRaster:
    """A read whose TCP connection is refused - through the REAL transport.

    Same discipline as `_ResolveTimeoutRaster`: raising
    `requests.ConnectionError` here would pin nothing, because the question is
    what the production stack actually DELIVERS to `fetch_crop`. So this opens
    a socket, closes it, and drives `HttpsTransport.get` at the now-dead port.
    No network leaves the machine - the peer is a closed loopback port.
    """
    name = "refused"

    def __init__(self, port, attempts=None, lock=None):
        self.port, self.attempts, self.lock = port, attempts, lock

    def read_native(self, req, *, transport):
        if self.attempts is not None:
            with self.lock:
                self.attempts.append(req.tile.tile_id)
        transport.get(f"https://127.0.0.1:{self.port}/sheet.tif", timeout=5)
        raise AssertionError("a closed port should have refused this")


@pytest.fixture
def dead_port():
    """A loopback port with nothing listening on it."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_a_host_that_refuses_connections_does_not_retire_its_crops(
        tmp_path, dead_port):
    """A connection that never opened is a fact about the ENDPOINT, not about
    the crop behind it, so it must not be persisted as a `.reject.json`.

    Measured on 2026-08-05: fetching from `nsc-vfp002`, which has no route to
    `nz-imagery`, wrote 84 `read_failed` sidecars in twenty minutes before the
    breaker tripped. Every one of those crops is PERFECTLY GOOD and reachable
    from a login node - but `fetch_crop` classifies any read exception as
    `read_failed`, which persists, and `fetch_crop` skips a crop that already
    has a reject sidecar. So a later run from a node that CAN reach the host
    skips them forever. 165 crops across four products were retired this way
    before it was caught.

    Same shape as `resolve_timeout`, which is already handled: count it
    against the host so the run sheds the host, and write nothing to disk.
    """
    from data.aerial.corpus.fetch import fetch_pool
    from data.aerial.drivers.transport.https import HttpsTransport

    attempts, lock = [], threading.Lock()
    entries = _hosted_entries(tmp_path, "refusing.example", 5)
    root = tmp_path / "corpus"

    report = _run_bounded(
        lambda: fetch_pool(entries,
                           driver_for=lambda e: (
                               _RefusedConnectionRaster(dead_port, attempts, lock),
                               HttpsTransport()),
                           out_root=root, workers=1, max_in_flight=1,
                           group_timeout_s=30.0, host_failure_limit=2,
                           breaker_cooldown_s=0.0),
        seconds=60)

    assert list(root.rglob("*.reject.json")) == [], (
        "a refused connection retired these crops permanently; a later run "
        "from a node that can reach the host will skip them")
    assert report.rejections == {"connect_failed": 3, "host_circuit_open": 2}
    assert len(attempts) == 3, f"the host was ground through, not shed: {attempts}"
    assert report.breaker_trips == {"refusing.example": "consecutive_timeouts"}


class _GdalCurlErrorRaster:
    """GDAL's own HTTP client failing to connect.

    A second, unrelated delivery path: GDAL does not use `requests`, so its
    failures arrive as `RasterioIOError` carrying libcurl's message as TEXT,
    with no typed cause anywhere in the chain. The message below is verbatim
    from a sidecar the 2026-08-05 run wrote against `nz-imagery`.
    """
    name = "gdal-curl"

    def __init__(self, message, attempts=None, lock=None):
        self.message, self.attempts, self.lock = message, attempts, lock

    def read_native(self, req, *, transport):
        if self.attempts is not None:
            with self.lock:
                self.attempts.append(req.tile.tile_id)
        from rasterio.errors import RasterioIOError
        raise RasterioIOError(self.message)


@pytest.mark.parametrize("message", [
    "CURL error: Connection timed out after 30001 milliseconds",
    "CURL error: Failed to connect to nz-imagery.s3.amazonaws.com port 443",
    "CURL error: Recv failure: Connection reset by peer",
])
def test_gdals_curl_connection_errors_are_not_persisted_either(
        tmp_path, message):
    """The other half of the fault surface, and the reason this classifies on
    text at all.

    GDAL reports through `RasterioIOError` with libcurl's message in the
    string and NOTHING typed in the chain, so the `isinstance` walk that
    catches the `requests` family cannot see these. 40 of the 165 crops
    retired on 2026-08-05 failed this way.
    """
    from data.aerial.corpus.fetch import fetch_pool

    attempts, lock = [], threading.Lock()
    entries = _hosted_entries(tmp_path, "gdalhost.example", 4)
    root = tmp_path / "corpus"

    report = _run_bounded(
        lambda: fetch_pool(entries,
                           driver_for=lambda e: (
                               _GdalCurlErrorRaster(message, attempts, lock),
                               _LocalTransport()),
                           out_root=root, workers=1, max_in_flight=1,
                           group_timeout_s=30.0, host_failure_limit=2,
                           breaker_cooldown_s=0.0),
        seconds=60)

    assert list(root.rglob("*.reject.json")) == [], (
        f"{message!r} retired these crops permanently")
    assert report.rejections == {"connect_failed": 3, "host_circuit_open": 1}


# Every distinct failure recorded by the 2026-08-05 pilot50k run, verbatim from
# its `.reject.json` sidecars, with the count that was actually observed. The
# question each one has to answer is the same: did the endpoint deliver bytes?
# If it never did, the crop is untouched and must stay retryable; if the server
# ANSWERED - a 404, a blank image, a refusal in XML - that is the crop's own
# fault and must persist, or every rerun re-fetches known-dead crops forever.
_RECORDED_FAILURES = [
    # (observed count, reason, exception text)
    (12, "connect_failed",
     "ChunkedEncodingError(ProtocolError('Connection broken: IncompleteRead("
     "0 bytes read, 8192 more expected)', IncompleteRead(0 bytes read, 8192 "
     "more expected)))"),
    (6, "connect_failed",
     "SSLError(MaxRetryError(\"HTTPSConnectionPool(host='www.ign.es', port=443)"
     ": Max retries exceeded (Caused by SSLError(SSLEOFError(8, '[SSL: "
     "UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol')))\"))"),
    (2, "connect_failed",
     "SSLError(MaxRetryError(\"HTTPSConnectionPool(host='ipi.eprostor.gov.si', "
     "port=443): Max retries exceeded (Caused by SSLError(SSLEOFError(8, "
     "'[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of "
     "protocol (_ssl.c:1016)')))\"))"),
    (1, "connect_failed",
     "HTTPError('502 Server Error: Bad Gateway for url: "
     "https://www.ign.es/wms-inspire/pnoa-ma?SERVICE=WMS')"),
    # --- the server answered: these stay the crop's fault ---
    (60, "read_failed", "RasterioIOError('HTTP response code: 404')"),
    (20, "read_failed",
     "RasterioIOError(\"'/vsicurl/https://nz-imagery.s3-ap-southeast-2."
     "amazonaws.com/auckland/BA31_5000_0504.tiff' does not exist in the file "
     "system, and is not recognized as a supported dataset name.\")"),
    (1, "read_failed",
     "WmsBlankResponseError('WMS GetMap returned a blank image - per-band std "
     "[0.0, 0.0, 0.0] below the 5.0 floor')"),
    (1, "read_failed",
     "WmsServiceExceptionError('WMS GetMap returned XML, not an image - the "
     "service refused the request in-band')"),
    (1, "read_failed",
     "HTTPError('500 Server Error: Internal Server Error for url: "
     "https://www.ign.es/wms-inspire/pnoa-ma?SERVICE=WMS')"),
    (7, "read_failed",
     "RasterioIOError('Read failed. See previous exception for details.')"),
]


@pytest.mark.parametrize("count,expected,text", _RECORDED_FAILURES,
                         ids=[f"{c}x-{r}-{t[:28]}"
                              for c, r, t in _RECORDED_FAILURES])
def test_every_failure_the_pilot_run_recorded_is_classified_by_whether_bytes_arrived(
        tmp_path, count, expected, text):
    """Regression table built from real sidecars, not from imagination.

    The first four shapes are why a chain walk alone is not enough:
    `requests.exceptions.SSLError` and `ChunkedEncodingError` are
    `RequestException` -> `IOError`, NOT builtin `ConnectionError`, and their
    causes bottom out in `SSLEOFError` and `IncompleteRead` - neither of which
    is a connection error by type either. 21 crops were retired by those three
    shapes alone.
    """
    class _Raiser:
        name = "recorded"

        def read_native(self, req, *, transport):
            raise OSError(text)

    root = tmp_path / "corpus"
    out = fetch_crop(_entry("nowhere.tif"), raster=_Raiser(),
                     transport=_LocalTransport(), out_root=root)

    assert out.reason == expected, (
        f"{count} crops failed this way in production; classifying it as "
        f"{out.reason!r} instead of {expected!r} "
        f"{'retires them permanently' if expected == 'connect_failed' else 'makes every rerun re-fetch dead crops'}")
    persisted = list(root.rglob("*.reject.json"))
    assert bool(persisted) == (expected == "read_failed"), (
        f"reason {expected!r} should "
        f"{'write' if expected == 'read_failed' else 'not write'} a sidecar")


def test_a_source_that_answers_with_a_bad_raster_is_still_the_crops_own_fault(
        tmp_path):
    """The other side of the line, so the fix cannot quietly swallow real
    rejects: if the server ANSWERED, the failure is about the crop and must
    still be persisted. A classifier that called everything a host fault would
    make every run retry genuinely dead crops forever."""
    from data.aerial.corpus.fetch import fetch_pool
    from rasterio.errors import RasterioIOError

    class _NotARaster:
        name = "answered"

        def read_native(self, req, *, transport):
            raise RasterioIOError(
                "'/vsicurl/https://answered.example/x.tif' not recognized as "
                "a supported file format")

    entries = _hosted_entries(tmp_path, "answered.example", 2)
    root = tmp_path / "corpus"
    report = fetch_pool(entries,
                        driver_for=lambda e: (_NotARaster(), _LocalTransport()),
                        out_root=root, workers=1)

    assert report.rejections == {"read_failed": 2}
    assert len(list(root.rglob("*.reject.json"))) == 2, (
        "a server that answered with junk is a fact about the crop and must "
        "stay persisted, or every rerun re-fetches known-dead crops")


def test_a_run_in_which_nothing_times_out_reports_no_stall(tmp_path):
    """Requirement 5: the guard is invisible when nothing goes wrong."""
    entries = _entries_for(_cell_tifs(tmp_path, 3))
    report = fetch_pool(entries,
                        driver_for=lambda e: (CogRaster(), _LocalTransport()),
                        out_root=tmp_path / "corpus", workers=2)
    assert report.written == 3 and report.rejected == 0
    assert report.host_timeouts == {}
    assert report.host_permits_retired == {}
    assert report.breaker_trips == {}


class _FlakyThenHealthyRaster:
    """A host that refuses connections for a while and then works again.

    Models what PDOK and IGN actually did on 2026-08-05 and 2026-08-06: five
    connection-level faults each under load, ZERO permits retired (every
    thread came back), the breaker tripped, and the host was fine minutes
    later. The endpoint was never broken - only briefly unreachable.
    """
    name = "flaky"

    def __init__(self, fail_groups, real, attempts, lock):
        self.remaining = fail_groups
        self.real = real
        self.attempts = attempts
        self.lock = lock

    def read_native(self, req, *, transport):
        with self.lock:
            self.attempts.append(req.tile.tile_id)
            failing = self.remaining > 0
            if failing:
                self.remaining -= 1
        if failing:
            raise OSError("CURL error: Connection timed out after 30000 milliseconds")
        return self.real.read_native(req, transport=transport)


def test_a_host_that_recovers_gets_its_deferred_groups_fetched(tmp_path):
    """The whole point of the change.

    Before this, a tripped host shed every remaining group INSTANTLY - and
    that is why a cooldown alone would have been useless: on 2026-08-06 the
    breaker tripped and 26,177 crops were shed in the seconds that followed,
    so by the time any host could have cooled down there was nothing left to
    fetch and the run had already exited.

    So the groups are deferred rather than shed, and a host that cools down
    gets a second phase over them.
    """
    real = CogRaster()
    attempts, lock = [], threading.Lock()
    entries = _hosted_entries(tmp_path, "flaky.example", 6)
    root = tmp_path / "corpus"

    flaky = _FlakyThenHealthyRaster(2, real, attempts, lock)
    report = _run_bounded(
        lambda: fetch_pool(
            entries,
            driver_for=lambda e: (flaky, _LocalTransport()),
            out_root=root, workers=1, max_in_flight=1,
            group_timeout_s=30.0, host_failure_limit=2,
            breaker_cooldown_s=0.0),
        seconds=90)

    assert report.written == 4, (
        f"the four groups deferred behind the trip were not recovered: "
        f"written={report.written}, rejections={report.rejections}")
    assert report.rejections.get("host_circuit_open") is None, (
        f"groups were shed instead of deferred: {report.rejections}")
    assert report.rejections.get("connect_failed") == 2
    assert report.breaker_recoveries == {"flaky.example": 1}


def test_a_host_that_is_still_sick_sheds_its_deferred_groups_after_one_trial(
        tmp_path):
    """Recovery must not become its own grind. A host that fails its trial
    group sheds the rest rather than spending a group budget on each - which
    is the failure the breaker was built to prevent in the first place."""
    real = CogRaster()
    attempts, lock = [], threading.Lock()
    entries = _hosted_entries(tmp_path, "sick.example", 6)
    root = tmp_path / "corpus"

    sick = _FlakyThenHealthyRaster(99, real, attempts, lock)  # never recovers
    report = _run_bounded(
        lambda: fetch_pool(
            entries,
            driver_for=lambda e: (sick, _LocalTransport()),
            out_root=root, workers=1, max_in_flight=1,
            group_timeout_s=30.0, host_failure_limit=2,
            breaker_cooldown_s=0.0),
        seconds=90)

    # 2 to trip + exactly ONE trial group, never the whole deferred backlog
    assert report.rejections.get("connect_failed") == 3, (
        f"the trial was not limited to one group: {report.rejections}")
    assert report.rejections.get("host_circuit_open") == 3
    assert report.written == 0
    assert list(root.rglob("*.reject.json")) == [], (
        "a host fault must still never be persisted")


def test_a_host_whose_permits_are_gone_is_not_revived(tmp_path):
    """`permits_exhausted` stays terminal. Those permits are gone because the
    threads holding them never returned, and they are still alive; minting
    replacements would break the bound that at most `len(hosts) x workers`
    body threads can ever exist - the one guarantee that keeps a wedged host
    from consuming the process."""
    from data.aerial.corpus.fetch import _HostBreaker

    b = _HostBreaker(limit=99, permits=2, cooldown_s=0.0, max_retired=2)
    for _ in range(3):
        b.record_retired_permit("h")
    assert b.is_open("h")
    assert b.tripped == {"h": "permits_exhausted"}
    assert b.reopen_if_cooled("h") is False, (
        "a host with no width was revived; every group would queue forever")
    assert b.is_open("h")


def test_a_fully_resumed_run_builds_no_drivers_at_all(tmp_path):
    """A resume over crops that are all on disk makes no contact with a host.

    `fetch_crop` answered `skipped` from the sidecar, but only after
    `run_group` had built a driver pair - an HTTP session, opened inside the
    host's semaphore. Over the 57,961 already-fetched groups of the 50k
    milestone that is a quarter of an hour of a resume spent opening sessions
    to be told nothing, serialised at the lane's width.
    """
    entries = _entries_for(_cell_tifs(tmp_path, 2))
    root = tmp_path / "corpus"
    fetch_pool(entries, driver_for=lambda e: (CogRaster(), _LocalTransport()),
               out_root=root, workers=2)

    calls = []

    def counting_driver_for(entry):
        calls.append(entry.crop_id)
        raise AssertionError("a settled group must not build a driver")

    report = fetch_pool(entries, out_root=root, driver_for=counting_driver_for,
                        workers=2)
    assert calls == [], f"built {len(calls)} drivers for crops already on disk"
    assert report.written == 0
    assert report.skipped == len(entries)


def test_a_settled_group_is_collected_even_when_its_host_is_open(tmp_path):
    """A crop already on disk makes no request, so a tripped host cannot shed
    it. Resuming after a run that opened a breaker must still see its work."""
    from data.aerial.corpus import fetch as fetch_module

    entries = _entries_for(_cell_tifs(tmp_path, 2))
    root = tmp_path / "corpus"
    fetch_pool(entries, driver_for=lambda e: (CogRaster(), _LocalTransport()),
               out_root=root, workers=2)

    class AlwaysOpen(fetch_module._HostBreaker):
        def is_open(self, host):        # every host is tripped
            return True

    def never_called(entry):
        raise AssertionError("a settled group must not build a driver")

    original = fetch_module._HostBreaker
    fetch_module._HostBreaker = AlwaysOpen
    try:
        report = fetch_pool(entries, out_root=root, workers=2,
                            driver_for=never_called)
    finally:
        fetch_module._HostBreaker = original

    assert report.skipped == len(entries)
    assert report.rejections.get("host_circuit_open", 0) == 0


def test_a_wedged_group_is_replaced_rather_than_ending_the_host(tmp_path):
    """A wedged read costs a thread, not the whole source.

    `permits` equalled `workers`, so the number of concurrent reads and the
    number of wedged reads a host may suffer were one number doing two jobs.
    At the measured lane width of 2 that killed a lane after TWO wedged groups:
    on 2026-08-12 `nz_linz` wrote 8 crops and shed 4,230, and `ch_swisstopo`
    wrote 214 and shed 2,374, each on exactly 2 host timeouts.

    Restoring a permit when the thread finishes late does not help here -
    these threads never finish. So a retirement now mints a REPLACEMENT permit
    while the wedged thread is written off, and the host keeps its width.

    The guarantee that a wedged host cannot eat the process is preserved by
    bounding the replacements instead: at most `permits + max_retired` body
    threads can ever exist for one host.
    """
    from data.aerial.corpus.fetch import _HostBreaker

    b = _HostBreaker(limit=99, permits=2, cooldown_s=0.0, max_retired=6)
    for i in range(6):
        assert b.record_retired_permit("h") is True, f"no replacement at {i}"
        assert not b.is_open("h"), f"host died after {i + 1} wedged groups"

    # The budget is a real bound, not an invitation: past it the host is done
    # and no further thread is spent on it.
    assert b.record_retired_permit("h") is False
    assert b.is_open("h")
    assert b.tripped == {"h": "permits_exhausted"}


def test_the_replacement_budget_defaults_to_more_than_the_lane_width(tmp_path):
    """Whatever the default is, it must not be `permits` - that is the bug."""
    from data.aerial.corpus.fetch import _HostBreaker

    b = _HostBreaker(limit=99, permits=2, cooldown_s=0.0)
    b.record_retired_permit("h")
    b.record_retired_permit("h")
    assert not b.is_open("h"), (
        "two wedged groups still ended the host; the permit budget is still "
        "tied to the lane width")


def test_a_late_thread_gives_its_permit_back(tmp_path):
    """A slot retired by a timeout is restored when its thread finishes.

    `permits` equals `workers`, so at the measured lane width of 2 a host dies
    after two slow groups. On 2026-08-11 that turned 34 timeouts into 16,380
    shed crops. A group that merely ran long is not a wedged host, and once its
    thread returns the width is real again.
    """
    from data.aerial.corpus.fetch import _HostBreaker

    b = _HostBreaker(limit=99, permits=2, cooldown_s=0.0)
    b.record_timeout("h")
    b.record_retired_permit("h")
    assert not b.is_open("h"), "one slow group must not open a 2-permit host"

    b.restore_retired_permit("h")
    # The second timeout would have tripped it had the first permit stayed
    # retired; with the width given back it is only halfway there again.
    b.record_timeout("h")
    b.record_retired_permit("h")
    assert not b.is_open("h")


def test_restoring_a_permit_does_not_reopen_a_tripped_host(tmp_path):
    """Whether a host is worth another try is `reopen_if_cooled`'s judgement,
    made once and on its own terms. Restoring a permit only corrects the
    arithmetic that judgement reads."""
    from data.aerial.corpus.fetch import _HostBreaker

    b = _HostBreaker(limit=99, permits=2, cooldown_s=0.0, max_retired=2)
    for _ in range(3):
        b.record_retired_permit("h")
    assert b.is_open("h")

    b.restore_retired_permit("h")
    assert b.is_open("h"), "a restored permit must not silently revive a host"


def test_a_permit_is_never_restored_below_zero(tmp_path):
    """Two threads landing late on a host that only ever retired one permit
    must not mint width that was never taken."""
    from data.aerial.corpus.fetch import _HostBreaker

    b = _HostBreaker(limit=99, permits=1, cooldown_s=0.0, max_retired=1)
    b.restore_retired_permit("h")
    b.restore_retired_permit("h")
    b.record_retired_permit("h")
    b.record_retired_permit("h")
    assert b.is_open("h"), (
        "restores below zero created width, so the one real retirement did "
        "not trip the host")


def test_the_deferred_phase_waits_for_the_cooldown_instead_of_shedding(tmp_path):
    """Without this the whole feature is decorative.

    When every host trips, the main pass has nothing left to run and drains in
    milliseconds - so the deferred phase arrives at the cooldown gate seconds
    after the trip, finds it unexpired, and sheds exactly what it was built to
    save. The phase has to be willing to WAIT for a cooldown it is already
    holding work for.
    """
    real = CogRaster()
    attempts, lock = [], threading.Lock()
    flaky = _FlakyThenHealthyRaster(2, real, attempts, lock)
    entries = _hosted_entries(tmp_path, "cooldown.example", 4)
    root = tmp_path / "corpus"

    started = time.monotonic()
    report = _run_bounded(
        lambda: fetch_pool(
            entries,
            driver_for=lambda e: (flaky, _LocalTransport()),
            out_root=root, workers=1, max_in_flight=1,
            group_timeout_s=30.0, host_failure_limit=2,
            breaker_cooldown_s=1.5),
        seconds=90)
    elapsed = time.monotonic() - started

    assert report.written == 2, (
        f"the deferred groups were shed rather than waited for: "
        f"written={report.written}, rejections={report.rejections}")
    assert elapsed >= 1.5, (
        f"the run returned in {elapsed:.2f}s, so it never waited out the "
        f"1.5s cooldown - the recovery cannot have been real")


def test_the_read_request_carries_the_corpus_target_resolution(tmp_path):
    """Wiring, but load-bearing wiring: a driver cannot choose a coarser
    overview without knowing what the corpus is targeting, and `NativeRequest`
    carried only what the TILE holds. Without this the overview path is
    unreachable from production however well a route measured."""
    seen = []
    real = CogRaster()

    class _Recording:
        name = "recording"

        def read_native(self, req, *, transport):
            seen.append(req.target_gsd_m)
            return real.read_native(req, transport=transport)

    href = _write_tif(tmp_path / "src.tif", _checkerboard())
    fetch_crop(_entry(href), raster=_Recording(), transport=_LocalTransport(),
               out_root=tmp_path / "corpus")

    assert seen == [TARGET_GSD_M], (
        f"the read was asked for {seen}, so no driver can tell whether an "
        f"overview would satisfy the corpus")


def test_a_host_that_tripped_on_timeouts_but_lost_all_its_permits_is_not_revived():
    """The gap that wedged the 2026-08-07 08:00 run for three hours.

    A host can trip on `consecutive_timeouts` AND have retired every permit -
    that is exactly what swisstopo and nz-imagery did (8 timeouts, 8 of 8
    permits retired). `_maybe_open` records whichever rule fired first, so the
    REASON reads `consecutive_timeouts` while the WIDTH is nonetheless zero.

    Reviving such a host is not merely useless, it hangs the run. `one_group`
    waits for a permit with:

        while not sem.acquire(timeout=_SLOT_POLL_S):
            if breaker.is_open(host): return defer(...)

    which is bounded only by the invariant that a waiter is eventually either
    served or released by the breaker opening. Reopening a host with no permits
    left breaks both halves at once: no permit can ever be released, and
    `is_open` is now False, so the escape never fires and the loop polls
    forever. Guarding on the trip REASON alone was not enough; the width has to
    be checked too.
    """
    from data.aerial.corpus.fetch import _HostBreaker

    # `max_retired=2` so the two retirements really do exhaust the width.
    # With the default replacement budget they would not: a retired permit is
    # replaced now, which is the point of that change, so a test about ZERO
    # width has to spend the whole budget to reach zero.
    b = _HostBreaker(limit=2, permits=2, cooldown_s=0.0, max_retired=2)
    # times out twice -> opens on consecutive_timeouts; the retirements below
    # then spend the replacement budget, so the host has no width left either
    for _ in range(2):
        b.record_timeout("h")
        b.record_retired_permit("h")
    b.record_retired_permit("h")          # past the budget: width is now zero

    assert b.tripped == {"h": "consecutive_timeouts"}
    assert b.reopen_if_cooled("h") is False, (
        "revived a host with zero permits; every group would poll for a slot "
        "that can never come back")
    assert b.seconds_until_cooled("h") == -1.0, (
        "the deferred phase would sleep waiting for a host it can never use")


def test_a_host_with_width_left_is_still_revived():
    """The guard must not close the door on the case it was built for: pdok and
    ign tripped having retired NO permits at all."""
    from data.aerial.corpus.fetch import _HostBreaker

    b = _HostBreaker(limit=2, permits=8, cooldown_s=0.0)
    b.record_timeout("h")
    b.record_timeout("h")
    assert b.tripped == {"h": "consecutive_timeouts"}
    assert b.reopen_if_cooled("h") is True
