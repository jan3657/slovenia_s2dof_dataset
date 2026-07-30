"""End-to-end ingest: pool -> fetch -> QC -> dedup -> Parquet.

Offline: the tiles are real GeoTIFFs in tmp_path, read through CogRaster with
a local transport stub.

    python -m pytest data/aerial/tests/test_corpus_ingest.py -v
"""
from __future__ import annotations

import json
from datetime import date

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from data.aerial.corpus.attribution import CentroidRegion
from data.aerial.corpus.candidate import read_parquet
from data.aerial.corpus.ingest import (
    CANDIDATES_FILENAME, REPORT_FILENAME, run_ingest,
)
from data.aerial.drivers.raster.cog import CogRaster
from data.aerial.probe.checks import GATING_CHECKS, CheckResult
from data.aerial.probe.runner import ProbeRecord, ProbeStore
from data.aerial.sources.schema import (
    RIGHTS, AccessRoute, Licence, Product, Registry, Source,
)
from data.aerial.types import SourceTile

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


def _tiles(href):
    return [SourceTile(source_id="si_dof", product_id="dof050", tile_id="t000",
                       bbox=TILE_BBOX, tile_crs=CRS, native_gsd_m=1.0,
                       acquired_start=date(2023, 5, 4), acquired_end=date(2023, 5, 4),
                       acquired_precision="day", href=href)]


def _run(tmp_path, out_root=None):
    href = _smooth_tif(tmp_path / "src.tif")
    return run_ingest(
        registry=_registry(), probe_store=_store(tmp_path),
        tiles_by_product={("si_dof", "dof050"): _tiles(href)},
        targets={"si_neighbours": TARGET}, seed=7, boundaries=_boundaries(),
        out_root=out_root or (tmp_path / "corpus"),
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
                "qc_rejections", "qc_gaps", "counts"):
        assert key in payload
    assert payload["counts"]["candidates"] == 2
    assert any("watermark" in g.lower() for g in payload["qc_gaps"])


def test_ingest_is_resumable_and_reproducible(tmp_path):
    root = tmp_path / "corpus"
    first = _run(tmp_path, out_root=root)
    second = _run(tmp_path, out_root=root)
    assert second.fetch.written == 0 and second.fetch.skipped == 2
    assert read_parquet(first.parquet_path) == read_parquet(second.parquet_path)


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
