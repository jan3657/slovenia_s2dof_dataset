"""Fetching a product's item index once, and proving it can be trusted after.

    python -m pytest data/aerial/tests/test_fetch_item_indexes.py -v

The third fetch-once cache in this repo, after `fetch_strata_layers` (two GHSL
rasters) and `fetch_worldcover_tiles` (175 tiles), and deliberately the same
shape: a lockfile that records what was fetched, a `--check` that re-verifies
it, and a re-run that skips what is already there AND still verifies.

The two things these tests protect are the two that fail quietly:

  * WHICH ROUTES. A route that is neither indexed nor deliberately left alone
    is a route nobody measured. Every product with a discovery driver has to
    appear in exactly one of the two tables, each entry carrying the number
    that put it there.
  * RESUMABILITY. A truncated index is the normal outcome of an interrupted
    transfer of 90,000+ items, and skipping on the filename alone would make
    it permanent.

The harvest is injected, so nothing here touches the network.
"""
from __future__ import annotations

import gzip
import json
from datetime import date, datetime, timedelta, timezone

import pytest

from data.aerial.drivers.discovery import item_index as ii
from data.aerial.types import SourceTile
from scripts import fetch_item_indexes as fii

NOW = datetime(2026, 8, 3, 12, 0, 0, tzinfo=timezone.utc)
KEY = "de_niedersachsen/dop20"


def _item(tile_id="t", bbox4326=(9.0, 52.0, 9.02, 52.02),
          bbox=(500000.0, 5000000.0, 501000.0, 5001000.0), crs="EPSG:25832"):
    return ii.IndexedItem(
        tile=SourceTile(source_id="de_niedersachsen", product_id="dop20",
                        tile_id=tile_id, bbox=bbox, tile_crs=crs,
                        native_gsd_m=0.2, acquired_start=date(2023, 5, 1),
                        acquired_end=date(2023, 5, 1), acquired_precision="day",
                        href=f"https://example.invalid/{tile_id}.tif"),
        bbox4326=bbox4326)


class FakeHarvester:
    """A discovery driver's harvest, without the endpoint."""

    def __init__(self, items, *, requests=3):
        self._items = list(items)
        self._requests = requests
        self.http_requests = 0
        self.calls = 0

    def harvest(self, *, vintage=None):
        self.calls += 1
        for i, item in enumerate(self._items):
            self.http_requests = min(self._requests, i + 1)
            yield item
        self.http_requests = self._requests


def _spec(key=KEY, **kw):
    base = dict(product_key=key, endpoint="https://example.invalid",
                collection="DOP", vintage=None,
                measurement="94 requests index 93,513 items",
                max_age_days=30)
    base.update(kw)
    return fii.IndexSpec(**base)


# --- which routes, and why ---------------------------------------------------
def test_every_indexed_route_names_a_real_product_with_a_discovery_driver():
    import scripts.smoke_build as sb

    by_key = {p.key: p for p in sb.build_plans()}
    for key in fii.INDEXED_ROUTES:
        assert key in by_key, f"{key} is not a release-ready product"
        assert by_key[key].discovery is not None, (
            f"{key} is a rendered route; it has no item index to fetch")


def test_every_indexed_route_carries_the_measurement_that_justifies_it():
    """The same discipline `UNRESOLVABLE_INDEX_ROUTES` is held to: a route is
    in this table because someone counted, and the count is written down."""
    for key, spec in fii.INDEXED_ROUTES.items():
        assert spec.measurement.strip(), f"{key} has no measurement"
        assert any(ch.isdigit() for ch in spec.measurement), (
            f"{key}'s measurement names no number: {spec.measurement!r}")


def test_every_route_with_an_index_is_either_cached_or_deliberately_not():
    """The silent-starvation guard on this file. A product with a discovery
    driver that is in NEITHER table is a route nobody measured, and it would
    keep paying ~1.1 s per bucket with nothing in the report to say so."""
    import scripts.smoke_build as sb

    with_index = {p.key for p in sb.build_plans() if p.discovery is not None}
    covered = set(fii.INDEXED_ROUTES) | set(fii.NOT_INDEXED)
    assert with_index - covered == set()
    assert set(fii.INDEXED_ROUTES) & set(fii.NOT_INDEXED) == set()


def test_an_index_is_built_for_exactly_the_vintage_the_harness_asks_for():
    """The one field that can be right in the lock and wrong for the run. NAIP
    is drawn with `vintage=(2021, 2024)`; an index fetched for anything
    narrower would report the years it never fetched as ground nobody flew."""
    import scripts.smoke_build as sb

    by_key = {p.key: p for p in sb.build_plans()}
    for key, spec in fii.INDEXED_ROUTES.items():
        assert spec.vintage == by_key[key].vintage, key


def test_an_indexed_route_takes_its_endpoint_from_the_probe_module():
    """The probe modules are the one place a route's endpoint and collection
    are written down; a second copy here is a copy that can drift."""
    import scripts.smoke_build as sb

    by_key = {p.key: p for p in sb.build_plans()}
    for key, spec in fii.INDEXED_ROUTES.items():
        driver = by_key[key].discovery()
        assert spec.endpoint == driver.endpoint, key
        assert spec.collection in (getattr(driver, "collection", None),
                                   *(getattr(driver, "collections", None) or ())), key


def test_every_route_left_alone_says_in_numbers_why():
    for key, note in fii.NOT_INDEXED.items():
        assert any(ch.isdigit() for ch in note), \
            f"{key} is left alone without a measurement: {note!r}"


def test_the_rendered_routes_are_not_in_either_table():
    """A WMS/WMTS route builds its request from the bbox alone and issues no
    catalogue query at all, so there is nothing here to cache or to excuse."""
    import scripts.smoke_build as sb

    rendered = {p.key for p in sb.build_plans() if p.discovery is None}
    assert rendered
    assert rendered & (set(fii.INDEXED_ROUTES) | set(fii.NOT_INDEXED)) == set()


# --- building ----------------------------------------------------------------
def test_a_build_writes_the_index_and_a_lock_that_describes_it(tmp_path):
    harvester = FakeHarvester([_item("a"), _item("b")], requests=4)
    locks = fii.build_indexes([_spec()], root=tmp_path, now=NOW,
                              harvesters={KEY: harvester})
    lock = locks[KEY]
    assert lock.items == 2
    assert lock.http_requests == 4
    assert lock.fetched_at == "2026-08-03T12:00:00Z"
    path = tmp_path / ii.index_filename(KEY)
    assert path.exists()
    assert len(gzip.decompress(path.read_bytes()).splitlines()) == 2
    assert ii.load_locks(tmp_path)[KEY] == lock


def test_a_second_run_skips_an_index_that_is_present_and_verified(tmp_path):
    harvester = FakeHarvester([_item("a")])
    fii.build_indexes([_spec()], root=tmp_path, now=NOW,
                      harvesters={KEY: harvester})
    again = FakeHarvester([_item("a")])
    fii.build_indexes([_spec()], root=tmp_path, now=NOW,
                      harvesters={KEY: again},
                      locked=ii.load_locks(tmp_path))
    assert again.calls == 0


def test_a_truncated_index_is_refetched_rather_than_made_permanent(tmp_path):
    """Skipping on the filename alone would leave an interrupted transfer in
    place forever, and it would answer queries - with a fraction of the
    country's items."""
    harvester = FakeHarvester([_item("a"), _item("b")])
    fii.build_indexes([_spec()], root=tmp_path, now=NOW,
                      harvesters={KEY: harvester})
    path = tmp_path / ii.index_filename(KEY)
    path.write_bytes(path.read_bytes()[:-5])
    again = FakeHarvester([_item("a"), _item("b")])
    fii.build_indexes([_spec()], root=tmp_path, now=NOW,
                      harvesters={KEY: again}, locked=ii.load_locks(tmp_path))
    assert again.calls == 1
    assert not ii.verify_lock(ii.load_locks(tmp_path)[KEY], path)


def test_a_forced_refresh_refetches_an_index_that_verifies(tmp_path):
    harvester = FakeHarvester([_item("a")])
    fii.build_indexes([_spec()], root=tmp_path, now=NOW,
                      harvesters={KEY: harvester})
    again = FakeHarvester([_item("a")])
    fii.build_indexes([_spec()], root=tmp_path, now=NOW,
                      harvesters={KEY: again},
                      locked=ii.load_locks(tmp_path), refresh=True)
    assert again.calls == 1


def test_an_index_that_harvests_nothing_is_refused_rather_than_written(tmp_path):
    """An empty index is indistinguishable, at query time, from a country with
    no imagery: every cell would drop `no_covering_item`. A harvest that
    returns nothing is a broken fetch, not a discovery about the ground."""
    with pytest.raises(SystemExit):
        fii.build_indexes([_spec()], root=tmp_path, now=NOW,
                          harvesters={KEY: FakeHarvester([])})
    assert not (tmp_path / ii.index_filename(KEY)).exists()


def test_an_empty_refresh_does_not_destroy_the_index_it_was_refreshing(tmp_path):
    """The version of that bug that costs something. A refresh writes over the
    live index, so an endpoint that answers with an empty page - a bad deploy,
    a changed collection name - would take out the working copy on its way to
    reporting the failure, and the next run would have no cache at all."""
    fii.build_indexes([_spec()], root=tmp_path, now=NOW,
                      harvesters={KEY: FakeHarvester([_item("a"), _item("b")])})
    good = ii.load_locks(tmp_path)[KEY]
    with pytest.raises(SystemExit):
        fii.build_indexes([_spec()], root=tmp_path, now=NOW,
                          harvesters={KEY: FakeHarvester([])},
                          locked=ii.load_locks(tmp_path), refresh=True)
    path = tmp_path / ii.index_filename(KEY)
    assert path.exists()
    assert ii.verify_lock(good, path) == []
    assert ii.open_index(KEY, root=tmp_path, now=NOW).items == 2


def test_the_index_is_written_through_a_part_file(tmp_path):
    """An interrupted write must not leave a file that LOOKS complete beside a
    lock that describes the whole thing."""
    harvester = FakeHarvester([_item("a")])
    fii.build_indexes([_spec()], root=tmp_path, now=NOW,
                      harvesters={KEY: harvester})
    assert list(tmp_path.glob("*.part")) == []


# --- checking ----------------------------------------------------------------
def test_check_is_clean_on_a_freshly_built_index(tmp_path):
    fii.build_indexes([_spec()], root=tmp_path, now=NOW,
                      harvesters={KEY: FakeHarvester([_item("a")])})
    assert fii.check_indexes([_spec()], root=tmp_path, now=NOW,
                             locked=ii.load_locks(tmp_path)) == []


def test_check_names_an_index_nobody_ever_fetched(tmp_path):
    problems = fii.check_indexes([_spec()], root=tmp_path, now=NOW, locked={})
    assert problems and KEY in problems[0]


def test_check_names_an_index_that_has_gone_stale(tmp_path):
    """Requirement 3 in the tool the operator actually runs: the age is a
    reported condition, not something a run discovers by resolving nothing."""
    fii.build_indexes([_spec()], root=tmp_path, now=NOW - timedelta(days=45),
                      harvesters={KEY: FakeHarvester([_item("a")])})
    problems = fii.check_indexes([_spec()], root=tmp_path,
                                 now=NOW, locked=ii.load_locks(tmp_path))
    assert problems and "45" in problems[0] and "stale" in problems[0]


def test_check_names_an_index_whose_bytes_drifted(tmp_path):
    fii.build_indexes([_spec()], root=tmp_path, now=NOW,
                      harvesters={KEY: FakeHarvester([_item("a")])})
    path = tmp_path / ii.index_filename(KEY)
    path.write_bytes(path.read_bytes()[:-3])
    problems = fii.check_indexes([_spec()], root=tmp_path, now=NOW,
                                 locked=ii.load_locks(tmp_path))
    assert problems


def test_check_names_an_index_built_for_a_different_vintage(tmp_path):
    """The spec is what the pipeline will ask; a lock built for a narrower
    date range answers a wider question with a survey gap that is not there."""
    fii.build_indexes([_spec(vintage=(2021, 2024))], root=tmp_path, now=NOW,
                      harvesters={KEY: FakeHarvester([_item("a")])})
    problems = fii.check_indexes([_spec(vintage=(2019, 2024))], root=tmp_path,
                                 now=NOW, locked=ii.load_locks(tmp_path))
    assert problems and "vintage" in problems[0]


# --- the live comparison ------------------------------------------------------
def test_a_live_sample_that_agrees_with_the_cache_reports_no_drift(tmp_path):
    fii.build_indexes([_spec()], root=tmp_path, now=NOW,
                      harvesters={KEY: FakeHarvester([_item("a")])})
    index = ii.open_index(KEY, root=tmp_path, now=NOW)

    class Live:
        def search(self, aoi, *, vintage=None, limit=50):
            return [_item("a").tile]

    drift = fii.compare_live(index, Live(), samples=3, seed=1)
    assert drift.compared == 3 and drift.disagreements == []


def test_a_live_sample_the_cache_has_never_heard_of_is_reported(tmp_path):
    """The drift check that is worth running: it compares the ANSWER, not a
    timestamp. A survey published since the snapshot shows up as a bucket the
    live catalogue answers and the cache does not."""
    fii.build_indexes([_spec()], root=tmp_path, now=NOW,
                      harvesters={KEY: FakeHarvester([_item("a")])})
    index = ii.open_index(KEY, root=tmp_path, now=NOW)

    class Live:
        def search(self, aoi, *, vintage=None, limit=50):
            return [_item("a").tile, _item("brand_new").tile]

    drift = fii.compare_live(index, Live(), samples=2, seed=1)
    assert drift.disagreements
    assert "brand_new" in drift.disagreements[0]


# --- the command line ---------------------------------------------------------
def test_plan_reports_what_would_be_fetched_without_fetching(tmp_path, capsys):
    """`--plan` is the same courtesy `fetch_worldcover_tiles --plan` gives:
    the number before the bytes."""
    def refuse(spec):
        raise AssertionError("--plan must not harvest")

    assert fii.main(["--plan", "--root", str(tmp_path)],
                    harvester_for=refuse) == 0
    out = capsys.readouterr().out
    for key in fii.INDEXED_ROUTES:
        assert key in out


def test_check_on_an_unbuilt_cache_exits_nonzero_and_says_which(tmp_path, capsys):
    assert fii.main(["--check", "--root", str(tmp_path)]) == 1
    err = capsys.readouterr().err
    assert any(key in err for key in fii.INDEXED_ROUTES)


def test_help_renders():
    """`fetch_worldcover_tiles`'s lesson: a literal % in a help string makes
    argparse raise, and a tool with no usable help is a tool nobody runs."""
    fii.build_parser().format_help()
