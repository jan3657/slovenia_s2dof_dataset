"""Wiring the cached item index into the resolver (Task 16).

    python -m pytest data/aerial/tests/test_smoke_build_item_index.py -v

`driver_tile_resolver` is the last thing in this pipeline that reaches the
network per unit of ground. These tests pin the three decisions that turns it
into a local read:

  * a product WITH a usable cached index is answered from disk and its live
    driver is never built, let alone called;
  * a product with NO cached index still queries live, exactly as before, so a
    checkout that has never run the fetcher still works;
  * a product whose cached index has gone STALE drops its cells under a
    counted reason and is NOT quietly answered from the old snapshot, and NOT
    quietly failed over to the per-bucket querying that does not finish.

Nothing here touches the network.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from shapely.geometry import box

import scripts.smoke_build as sb
from data.aerial.corpus.discover_pool import RESOLUTION_DROP_REASONS
from data.aerial.drivers.discovery import item_index as ii
from data.aerial.types import SourceTile

NOW = datetime(2026, 8, 3, 12, 0, 0, tzinfo=timezone.utc)
KEY = "ch_swisstopo/swissimage_dop10"
CRS = "EPSG:2193"


def _refs(*cells):
    from data.aerial.corpus.footprint_index import CellRef
    from data.aerial.corpus.lattice import CROP_SIZE_M, Cell, cell_bbox

    return tuple(CellRef(crs=CRS, col=ix, row=iy,
                         bbox=cell_bbox(Cell(crs=CRS, size_m=CROP_SIZE_M,
                                             ix=ix, iy=iy)))
                 for ix, iy in cells)


def _plan(**kw):
    from data.aerial.corpus.discover_pool import DiscoveryPlan

    base = dict(source_id="ch_swisstopo", product_id="swissimage_dop10",
                route_id="cog", block="si_neighbours", country="NZ", crs=CRS,
                footprint=box(174.7, -41.3, 174.8, -41.2),
                licence_ref="CC-BY-4.0", geometry="orthophoto",
                declared_bands=("R", "G", "B"), native_gsd_m=0.3,
                delivered_gsd_m=0.3, route_rendered=False,
                href="https://catalog.invalid")
    base.update(kw)
    return DiscoveryPlan(**base)


def _indexed(*cells):
    """One index item per crop cell, carrying both frames of its bbox."""
    from data.aerial.corpus.lattice import CROP_SIZE_M, Cell, cell_bbox
    from rasterio.warp import transform_bounds

    out = []
    for ix, iy in cells:
        bbox = cell_bbox(Cell(crs=CRS, size_m=CROP_SIZE_M, ix=ix, iy=iy))
        out.append(ii.IndexedItem(
            tile=SourceTile(source_id="ch_swisstopo",
                            product_id="swissimage_dop10",
                            tile_id=f"i_{ix}_{iy}", bbox=bbox, tile_crs=CRS,
                            native_gsd_m=0.3, acquired_start=date(2023, 6, 1),
                            acquired_end=date(2023, 6, 1),
                            acquired_precision="day",
                            href=f"https://items.invalid/{ix}_{iy}.tif"),
            bbox4326=tuple(transform_bounds(CRS, "EPSG:4326", *bbox))))
    return out


def _cache(tmp_path, cells, *, fetched_at=NOW, max_age_days=30, key=KEY):
    path = tmp_path / ii.index_filename(key)
    written = ii.write_index(path, _indexed(*cells))
    ii.write_locks(tmp_path, {key: ii.IndexLock.of(
        path, product_key=key, endpoint="https://stac.invalid",
        collection="c", vintage=None, items=written.items,
        fetched_at=fetched_at, max_age_days=max_age_days, http_requests=9,
        seconds=1.0, bbox=written.bbox, tile_crs=written.tile_crs)})
    return tmp_path


class _NeverBuilt:
    """A `SourcePlan.discovery` factory that fails the test if it is called."""

    def __init__(self):
        self.built = 0

    def __call__(self):
        self.built += 1
        raise AssertionError("the live driver was built despite a cached index")


class _Live:
    def __init__(self, tiles=()):
        self.calls = 0
        self.tiles = list(tiles)

    def search(self, aoi, *, vintage=None, limit=50):
        self.calls += 1
        return self.tiles[:limit]


# --- the cache is preferred ---------------------------------------------------
def test_a_product_with_a_cached_index_is_answered_from_disk(tmp_path):
    root = _cache(tmp_path, [(1000, 2000), (1001, 2000)])
    harness = sb.SourcePlan(source_id="ch_swisstopo",
                            product_id="swissimage_dop10", aois={},
                            raster=lambda: None, discovery=_NeverBuilt())
    report: dict = {}
    resolve = sb.driver_tile_resolver([harness], report, index_root=root,
                                      now=NOW)
    answers = resolve(_plan(), _refs((1000, 2000), (1001, 2000)))
    assert all(a.tiles for a in answers)
    assert [a.tiles[0].tile_id for a in answers] == ["i_1000_2000", "i_1001_2000"]


def test_the_report_says_which_products_were_answered_from_a_cache(tmp_path):
    """A run that got its answers from a month-old snapshot and one that asked
    the catalogue are not the same run, and the report has to be able to tell
    them apart."""
    root = _cache(tmp_path, [(1000, 2000)], fetched_at=NOW - timedelta(days=3))
    harness = sb.SourcePlan(source_id="ch_swisstopo",
                            product_id="swissimage_dop10", aois={},
                            raster=lambda: None, discovery=_NeverBuilt())
    report: dict = {}
    resolve = sb.driver_tile_resolver([harness], report, index_root=root,
                                      now=NOW)
    resolve(_plan(), _refs((1000, 2000)))
    per = report["tile_resolve"]["per_product"][KEY]
    assert per["index"]["source"] == "cache"
    assert per["index"]["items"] == 1
    assert round(per["index"]["age_days"]) == 3
    assert report["tile_resolve"]["http_requests"] == 0


def test_a_cached_product_costs_no_http_requests_however_many_buckets(tmp_path):
    """Requirement 1, at the resolver. 200 buckets 20 km apart is 200 queries
    and zero requests; before this task it was 200 requests, ~1.1 s each."""
    # 20 x 10 buckets, 40 crop cells apart. Spread over one axis only, 200
    # buckets would run 8,000 km east and leave EPSG:2193's valid domain, where
    # `transform_bounds` stops returning a usable box - a fact about NZTM, not
    # about the index.
    cells = [(1000 + 40 * (i % 20), 2000 + 40 * (i // 20)) for i in range(200)]
    root = _cache(tmp_path, cells)
    harness = sb.SourcePlan(source_id="ch_swisstopo",
                            product_id="swissimage_dop10", aois={},
                            raster=lambda: None, discovery=_NeverBuilt())
    report: dict = {}
    resolve = sb.driver_tile_resolver([harness], report, index_root=root,
                                      now=NOW)
    resolve(_plan(), _refs(*cells))
    stats = report["tile_resolve"]
    assert stats["queries"] == 200
    assert stats["http_requests"] == 0
    assert stats["resolved"] == 200


# --- no cache: unchanged behaviour --------------------------------------------
def test_a_product_with_no_cached_index_still_queries_live(tmp_path):
    """The pre-Task-16 path, kept: an empty cache directory must not turn a
    working route into a starved one."""
    live = _Live()
    harness = sb.SourcePlan(source_id="ch_swisstopo",
                            product_id="swissimage_dop10", aois={},
                            raster=lambda: None, discovery=lambda: live)
    report: dict = {}
    resolve = sb.driver_tile_resolver([harness], report,
                                      index_root=tmp_path / "empty", now=NOW)
    resolve(_plan(), _refs((1000, 2000)))
    assert live.calls == 1
    assert report["tile_resolve"]["per_product"][KEY]["index"]["source"] == "live"


# --- staleness ----------------------------------------------------------------
def test_index_stale_is_a_documented_drop_reason():
    assert "index_stale" in RESOLUTION_DROP_REASONS
    assert "fetch_item_indexes" in RESOLUTION_DROP_REASONS["index_stale"]


def test_a_stale_cached_index_drops_its_cells_with_a_counted_reason(tmp_path):
    """Requirement 3 and requirement 5 together. The snapshot is old enough
    that an href in it may already 404, so it is not used - and the cells are
    dropped under their own name, never folded into `no_covering_item`, which
    would read as ground nobody flew."""
    root = _cache(tmp_path, [(1000, 2000)], fetched_at=NOW - timedelta(days=61),
                  max_age_days=30)
    harness = sb.SourcePlan(source_id="ch_swisstopo",
                            product_id="swissimage_dop10", aois={},
                            raster=lambda: None, discovery=_NeverBuilt())
    report: dict = {}
    resolve = sb.driver_tile_resolver([harness], report, index_root=root,
                                      now=NOW)
    answers = resolve(_plan(), _refs((1000, 2000), (1001, 2000)))
    assert [a.reason for a in answers] == ["index_stale", "index_stale"]
    per = report["tile_resolve"]["per_product"][KEY]
    assert per["dropped"] == {"index_stale": 2}
    assert "61" in per["note"]


def test_a_stale_index_does_not_silently_fall_back_to_querying_live(tmp_path):
    """The alternative failure. Falling back would be correct and would take
    hours - the exact run this task exists to make finish - so it is a
    decision the operator makes, not one the code makes quietly."""
    root = _cache(tmp_path, [(1000, 2000)], fetched_at=NOW - timedelta(days=61))
    live = _Live()
    harness = sb.SourcePlan(source_id="ch_swisstopo",
                            product_id="swissimage_dop10", aois={},
                            raster=lambda: None, discovery=lambda: live)
    resolve = sb.driver_tile_resolver([harness], {}, index_root=root, now=NOW)
    resolve(_plan(), _refs((1000, 2000)))
    assert live.calls == 0


def test_a_stale_index_is_used_when_the_operator_asks_for_it(tmp_path):
    root = _cache(tmp_path, [(1000, 2000)], fetched_at=NOW - timedelta(days=61))
    harness = sb.SourcePlan(source_id="ch_swisstopo",
                            product_id="swissimage_dop10", aois={},
                            raster=lambda: None, discovery=_NeverBuilt())
    report: dict = {}
    resolve = sb.driver_tile_resolver([harness], report, index_root=root,
                                      now=NOW, allow_stale_index=True)
    answers = resolve(_plan(), _refs((1000, 2000)))
    assert answers[0].tiles
    per = report["tile_resolve"]["per_product"][KEY]
    assert per["index"]["source"] == "cache"
    assert per["index"]["stale"] is True


def test_the_stale_policy_is_reported_whether_or_not_it_bites(tmp_path):
    root = _cache(tmp_path, [(1000, 2000)])
    harness = sb.SourcePlan(source_id="ch_swisstopo",
                            product_id="swissimage_dop10", aois={},
                            raster=lambda: None, discovery=_NeverBuilt())
    report: dict = {}
    sb.driver_tile_resolver([harness], report, index_root=root, now=NOW)
    assert report["tile_resolve"]["allow_stale_index"] is False


def test_every_discovery_driver_the_harness_builds_counts_its_own_requests():
    """`report['tile_resolve']['http_requests']` is THE number this task
    claims, and it is a sum over whatever drivers the run happened to build. A
    driver that answered 30,000 buckets while reporting nothing would make the
    claim unfalsifiable, so every one of them carries the counter - including
    the routes that were deliberately left querying live."""
    built = [p.discovery() for p in sb.build_plans() if p.discovery is not None]
    assert len(built) >= 5
    for driver in built:
        assert getattr(driver, "http_requests", None) == 0, type(driver).__name__
    assert ii.LocalItemIndex.http_requests == 0


# --- the command line ---------------------------------------------------------
def test_the_national_run_takes_an_explicit_stale_index_flag():
    args = sb.build_parser().parse_args(["--out", "x", "--national",
                                         "--allow-stale-index"])
    assert args.allow_stale_index is True
    assert sb.build_parser().parse_args(["--out", "x"]).allow_stale_index is False


def test_a_corrupt_cached_index_refuses_rather_than_answering_half(tmp_path):
    """A truncated file is the normal outcome of an interrupted transfer. It
    would answer - with a fraction of the country - so it must not open."""
    root = _cache(tmp_path, [(1000, 2000), (1001, 2000)])
    path = root / ii.index_filename(KEY)
    path.write_bytes(path.read_bytes()[:-5])
    harness = sb.SourcePlan(source_id="ch_swisstopo",
                            product_id="swissimage_dop10", aois={},
                            raster=lambda: None, discovery=_NeverBuilt())
    report: dict = {}
    resolve = sb.driver_tile_resolver([harness], report, index_root=root,
                                      now=NOW)
    answers = resolve(_plan(), _refs((1000, 2000)))
    assert [a.reason for a in answers] == ["index_corrupt"]
    assert "index_corrupt" in RESOLUTION_DROP_REASONS
