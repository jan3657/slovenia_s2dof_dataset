"""End-to-end ingest: pool -> fetch -> QC -> dedup -> Parquet.

Offline: the tiles are real GeoTIFFs in tmp_path, read through CogRaster with
a local transport stub.

    python -m pytest data/aerial/tests/test_corpus_ingest.py -v
"""
from __future__ import annotations

import dataclasses
import json
from datetime import date

import numpy as np
import pytest
import rasterio
from PIL import Image
from rasterio.transform import from_origin

from data.aerial.corpus.attribution import CentroidRegion
from data.aerial.corpus import ingest
from data.aerial.corpus.candidate import CropCandidate, read_parquet
from data.aerial.corpus.fetch import (
    CROP_PX, IngestRecord, valid_mask_path, write_ingest_record,
)
from data.aerial.corpus.ingest import (
    CANDIDATES_FILENAME, FETCH_REPORT_FILENAME, POOL_FILENAME, REPORT_FILENAME,
    run_ingest,
)
from data.aerial.corpus.plan_pool import read_pool, write_pool
from data.aerial.corpus.qc import run_qc
from data.aerial.drivers.raster.cog import CogRaster
from data.aerial.probe.checks import GATING_CHECKS, CheckResult
from data.aerial.probe.runner import ProbeRecord, ProbeStore
from data.aerial.sources.schema import (
    RIGHTS, AccessRoute, Licence, Product, Registry, Source,
)
from data.aerial.types import Provenance, SourceTile

CRS = "EPSG:3794"
TILE_BBOX = (460_800.0, 100_352.0, 462_848.0, 101_376.0)   # exactly two crops


class _LocalTransport:
    name = "local"

    def open_path(self, href):
        return href

    def get(self, href, *, byte_range=None, timeout=60.0):
        raise AssertionError("no network in tests")


def _smooth_tif(path, w=2048, h=1024):
    y, x = np.mgrid[0:h, 0:w].astype(np.float64)
    base = (110.0 + 35.0 * np.sin(x / 21.0) + 28.0 * np.cos(y / 17.0)
            + 9.0 * np.sin((x + y) / 6.0))
    base = base + np.random.default_rng(2).normal(0.0, 2.0, size=(h, w))
    bands = [np.clip(base + 10.0, 0, 255), np.clip(base, 0, 255),
             np.clip(base - 10.0, 0, 255)]
    with rasterio.open(path, "w", driver="GTiff", height=h, width=w, count=3,
                       dtype="uint8", crs=CRS,
                       transform=from_origin(TILE_BBOX[0], TILE_BBOX[3], 1.0, 1.0)) as dst:
        for i, b in enumerate(bands):
            dst.write(b.astype(np.uint8), i + 1)
    return str(path)


def _registry():
    rights = {n: {"decision": "allow", "evidence": ["ev"], "reviewed_on": "2026-07-29"}
              for n in RIGHTS}
    rights["redistribute_model_outputs"] = {"decision": "unknown"}
    rights["redistribute_weights"] = {"decision": "unknown"}
    lic = Licence(id="lic", instrument="Test Licence", spdx=None,
                  snapshot_id="lic@2026-07-29", source_url="https://x",
                  text_sha256="a" * 64,
                  attribution={"required": True, "string": "(c) Test"}, rights=rights)
    route = AccessRoute(id="cog", rendered=False, verification="verified_2026-07-29",
                        delivered_gsd_m=1.0,
                        discovery={"driver": "stac", "endpoint": "https://x"},
                        transport={"driver": "https", "auth": "none"},
                        raster={"driver": "cog"})
    prod = Product(id="dof050", geometry="ortho", native_gsd_m={"min": 1.0, "max": 1.0},
                   bands=["R", "G", "B"], bit_depth=8,
                   compression={"codec": "deflate", "lossy": False},
                   licence="lic@2026-07-29",
                   acquisition={"level": "tile", "precision": "day",
                                "provenance": "ttn5_formula"},
                   training_suitability={"rating": "preferred", "reasons": ["x"]},
                   access_routes=[route])
    return Registry(licences={"lic": lic},
                    sources=[Source(id="si_dof", name="GURS", block="si_neighbours",
                                    countries=["SI"], products=[prod])])


def _store(tmp_path):
    store = ProbeStore(tmp_path / "probes")
    store.write(ProbeRecord(
        run_id="run_1", source_id="si_dof", product_id="dof050", route_id="cog",
        started_utc="2026-07-29T00:00:00Z",
        checks=[CheckResult(name=n, status="pass") for n in GATING_CHECKS],
        route_probed=True))
    return store


def _boundaries():
    return CentroidRegion({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"name": "osrednjeslovenska"},
         "geometry": {"type": "Polygon", "coordinates": [
             [[-180.0, -85.0], [180.0, -85.0], [180.0, 85.0], [-180.0, 85.0],
              [-180.0, -85.0]]]}}]}, property_name="name")


# The plan's own risk R4: a share cap floors to zero for a tiny block target
# - floor(0.15 x 5) is 0, which rejects every crop on the survey cap. The
# production caps are used unchanged; the target is simply large enough for
# them to mean what they mean at pilot scale, matching test_corpus_plan_pool.
TARGET = 100


def _tiles(href, bbox=TILE_BBOX):
    return [SourceTile(source_id="si_dof", product_id="dof050", tile_id="t000",
                       bbox=bbox, tile_crs=CRS, native_gsd_m=1.0,
                       acquired_start=date(2023, 5, 4), acquired_end=date(2023, 5, 4),
                       acquired_precision="day", href=href)]


def _run(tmp_path, out_root=None, *, tiles_by_product=None, pool=None,
         stop_after_fetch=False):
    href = _smooth_tif(tmp_path / "src.tif")
    if tiles_by_product is None and pool is None:
        tiles_by_product = {("si_dof", "dof050"): _tiles(href)}
    return run_ingest(
        registry=_registry(), probe_store=_store(tmp_path),
        tiles_by_product=tiles_by_product,
        targets={"si_neighbours": TARGET}, seed=7, boundaries=_boundaries(),
        out_root=out_root or (tmp_path / "corpus"), pool=pool,
        stop_after_fetch=stop_after_fetch,
        driver_for=lambda e: (CogRaster(), _LocalTransport()), workers=2)


def test_ingest_writes_a_parquet_table_of_candidates(tmp_path):
    res = _run(tmp_path)
    assert res.parquet_path.name == CANDIDATES_FILENAME
    rows = read_parquet(res.parquet_path)
    assert len(rows) == 2
    assert {r.crop_id for r in rows} == {"dof050__epsg3794__450_98",
                                         "dof050__epsg3794__451_98"}


def test_every_candidate_carries_its_refetch_record(tmp_path):
    rows = read_parquet(_run(tmp_path).parquet_path)
    for r in rows:
        assert r.provenance.tile_id == "t000"
        assert r.provenance.licence_ref == "lic@2026-07-29"
        assert len(r.provenance.transform) == 6


def test_every_candidate_is_qc_scored_and_dedup_grouped(tmp_path):
    rows = read_parquet(_run(tmp_path).parquet_path)
    for r in rows:
        assert r.qc_status in ("pass", "reject")
        assert (r.qc_reasons == ()) == (r.qc_status == "pass")
        assert r.dedup_group != ""
    assert any(r.dedup_survivor for r in rows)


def test_a_clean_synthetic_crop_passes_qc(tmp_path):
    rows = read_parquet(_run(tmp_path).parquet_path)
    passing = [r for r in rows if r.qc_status == "pass"]
    assert passing, {r.crop_id: r.qc_reasons for r in rows}
    assert all(0.0 < r.quality_score <= 1.0 for r in passing)


def test_the_report_names_every_refusal_and_rejection_reason(tmp_path):
    res = _run(tmp_path)
    payload = json.loads(res.report_path.read_text())
    assert res.report_path.name == REPORT_FILENAME
    for key in ("pool_refusals", "cap_binds", "shortfalls", "fetch_rejections",
                "qc_rejections", "qc_gaps", "counts",
                # A stalled host must be legible AFTER the run, not only in a
                # watchdog dump: a shortfall caused by one dead endpoint and a
                # shortfall caused by missing coverage look identical without
                # these two.
                "fetch_host_timeouts", "fetch_permits_retired",
                "fetch_breaker_trips"):
        assert key in payload
    assert payload["fetch_host_timeouts"] == {}
    assert payload["fetch_permits_retired"] == {}
    # host -> WHY it was dropped, not a bare list of names: "this endpoint
    # stopped answering" and "we abandoned enough groups here that it has no
    # width left" call for different responses from an operator.
    assert payload["fetch_breaker_trips"] == {}
    assert payload["counts"]["candidates"] == 2
    assert any("watermark" in g.lower() for g in payload["qc_gaps"])


def test_a_stalled_hosts_counters_survive_into_the_report_file(tmp_path):
    """The empty case above proves the KEYS are written. It cannot prove the
    values survive, and a `host -> rule` map is exactly the shape that gets
    flattened to a list of names on the way through JSON - which would throw
    away the one thing that distinguishes a dead endpoint from a host that
    merely ran out of width."""
    res = _run(tmp_path)
    stalled = dataclasses.replace(
        res.fetch,
        host_timeouts={"nz_linz.example": 4, "swisstopo.example": 1},
        host_permits_retired={"nz_linz.example": 8},
        breaker_trips={"nz_linz.example": "permits_exhausted",
                       "swisstopo.example": "consecutive_timeouts"})
    path = ingest.write_ingest_report(dataclasses.replace(res, fetch=stalled),
                                      tmp_path / "stalled_report.json")
    payload = json.loads(path.read_text())
    assert payload["fetch_host_timeouts"] == {"nz_linz.example": 4,
                                              "swisstopo.example": 1}
    assert payload["fetch_permits_retired"] == {"nz_linz.example": 8}
    assert payload["fetch_breaker_trips"] == {
        "nz_linz.example": "permits_exhausted",
        "swisstopo.example": "consecutive_timeouts"}


def test_the_breaker_recovery_counters_survive_into_the_report_file(tmp_path):
    """`FetchReport` carries these; the report file did not.

    They were added to the dataclass on 2026-08-07 and never plumbed into the
    payload, so three consecutive production passes were judged on fields that
    do not exist on disk - and the question they were added to answer ("did the
    deferred phase recover anything?") stayed unanswerable while looking like a
    null result. `write_ingest_report` copies named keys, so a new field on the
    dataclass is invisible here until someone adds it, and nothing fails.
    """
    res = _run(tmp_path)
    recovered = dataclasses.replace(
        res.fetch,
        breaker_trips={"ign.example": "consecutive_timeouts"},
        breaker_recoveries={"ign.example": 1},
        deferred_retried=412,
        deferred_shed=37)
    path = ingest.write_ingest_report(dataclasses.replace(res, fetch=recovered),
                                      tmp_path / "recovered_report.json")
    payload = json.loads(path.read_text())

    assert payload["fetch_breaker_recoveries"] == {"ign.example": 1}, (
        "a host that was dropped and came back is not recorded, so the "
        "cooldown cannot be judged from the report")
    assert payload["fetch_deferred_retried"] == 412
    assert payload["fetch_deferred_shed"] == 37
    # trips must still be reported alongside: "dropped" and "dropped then
    # recovered" are different facts and one must not hide the other
    assert payload["fetch_breaker_trips"] == {"ign.example": "consecutive_timeouts"}


def test_ingest_is_resumable_and_reproducible(tmp_path):
    root = tmp_path / "corpus"
    first = _run(tmp_path, out_root=root)
    second = _run(tmp_path, out_root=root)
    assert second.fetch.written == 0 and second.fetch.skipped == 2
    assert read_parquet(first.parquet_path) == read_parquet(second.parquet_path)


# ── the fetch-only stop point: network here, CPU/GPU there ───────────────────
#
# The compute nodes reach IPv4-only hosts only through an institutional proxy
# and the login nodes have no GPU, so the network stage and the CPU/GPU stages
# must be able to run on DIFFERENT MACHINES. `stop_after_fetch` is the barrier
# between them and `pool.json` is what crosses it: discovery is itself a network
# call, and two machines' discovery can legitimately disagree (a STAC catalogue
# changes, a WMS advertises a new vintage, a manifest is re-cut), so the pool
# the fetch actually ran on is persisted and the resuming run consumes THAT
# rather than re-deriving one from its own view of the catalogues.

# A drifted discovery: the same tile id re-cut over twice the ground, so a
# REBUILT pool holds four crops where the fetched one holds two. This is what
# makes the tests below load-bearing rather than decorative - a resumed run
# that rebuilt its pool would both move the table and go back to the network.
DRIFTED_TILE_BBOX = (460_800.0, 99_328.0, 462_848.0, 101_376.0)


def _drifted(tmp_path):
    href = _smooth_tif(tmp_path / "drifted.tif", w=2048, h=2048)
    return {("si_dof", "dof050"): _tiles(href, bbox=DRIFTED_TILE_BBOX)}


def test_stop_after_fetch_leaves_the_crops_but_writes_no_candidate_table(tmp_path):
    root = tmp_path / "corpus"
    res = _run(tmp_path, out_root=root, stop_after_fetch=True)

    assert res.fetch.written == 2
    assert len(list((root / "crops").rglob("*.png"))) == 2
    assert res.candidates == ()
    assert res.parquet_path is None
    assert not (root / CANDIDATES_FILENAME).exists()


def test_the_fetch_only_report_records_the_fetch_and_its_liveness_fields(tmp_path):
    """The machine that did the fetching is the only one that can report on
    it, so the fetch-only run still writes `ingest_report.json` - counts and
    all three liveness fields included. `stopped_after` is what keeps a
    fetch-only report from reading like a run whose QC rejected everything:
    both carry zero candidates."""
    res = _run(tmp_path, stop_after_fetch=True)
    payload = json.loads(res.report_path.read_text())

    assert payload["stopped_after"] == "fetch"
    assert payload["counts"]["pool_entries"] == 2
    assert payload["counts"]["fetch_written"] == 2
    assert payload["counts"]["candidates"] == 0
    assert payload["fetch_rejections"] == {}
    for key in ("fetch_host_timeouts", "fetch_permits_retired",
                "fetch_breaker_trips"):
        assert key in payload, key


def test_the_fetch_only_report_survives_the_run_that_resumes_it(tmp_path):
    """Both runs write `ingest_report.json` into the SAME out_root - on this
    cluster the login and compute nodes share /ceph, so it is literally the
    same file - and the resuming run's fetch skipped everything, so its report
    carries `fetch_written: 0` and empty liveness fields. Overwriting is how a
    250k run that lost two hosts to the breaker ends with nothing anywhere
    recording that a host died: `fetch.py` says those fields are the only
    record. The fetch-only run therefore writes its report TWICE, and the
    second copy is one no later stage writes."""
    root = tmp_path / "corpus"
    fetched = _run(tmp_path, out_root=root, stop_after_fetch=True)
    assert fetched.fetch_report_path == root / FETCH_REPORT_FILENAME

    _run(tmp_path, out_root=root, pool=read_pool(root / POOL_FILENAME))

    resumed_payload = json.loads((root / REPORT_FILENAME).read_text())
    assert resumed_payload["counts"]["fetch_written"] == 0

    kept = json.loads((root / FETCH_REPORT_FILENAME).read_text())
    assert kept["stopped_after"] == "fetch"
    assert kept["counts"]["fetch_written"] == 2
    for key in ("fetch_host_timeouts", "fetch_permits_retired",
                "fetch_breaker_trips"):
        assert key in kept, key


def test_a_resumed_run_over_a_fetched_pool_refetches_nothing(tmp_path):
    """The per-crop sidecars carry resumability across the split exactly as
    they carry it across an interrupted run: every crop is already on disk, so
    the resuming machine touches no endpoint at all."""
    root = tmp_path / "corpus"
    _run(tmp_path, out_root=root, stop_after_fetch=True)

    resumed = _run(tmp_path, out_root=root, pool=read_pool(root / POOL_FILENAME))

    assert resumed.fetch.written == 0
    assert resumed.fetch.skipped == 2


def test_a_resumed_run_operates_on_the_persisted_pool_byte_for_byte(tmp_path):
    root = tmp_path / "corpus"
    fetched = _run(tmp_path, out_root=root, stop_after_fetch=True)

    # The resuming machine's own discovery disagrees with the fetching
    # machine's. It must not matter: the pool it fetched is the pool it works.
    resumed = _run(tmp_path, out_root=root, tiles_by_product=_drifted(tmp_path),
                   pool=read_pool(root / POOL_FILENAME))

    assert resumed.pool.entries == fetched.pool.entries
    round_tripped = tmp_path / "round_tripped.json"
    # Round-trip with the pool's own stamp. The stamp records which gate
    # discovered these crops, so it is part of the persisted pool, not part of
    # its contents - re-writing without it would compare the payload against a
    # different document and prove nothing about the entries.
    from data.aerial.corpus.plan_pool import read_pool_stamp
    write_pool(resumed.pool, round_tripped,
               stamp=read_pool_stamp(root / POOL_FILENAME))
    assert round_tripped.read_bytes() == (root / POOL_FILENAME).read_bytes()
    assert resumed.fetch.written == 0
    assert ({c.crop_id for c in resumed.candidates}
            == {e.crop_id for e in fetched.pool.entries})

    # ...and the drift really is a drift: rebuilding from it gives a different
    # pool over different ground, so the assertions above are not comparing a
    # fixture with itself.
    rebuilt = _run(tmp_path, out_root=tmp_path / "rebuilt",
                   tiles_by_product=_drifted(tmp_path), stop_after_fetch=True)
    assert len(rebuilt.pool.entries) == 4


def test_splitting_the_run_at_fetch_does_not_change_the_candidate_table(tmp_path):
    """Requirement 4: splitting the run must not change a single value. The
    resumed half rebuilds its records from the crop sidecars rather than from
    the fetch it never ran, so this compares the table column by column, not
    row counts."""
    whole = _run(tmp_path, out_root=tmp_path / "whole")

    split_root = tmp_path / "split"
    _run(tmp_path, out_root=split_root, stop_after_fetch=True)
    split = _run(tmp_path, out_root=split_root,
                 pool=read_pool(split_root / POOL_FILENAME))

    rows_whole = read_parquet(whole.parquet_path)
    rows_split = read_parquet(split.parquet_path)
    assert len(rows_whole) == 2
    assert [r.crop_id for r in rows_whole] == [r.crop_id for r in rows_split]
    for a, b in zip(rows_whole, rows_split):
        for field in dataclasses.fields(CropCandidate):
            assert getattr(a, field.name) == getattr(b, field.name), field.name
    # and, since every value survives, so does the file: same rows, same order,
    # same encoder, same bytes.
    assert whole.parquet_path.read_bytes() == split.parquet_path.read_bytes()


def test_nothing_from_an_ungated_product_reaches_the_table(tmp_path):
    """The gate is called at pool construction; a product with no probe
    record contributes no rows at all."""
    href = _smooth_tif(tmp_path / "src.tif")
    res = run_ingest(
        registry=_registry(), probe_store=ProbeStore(tmp_path / "empty"),
        tiles_by_product={("si_dof", "dof050"): _tiles(href)},
        targets={"si_neighbours": TARGET}, seed=7, boundaries=_boundaries(),
        out_root=tmp_path / "corpus",
        driver_for=lambda e: (CogRaster(), _LocalTransport()), workers=2)
    assert read_parquet(res.parquet_path) == ()
    assert res.pool.refusals


# --- the default boundary loader (ingest plan Task 14, Step 8) --------------
#
# Six of the nine Wave A sources carry no region field, so a production
# run_ingest with no explicit `boundaries=` must reach for the licensed admin
# layers rather than pass None straight through - passing None refuses every
# crop from those six sources, loudly and countably, but leaves the pool
# empty. The loader is monkeypatched here: the real one reads two GeoJSON
# layers off disk that a fresh clone does not have.
def test_boundaries_default_to_the_licensed_wave_a_layers(tmp_path,
                                                          monkeypatch):
    import data.aerial.corpus.boundaries as boundaries_module
    from data.aerial.corpus import ingest as ingest_module

    calls = []
    sentinel = _boundaries()

    def fake_loader():
        calls.append(True)
        return sentinel

    monkeypatch.setattr(boundaries_module, "load_wave_a_boundaries", fake_loader)

    seen = {}
    real_build_pool = ingest_module.build_pool

    def spy_build_pool(**kwargs):
        seen["boundaries"] = kwargs["boundaries"]
        return real_build_pool(**kwargs)

    monkeypatch.setattr(ingest_module, "build_pool", spy_build_pool)

    href = _smooth_tif(tmp_path / "src.tif")
    run_ingest(
        registry=_registry(), probe_store=_store(tmp_path),
        tiles_by_product={("si_dof", "dof050"): _tiles(href)},
        targets={"si_neighbours": TARGET}, seed=7,
        out_root=tmp_path / "corpus",
        driver_for=lambda e: (CogRaster(), _LocalTransport()), workers=2)

    assert calls, "run_ingest did not load the default boundary layers"
    assert seen["boundaries"] is sentinel


def test_an_explicit_boundary_resolver_is_not_overridden(tmp_path, monkeypatch):
    import data.aerial.corpus.boundaries as boundaries_module

    def refuse():
        raise AssertionError("the default loader must not run when boundaries "
                             "are passed explicitly")

    monkeypatch.setattr(boundaries_module, "load_wave_a_boundaries", refuse)
    assert len(read_parquet(_run(tmp_path).parquet_path)) == 2


def test_the_report_carries_the_tile_cache_statistics(tmp_path):
    """`FetchReport.cache_stats` is required, so the report must pass it
    through: one-fetch-per-source-tile is only auditable if the hit/miss
    counts reach the report."""
    res = _run(tmp_path)
    payload = json.loads(res.report_path.read_text())
    assert "cache" in payload
    assert set(payload["cache"]) >= {"hits", "misses"}
    assert res.fetch.cache_stats is not None


def test_a_pool_refusal_is_reported_with_its_reason(tmp_path):
    href = _smooth_tif(tmp_path / "src.tif")
    res = run_ingest(
        registry=_registry(), probe_store=ProbeStore(tmp_path / "empty"),
        tiles_by_product={("si_dof", "dof050"): _tiles(href)},
        targets={"si_neighbours": TARGET}, seed=7, boundaries=_boundaries(),
        out_root=tmp_path / "corpus",
        driver_for=lambda e: (CogRaster(), _LocalTransport()), workers=2)
    payload = json.loads(res.report_path.read_text())
    assert payload["pool_refusals"]
    entry = payload["pool_refusals"][0]
    assert entry["source_id"] == "si_dof"
    assert entry["product_id"] == "dof050"
    assert entry["reason"]
    assert payload["counts"]["candidates"] == 0


@pytest.mark.parametrize("key", ("dedup", "counts"))
def test_the_report_accounts_for_the_dedup_stages(tmp_path, key):
    payload = json.loads(_run(tmp_path).report_path.read_text())
    assert key in payload
    if key == "dedup":
        assert set(payload["dedup"]) >= {"geographic", "perceptual",
                                         "total_removed"}


# ── dedup's parallel pHash path is actually reached in production ─────────────
#
# dedup_with_report only builds a process pool for representative hashes when
# it is given out_root - the closure `png_loader(out_root)` cannot itself cross
# a process boundary, so out_root has to be handed to the pool separately. A
# run_ingest call site that forgets out_root= is a silent no-op: dedup still
# works, byte-for-byte, but every hash goes back to computing inline in this
# process, and the 3.3 h -> ~0.10 h speedup at 250k this task exists for never
# happens. This spies on the ingest module's own dedup_with_report to prove the
# production call site actually passes it, rather than merely asserting on
# output that would look identical either way.
def test_run_ingest_wires_dedup_through_the_process_pool(tmp_path, monkeypatch):
    from data.aerial.corpus import ingest as ingest_module

    seen = {}
    real_dedup_with_report = ingest_module.dedup_with_report

    def spy_dedup_with_report(*args, **kwargs):
        seen["out_root"] = kwargs.get("out_root")
        seen["workers"] = kwargs.get("workers")
        return real_dedup_with_report(*args, **kwargs)

    monkeypatch.setattr(ingest_module, "dedup_with_report", spy_dedup_with_report)

    href = _smooth_tif(tmp_path / "src.tif")
    root = tmp_path / "corpus"
    run_ingest(
        registry=_registry(), probe_store=_store(tmp_path),
        tiles_by_product={("si_dof", "dof050"): _tiles(href)},
        targets={"si_neighbours": TARGET}, seed=7, boundaries=_boundaries(),
        out_root=root, driver_for=lambda e: (CogRaster(), _LocalTransport()),
        workers=2, dedup_workers=3)

    assert seen, "run_ingest never called dedup_with_report"
    assert seen["out_root"] == root, (
        "run_ingest did not pass out_root to dedup_with_report - the parallel "
        "pHash path is unreachable in production")
    assert seen["workers"] == 3, (
        "run_ingest's dedup_workers did not reach dedup_with_report's workers")


# ── QC gets every read a mosaicked crop was assembled from ────────────────────
def _mosaic_record():
    """A crop cut from two source sheets meeting inside it, with the real
    geometry of dof050__epsg3794__451_100 from the first complete live run.
    The primary read owes the crop only its southern 600 m."""
    bbox = (461_824.0, 102_400.0, 462_848.0, 103_424.0)
    reads = tuple(
        Provenance(source_id="si_dof", product_id="dof050", route_id="r",
                   tile_id=tid, native_window=window, level=None,
                   transform=transform, crs=CRS, source_file_sha256=None,
                   licence_ref="lic@2026-07-29", route_rendered=False,
                   delivered_gsd_m=0.5)
        for tid, transform, window in (
            ("E0644", (0.5, 0.0, 461_824.0, 0.0, -0.5, 103_000.0), (148, 0, 2048, 1200)),
            ("E0634", (0.5, 0.0, 461_824.0, 0.0, -0.5, 103_424.0), (148, 5152, 2048, 848)),
        ))
    return IngestRecord(
        crop_id="dof050__epsg3794__451_100", source_id="si_dof", product_id="dof050", route_id="r",
        tile_id="E0644", block="si_neighbours", provider="GURS",
        survey_id="s", admin_region="SI", crs=CRS, bbox=bbox,
        centroid_lonlat=(14.0, 46.0), spatial_cell_id="sc", split_block_id="sb",
        geo_identity="g", canonical_crop_hash="h", native_gsd_m=0.5,
        delivered_gsd_m=0.5, acquired_start=date(2023, 1, 1),
        acquired_end=date(2023, 12, 31), acquired_precision="year",
        valid_fraction=1.0, png_path="c.png", provenance=reads[0],
        licence_ref="lic@2026-07-29", route_rendered=False, geometry="ortho",
        provenances=reads)


def test_qc_is_handed_every_read_a_mosaicked_crop_was_assembled_from(monkeypatch,
                                                                    tmp_path):
    """The wiring that makes the orthorectification fix real. Each read of a
    mosaicked crop is clipped to its OWN tile's ground, so handing QC the
    primary alone reads the other tiles' share as ground the source never
    delivered - 48 of 242 crops on the first complete live run, all 14
    ch_swisstopo among them. Without this line the check is measuring a
    quarter of the delivery."""
    record = _mosaic_record()
    monkeypatch.setattr(ingest, "load_rgb",
                        lambda root, rec: np.zeros((8, 8, 3), np.uint8))
    monkeypatch.setattr(ingest, "load_valid_mask",
                        lambda root, rec: np.ones((8, 8), bool))
    seen = {}

    def _spy(rgb, valid, **kwargs):
        seen.update(kwargs)
        return run_qc(rgb, valid, **kwargs)

    monkeypatch.setattr(ingest, "run_qc", _spy)
    out = ingest.qc_candidates([record], out_root=tmp_path)
    assert seen["provenances"] == record.provenances
    assert "orthorectification_error" not in out[0].qc_reasons


def test_a_single_tile_crop_still_reaches_qc_with_its_one_read(monkeypatch,
                                                              tmp_path):
    """Records written before crops could span tiles carry no `provenances`.
    They must reach QC as their one primary read, not as an empty set - which
    the check refuses outright."""
    record = dataclasses.replace(_mosaic_record(), provenances=())
    monkeypatch.setattr(ingest, "load_rgb",
                        lambda root, rec: np.zeros((8, 8, 3), np.uint8))
    monkeypatch.setattr(ingest, "load_valid_mask",
                        lambda root, rec: np.ones((8, 8), bool))
    seen = {}

    def _spy(rgb, valid, **kwargs):
        seen.update(kwargs)
        return run_qc(rgb, valid, **kwargs)

    monkeypatch.setattr(ingest, "run_qc", _spy)
    ingest.qc_candidates([record], out_root=tmp_path)
    assert seen["provenances"] == (record.provenance,)


# ── QC in a process pool ───────────────────────────────────────────────────
def _written_records(tmp_path, n=9):
    """Write `n` real crop PNGs, their valid masks, and their sidecars under
    `tmp_path`, and return the `IngestRecord`s that describe them.

    Genuinely loadable, not mocked: the point of the determinism test is that
    a worker subprocess can load these off disk exactly as the parent would,
    so `load_rgb`/`load_valid_mask` must find real files at `record.png_path`
    and `valid_mask_path(record)`.
    """
    records = []
    for i in range(n):
        # The crop lattice (`corpus.lattice`) recovers a crop's footprint from
        # its id alone, and `CropCandidate` enforces that the bbox agrees -
        # so the bbox below is the lattice's own arithmetic for cell
        # (450 + i, 98), not an arbitrary offset.
        ix, iy = 450 + i, 98
        crop_id = f"dof050__epsg3794__{ix}_{iy}"
        bbox = (ix * 1024.0, iy * 1024.0, (ix + 1) * 1024.0, (iy + 1) * 1024.0)
        rel_png = f"crops/si_neighbours/sb/{crop_id}.png"
        y, x = np.mgrid[0:CROP_PX, 0:CROP_PX].astype(np.float64)
        base = (110.0 + 35.0 * np.sin((x + i) / 21.0)
                + 28.0 * np.cos((y + i) / 17.0) + 9.0 * np.sin((x + y) / 6.0))
        base = base + np.random.default_rng(100 + i).normal(
            0.0, 2.0, size=(CROP_PX, CROP_PX))
        rgb = np.stack([np.clip(base + 10.0, 0, 255), np.clip(base, 0, 255),
                        np.clip(base - 10.0, 0, 255)], axis=-1).astype(np.uint8)
        png_path = tmp_path / rel_png
        png_path.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(rgb, mode="RGB").save(png_path)

        provenance = Provenance(
            source_id="si_dof", product_id="dof050", route_id="r",
            tile_id=f"t{i:03d}", native_window=(0, 0, CROP_PX, CROP_PX),
            level=None,
            transform=(1.0, 0.0, bbox[0], 0.0, -1.0, bbox[3]),
            crs=CRS, source_file_sha256=None, licence_ref="lic@2026-07-29",
            route_rendered=False, delivered_gsd_m=1.0)
        record = IngestRecord(
            crop_id=crop_id, source_id="si_dof", product_id="dof050",
            route_id="r", tile_id=provenance.tile_id, block="si_neighbours",
            provider="GURS", survey_id="s", admin_region="SI", crs=CRS,
            bbox=bbox, centroid_lonlat=(14.0 + i * 0.001, 46.0),
            spatial_cell_id="sc", split_block_id="sb", geo_identity=f"g{i}",
            canonical_crop_hash=f"h{i}", native_gsd_m=1.0, delivered_gsd_m=1.0,
            acquired_start=date(2023, 1, 1), acquired_end=date(2023, 12, 31),
            acquired_precision="year", valid_fraction=1.0, png_path=rel_png,
            provenance=provenance, licence_ref="lic@2026-07-29",
            route_rendered=False, geometry="ortho", provenances=(provenance,))

        # Fully valid, written for realism though its absence would mean the
        # same thing - see `load_valid_mask`.
        mask = np.full((CROP_PX, CROP_PX), 255, dtype=np.uint8)
        mask_path = tmp_path / valid_mask_path(record)
        mask_path.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(mask, mode="L").save(mask_path)

        write_ingest_record(record, png_path.with_suffix(".json"))
        records.append(record)
    return tuple(records)


def test_parallel_qc_returns_exactly_what_serial_qc_returns(tmp_path):
    """The invariant that makes 'faster without affecting quality' checkable.

    Same records, same out_root, one worker versus four - the full
    CropCandidate tuple must be equal, field for field and in the same
    order, because candidates.parquet is built straight from it.
    """
    records = _written_records(tmp_path, n=9)

    serial = ingest.qc_candidates(records, out_root=tmp_path, workers=1)
    parallel = ingest.qc_candidates(records, out_root=tmp_path, workers=4)

    assert parallel == serial
    assert [c.crop_id for c in parallel] == [r.crop_id for r in records]


def test_the_breaker_bounds_are_reachable_from_a_caller(tmp_path, monkeypatch):
    """`group_timeout_s` and `host_failure_limit` decide whether a slow source
    survives its own reads, and until now neither could be set from outside
    `fetch_pool`: `run_ingest` accepted `workers` and `max_in_flight` and
    nothing else, so every production run used the defaults whatever the source.

    That cost 6,077 crops on 2026-08-14. swisstopo reads ~105 Mpx per 1 Mpx
    crop and cannot use its overviews (`overview_fidelity: unusable`), so three
    CONSECUTIVE slow groups - the default limit - is easy to reach on a source
    that is working exactly as designed, and the whole backlog sheds behind it.
    """
    from data.aerial.corpus import fetch as fetch_module

    seen = {}

    def spy(entries, **kwargs):
        seen.update(kwargs)
        raise _StopIngest

    monkeypatch.setattr(fetch_module, "fetch_pool", spy)
    monkeypatch.setattr("data.aerial.corpus.ingest.fetch_pool", spy)
    try:
        run_ingest(registry=_registry(), probe_store=_store(tmp_path),
                   tiles_by_product={("si_dof", "dof050"): _tiles(None)},
                   targets={"si_neighbours": TARGET}, seed=7,
                   boundaries=_boundaries(), out_root=tmp_path / "corpus",
                   stop_after_fetch=True, workers=2,
                   group_timeout_s=1800.0, host_failure_limit=9,
                   driver_for=lambda e: (None, None))
    except _StopIngest:
        pass
    assert seen.get("group_timeout_s") == 1800.0
    assert seen.get("host_failure_limit") == 9


class _StopIngest(Exception):
    """Stops the run at the fetch call, which is all this test is about."""
