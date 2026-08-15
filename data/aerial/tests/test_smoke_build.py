"""Smoke build diagnostics and calibration tests.

    python -m pytest data/aerial/tests/test_smoke_build.py -v
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from PIL import Image

from data.aerial.corpus.candidate import CropCandidate
from data.aerial.corpus.plan_pool import PoolRefusal, PoolResult, write_pool
from data.aerial.corpus.package import build_stamp

# These tests resume a pool under the default (release) profile, so the pool
# must carry the stamp a real discovery run now writes. An UNSTAMPED pool is
# refused into a release build on purpose - see check_resumed_pool_profile.
_RELEASE_STAMP = build_stamp("release")
from data.aerial.types import Provenance


def _prov(source_id="si_dof", product_id="dof050"):
    return Provenance(
        source_id=source_id,
        product_id=product_id,
        route_id="r",
        tile_id="t",
        native_window=(0, 0, 2048, 2048),
        level=None,
        transform=(0.5, 0.0, 460_800.0, 0.0, -0.5, 101_376.0),
        crs="EPSG:3794",
        source_file_sha256=None,
        licence_ref="lic@2026-07-29",
        route_rendered=False,
        delivered_gsd_m=0.5,
    )


def _row(
    crop_id="dof050__epsg3794__450_98",
    bbox=(460_800.0, 100_352.0, 461_824.0, 101_376.0),
    crs="EPSG:3794",
    source_id="si_dof",
    product_id="dof050",
    native_gsd_m=0.5,
    start=date(2023, 5, 4),
    qc_status="pass",
    qc_reasons=(),
    png_path=None,
    survey_id="s",
):
    """Create a test CropCandidate."""
    return CropCandidate(
        crop_id=crop_id,
        source_id=source_id,
        product_id=product_id,
        route_id="r",
        tile_id="t",
        block="si_neighbours",
        provider="GURS",
        survey_id=survey_id,
        admin_region="SI-osrednjeslovenska",
        crs=crs,
        bbox=bbox,
        centroid_lonlat=(14.5, 46.05),
        spatial_cell_id="epsg3794_10000_46_10",
        split_block_id="epsg3794_20000_23_5",
        geo_identity=f"{crs}|{bbox}|{start}",
        canonical_crop_hash="c" * 64,
        native_gsd_m=native_gsd_m,
        delivered_gsd_m=native_gsd_m,
        acquired_start=start,
        acquired_end=start,
        acquired_precision="day",
        valid_fraction=1.0,
        qc_status=qc_status,
        qc_reasons=qc_reasons,
        quality_score=0.5 if qc_status == "pass" else 0.0,
        dedup_group="",
        dedup_survivor=False,
        png_path=png_path or f"crops/{crop_id}_{start.isoformat()}.png",
        provenance=_prov(source_id, product_id),
        licence_ref="lic@2026-07-29",
        route_rendered=False,
    )


def _tile(i):
    """Create a simple test RGB tile for image i."""
    import numpy as np

    # Create distinct tiles so pHash distinguishes them
    arr = np.zeros((256, 256, 3), dtype=np.uint8)
    # Vary by index to create different patterns
    arr[:, :, 0] = (i * 23) % 256
    arr[:, :, 1] = (i * 17) % 256
    arr[:, :, 2] = (i * 31) % 256
    return arr


def _passing_candidates(tmp_path: Path, n: int = 40):
    """Create n passing candidates with real PNG files on disk."""
    rows = []
    for i in range(n):
        col, r = 400 + i % 20, 100 + i // 20
        crop_id = f"dof050__epsg3794__{col}_{r}"
        bbox = (col * 1024.0, r * 1024.0, (col + 1) * 1024.0, (r + 1) * 1024.0)
        # Vary source_id so we get both same-source and cross-source pairs
        source_id = "si_dof" if i % 2 == 0 else "ch_swisstopo"
        row = _row(crop_id=crop_id, bbox=bbox, source_id=source_id)
        rows.append(row)
        # Write the PNG file
        path = tmp_path / row.png_path
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(_tile(i), mode="RGB").save(path)
    return rows


def test_calibration_pair_count_is_bounded_by_the_sample(tmp_path):
    """All-pairs is 31bn at 250k. The sample is what keeps it finite.

    Also asserts the seed reproduces the same sample, because a calibration
    number nobody can reproduce is not a measurement.
    """
    from scripts.smoke_build import dedup_measurements

    rows = _passing_candidates(tmp_path, n=40)

    a: dict = {}
    dedup_measurements(rows, tmp_path, a, sample=10, seed=7)
    b: dict = {}
    dedup_measurements(rows, tmp_path, b, sample=10, seed=7)

    assert a["dedup_measurement"]["crops_compared"] == 10
    assert a["dedup_measurement"]["phash_hamming"]["n"] == 10 * 9 // 2
    assert a["dedup_measurement"]["sample_seed"] == 7
    assert a["dedup_measurement"] == b["dedup_measurement"]


# ── the fetch-only stop point, at the CLI ────────────────────────────────────
#
# The two halves of a split run, each exercised through `main` because that is
# where the wiring can be wrong: a stop that returns too late reads a candidate
# table that was never written, and a resume that runs discovery anyway defeats
# the persisted pool it was supposed to honour. Discovery is stubbed - no test
# reaches the network - which leaves the pool empty, so these assert on the
# CONTROL FLOW and the artefacts, not on crops.


def test_stop_after_fetch_returns_before_any_candidate_table_is_read(tmp_path,
                                                                     monkeypatch):
    import data.aerial.corpus.boundaries as boundaries_module
    import scripts.smoke_build as smoke

    monkeypatch.setattr(boundaries_module, "load_wave_a_boundaries", lambda: None)
    monkeypatch.setattr(smoke, "discover", lambda plans, report: {})

    rc = smoke.main(["--out", str(tmp_path), "--limit", "10",
                     "--stop-after", "fetch", "--skip-calibrate"])

    assert rc == 0
    assert not (tmp_path / "candidates.parquet").exists()
    payload = json.loads((tmp_path / "ingest_report.json").read_text())
    assert payload["stopped_after"] == "fetch"
    # the pool it fetched, written down for whichever machine resumes
    assert (tmp_path / "pool.json").exists()
    # and both reports in a second copy the resume does not write, so the
    # fetch's own record survives a resume into the same directory
    assert json.loads((tmp_path / "ingest_report.fetch.json").read_text()) == payload
    assert json.loads(
        (tmp_path / "smoke_report.fetch.json").read_text())["stopped_after"] == "fetch"


def test_resume_fetched_skips_discovery_and_works_the_persisted_pool(tmp_path,
                                                                     monkeypatch):
    from data.aerial.corpus import ingest as ingest_module
    import scripts.smoke_build as smoke

    def refuse(plans, report):
        raise AssertionError("a resumed run must not re-run discovery: it is a "
                             "second network call and may answer differently")

    monkeypatch.setattr(smoke, "discover", refuse)
    write_pool(PoolResult(entries=(),
                          refusals=(PoolRefusal("si_dof", "dof050", "no_tiles_discovered"),),
                          cap_binds={"provider": 3}, shortfalls={"naip": 5}),
               tmp_path / "pool.json", stamp=_RELEASE_STAMP)

    seen: dict = {}
    real_run_ingest = ingest_module.run_ingest

    def spy_run_ingest(**kwargs):
        seen.update(kwargs)
        return real_run_ingest(**kwargs)

    monkeypatch.setattr(ingest_module, "run_ingest", spy_run_ingest)

    rc = smoke.main(["--out", str(tmp_path), "--limit", "10",
                     "--resume-fetched", "--stop-after", "ingest"])

    assert rc == 0
    assert seen["tiles_by_product"] is None
    assert seen["pool"] is not None
    # the persisted pool's own findings, not a re-derived pool's: only the
    # machine that built it knows why a product contributed nothing
    payload = json.loads((tmp_path / "ingest_report.json").read_text())
    assert payload["pool_refusals"] == [{"source_id": "si_dof",
                                         "product_id": "dof050",
                                         "reason": "no_tiles_discovered"}]
    assert payload["cap_binds"] == {"provider": 3}
    assert payload["shortfalls"] == {"naip": 5}


# ── refusing to resume an incomplete fetch ───────────────────────────────────
#
# Crops shed as `fetch_timeout` or `host_circuit_open` are deliberately NOT
# persisted, so a resumed run retries them. On a machine that cannot reach the
# endpoint that retry does not fail harmlessly. Measured on this cluster with
# every proxy variable cleared, against a real NAIP blob URL, classified by
# `fetch.is_resolve_timeout` itself:
#
#     ConnectTimeout -> MaxRetryError -> ConnectTimeoutError -> TimeoutError
#     is_resolve_timeout: False   =>   read_failed, .reject.json WRITTEN
#
# The name resolves - NAIP has an A record - it is the ROUTE that is missing,
# so this is a TCP connect timeout and not a resolve timeout, and `_reject`
# persists it. The crop is then retired until someone deletes the sidecar by
# hand, and on the next resume it comes back as `skipped`, which `rejections`
# does not count at all. NAIP is the largest block in the corpus. So the guard
# refuses by default and `--allow-incomplete` is the escape hatch.


def _pool_entry(crop_id="dof050__epsg3794__450_98", href="https://ipi.example/x"):
    from data.aerial.corpus.plan_pool import PoolEntry
    from data.aerial.types import SourceTile

    tile = SourceTile(source_id="si_dof", product_id="dof050", tile_id="t000",
                      bbox=(460_800.0, 100_352.0, 462_848.0, 101_376.0),
                      tile_crs="EPSG:3794", native_gsd_m=1.0,
                      acquired_start=date(2023, 5, 4), acquired_end=date(2023, 5, 4),
                      acquired_precision="day", href=href)
    return PoolEntry(
        crop_id=crop_id, source_id="si_dof", product_id="dof050", route_id="cog",
        tile_id="t000", block="si_neighbours", provider="GURS", survey_id="s",
        admin_region="SI-osrednjeslovenska", crs="EPSG:3794",
        bbox=(460_800.0, 100_352.0, 461_824.0, 101_376.0),
        centroid_lonlat=(14.5, 46.05), spatial_cell_id="sc", split_block_id="sb",
        native_gsd_m=1.0, delivered_gsd_m=1.0, acquired_start=date(2023, 5, 4),
        acquired_end=date(2023, 5, 4), acquired_precision="day",
        licence_ref="lic@2026-07-29", route_rendered=False, geometry="ortho",
        declared_bands=("R", "G", "B"), href=href, tile=tile)


class _ReachedIngest(Exception):
    """Raised by a stubbed `run_ingest` so a test can prove the guard let the
    run THROUGH without the run then touching a driver."""


def _stub_ingest(monkeypatch):
    from data.aerial.corpus import ingest as ingest_module

    def stop_here(**kwargs):
        raise _ReachedIngest

    monkeypatch.setattr(ingest_module, "run_ingest", stop_here)


def test_unfetched_entries_are_counted_by_host(tmp_path):
    """A crop is done when it has EITHER sidecar: the record of a successful
    fetch, or the record of a rejection the fetch persisted. Anything else was
    never fetched."""
    from data.aerial.corpus.fetch import crop_png_path
    import scripts.smoke_build as smoke

    done, rejected, missing = (
        _pool_entry("dof050__epsg3794__450_98", "https://a.example/x"),
        _pool_entry("dof050__epsg3794__451_98", "https://a.example/x"),
        _pool_entry("dof050__epsg3794__452_98", "https://b.example/x"))
    for entry, suffix in ((done, ".json"), (rejected, ".reject.json")):
        png = tmp_path / crop_png_path(entry)
        png.parent.mkdir(parents=True, exist_ok=True)
        png.with_name(f"{entry.crop_id}{suffix}").write_text("{}")

    assert smoke.unfetched_by_host(tmp_path, [done, rejected, missing]) == {
        "b.example": 1}


def test_fetched_only_keeps_exactly_the_crops_that_are_on_disk(tmp_path):
    """`--fetched-only` restricts the pool to crops that already exist.

    The milestone build runs the downstream stages over a fetch that is
    deliberately incomplete. Resuming it normally would RETRY every unfetched
    entry, and a retry this node cannot route persists a `read_failed` that
    retires the crop for good - the mechanism that permanently lost 165 good
    crops once already. Restricting the pool means the fetch stage has nothing
    to attempt, so the downstream stages run over exactly what is on disk and
    nothing is retired to get there.

    A crop that was REJECTED is not on disk as a crop, so it is dropped too:
    the pool this leaves behind is the set of crops that have pixels.
    """
    from data.aerial.corpus.fetch import crop_png_path
    import scripts.smoke_build as smoke

    done, rejected, missing = (
        _pool_entry("dof050__epsg3794__450_98", "https://a.example/x"),
        _pool_entry("dof050__epsg3794__451_98", "https://a.example/x"),
        _pool_entry("dof050__epsg3794__452_98", "https://b.example/x"))
    for entry, suffix in ((done, ".json"), (rejected, ".reject.json")):
        png = tmp_path / crop_png_path(entry)
        png.parent.mkdir(parents=True, exist_ok=True)
        png.with_name(f"{entry.crop_id}{suffix}").write_text("{}")

    kept = smoke.filter_pool_to_fetched(tmp_path, [done, rejected, missing])
    assert [e.crop_id for e in kept] == [done.crop_id]


def test_fetched_only_on_an_empty_tree_is_an_error_not_an_empty_build(tmp_path):
    """Nothing on disk means the wrong --out, not a corpus of zero crops."""
    import pytest
    import scripts.smoke_build as smoke

    entry = _pool_entry("dof050__epsg3794__450_98", "https://a.example/x")
    with pytest.raises(SystemExit, match="no crops on disk"):
        smoke.filter_pool_to_fetched(tmp_path, [entry])


def test_resume_fetched_refuses_an_incomplete_fetch(tmp_path, monkeypatch):
    import pytest
    import scripts.smoke_build as smoke

    monkeypatch.setattr(smoke, "discover", lambda plans, report: {})
    _stub_ingest(monkeypatch)
    write_pool(PoolResult(entries=(_pool_entry(),), refusals=(), cap_binds={},
                          shortfalls={}), tmp_path / "pool.json",
               stamp=_RELEASE_STAMP)

    with pytest.raises(SystemExit) as caught:
        smoke.main(["--out", str(tmp_path), "--limit", "10", "--resume-fetched"])

    message = str(caught.value)
    assert "1 of 1" in message
    # what it costs, not just that it stopped
    assert "read_failed" in message and "--allow-incomplete" in message
    # which hosts are short, so one dead endpoint is distinguishable from a
    # broad shortfall without opening anything
    assert "ipi.example" in message


def test_allow_incomplete_lets_an_incomplete_resume_through(tmp_path, monkeypatch):
    import pytest
    import scripts.smoke_build as smoke

    monkeypatch.setattr(smoke, "discover", lambda plans, report: {})
    _stub_ingest(monkeypatch)
    write_pool(PoolResult(entries=(_pool_entry(),), refusals=(), cap_binds={},
                          shortfalls={}), tmp_path / "pool.json",
               stamp=_RELEASE_STAMP)

    with pytest.raises(_ReachedIngest):
        smoke.main(["--out", str(tmp_path), "--limit", "10", "--resume-fetched",
                    "--allow-incomplete"])


def test_resume_fetched_without_a_persisted_pool_refuses(tmp_path, monkeypatch):
    """Loudly, not by quietly rebuilding: a silently re-derived pool is the one
    failure this whole mechanism exists to prevent."""
    import pytest
    import scripts.smoke_build as smoke

    monkeypatch.setattr(smoke, "discover", lambda plans, report: {})

    with pytest.raises(SystemExit, match="pool"):
        smoke.main(["--out", str(tmp_path), "--limit", "10", "--resume-fetched"])


# ── the cover stage must report what it lost ─────────────────────────────────

def test_cover_labels_survives_a_wedged_bucket_and_says_what_it_lost(monkeypatch,
                                                                    tmp_path):
    """The 2026-08-01 rehearsal sat in this stage for 5 h 24 m, so no `cover`
    entry ever reached `smoke_report.json` at all. A stage that loses cover
    labels must finish and name the loss - `failed` alone cannot tell a dead
    endpoint from a handful of crops on a tile boundary.

    An empty mirror, so this is the BUCKET wedging (Task 14): with tiles on
    disk the stage would not reach the bucket at all, and the test would be
    asserting about whichever machine it ran on."""
    import threading

    import rasterio
    import scripts.smoke_build as smoke

    monkeypatch.setenv("AERIAL_WORLDCOVER_DIR", str(tmp_path / "no-mirror"))
    release = threading.Event()

    def wedged_open(path, *a, **kw):
        release.wait(30)
        raise AssertionError("a wedged /vsis3 read must have been abandoned")

    monkeypatch.setattr(rasterio, "open", wedged_open)
    rows = [_row(crop_id=f"dof050__epsg3794__{450 + i}_98",
                 bbox=((450 + i) * 1024.0, 98 * 1024.0,
                       (451 + i) * 1024.0, 99 * 1024.0))
            for i in range(5)]
    report: dict = {}
    try:
        # `workers=1` because THIS test is about the strict guarantee: a
        # wedged bucket must stop reads being ISSUED, not merely unlabelled.
        # The parallel default spends a bounded amount of that on purpose and
        # is covered by its own test below.
        out = smoke.cover_labels(rows, report, timeout_s=0.2, stall_limit=2,
                                 workers=1)
    finally:
        release.set()

    assert out == {}
    entry = report["cover"]
    assert entry["labelled"] == 0
    assert entry["failed"] == 5
    assert entry["read_timeouts"] == 2
    assert entry["abandoned"] == 3
    assert entry["failure_reasons"]["CoverReadTimeout"] == 2
    assert entry["failure_sample"]


def test_the_bounded_read_still_sees_the_stages_gdal_configuration(monkeypatch,
                                                                   tmp_path):
    """The deadline runs the read on its own thread, and rasterio's env
    bookkeeping (`rasterio.env.local`) is THREAD-LOCAL. A guard built this way
    could easily leave the stage's AWS and timeout options behind on the main
    thread - which would be this bug again, a fix that never reaches its call
    site. Assert the wiring where it lands: inside `rasterio.open`.

    Pointed at an EMPTY mirror on purpose (Task 14). The stage now prefers a
    local tile, so on a machine where `scripts/fetch_worldcover_tiles.py` has
    been run this test would exercise a file open and assert nothing about the
    /vsis3 wiring at all - passing or failing on whether 11.6 GB happened to be
    on disk. The remote path is what this test is about, so it is asked for."""
    import threading

    import rasterio
    from rasterio.env import get_gdal_config
    import scripts.smoke_build as smoke

    monkeypatch.setenv("AERIAL_WORLDCOVER_DIR", str(tmp_path / "no-mirror"))
    seen: dict = {}

    def watching_open(path, *a, **kw):
        seen["path"] = path
        seen["thread"] = threading.current_thread().name
        seen["no_sign"] = get_gdal_config("AWS_NO_SIGN_REQUEST")
        seen["timeout"] = get_gdal_config("GDAL_HTTP_TIMEOUT")
        seen["connect"] = get_gdal_config("GDAL_HTTP_CONNECTTIMEOUT")
        raise OSError("the wiring is the assertion; no bytes wanted")

    monkeypatch.setattr(rasterio, "open", watching_open)
    row = _row(bbox=(450 * 1024.0, 98 * 1024.0, 451 * 1024.0, 99 * 1024.0),
               crop_id="dof050__epsg3794__450_98")
    report: dict = {}

    assert smoke.cover_labels([row], report) == {}
    assert seen["thread"] != "MainThread"
    assert seen["path"].startswith("/vsis3/esa-worldcover/")
    assert seen["no_sign"] == "YES"
    assert int(seen["timeout"]) > 0
    assert int(seen["connect"]) > 0
    assert report["cover"]["failure_reasons"] == {"OSError": 1}


def test_help_renders():
    """`--help` is how an operator finds `--national` and `--stop-after`, and
    it crashed: argparse runs every help string through `%`-formatting, so a
    literal per-cent sign in one of them (`45%` in `--no-cover-refine`) raised
    `TypeError: %o format: an integer is required, not dict` and the tool had
    no usable help at all. Cheap to pin, and the next `%` will be caught here
    rather than by whoever next reaches for the flag."""
    import data.aerial.corpus  # noqa: F401 - keeps the import style of the file
    from scripts import smoke_build as smoke_mod

    assert "--national" in smoke_mod.build_parser().format_help()


# --- source expansion: AT BEV -------------------------------------------
def test_at_bev_has_an_aoi_plan_so_the_gate_admits_it():
    """The gate passes `at_bev/dop_rgb` under `private_research`, and until now
    `build_plans()` had no plan for it - so every run either refused outright
    ("no AOI plan for release-ready product(s)") or had to name its sources
    explicitly to route around it.

    Austria is the single best source for what M1 is shortest on: it is alpine
    AND urban, which is the mountain and built supply in one country.
    """
    import scripts.smoke_build as smoke

    plans = {p.key: p for p in smoke.build_plans()}
    assert "at_bev/dop_rgb" in plans, sorted(plans)
    plan = plans["at_bev/dop_rgb"]
    assert plan.discovery is not None, "grid_cog is a real discovery route"
    assert plan.aois, "a plan with no AOI discovers nothing"


def test_the_at_bev_plan_covers_alpine_and_urban_ground():
    """Both, deliberately. An Austrian plan drawn only over Vienna would add
    built crops and none of the mountain supply that is scarcer."""
    import scripts.smoke_build as smoke

    plan = {p.key: p for p in smoke.build_plans()}["at_bev/dop_rgb"]
    names = set(plan.aois)
    assert {"wien", "graz"} & names, f"no urban AOI: {sorted(names)}"
    assert {"tirol", "salzburg", "kaernten"} & names, f"no alpine AOI: {sorted(names)}"


def test_every_at_bev_aoi_is_inside_austria():
    """A box that strays over a border would discover tiles the BEV grid does
    not serve, and the refusal would look like a driver fault."""
    import scripts.smoke_build as smoke

    plan = {p.key: p for p in smoke.build_plans()}["at_bev/dop_rgb"]
    for name, (w, s, e, n) in plan.aois.items():
        assert 9.4 < w < e < 17.2, f"{name} outside Austria's longitudes"
        assert 46.3 < s < n < 49.1, f"{name} outside Austria's latitudes"


def test_the_parallel_cover_read_bounds_what_a_wedged_bucket_costs(monkeypatch,
                                                                   tmp_path):
    """Parallel reads spend part of the stall guarantee, and only part.

    Serially a dead bucket costs `stall_limit` reads and the rest are shed
    untried. Reading in waves means a wave is issued before its stalls are
    counted, so the cost becomes at most one wave - which is why the wave is
    the concurrency and not a large chunk. Bounded, and bounded by a number the
    stage names.
    """
    import threading

    import rasterio
    import scripts.smoke_build as smoke

    monkeypatch.setenv("AERIAL_WORLDCOVER_DIR", str(tmp_path / "no-mirror"))
    release = threading.Event()
    attempts = {"n": 0}
    lock = threading.Lock()

    def wedged_open(path, *a, **kw):
        with lock:
            attempts["n"] += 1
        release.wait(30)
        raise AssertionError("a wedged read must have been abandoned")

    monkeypatch.setattr(rasterio, "open", wedged_open)
    rows = [_row(crop_id=f"dof050__epsg3794__{450 + i}_98",
                 bbox=((450 + i) * 1024.0, 98 * 1024.0,
                       (451 + i) * 1024.0, 99 * 1024.0))
            for i in range(24)]
    report: dict = {}
    try:
        smoke.cover_labels(rows, report, timeout_s=0.2, stall_limit=2, workers=4)
    finally:
        release.set()

    assert attempts["n"] <= 4 + 4, (
        f"a wedged bucket cost {attempts['n']} reads; the wave is 4, so at "
        f"most one wave should be spent before the stalls are counted")
    entry = report["cover"]
    assert entry["labelled"] == 0
    assert entry["labelled"] + entry["failed"] == len(rows)
