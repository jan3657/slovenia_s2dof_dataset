"""Two lanes running at once must not overwrite each other's record of a run.

The first lane implementation copied the shared report files aside *after* the
run. That is a race, not a fix: both lanes write `ingest_report.json` and
`ingest_report.fetch.json` in the same directory while running, so the copy at
the end preserves whichever write landed last - and the other lane's counts,
failures and build stamp are simply gone. Worse, they are gone silently, and
what survives looks like a complete report.

So lane state is native, from the first write: reports, the candidates table
and the run marker live under `lanes/<source>/`. Three things stay shared, and
each is safe for a different reason:

  * `pool.json` - read-only during a lane run; only discovery writes it.
  * the `crops/` tree - crop filenames already carry the product
    (`<product>__<crs>__<tile>`), so two lanes cannot target one path.
  * the crop sidecars - one file per crop, written by the lane that fetched it.

The merge is deterministic and runs after all lanes finish, so it never reads a
report that is still being written.
"""
from __future__ import annotations

import json
import threading

import pytest

from data.aerial.corpus.ingest import (
    FETCH_REPORT_FILENAME, REPORT_FILENAME, lane_state_root, merge_lane_reports,
)


def _write_lane(root, source, counts, stamp):
    """Stand in for a lane's report writes, at the paths the real run uses."""
    state = lane_state_root(root, source)
    state.mkdir(parents=True, exist_ok=True)
    payload = {"source": source, "counts": counts, "build": stamp,
               "fetch_rejections": {"host_circuit_open": counts["rejected"]}}
    for name in (REPORT_FILENAME, FETCH_REPORT_FILENAME):
        (state / name).write_text(json.dumps(payload, sort_keys=True))
    return state


def test_lane_state_root_is_per_source(tmp_path):
    a = lane_state_root(tmp_path, "at_bev")
    b = lane_state_root(tmp_path, "de_niedersachsen")
    assert a != b
    assert a.parent == b.parent == tmp_path / "lanes"


def test_no_lane_state_path_is_shared(tmp_path):
    """The property under test, stated directly: no filename written while a
    lane runs may be shared with another lane."""
    a = lane_state_root(tmp_path, "at_bev")
    b = lane_state_root(tmp_path, "de_niedersachsen")
    names = {REPORT_FILENAME, FETCH_REPORT_FILENAME, "candidates.parquet"}
    assert {a / n for n in names}.isdisjoint({b / n for n in names})


def test_a_full_run_still_writes_at_the_root(tmp_path):
    """No lane means no lanes/ directory - the single-run layout is unchanged."""
    assert lane_state_root(tmp_path, None) == tmp_path


def test_two_simultaneous_lanes_each_keep_their_own_record(tmp_path):
    """The actual race. Both lanes write throughout, concurrently."""
    barrier = threading.Barrier(2)
    results = {}

    def lane(source, counts, stamp):
        barrier.wait()                      # maximise overlap
        for _ in range(25):                 # write repeatedly, as a run does
            _write_lane(tmp_path, source, counts, stamp)
        results[source] = json.loads(
            (lane_state_root(tmp_path, source) / REPORT_FILENAME).read_text())

    specs = [("at_bev", {"written": 1200, "rejected": 3},
              {"build_profile": "private_research", "distributable": False}),
             ("de_niedersachsen", {"written": 77, "rejected": 900},
              {"build_profile": "private_research", "distributable": False})]
    threads = [threading.Thread(target=lane, args=s) for s in specs]
    for t in threads: t.start()
    for t in threads: t.join()

    assert results["at_bev"]["counts"]["written"] == 1200
    assert results["at_bev"]["counts"]["rejected"] == 3
    assert results["de_niedersachsen"]["counts"]["written"] == 77
    assert results["de_niedersachsen"]["counts"]["rejected"] == 900
    for source, res in results.items():
        assert res["source"] == source
        assert res["build"]["distributable"] is False


def test_merge_is_deterministic_and_totals_every_lane(tmp_path):
    _write_lane(tmp_path, "at_bev", {"written": 10, "rejected": 1},
                {"build_profile": "private_research", "distributable": False})
    _write_lane(tmp_path, "de_niedersachsen", {"written": 5, "rejected": 2},
                {"build_profile": "private_research", "distributable": False})
    first = merge_lane_reports(tmp_path)
    second = merge_lane_reports(tmp_path)
    assert first == second, "merge must not depend on directory iteration order"
    assert first["lanes"] == ["at_bev", "de_niedersachsen"]   # sorted
    assert first["counts"]["written"] == 15
    assert first["counts"]["rejected"] == 3
    assert first["fetch_rejections"]["host_circuit_open"] == 3


def test_merge_refuses_lanes_built_under_different_profiles(tmp_path):
    """Merging a private lane with a release lane would produce a corpus whose
    provenance is two different gates. Refused rather than resolved."""
    _write_lane(tmp_path, "at_bev", {"written": 1, "rejected": 0},
                {"build_profile": "private_research", "distributable": False})
    _write_lane(tmp_path, "de_niedersachsen", {"written": 1, "rejected": 0},
                {"build_profile": "release", "distributable": True})
    with pytest.raises(ValueError, match="(?i)profile"):
        merge_lane_reports(tmp_path)


def test_merge_of_no_lanes_is_refused_not_an_empty_success(tmp_path):
    """An empty merge reports zero crops and succeeds, which is
    indistinguishable from every lane having failed."""
    with pytest.raises(ValueError, match="(?i)no lane"):
        merge_lane_reports(tmp_path)


def test_two_writers_of_one_pool_do_not_destroy_each_others_temp_file(tmp_path):
    """`write_pool` must not name its temp file after its target.

    A fixed `pool.json.tmp` is not merely untidy under concurrency: the first
    writer's `replace` moves the shared temp out from under the second, whose
    own `replace` then fails with FileNotFoundError. Nothing is corrupted, but
    a lane dies for a reason that has nothing to do with its own work - and it
    only happens when two lanes overlap, which is the configuration the lane
    design exists to support.

    Driven through the real `write_pool` rather than a stand-in, because the
    defect was in how it named a file, not in how a caller used it.
    """
    from data.aerial.corpus.plan_pool import PoolResult, write_pool

    path = tmp_path / "pool.json"
    empty = PoolResult(entries=(), refusals={}, cap_binds={}, shortfalls={})
    barrier = threading.Barrier(8)
    errors: list[BaseException] = []

    def writer():
        try:
            barrier.wait()
            for _ in range(20):
                write_pool(empty, path)
        except BaseException as exc:                   # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer) for _ in range(8)]
    for t in threads: t.start()
    for t in threads: t.join()

    assert not errors, errors
    assert json.loads(path.read_text()) is not None
    # And no debris: every temp file was either renamed into place or removed.
    assert [p.name for p in tmp_path.iterdir()] == ["pool.json"]


def _two_product_registry():
    """The one-source ingest registry, plus a second source and product.

    Lane isolation is only meaningful between DIFFERENT products: that is what
    keeps two lanes off one crop path. A registry with a single product cannot
    express the situation the lanes exist for.
    """
    from data.aerial.sources.schema import Source
    from data.aerial.tests.test_corpus_ingest import _registry

    # pydantic models, not dataclasses: `model_copy` rather than
    # `dataclasses.replace`.
    base = _registry()
    si = base.sources[0]
    fvg_product = si.products[0].model_copy(update={"id": "trueorto"})
    fvg = Source(id="it_fvg", name="Friuli", block="si_neighbours",
                 countries=["IT"], products=[fvg_product])
    return base.model_copy(update={"sources": [si, fvg]})


def _lane_store(tmp_path, source_id: str, product_id: str):
    """A probe store that clears the gate for this lane's own product."""
    from data.aerial.probe.checks import GATING_CHECKS, CheckResult
    from data.aerial.probe.runner import ProbeRecord, ProbeStore

    store = ProbeStore(tmp_path / f"probes_{source_id}")
    for src, prod in (("si_dof", "dof050"), ("it_fvg", "trueorto")):
        store.write(ProbeRecord(
            run_id="run_1", source_id=src, product_id=prod, route_id="cog",
            started_utc="2026-07-29T00:00:00Z",
            checks=[CheckResult(name=n, status="pass") for n in GATING_CHECKS],
            route_probed=True))
    return store


def _lane_tiles(href, source_id: str, product_id: str):
    """One tile, owned by the lane's own source and product, so the crop ids
    the two lanes produce cannot collide."""
    from datetime import date as _date
    from data.aerial.tests.test_corpus_ingest import CRS, TILE_BBOX
    from data.aerial.types import SourceTile

    return [SourceTile(source_id=source_id, product_id=product_id,
                       tile_id="t000", bbox=TILE_BBOX, tile_crs=CRS,
                       native_gsd_m=1.0,
                       acquired_start=_date(2023, 5, 4),
                       acquired_end=_date(2023, 5, 4),
                       acquired_precision="day", href=href)]


def test_two_real_ingest_runs_in_parallel_keep_separate_reports(tmp_path):
    """The real thing: two `run_ingest` calls, concurrently, over one shared
    out_root, each with its own state_root - and each ends up with its own
    counts and its own fetch record rather than the other's.

    Drives the actual ingest path with the same local-file driver the ingest
    suite uses, so the reports are produced by the code that runs in
    production, not written by the test.
    """
    from data.aerial.corpus.ingest import run_ingest
    from data.aerial.tests.test_corpus_ingest import (
        TARGET, _boundaries, _LocalTransport, _smooth_tif,
    )
    from data.aerial.drivers.raster.cog import CogRaster

    out_root = tmp_path / "corpus"
    # A REAL raster per lane, and a DIFFERENT product per lane.
    #
    # Both of those were wrong before, and the second is the one that matters.
    # The lane design's claim is that the shared crops tree is safe *because*
    # crop filenames carry the product, so two lanes cannot target one path.
    # Driving both lanes through `("si_dof", "dof050")` made them write
    # identical crop ids into one tree - exactly the collision the design says
    # cannot happen - so the test raced, and passed only when it happened to
    # lose the race quietly. It also passed `href=None`, so any lane that did
    # reach a read failed with FileNotFoundError.
    href = _smooth_tif(tmp_path / "src.tif")
    lanes = {"si_dof": ("si_dof", "dof050"), "it_fvg": ("it_fvg", "trueorto")}
    results, errors = {}, {}
    barrier = threading.Barrier(2)

    def lane(source):
        try:
            barrier.wait()
            res = run_ingest(
                registry=_two_product_registry(),
                probe_store=_lane_store(tmp_path, *lanes[source]),
                tiles_by_product={lanes[source]: _lane_tiles(href, *lanes[source])},
                targets={"si_neighbours": TARGET}, seed=7,
                boundaries=_boundaries(), out_root=out_root,
                state_root=lane_state_root(out_root, source),
                stop_after_fetch=True,
                driver_for=lambda e: (CogRaster(), _LocalTransport()),
                workers=1)
            results[source] = res
        except Exception as exc:                       # noqa: BLE001
            errors[source] = exc

    threads = [threading.Thread(target=lane, args=(s,))
               for s in ("si_dof", "it_fvg")]
    for t in threads: t.start()
    for t in threads: t.join()

    assert not errors, errors
    for source, res in results.items():
        expected = lane_state_root(out_root, source) / REPORT_FILENAME
        assert res.report_path == expected
        assert expected.exists(), f"{source} wrote no report of its own"
        assert res.fetch_report_path.parent == lane_state_root(out_root, source)
    # and neither lane left anything at the shared root to be raced over
    assert not (out_root / REPORT_FILENAME).exists()
    assert not (out_root / FETCH_REPORT_FILENAME).exists()
