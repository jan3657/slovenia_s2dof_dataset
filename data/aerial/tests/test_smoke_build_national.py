"""`--national`: the wiring, and the two silences it must not have.

The AOI path is not under test here - it is under test by the other 1466 tests,
which is exactly the point: `--national` defaults OFF, so every existing
invocation keeps its behaviour and the proof of that is the unchanged suite.
What IS under test is the new path, and specifically the two places where it
could report success while producing nothing:

  * A FOOTPRINT BUILT FROM ONE BOUNDARY LAYER. `admin_ne10m.geojson` carries
    zero German features; Germany lives in `admin_de_kreise.geojson`. A
    footprint assembled from the first layer alone hands `de_niedersachsen/dop20`
    - one of the eight release-ready products - zero candidate cells and no
    error. So a declared country with no polygons is REFUSED here, and the
    German footprint is asserted to come back non-empty from the pair.

  * A CAP THAT COULD NOT BE EVALUATED. `discover_pool` defers `source_tile` and
    leaves it out of `cap_binds` entirely rather than sitting it at 0. If the
    deferral never reaches the report, an operator reads four caps and cannot
    tell that the fifth was not applied.

No network, and no real strata rasters: the footprint tests run on two-feature
synthetic GeoJSON layers written to `tmp_path`, and the report tests build a
`DiscoveryResult` directly.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from shapely.geometry import box, mapping

import scripts.smoke_build as sb


# --- synthetic boundary layers ----------------------------------------------
def _feature(unit: str, geom, iso: str | None = None) -> dict:
    props = {"unit": unit}
    if iso is not None:
        props["iso_a2"] = iso
    return {"type": "Feature", "properties": props, "geometry": mapping(geom)}


def _write_layers(root, ne_features, de_features):
    """The two layers, under the names `corpus.boundaries` uses for them."""
    from data.aerial.corpus.boundaries import (
        DE_KREISE_LAYER_FILENAME, NE_LAYER_FILENAME,
    )
    root.mkdir(parents=True, exist_ok=True)
    for name, feats in ((NE_LAYER_FILENAME, ne_features),
                        (DE_KREISE_LAYER_FILENAME, de_features)):
        (root / name).write_text(json.dumps(
            {"type": "FeatureCollection", "features": feats}))
    return root


@pytest.fixture
def layers(tmp_path):
    """One Slovenian region and one Italian province in Natural Earth, two
    Lower Saxony Kreise and one Bavarian one in the Kreise layer. The Kreis
    names carry their AGS key, which is how Niedersachsen (03) is selected."""
    return _write_layers(
        tmp_path / "boundaries",
        ne_features=[
            _feature("Osrednjeslovenska", box(14.4, 46.0, 14.6, 46.2), iso="SI"),
            _feature("Udine", box(13.0, 46.0, 13.2, 46.2), iso="IT"),
            _feature("Roma", box(12.4, 41.8, 12.6, 42.0), iso="IT"),
        ],
        de_features=[
            _feature("03404-Osnabrück", box(7.9, 52.2, 8.1, 52.4)),
            _feature("03454-Emsland", box(7.2, 52.6, 7.4, 52.8)),
            _feature("09162-München", box(11.4, 48.0, 11.6, 48.2)),
        ])


# --- both layers are queried ------------------------------------------------
def test_germany_yields_a_footprint_from_the_kreise_layer(layers):
    units = sb.admin_units(layers)
    assert "DE" in units, "Germany must be present from the Kreise layer"
    footprint = sb.country_footprint(["DE"], units,
                                     sb.NationalCoverage(crs="EPSG:25832"))
    assert not footprint.is_empty
    assert footprint.area > 0


def test_a_declared_country_with_no_polygons_is_refused_not_silently_empty(
        tmp_path):
    """The Germany bug, as a test. With only Natural Earth loaded, `DE` has no
    features at all; an empty footprint would be zero candidate cells and no
    error - the silent starvation this project keeps finding."""
    layers = _write_layers(
        tmp_path / "b",
        ne_features=[_feature("Udine", box(13.0, 46.0, 13.2, 46.2), iso="IT")],
        de_features=[])
    units = sb.admin_units(layers)
    with pytest.raises(sb.NationalPlanError) as exc:
        sb.country_footprint(["DE"], units, sb.NationalCoverage(crs="EPSG:25832"))
    assert "DE" in str(exc.value)


def test_a_sub_national_product_is_cut_to_its_own_admin_units(layers):
    units = sb.admin_units(layers)
    whole = sb.country_footprint(["DE"], units,
                                 sb.NationalCoverage(crs="EPSG:25832"))
    lower_saxony = sb.country_footprint(
        ["DE"], units,
        sb.NationalCoverage(crs="EPSG:25832", unit_prefixes=("03",)))
    assert lower_saxony.area < whole.area
    assert not lower_saxony.intersects(box(11.4, 48.0, 11.6, 48.2))


def test_an_admin_unit_name_that_does_not_exist_is_refused(layers):
    """A typo in a declared unit list must not quietly shrink a footprint."""
    units = sb.admin_units(layers)
    with pytest.raises(sb.NationalPlanError) as exc:
        sb.country_footprint(
            ["IT"], units,
            sb.NationalCoverage(crs="EPSG:32633",
                                include_units=frozenset({"Udine", "Udnie"})))
    assert "Udnie" in str(exc.value)


def test_every_declared_coverage_names_a_release_ready_product():
    """The coverage table and the harness's product list are one decision
    written twice; a key in one and not the other is a product discovered over
    the wrong ground, or not at all."""
    planned = {p.key for p in sb.build_plans()}
    assert set(sb.NATIONAL_COVERAGE) == planned


# --- targets ----------------------------------------------------------------
def test_national_targets_are_six_units_summing_to_the_overbuilt_pool():
    from data.aerial.corpus.plan_pool import POOL_OVERBUILD, QUOTA_FAMILY_SHARES

    targets = sb.national_targets(2000)
    assert set(targets) == set(QUOTA_FAMILY_SHARES)
    assert sum(targets.values()) == round(2000 * POOL_OVERBUILD)


# --- the report -------------------------------------------------------------
def _result(**kw):
    from data.aerial.corpus.discover_pool import (
        BlockCensus, DiscoveryResult, Redistribution,
    )
    base = dict(
        entries=(), refusals=(), cap_binds={"provider": 3, "survey": 1},
        shortfalls={"southern/built": 12},
        blocks=(BlockCensus(block="southern", counts={"built": 2153},
                            supply={"built": 2053}, target={"built": 100},
                            capped={"built": 88}, final={"built": 88}),),
        redistribution=(Redistribution(unit="built", deficit=12,
                                       moved={"naip": 10}, unplaced=2),),
        reasons={"southern/built": "supply: ..."},
        built_threshold=0.10, deferred_caps=("source_tile",))
    base.update(kw)
    return DiscoveryResult(**base)


def test_the_discovery_report_records_census_threshold_and_redistribution():
    report = sb.national_discovery_report(_result(), [], targets={"built": 100},
                                          seconds=1.5)
    assert report["mode"] == "national"
    assert report["built_threshold"] == 0.10
    assert report["blocks"][0]["block"] == "southern"
    assert report["blocks"][0]["counts"]["built"] == 2153
    assert report["blocks"][0]["capped"]["built"] == 88
    assert report["redistribution"][0] == {
        "unit": "built", "deficit": 12, "moved": {"naip": 10}, "unplaced": 2}
    assert report["shortfalls"] == {"southern/built": 12}


def test_the_discovery_report_names_the_cap_that_could_not_be_evaluated():
    report = sb.national_discovery_report(_result(), [], targets={}, seconds=0.0)
    assert report["deferred_caps"] == ["source_tile"]
    assert "source_tile" in report["deferred_cap_reasons"]
    assert set(report["cap_binds"]) & set(report["deferred_caps"]) == set()


# --- deferred caps reach the ingest report ----------------------------------
def test_deferred_caps_reach_the_ingest_report(tmp_path):
    """`cap_binds` alone cannot say whether a missing cap was enforced and
    never bound, or never evaluated. Both halves must be in the file."""
    from data.aerial.corpus.discover_pool import DEFERRED_CAP_REASONS
    from data.aerial.corpus.ingest import write_ingest_report

    result = SimpleNamespace(
        pool=_result(), stopped_after="",
        fetch=SimpleNamespace(cache_stats=None, rejections={}, host_timeouts={},
                              host_permits_retired={}, breaker_trips={},
                              written=0, skipped=0, rejected=0),
        qc_rejections={}, candidates=(), dedup=None)
    path = write_ingest_report(result, tmp_path / "ingest_report.json")
    payload = json.loads(path.read_text())
    assert payload["deferred_caps"] == ["source_tile"]
    assert payload["deferred_cap_reasons"]["source_tile"] == \
        DEFERRED_CAP_REASONS["source_tile"]
    assert "source_tile" not in payload["cap_binds"]


def test_a_pool_with_every_cap_enforced_reports_no_deferral(tmp_path):
    """The AOI path enforces all five, so its report must say so with an empty
    list rather than by omitting the key - an absent key reads as an old
    report, not as a complete one."""
    from data.aerial.corpus.ingest import write_ingest_report
    from data.aerial.corpus.plan_pool import PoolResult

    result = SimpleNamespace(
        pool=PoolResult(entries=(), refusals=(),
                        cap_binds={"source_tile": 0}, shortfalls={}),
        stopped_after="",
        fetch=SimpleNamespace(cache_stats=None, rejections={}, host_timeouts={},
                              host_permits_retired={}, breaker_trips={},
                              written=0, skipped=0, rejected=0),
        qc_rejections={}, candidates=(), dedup=None)
    payload = json.loads(
        write_ingest_report(result, tmp_path / "r.json").read_text())
    assert payload["deferred_caps"] == []
    assert payload["deferred_cap_reasons"] == {}


# --- the default path is untouched ------------------------------------------
def test_national_defaults_off():
    """Every existing invocation must keep working exactly as it does today,
    and that rests on this one default."""
    assert sb.build_parser().parse_args([]).national is False
    assert sb.build_parser().parse_args(["--national"]).national is True


# --- the fetch's liveness knobs are on the command line ----------------------
def test_the_fetch_liveness_knobs_are_settable_and_default_to_the_modules():
    """The national fetch shed 74,269 crops when eight hosts tripped on a
    900 s group budget at 64-way width. Neither number was reachable: the CLI
    offered `--workers` and nothing else. All four are now settable, and all
    but `--workers` default to None, which means "whatever `fetch_pool`
    defaults to" - so no number is restated on the command line either."""
    from data.aerial.corpus.fetch import DEFAULT_WORKERS

    d = sb.build_parser().parse_args([])
    assert d.workers == DEFAULT_WORKERS
    assert d.max_in_flight is None
    assert d.group_timeout_s is None
    assert d.host_failure_limit is None

    a = sb.build_parser().parse_args(
        ["--workers", "2", "--max-in-flight", "6",
         "--group-timeout-s", "240", "--host-failure-limit", "5"])
    assert (a.workers, a.max_in_flight) == (2, 6)
    assert (a.group_timeout_s, a.host_failure_limit) == (240.0, 5)


def test_the_fetch_liveness_knobs_reach_run_ingest(monkeypatch, tmp_path):
    """A knob that parses but never reaches `fetch_pool` is worse than no
    knob: the operator believes the run was bounded the way they asked and the
    report says nothing to the contrary."""
    seen: dict = {}

    def spy_run_ingest(**kwargs):
        seen.update(kwargs)
        raise SystemExit("stop: the wiring is what is under test")

    import data.aerial.corpus.ingest as ingest_module
    monkeypatch.setattr(ingest_module, "run_ingest", spy_run_ingest)
    monkeypatch.setattr(sb, "discover", lambda plans, rep: {})
    monkeypatch.setattr(sb, "calibrate", lambda *a, **k: {}, raising=False)

    with pytest.raises(SystemExit):
        sb.main(["--out", str(tmp_path / "o"), "--limit", "1",
                 "--skip-calibrate", "--stop-after", "fetch",
                 "--workers", "3", "--max-in-flight", "7",
                 "--group-timeout-s", "45", "--host-failure-limit", "4"])

    assert seen.get("workers") == 3
    assert seen.get("max_in_flight") == 7
    assert seen.get("group_timeout_s") == 45.0
    assert seen.get("host_failure_limit") == 4


def test_the_refiner_sheds_the_pass_once_the_endpoint_has_clearly_died():
    """A dead WorldCover bucket must cost a shorter pool and a line in the
    report, never a wedged run. After `stall_limit` consecutive failures the
    pass stops READING - the later cells are counted as abandoned, not as
    further reads - which is `label_cover`'s own posture, driven here without
    a bucket."""
    from data.aerial.corpus.footprint_index import CellRef

    calls = {"n": 0}

    def dead(bbox, crs, *, version, open_dataset, timeout_s):
        calls["n"] += 1
        raise OSError("bucket is gone")

    report: dict = {}
    refine = sb.worldcover_refiner(report, stall_limit=2, read_window=dead)
    refs = [CellRef(crs="EPSG:25832", col=i, row=0,
                    bbox=(i * 1024.0, 0.0, (i + 1) * 1024.0, 1024.0))
            for i in range(5)]
    assert refine(refs) == [None] * 5
    assert calls["n"] == 2, "reads must stop once the endpoint has died"
    assert report["cover_refine"]["failed"] == 2
    assert report["cover_refine"]["abandoned"] == 3


def test_the_refiner_labels_a_cell_from_the_window_it_read():
    """The whole path, end to end, with only the network stubbed: a window of
    cropland comes back as `agriculture` and is counted as labelled."""
    import numpy as np
    from affine import Affine

    from data.aerial.corpus.footprint_index import CellRef

    from data.aerial.corpus.label_cover import WORLDCOVER_DEG_PER_PIXEL

    def cropland(bbox, crs, *, version, open_dataset, timeout_s):
        # What read_cover_window returns: a window of WorldCover codes on the
        # product's own 1/12000-degree lon/lat grid, wider than the crop, plus
        # its geotransform and the keys it came from. Class 40 is cropland.
        step = WORLDCOVER_DEG_PER_PIXEL
        return (np.full((200, 200), 40, dtype="uint8"),
                Affine(step, 0.0, 7.995, 0.0, -step, 52.005), ("k",))

    report: dict = {}
    refine = sb.worldcover_refiner(report, read_window=cropland)
    ref = CellRef(crs="EPSG:4326", col=0, row=0,
                  bbox=(8.0, 51.995, 8.010, 52.000))
    assert refine([ref]) == ["agriculture"]
    assert report["cover_refine"]["labelled"] == 1
    assert report["cover_refine"]["failed"] == 0


# --- the refiner at pilot scale: parallel, and honest about what it lost ----
#
# Task 13. Serially, at the 0.15 s a warm `/vsis3` window costs through this
# host's proxy, refinement is the whole cost of a national pool. These tests
# pin the two things that had to change to make it affordable and safe, and
# the injected `read_window` means none of them reaches the network.
from data.aerial.corpus.footprint_index import CellRef as _CellRef


def _window(bbox, code: int):
    """What `read_cover_window` returns for `bbox`: a window of one WorldCover
    class on the product's own 1/12000-degree grid, positioned to cover the
    crop that asked for it. Built FROM the bbox so that a test is free to give
    every cell its own patch of ground - `cover_label` reports a window that
    misses its crop as unusable, which would quietly turn every assertion here
    into `None == None`."""
    import numpy as np
    from affine import Affine

    from data.aerial.corpus.label_cover import WORLDCOVER_DEG_PER_PIXEL

    step = WORLDCOVER_DEG_PER_PIXEL
    west, _south, _east, north = bbox
    return (np.full((200, 200), code, dtype="uint8"),
            Affine(step, 0.0, west - 2 * step, 0.0, -step, north + 2 * step),
            ("k",))


def _cover(code: int):
    """A `read_window` stand-in that answers every crop with one class."""
    def read(bbox, crs, *, version, open_dataset, timeout_s):
        return _window(bbox, code)
    return read


def _index(bbox) -> int:
    """Which of `_lonlat_refs`'s cells asked for this window."""
    return int(round(bbox[0] - 8.0))


def _lonlat_refs(n: int):
    """`n` cells, each on its own degree of longitude so that a fake read can
    tell them apart from the bbox alone - no call-order bookkeeping, which
    under a thread pool would not be well defined."""
    return [_CellRef(crs="EPSG:4326", col=i, row=0,
                     bbox=(8.0 + i, 51.995, 8.010 + i, 52.000))
            for i in range(n)]


def test_the_refiner_reads_in_parallel_and_keeps_labels_on_their_own_cells():
    """The reads are network-bound, so they run on threads - but a label is
    matched to a cell BY POSITION, so a completion-ordered collect would put
    the wrong unit on the wrong ground. Descending sleeps make the first cell
    finish last, which is what a completion-ordered implementation fails on."""
    import time

    # cropland -> agriculture, tree_cover -> forest, bare -> mountain
    codes = [40, 10, 60, 40, 10, 60, 40, 10]
    want = ["agriculture", "forest", "mountain"] * 2 + ["agriculture", "forest"]

    def read(bbox, crs, *, version, open_dataset, timeout_s):
        i = _index(bbox)
        # Descending sleep: cell 0 finishes LAST.
        time.sleep((len(codes) - i) * 0.02)
        return _window(bbox, codes[i])

    refs = _lonlat_refs(len(codes))
    report: dict = {}
    refine = sb.worldcover_refiner(report, read_window=read, workers=8)
    assert refine(refs) == want
    assert report["cover_refine"]["labelled"] == len(codes)


def test_parallel_refinement_gives_the_same_labels_as_serial_refinement():
    """Determinism across the worker count. The pool is compared against a
    serial build, so a refinement that depended on how many threads happened to
    be free would make the corpus unreproducible."""
    codes = [40, 10, 60, 50, 40, 10, 80, 60, 40, 10, 30, 60]

    def read(bbox, crs, *, version, open_dataset, timeout_s):
        return _window(bbox, codes[_index(bbox)])

    refs = _lonlat_refs(len(codes))
    serial = sb.worldcover_refiner({}, read_window=read, workers=1)(refs)
    for workers in (2, 4, 16):
        assert sb.worldcover_refiner({}, read_window=read,
                                     workers=workers)(refs) == serial


def test_a_cell_whose_window_spans_two_tiles_is_not_evidence_that_the_bucket_died():
    """THE LOAD-BEARING GUARD. `_read_cover_window` refuses a crop that
    straddles two WorldCover tiles with `NotImplementedError` - and that
    refusal is pure geometry, decided before a single byte crosses the network.

    It matters because the 15 degree E tile seam runs straight through
    Slovenia and the 3 degree grid cuts every other footprint too, so ~0.5% of
    drawn cells hit it. Counting those as endpoint stalls means three that
    happen to land together shed the ENTIRE national pass - every later cell
    abandoned, three units short, and the report blaming a bucket that was
    answering perfectly. That is a fifth silent starvation, so the refusal is
    counted under its own name and never touches the stall budget.
    """
    def read(bbox, crs, *, version, open_dataset, timeout_s):
        if _index(bbox) < 4:          # the first four straddle the seam
            raise NotImplementedError("crop spans 2 WorldCover tiles ('a', 'b')")
        return _window(bbox, 40)

    refs = _lonlat_refs(8)
    report: dict = {}
    # stall_limit=3 and workers=1: serial, so "three in a row" is unambiguous.
    refine = sb.worldcover_refiner(report, read_window=read, workers=1,
                                   stall_limit=3)
    labels = refine(refs)

    stats = report["cover_refine"]
    assert labels[:4] == [None] * 4, "a straddling cell cannot be decided"
    assert labels[4:] == ["agriculture"] * 4, (
        "four consecutive seam cells must not shed the pass - the cells after "
        "them were readable and are the ones the three natural units need")
    assert stats["spanning"] == 4
    assert stats["failed"] == 0, "geometry is not an endpoint failure"
    assert stats["abandoned"] == 0
    assert stats["reads"] == 8


def test_every_read_lands_in_exactly_one_outcome_counter():
    """The pool's audit trail. A cell that is neither labelled nor accounted
    for under some named reason is a cell that vanished, which is how the
    previous four starvations hid."""
    from data.aerial.corpus.label_cover import CoverReadTimeout

    def read(bbox, crs, *, version, open_dataset, timeout_s):
        i = _index(bbox)
        if i == 1:
            raise NotImplementedError("crop spans 2 WorldCover tiles")
        if i == 2:
            raise CoverReadTimeout("too slow")
        if i == 3:
            raise OSError("connection reset")
        # 80 = permanent water, which is a real read that decides nothing.
        return _window(bbox, 40 if i % 2 == 0 else 80)

    refs = _lonlat_refs(8)
    report: dict = {}
    sb.worldcover_refiner(report, read_window=read, workers=1,
                          stall_limit=99)(refs)
    s = report["cover_refine"]
    assert s["reads"] == (s["labelled"] + s["undecided"] + s["spanning"]
                          + s["failed"])
    assert s["reads"] + s["abandoned"] == 8
    assert s["timeouts"] == 1 and s["spanning"] == 1 and s["failed"] == 2


def test_one_cells_failure_leaves_the_others_untouched():
    """Requirement 3, stated directly: a refiner failure is confined to its own
    cell. It is never a default into a family, and it never costs a neighbour
    the label the neighbour's own read earned."""
    def read(bbox, crs, *, version, open_dataset, timeout_s):
        if _index(bbox) == 3:
            raise OSError("this one cell only")
        return _window(bbox, 10)                             # tree_cover

    refs = _lonlat_refs(8)
    report: dict = {}
    labels = sb.worldcover_refiner(report, read_window=read, workers=4,
                                   stall_limit=3)(refs)
    assert labels == ["forest"] * 3 + [None] + ["forest"] * 4
    assert report["cover_refine"]["failed"] == 1
    assert report["cover_refine"]["labelled"] == 7


def test_a_dead_bucket_costs_at_most_stall_limit_reads_however_many_workers():
    """Shedding survives the thread pool. The reads go out in a chunk, so
    without a slow start `workers` of them would be in flight before the first
    failure could be seen - on a dead bucket that is a whole pool's worth of
    120 s deadlines paid to learn what the first three reads already said."""
    import threading

    calls = {"n": 0}
    lock = threading.Lock()

    def dead(bbox, crs, *, version, open_dataset, timeout_s):
        with lock:
            calls["n"] += 1
        raise OSError("bucket is gone")

    report: dict = {}
    refine = sb.worldcover_refiner(report, read_window=dead, workers=64,
                                   stall_limit=3)
    assert refine(_lonlat_refs(200)) == [None] * 200
    assert calls["n"] == 3, (
        f"a dead bucket cost {calls['n']} reads; the stall limit is 3 and "
        f"nothing should be in flight beyond it until the endpoint answers")
    assert report["cover_refine"]["abandoned"] == 197


def test_the_refiner_opens_up_once_the_endpoint_has_answered():
    """The other half of the slow start: after a clean chunk the pass reads at
    full width, which is the whole point of parallelising it."""
    import threading

    inflight = {"now": 0, "peak": 0}
    lock = threading.Lock()
    read_one = _cover(40)

    def read(bbox, crs, **kw):
        with lock:
            inflight["now"] += 1
            inflight["peak"] = max(inflight["peak"], inflight["now"])
        try:
            import time
            time.sleep(0.05)
            return read_one(bbox, crs, **kw)
        finally:
            with lock:
                inflight["now"] -= 1

    report: dict = {}
    refine = sb.worldcover_refiner(report, read_window=read, workers=8,
                                   stall_limit=3)
    assert refine(_lonlat_refs(60)) == ["agriculture"] * 60
    assert inflight["peak"] > 3, (
        f"peak concurrency was {inflight['peak']}; the pass never opened up "
        f"past its slow start and is still paying serial latency")


def test_the_cover_refiner_maps_worldcover_onto_the_three_refinable_units():
    """Design D2: cropland/grassland -> agriculture, tree/shrub -> forest,
    bare/snow -> mountain. A crop that is mostly none of those is None, not a
    guess - the three units it could fill are precisely the natural ones."""
    assert sb.refine_unit({"cropland": 0.8, "tree_cover": 0.2}) == "agriculture"
    assert sb.refine_unit({"tree_cover": 0.6, "grassland": 0.4}) == "forest"
    assert sb.refine_unit({"bare_sparse_vegetation": 0.9}) == "mountain"
    assert sb.refine_unit({"built_up": 0.7, "cropland": 0.3}) is None
    assert sb.refine_unit({"permanent_water": 1.0}) is None


# --- resolving a drawn cell against its route's own index -------------------
#
# The driver is faked, never built: `driver_tile_resolver` takes `drivers=` for
# the same reason `worldcover_refiner` takes `read_window=`. What IS real here
# is the bucketing and the matching, which is where the request count lives.
RESOLVE_CRS = "EPSG:2193"


def _refs(*cells):
    from data.aerial.corpus.footprint_index import CellRef
    from data.aerial.corpus.lattice import CROP_SIZE_M, Cell, cell_bbox

    return tuple(CellRef(crs=RESOLVE_CRS, col=ix, row=iy,
                         bbox=cell_bbox(Cell(crs=RESOLVE_CRS,
                                             size_m=CROP_SIZE_M, ix=ix, iy=iy)))
                 for ix, iy in cells)


def _items(*cells, crs=RESOLVE_CRS):
    from data.aerial.corpus.lattice import CROP_SIZE_M, Cell, cell_bbox
    from data.aerial.types import SourceTile

    return [SourceTile(
        source_id="ch_swisstopo", product_id="swissimage_dop10",
        tile_id=f"i_{ix}_{iy}",
        bbox=cell_bbox(Cell(crs=RESOLVE_CRS, size_m=CROP_SIZE_M, ix=ix, iy=iy)),
        tile_crs=crs, native_gsd_m=0.3, acquired_start=None, acquired_end=None,
        acquired_precision="range", href=f"https://items.invalid/{ix}_{iy}.tif")
        for ix, iy in cells]


class _FakeDriver:
    """A catalogue that answers a bbox query from a fixed item list."""

    def __init__(self, tiles, raises: Exception | None = None) -> None:
        self.tiles = list(tiles)
        self.raises = raises
        self.calls: list = []

    def search(self, aoi_wgs84, *, vintage=None, limit=50):
        self.calls.append((tuple(aoi_wgs84), limit))
        if self.raises is not None:
            raise self.raises
        return self.tiles[:limit]


def _plan(**kw):
    from data.aerial.corpus.discover_pool import DiscoveryPlan

    base = dict(source_id="ch_swisstopo", product_id="swissimage_dop10",
                route_id="cog", block="si_neighbours", country="NZ", crs=RESOLVE_CRS,
                footprint=box(174.7, -41.3, 174.8, -41.2),
                licence_ref="CC-BY-4.0", geometry="orthophoto",
                declared_bands=("R", "G", "B"), native_gsd_m=0.3,
                delivered_gsd_m=0.3, route_rendered=False,
                href="https://catalog.invalid")
    base.update(kw)
    return DiscoveryPlan(**base)


def test_one_index_query_serves_every_cell_in_its_region():
    """The request-count guard. Twenty cells inside one 20 km bucket must cost
    ONE query, not twenty: 39,209 cells at one query each is tens of thousands
    of requests against public national catalogues."""
    cells = [(1000 + i, 2000) for i in range(20)]
    driver = _FakeDriver(_items(*cells))
    report: dict = {}
    resolve = sb.driver_tile_resolver([], report, drivers={"ch_swisstopo/swissimage_dop10": driver})

    answers = resolve(_plan(), _refs(*cells))
    assert len(driver.calls) == 1, (
        f"{len(driver.calls)} queries for 20 cells in one region is per-cell "
        f"querying")
    assert all(a.tiles for a in answers)
    assert report["tile_resolve"]["queries"] == 1
    assert report["tile_resolve"]["resolved"] == 20


def test_queries_scale_with_the_ground_touched_not_with_the_pool_size():
    """Cells 20 km apart fall in different buckets and cost a query each; cells
    beside each other share one. The bound is regions, not cells."""
    near = [(1000, 2000), (1001, 2000), (1002, 2000)]
    far = [(1000 + 40, 2000), (1000, 2000 + 40)]
    driver = _FakeDriver(_items(*(near + far)))
    resolve = sb.driver_tile_resolver([], {}, drivers={"ch_swisstopo/swissimage_dop10": driver})

    resolve(_plan(), _refs(*(near + far)))
    assert len(driver.calls) == 3, (
        f"three regions must cost three queries, got {len(driver.calls)}")


def test_a_truncated_index_answer_is_not_reported_as_missing_ground():
    """An answer at the query limit is incomplete. Calling the cells it did not
    cover 'no covering item' would blame a survey gap that is not there."""
    driver = _FakeDriver(_items((1000, 2000), (1001, 2000)))
    resolve = sb.driver_tile_resolver([], {}, query_limit=2,
                                      drivers={"ch_swisstopo/swissimage_dop10": driver})

    answers = resolve(_plan(), _refs((1000, 2000), (1005, 2000)))
    assert answers[0].tiles
    assert answers[1].reason == "index_truncated", answers[1]


def test_an_index_that_cannot_be_queried_drops_its_cells_with_that_reason():
    driver = _FakeDriver([], raises=RuntimeError("connection reset"))
    report: dict = {}
    resolve = sb.driver_tile_resolver([], report,
                                      drivers={"ch_swisstopo/swissimage_dop10": driver})

    answers = resolve(_plan(), _refs((1000, 2000), (1001, 2000)))
    assert [a.reason for a in answers] == ["index_error", "index_error"]
    per = report["tile_resolve"]["per_product"]["ch_swisstopo/swissimage_dop10"]
    assert per["dropped"] == {"index_error": 2}
    assert "connection reset" in per["errors"][0]


def test_a_route_declared_unresolvable_is_never_queried():
    """A catalogue with no spatial index would cost one request per item
    examined. Its cells are dropped with the measurement that says so, not
    walked at that price and not pooled with nothing to fetch."""
    driver = _FakeDriver(_items((1000, 2000)))
    report: dict = {}
    resolve = sb.driver_tile_resolver(
        [], report, drivers={"ch_swisstopo/swissimage_dop10": driver},
        unresolvable={"ch_swisstopo/swissimage_dop10":
                      ("index_unavailable", "measured: 2105 item GETs/bucket")})

    answers = resolve(_plan(), _refs((1000, 2000), (1001, 2000)))
    assert not driver.calls, "a route declared unresolvable must not be queried"
    assert [a.reason for a in answers] == ["index_unavailable"] * 2
    per = report["tile_resolve"]["per_product"]["ch_swisstopo/swissimage_dop10"]
    assert per["note"] == "measured: 2105 item GETs/bucket"
    assert per["dropped"] == {"index_unavailable": 2}


def test_a_per_route_query_limit_replaces_the_default_for_that_route():
    """One service refusing the default limit must not be worked around by
    lowering it for everybody: `si_dof`'s WFS answers count=300 and 400s on
    count=400, while swisstopo needs hundreds of items per bucket."""
    driver = _FakeDriver(_items((1000, 2000)))
    resolve = sb.driver_tile_resolver(
        [], {}, drivers={"ch_swisstopo/swissimage_dop10": driver},
        query_limit=1000, query_limits={"ch_swisstopo/swissimage_dop10": 250})

    resolve(_plan(), _refs((1000, 2000)))
    assert driver.calls[0][1] == 250, driver.calls


def test_every_declared_query_limit_names_a_real_product():
    keys = {p.key for p in sb.build_plans()}
    for key, limit in sb.RESOLUTION_QUERY_LIMITS.items():
        assert key in keys, f"{key!r} is not a release-ready product"
        assert 0 < limit <= sb.RESOLUTION_QUERY_LIMIT, limit


def test_every_route_declared_unresolvable_names_a_real_product_and_reason():
    """A key that matches no product would silently resolve nothing it was
    meant to skip, and a reason outside the vocabulary would print as an
    unexplained drop - both are the silent starvation this stage exists to
    prevent, one indirection further out."""
    from data.aerial.corpus.discover_pool import RESOLUTION_DROP_REASONS

    keys = {p.key for p in sb.build_plans()}
    for key, (reason, note) in sb.UNRESOLVABLE_INDEX_ROUTES.items():
        assert key in keys, f"{key!r} is not a release-ready product"
        assert reason in RESOLUTION_DROP_REASONS, reason
        assert "measured" in note, (
            f"{key!r} is declared unresolvable without a measurement; the "
            f"cost of asking is exactly what justifies not asking")


def test_the_discovery_report_carries_the_resolved_and_dropped_counts():
    """Requirement 4: fetchability as a number in the report, per product,
    beside the reason for every cell that did not make it."""
    from data.aerial.corpus.discover_pool import ProductResolution

    result = _result(resolution=(
        ProductResolution(key="nz_linz/nz_imagery", route_rendered=False,
                          offered=100, resolved=60, dropped=40, admitted=60,
                          fetchable=60,
                          dropped_by_reason={"no_covering_item": 40}),
        ProductResolution(key="it_fvg/trueorto_1720", route_rendered=True,
                          offered=20, resolved=20, dropped=0, admitted=20,
                          fetchable=20, dropped_by_reason={}),))
    report = sb.national_discovery_report(result, [], targets={}, seconds=0.0)

    assert report["pool_fetchable"] == 80
    assert report["resolution"][0]["dropped_by_reason"] == {"no_covering_item": 40}
    assert "no_covering_item" in report["resolution_drop_reasons"]


# --- NAIP: one discovery plan per UTM zone (Task 12) -------------------------
#
# NAIP is 35% of the corpus by design share and resolved ZERO cells until this
# section existed. The cause was never the catalogue: `us_naip/naip_pc` was
# planned as ONE national footprint in EPSG:5070, and every NAIP item is
# indexed in the UTM zone its state was flown in (EPSG:26910-26919 across
# CONUS). `match_cells_to_tiles` sets aside every tile whose `tile_crs` is not
# the crop lattice's CRS - it has to, because `fetch` windows a crop out of its
# tile by raw bbox arithmetic in one CRS - so every NAIP cell was dropped
# `tile_crs_mismatch`. The fix is one plan per zone, each with its own lattice,
# its own slice of the footprint and its own catalogue query.
#
# Nothing here reaches the network: the driver is faked exactly as it is above,
# and the strata is a synthetic all-built grid over a few km of Kansas.
NAIP_ZONE_14, NAIP_ZONE_15 = 14, 15


def test_a_longitude_belongs_to_exactly_one_utm_zone():
    """The mapping from ground to zone, and its only home.

    Bands are six degrees wide and HALF-OPEN in the east, so no longitude has
    two zones and none has none. The meridian itself belongs to the zone it
    opens - asserted, because a closed band is exactly how a boundary cell
    would end up in two plans.
    """
    assert sb.utm_zone_for_lon(-96.0) == 15
    assert sb.utm_zone_for_lon(-96.0000001) == 14
    assert sb.utm_zone_for_lon(-95.9999999) == 15
    assert sb.utm_zone_for_lon(-119.7871) == 11        # Fresno
    assert sb.utm_zone_for_lon(-93.6250) == 15         # Des Moines
    assert sb.utm_zone_for_lon(-70.2568) == 19         # Portland, Maine
    assert sb.utm_zone_band(15) == (-96.0, -90.0)
    for zone in range(1, 61):
        west, east = sb.utm_zone_band(zone)
        assert sb.utm_zone_for_lon(west) == zone
        assert sb.utm_zone_for_lon(east - 1e-9) == zone


def test_a_zone_crs_is_derived_from_the_zone_number_not_listed_twice():
    """Requirement 2: the zone number IS the CRS, by arithmetic. A hand-kept
    table of ten EPSG codes is a table that can drift from the band table
    beside it."""
    assert sb.utm_zone_epsg(15, sb.NAD83_UTM_EPSG_BASE) == "EPSG:26915"
    assert sb.utm_zone_epsg(10, sb.NAD83_UTM_EPSG_BASE) == "EPSG:26910"


def test_a_footprint_spanning_a_zone_boundary_splits_into_disjoint_clips():
    """No duplicates and no gaps, as areas: the clips tile the footprint and
    overlap in nothing but the meridian itself, which has no area."""
    footprint = box(-96.4, 38.4, -95.6, 38.6)
    clips = sb.zone_footprints(footprint, sb.NAD83_UTM_EPSG_BASE)

    assert sorted(clips) == [NAIP_ZONE_14, NAIP_ZONE_15]
    assert clips[NAIP_ZONE_14].union(clips[NAIP_ZONE_15]).area == \
        pytest.approx(footprint.area, rel=1e-9), "the clips must lose no ground"
    assert clips[NAIP_ZONE_14].intersection(clips[NAIP_ZONE_15]).area == 0.0, (
        "two zones sharing ground would discover the same crop twice")


def test_a_zone_with_no_ground_gets_no_plan():
    """A footprint wholly inside one band must not mint an empty plan for its
    neighbours: `candidate_cells` refuses an empty footprint outright."""
    clips = sb.zone_footprints(box(-95.0, 38.0, -94.0, 39.0),
                               sb.NAD83_UTM_EPSG_BASE)
    assert list(clips) == [NAIP_ZONE_15]


def test_every_cell_drawn_beside_a_zone_boundary_lands_in_exactly_one_zone():
    """The case most likely to be wrong, measured on real drawn cells.

    Each zone's clip is enumerated on that zone's OWN lattice, in that zone's
    own CRS, and every accepted cell centre is transformed back to lon/lat and
    handed to the one zone function. A cell drawn from the zone-14 plan whose
    centre is east of the meridian would be a crop cut in the wrong frame and
    paired with the wrong items; a cell no zone's draw can reach would be a
    hole in the corpus along every zone boundary in the country.
    """
    from pyproj import Transformer

    from data.aerial.corpus.footprint_index import candidate_cells
    from data.aerial.corpus.lattice import cell_centre

    footprint = box(-96.1, 38.4, -95.9, 38.6)      # 0.1 deg either side
    clips = sb.zone_footprints(footprint, sb.NAD83_UTM_EPSG_BASE)
    assert sorted(clips) == [NAIP_ZONE_14, NAIP_ZONE_15]

    seen_ground: set[tuple[float, float]] = set()
    per_zone: dict[int, int] = {}
    for zone, clip in clips.items():
        crs = sb.utm_zone_epsg(zone, sb.NAD83_UTM_EPSG_BASE)
        cells = candidate_cells(clip, crs, seed=12, limit=200)
        assert cells, f"zone {zone} drew nothing from ground it owns"
        to_wgs = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
        per_zone[zone] = len(cells)
        for ref in cells:
            lon, lat = to_wgs.transform(*cell_centre(ref.cell()))
            assert sb.utm_zone_for_lon(lon) == zone, (
                f"a cell drawn on the zone {zone} lattice sits at lon {lon}, "
                f"which is zone {sb.utm_zone_for_lon(lon)}")
            key = (round(lon, 6), round(lat, 6))
            assert key not in seen_ground, f"ground drawn twice, at {key}"
            seen_ground.add(key)
    assert min(per_zone.values()) > 0


# --- the coverage table declares the split ----------------------------------
def test_naip_is_covered_by_utm_zones_and_the_others_by_one_crs():
    """Exactly one of the two ways of saying where a product's crops are cut.
    A coverage carrying both would hold a CRS nothing reads, and a reader with
    no way to tell which one won."""
    for key, coverage in sb.NATIONAL_COVERAGE.items():
        assert bool(coverage.crs) != bool(coverage.utm_zone_epsg_base), key
    assert sb.NATIONAL_COVERAGE["us_naip/naip_pc"].utm_zone_epsg_base == \
        sb.NAD83_UTM_EPSG_BASE


def test_a_coverage_declaring_both_a_crs_and_a_zone_base_is_refused():
    with pytest.raises(sb.NationalPlanError):
        sb.NationalCoverage(crs="EPSG:5070", utm_zone_epsg_base=26900)
    with pytest.raises(sb.NationalPlanError):
        sb.NationalCoverage()


def test_the_conterminous_states_are_planned_across_ten_zones():
    """CONUS spans EPSG:26910..26919. Measured off the real coverage entry, so
    a coverage change that quietly dropped a coast shows up here."""
    conus = box(-124.8, 24.5, -66.9, 49.4)
    grounds = sb.plan_grounds(sb.NATIONAL_COVERAGE["us_naip/naip_pc"], conus)
    assert [crs for crs, _ in grounds] == [
        f"EPSG:269{zone}" for zone in range(10, 20)]


def test_a_single_crs_coverage_still_yields_exactly_one_ground():
    """--national's other seven products must be planned exactly as they are
    today; the split is NAIP's alone."""
    grounds = sb.plan_grounds(sb.NATIONAL_COVERAGE["nl_pdok/ortho25"],
                              box(4.0, 52.0, 5.0, 53.0))
    assert [crs for crs, _ in grounds] == ["EPSG:28992"]


# --- NAIP is no longer declared unresolvable --------------------------------
def _refs_in(crs, *cells):
    from data.aerial.corpus.footprint_index import CellRef
    from data.aerial.corpus.lattice import CROP_SIZE_M, Cell, cell_bbox

    return tuple(CellRef(crs=crs, col=ix, row=iy,
                         bbox=cell_bbox(Cell(crs=crs, size_m=CROP_SIZE_M,
                                             ix=ix, iy=iy)))
                 for ix, iy in cells)


def _naip_plan(zone: int, footprint, **kw):
    from data.aerial.corpus.discover_pool import DiscoveryPlan

    base = dict(source_id="us_naip", product_id="naip_pc", route_id="cog",
                block="naip", country="US",
                crs=sb.utm_zone_epsg(zone, sb.NAD83_UTM_EPSG_BASE),
                footprint=footprint, licence_ref="PD", geometry="orthophoto",
                declared_bands=("R", "G", "B", "NIR"), native_gsd_m=0.6,
                delivered_gsd_m=0.6, route_rendered=False,
                href="https://planetarycomputer.invalid/stac")
    base.update(kw)
    return DiscoveryPlan(**base)


def _naip_items(plan, refs, *, state: str = "ks", zone: int = 15):
    """One NAIP item per cell, in the plan's own CRS, with a real NAIP item id.

    The id matters twice over: `attribution.ADMIN_DECODERS['us_naip']` reads
    the state out of `^[a-z]{2}_m_`, and the §7.2 survey cap is keyed on what
    that decode returns.
    """
    from datetime import date

    from data.aerial.types import SourceTile

    acquired = date(2023, 7, 15)
    return [SourceTile(
        source_id="us_naip", product_id="naip_pc",
        tile_id=f"{state}_m_39095{i:02d}_ne_{zone}_060_20230715",
        bbox=ref.bbox, tile_crs=plan.crs, native_gsd_m=0.6,
        acquired_start=acquired, acquired_end=acquired,
        acquired_precision="day", href=f"https://blob.invalid/{state}_{i}.tif")
        for i, ref in enumerate(refs)]


def test_naip_is_not_declared_unresolvable_and_its_cells_carry_hrefs():
    """Requirement 1, at the resolver: the drop counter is what proves the
    declaration is no longer needed, so it is read here rather than asserted
    away."""
    assert "us_naip/naip_pc" not in sb.UNRESOLVABLE_INDEX_ROUTES, (
        "NAIP resolves once it is planned per UTM zone; the declaration that "
        "it cannot is what this task removes")

    plan = _naip_plan(15, box(-95.6, 38.4, -95.4, 38.6))
    refs = _refs_in(plan.crs, (10000, 4200), (10001, 4200))
    driver = _FakeDriver(_naip_items(plan, refs))
    report: dict = {}
    resolve = sb.driver_tile_resolver([], report,
                                      drivers={"us_naip/naip_pc": driver})

    answers = resolve(plan, refs)
    assert all(a.tiles for a in answers), [a.reason for a in answers]
    assert all(a.tiles[0].href.startswith("https://blob.invalid/")
               for a in answers)
    per = report["tile_resolve"]["per_product"]["us_naip/naip_pc"]
    assert per["dropped"] == {}, per
    assert per["resolved"] == 2


def test_a_naip_cell_resolves_only_against_items_from_its_own_zone():
    """The load-bearing half of the split. The SAME cells, resolved against a
    catalogue answering in the neighbouring zone's CRS, go back to being
    dropped `tile_crs_mismatch` - which is exactly what the single national
    EPSG:5070 plan did to every NAIP cell in the country."""
    plan = _naip_plan(15, box(-95.6, 38.4, -95.4, 38.6))
    refs = _refs_in(plan.crs, (10000, 4200), (10001, 4200))
    wrong_zone = _naip_items(_naip_plan(14, plan.footprint), refs, zone=14)
    report: dict = {}
    resolve = sb.driver_tile_resolver(
        [], report, drivers={"us_naip/naip_pc": _FakeDriver(wrong_zone)})

    answers = resolve(plan, refs)
    assert [a.reason for a in answers] == ["tile_crs_mismatch"] * 2
    per = report["tile_resolve"]["per_product"]["us_naip/naip_pc"]
    assert per["dropped"] == {"tile_crs_mismatch": 2}


# --- the §7.2 survey cap key is unchanged by the split ----------------------
def _all_built_strata(footprint_wgs84, cell_m: float = 500.0):
    """A `Strata` whose every cell over `footprint_wgs84` is `built`.

    Genuine rather than duck-typed: `census` reads the arrays directly, and
    the census is what every target in `discover_pool` is capped against.
    """
    import numpy as np
    from affine import Affine
    from pyproj import Transformer
    from rasterio.crs import CRS

    from data.aerial.corpus.strata import QUOTA_FAMILIES, Strata

    moll = "ESRI:54009"
    to_moll = Transformer.from_crs("EPSG:4326", moll, always_xy=True)
    w, s, e, n = footprint_wgs84.bounds
    xs, ys = to_moll.transform([w, e, w, e], [s, s, n, n])
    pad = 8_000.0
    x0, y1 = min(xs) - pad, max(ys) + pad
    width = int(np.ceil((max(xs) + pad - x0) / cell_m)) + 1
    height = int(np.ceil((y1 - (min(ys) - pad)) / cell_m)) + 1
    return Strata(
        codes=np.full((height, width), QUOTA_FAMILIES.index("built"),
                      dtype=np.int8),
        transform=Affine(cell_m, 0.0, x0, 0.0, -cell_m, y1),
        crs=CRS.from_string(moll))


#: Kansas either side of the 14/15 boundary meridian, and a strata that calls
#: all of it built - so the only thing under test is what the split does.
KS_ZONE_14 = box(-96.10, 38.40, -96.02, 38.48)
KS_ZONE_15 = box(-95.98, 38.40, -95.90, 38.48)
KS_STRATA_GROUND = box(-96.2, 38.3, -95.8, 38.6)


def _ks_resolver(plan, refs):
    """Every drawn cell answered by one NAIP item in the plan's own zone."""
    from data.aerial.corpus.discover_pool import CellResolution

    zone = int(plan.crs.split(":")[1]) - sb.NAD83_UTM_EPSG_BASE
    return [CellResolution(tiles=(item,))
            for item in _naip_items(plan, refs, state="ks", zone=zone)]


def test_the_survey_cap_key_is_unchanged_by_the_utm_zone_split():
    """Requirement 3, proven on a state that straddles a zone boundary.

    The §7.2 survey cap is (product x region x year) and for NAIP the region
    decodes from the ITEM id, not from the plan. Kansas is flown in zones 14
    and 15, so it is now drawn by two plans - and both halves must still count
    as ONE survey.

    Asserted on what the CAP DID, not only on the string. Under the default
    caps a block of 24 allows one survey `floor(0.15 * 24) == 3` crops, and
    that is what the two zone plans get BETWEEN them. Had the split reached the
    cap key - a per-zone product id, a per-zone region, a survey id carrying
    the CRS - the same run would hold 6, the ceiling would have doubled
    silently, and the anti-dominance guarantee §7.2 exists for would be gone.
    """
    from collections import Counter

    from data.aerial.corpus.discover_pool import discover_pool

    plans = [_naip_plan(14, KS_ZONE_14), _naip_plan(15, KS_ZONE_15)]
    result = discover_pool(plans, _all_built_strata(KS_STRATA_GROUND),
                           targets={"built": 24}, seed=12,
                           tile_resolver=_ks_resolver)

    assert {e.survey_id for e in result.entries} == {"naip_pc:US-KS:2023"}, (
        f"one state in two zones is still one survey: "
        f"{Counter(e.survey_id for e in result.entries)}")
    assert {e.admin_region for e in result.entries} == {"US-KS"}
    assert {e.product_id for e in result.entries} == {"naip_pc"}, (
        "the split must not reach the product id: it keys the survey cap, the "
        "crop id, the registry lookup and every downstream join")
    assert len(result.entries) == 3, (
        f"two zone plans of one state must share ONE survey's ceiling of "
        f"floor(0.15 * 24) == 3, not hold one each: {len(result.entries)}")
    assert result.cap_binds["survey"] > 0, (
        f"the cap has to be the thing that bound, or the count above is "
        f"arithmetic about supply: {dict(result.cap_binds)}")
    assert result.fetchable == len(result.entries)


def test_the_zones_of_one_product_share_that_products_quota():
    """A block visits its plans in order and the first is offered everything
    the caps allow - deliberate, and what the §7.2 caps redirect. But that is a
    rule about PRODUCTS: applying it between the ten plans of one product would
    hand NAIP's whole 35% to whichever UTM zone sorts first, i.e. three states
    on one coast.

    Measured with the caps out of the way, so the only thing deciding the mix
    is the quota machinery. Without `plan_share` this run is 24/0.
    """
    from collections import Counter

    from data.aerial.corpus.discover_pool import discover_pool
    from data.aerial.corpus.plan_pool import PoolCaps

    loose = PoolCaps(provider_fraction=10.0, survey_fraction=10.0,
                     admin_region_fraction=10.0, source_tile_max=999,
                     spatial_cell_max=999)
    plans = [_naip_plan(14, KS_ZONE_14), _naip_plan(15, KS_ZONE_15)]
    result = discover_pool(plans, _all_built_strata(KS_STRATA_GROUND),
                           targets={"built": 24}, seed=12, caps=loose,
                           tile_resolver=_ks_resolver)

    by_zone = Counter(e.crs for e in result.entries)
    assert len(result.entries) == 24, (
        f"sharing must not shrink a product whose ground is there: {by_zone}")
    assert by_zone == {"EPSG:26914": 12, "EPSG:26915": 12}, (
        f"one product's quota split evenly across its zones: {by_zone}")


def test_a_product_split_into_zones_still_takes_one_products_share():
    """The invariant that makes the split invisible to everything else: the
    block cannot tell a product drawn from two plans from the same product
    drawn from one. A second product in the same block must be offered exactly
    what it was offered before NAIP was split, or the split has quietly moved
    quota between products.
    """
    from collections import Counter

    from data.aerial.corpus.discover_pool import discover_pool

    other = _naip_plan(14, box(-96.10, 38.50, -96.02, 38.58),
                       product_id="other_pc")

    def run(naip_plans):
        return Counter(e.product_id for e in discover_pool(
            naip_plans + [other], _all_built_strata(KS_STRATA_GROUND),
            targets={"built": 100}, seed=12, tile_resolver=_ks_resolver).entries)

    one_plan = run([_naip_plan(14, KS_ZONE_14.union(KS_ZONE_15).envelope)])
    two_plans = run([_naip_plan(14, KS_ZONE_14), _naip_plan(15, KS_ZONE_15)])
    assert one_plan["other_pc"] > 0, "the control must draw the other product"
    assert two_plans["other_pc"] == one_plan["other_pc"], (
        f"splitting NAIP into zones moved quota between products: "
        f"{dict(one_plan)} -> {dict(two_plans)}")


def test_the_parser_can_print_its_own_help():
    """`--help` crashed with `TypeError: %o format: an integer is required`.

    argparse expands `%` in a help string, so a literal percent - here "45% of
    the corpus" in `--no-cover-refine` - is read as a format spec. Nothing in
    the suite invoked the formatter, so the crash shipped. Building the parser
    is not enough to catch it; the help must actually be FORMATTED.
    """
    import importlib.util
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    spec = importlib.util.spec_from_file_location(
        "_smoke_build_help", root / "scripts" / "smoke_build.py")
    module = importlib.util.module_from_spec(spec)
    import sys
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        text = module.build_parser().format_help()
    finally:
        sys.modules.pop(spec.name, None)
    assert "--no-cover-refine" in text
    assert "45% of the" in text


# --- LINZ resolves through its root catalogue (task 15) ---------------------
def test_linz_is_not_declared_unresolvable_and_its_cells_carry_hrefs():
    """The declaration that `s3://nz-imagery` cannot answer 'which item covers
    this cell' rested on the walk BEING the query - 2,105 item GETs against one
    of 823 collections. The root catalogue answers it in one GET plus one per
    candidate collection, so the declaration is what this task removes. The
    drop counter is what proves it; this is the cheap half."""
    assert "nz_linz/nz_imagery" not in sb.UNRESOLVABLE_INDEX_ROUTES, (
        "LINZ resolves once discovery reads catalog.json instead of walking "
        "items; the declaration that it cannot is what this task removes")


def test_the_linz_plan_drives_the_catalogue_index_not_the_item_walk():
    """`build_plans` is the one place a route's driver is configured, and a
    LINZ plan still walking items would resolve nothing however good the
    catalogue path is."""
    plan = next(p for p in sb.build_plans() if p.key == "nz_linz/nz_imagery")
    driver = plan.discovery()
    assert driver.catalog_index is True
    assert driver.tile_epsg == 2193
    assert driver.collection_gsd_max_m == 0.25
    # The gate is a BAND, not a ceiling: `<= 0.25 m` alone would admit the
    # 0.04-0.2 m urban programme, whose 1:500 and 1:1000 tiles are too small
    # to fill a 1024 m crop cell and whose native GSD is outside the range the
    # registry declares for this product.
    assert driver.collection_gsd_min_m == 0.25
    assert driver.min_tile_scale >= 2000


def test_linz_collections_are_selected_by_the_registrys_own_native_gsd_range():
    """Requirement 3. A discovery gate wider than the product's declared
    native GSD would ship crops whose `native_gsd_m` contradicts the manifest
    `package.py` writes from the registry."""
    from data.aerial.probe import measure_nz_linz as m_nz
    from data.aerial.sources.loader import load_registry

    registry = load_registry(sb.REGISTRY_PATH)
    product = next(p for s in registry.sources if s.id == "nz_linz"
                   for p in s.products if p.id == "nz_imagery")
    assert (m_nz.COLLECTION_GSD_MIN_M, m_nz.COLLECTION_GSD_MAX_M) == (
        product.native_gsd_m.min, product.native_gsd_m.max)


def test_a_linz_cell_resolves_to_a_real_tiff_href_through_the_resolver():
    """End to end through `driver_tile_resolver`, with the catalogue faked but
    the driver, the bucketing and the matching all real."""
    from data.aerial.corpus.lattice import CROP_SIZE_M
    from data.aerial.drivers import http_session
    from data.aerial.tests import test_discovery_linz_catalog as fx

    plan = _plan(source_id="nz_linz", product_id="nz_imagery", block="southern",
                 route_id="s3_static_cog", crs="EPSG:2193", native_gsd_m=0.25,
                 delivered_gsd_m=0.25, footprint=box(166.0, -47.0, 179.0, -34.0),
                 href="https://nz-imagery.s3.ap-southeast-2.amazonaws.com/catalog.json")
    b = fx.LIVE_COG_BOUNDS["CB08_5000_0107"]
    refs = _refs((int(b[0] // CROP_SIZE_M) + 1, int(b[1] // CROP_SIZE_M) + 1))

    fake = fx.FakeSession()
    real = http_session.session
    http_session.session = lambda: fake
    try:
        report: dict = {}
        resolve = sb.driver_tile_resolver(
            [], report, drivers={"nz_linz/nz_imagery": fx._driver()})
        answers = resolve(plan, refs)
    finally:
        http_session.session = real

    assert all(a.tiles for a in answers), [a.reason for a in answers]
    assert answers[0].tiles[0].href.endswith(".tiff")
    per = report["tile_resolve"]["per_product"]["nz_linz/nz_imagery"]
    assert per["resolved"] == 1 and per["dropped"] == {}
# --- the refiner over the LOCAL tile mirror (Task 14) ------------------------
#
# A national pass wedged at 38 s CPU / 73 threads / zero sockets because every
# distinct 3 degree tile is its own /vsis3 open through one site proxy. The
# tiles the footprints need are mirrored to disk instead; these pin what the
# refiner does with that mirror and what it says when a tile is not in it.
def _tile_on_disk(root, key: str, code: int = 40, *, n: int = 600):
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    from data.aerial.corpus.label_cover import WORLDCOVER_DEG_PER_PIXEL

    root.mkdir(parents=True, exist_ok=True)
    path = root / key.rsplit("/", 1)[-1]
    with rasterio.open(path, "w", driver="GTiff", width=n, height=n, count=1,
                       dtype="uint8", crs="EPSG:4326",
                       transform=from_origin(15.99, 46.01,
                                             WORLDCOVER_DEG_PER_PIXEL,
                                             WORLDCOVER_DEG_PER_PIXEL)) as dst:
        dst.write(np.full((n, n), code, dtype="uint8"), 1)
    return path


def _slovenia_refs(n: int):
    """`n` cells inside the one 3 degree tile a mirrored file can stand in for,
    each on its own patch of ground so a fake read can tell them apart."""
    return [_CellRef(crs="EPSG:4326", col=i, row=0,
                     bbox=(16.000 + 0.01 * i, 45.995,
                           16.009 + 0.01 * i, 46.004))
            for i in range(n)]


def test_the_refiner_labels_from_the_LOCAL_mirror_and_never_opens_a_socket(tmp_path):
    """THE LOAD-BEARING TEST for the refiner. The remote opener raises, so the
    only way these cells get labelled is off the files on disk. Take the
    local-tile preference out and this fails, which is precisely the property
    the mirror exists to buy: a pilot-scale pass with no /vsis3 opens at all.
    """
    from data.aerial.corpus.label_cover import (
        LocalFirstTileOpener, worldcover_key,
    )

    key = worldcover_key(16.0, 46.0)
    _tile_on_disk(tmp_path, key, 10, n=1500)         # tree_cover -> forest

    def never(k):
        raise AssertionError(f"went to the network for {k}")

    opener = LocalFirstTileOpener(tmp_path, remote_opener=never)
    report: dict = {}
    labels = sb.worldcover_refiner(report, tile_opener=opener, workers=4)(
        _slovenia_refs(6))

    assert labels == ["forest"] * 6
    stats = report["cover_refine"]
    assert stats["labelled"] == 6 and stats["failed"] == 0
    assert stats["tiles"]["local"] == 6
    assert stats["tiles"]["remote"] == 0


def test_a_tile_missing_from_the_mirror_is_NAMED_in_the_report(tmp_path):
    """Silent starvation guard number six. A tile the mirror does not hold
    still works - the remote path is still there and still bounded - but the
    run must be able to say WHICH tile it fell back on, or a mirror built from
    the wrong footprints looks exactly like a slow endpoint."""
    from data.aerial.corpus.label_cover import (
        LocalFirstTileOpener, worldcover_key,
    )

    key = worldcover_key(16.0, 46.0)
    remote_path = _tile_on_disk(tmp_path / "remote", key, 40, n=1500)
    (tmp_path / "mirror").mkdir()

    def remote(k):
        import rasterio
        return rasterio.open(remote_path)

    opener = LocalFirstTileOpener(tmp_path / "mirror", remote_opener=remote)
    report: dict = {}
    labels = sb.worldcover_refiner(report, tile_opener=opener, workers=1)(
        _slovenia_refs(3))

    assert labels == ["agriculture"] * 3, "the remote fallback still works"
    stats = report["cover_refine"]
    assert stats["tiles"]["remote"] == 3 and stats["tiles"]["local"] == 0
    assert stats["tiles"]["missing_tiles"] == {"N45E015": 3}


def test_a_cell_over_a_tile_that_does_not_EXIST_is_not_an_endpoint_failure(tmp_path):
    """The same argument as the tile seam, one level out. WorldCover ships land
    only, so a derived tile over open ocean 404s forever; three such cells in a
    row must not shed the pass as if the bucket had died. Counted under its own
    name, and it never touches the stall budget."""
    from data.aerial.corpus.label_cover import (
        LocalFirstTileOpener, worldcover_key,
    )

    key = worldcover_key(16.0, 46.0)
    _tile_on_disk(tmp_path, key, 10, n=1500)

    def never(k):
        raise AssertionError("an absent tile must not be asked for")

    # Every cell resolves to N45E015; declaring it absent makes all of them
    # absent, which is the pessimal case for the stall budget.
    opener = LocalFirstTileOpener(tmp_path / "empty", remote_opener=never,
                                  absent=("N45E015",))
    report: dict = {}
    refs = _slovenia_refs(8)
    labels = sb.worldcover_refiner(report, tile_opener=opener, workers=1,
                                   stall_limit=3)(refs)

    stats = report["cover_refine"]
    assert labels == [None] * 8
    assert stats["absent"] == 8
    assert stats["failed"] == 0, "a tile that does not exist is not a stall"
    assert stats["abandoned"] == 0, "eight absent tiles must not shed the pass"
    assert stats["reads"] == 8


def test_every_read_still_lands_in_exactly_one_outcome_counter_with_absent(tmp_path):
    """The audit invariant, extended by the new outcome. A cell that is neither
    labelled nor accounted for under some named reason is a cell that vanished,
    which is how the previous five starvations hid."""
    from data.aerial.corpus.label_cover import (
        CoverReadTimeout, WorldCoverTileAbsent,
    )

    def read(bbox, crs, *, version, open_dataset, timeout_s):
        i = _index(bbox)
        if i == 1:
            raise WorldCoverTileAbsent("S51E177 is not published")
        if i == 2:
            raise NotImplementedError("crop spans 2 WorldCover tiles")
        if i == 3:
            raise CoverReadTimeout("too slow")
        if i == 4:
            raise OSError("connection reset")
        return _window(bbox, 40 if i % 2 == 0 else 80)

    report: dict = {}
    sb.worldcover_refiner(report, read_window=read, workers=1,
                          stall_limit=99)(_lonlat_refs(8))
    s = report["cover_refine"]
    assert s["reads"] == (s["labelled"] + s["undecided"] + s["spanning"]
                          + s["absent"] + s["failed"])
    assert s["reads"] + s["abandoned"] == 8
    assert s["absent"] == 1 and s["spanning"] == 1
    assert s["timeouts"] == 1 and s["failed"] == 2
