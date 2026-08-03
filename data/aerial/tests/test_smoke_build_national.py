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
