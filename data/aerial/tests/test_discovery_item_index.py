"""A product's item index, fetched once and then read from disk (Task 16).

    python -m pytest data/aerial/tests/test_discovery_item_index.py -v

WHY THIS EXISTS
---------------
`driver_tile_resolver` issues one catalogue query per 20 km bucket. Measured
2026-08-02 through this site's proxy that is ~1.1 s per query, and NAIP's
national ground is ~20,000 buckets over four draw rounds - hours, and the
reason a `--limit 50000` run has never finished. The same disease this project
cured for GHSL (two rasters, read locally), for WorldCover (175 tiles, read
locally) and for LINZ (one catalogue GET instead of a 2,105-item walk).

The cure here is the same: fetch the item index ONCE, then answer every bucket
from disk. These tests pin the three things that can go wrong quietly:

  * the ANSWER. A local index that answers differently from the live one ships
    a different corpus. Intersection is tested in the same WGS84 frame the
    service tests it in, `limit` truncates the same way, and a `vintage` the
    snapshot does not cover is REFUSED rather than answered from a narrower
    index.
  * the COST. A query must cost zero HTTP requests, however many are asked.
    The fake session here raises if anything reaches for it.
  * the AGE. A cached index is a snapshot of a live catalogue, so a stale one
    resolves cells to assets that may no longer exist. Age is enforced, not
    advisory: past `max_age_days` the index refuses to open.

Nothing here touches the network.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest

from data.aerial.drivers.discovery import item_index as ii
from data.aerial.types import SourceTile

NOW = datetime(2026, 8, 3, 12, 0, 0, tzinfo=timezone.utc)


def _tile(tile_id="t", bbox=(500000.0, 5000000.0, 501000.0, 5001000.0),
          crs="EPSG:25832", gsd=0.2, start=date(2023, 5, 1), end=date(2023, 5, 1),
          precision="day", href="https://example.invalid/t.tif"):
    return SourceTile(source_id="de_niedersachsen", product_id="dop20",
                      tile_id=tile_id, bbox=bbox, tile_crs=crs,
                      native_gsd_m=gsd, acquired_start=start, acquired_end=end,
                      acquired_precision=precision, href=href)


def _item(tile_id="t", bbox4326=(9.0, 52.0, 9.02, 52.02), **kw):
    return ii.IndexedItem(tile=_tile(tile_id=tile_id, **kw), bbox4326=bbox4326)


def _build(tmp_path, items, *, key="de_niedersachsen/dop20", fetched_at=NOW,
           vintage=None, max_age_days=ii.DEFAULT_MAX_AGE_DAYS,
           endpoint="https://example.invalid", collection="DOP",
           http_requests=1, seconds=0.0):
    """Write an index plus its lock the way the fetcher does."""
    root = tmp_path
    path = root / ii.index_filename(key)
    written = ii.write_index(path, items)
    lock = ii.IndexLock.of(
        path, product_key=key, endpoint=endpoint, collection=collection,
        vintage=vintage, items=written.items, fetched_at=fetched_at,
        max_age_days=max_age_days, http_requests=http_requests,
        seconds=seconds, bbox=written.bbox, tile_crs=written.tile_crs)
    ii.write_locks(root, {key: lock})
    return root


# --- the record round-trip ---------------------------------------------------
def test_a_tile_written_to_the_index_reads_back_identical():
    """The cache holds SourceTiles, so a cached answer and a live one are the
    same object or the corpus differs by which path drew it."""
    item = _item()
    assert ii.record_to_item(ii.item_to_record(item)) == item


def test_a_tile_with_no_dates_round_trips_as_no_dates():
    """`None` and 'never flown' are different from a date, and a JSON round
    trip is exactly where one silently becomes the other."""
    item = _item(start=None, end=None, precision="range")
    back = ii.record_to_item(ii.item_to_record(item))
    assert back.tile.acquired_start is None and back.tile.acquired_end is None
    assert back.tile.acquired_precision == "range"


def test_the_native_bbox_and_the_wgs84_bbox_are_both_kept():
    """The native bbox is what `match_cells_to_tiles` does arithmetic in; the
    WGS84 one is what the SERVICE intersects a bbox query against. Keeping
    only one means either the match is done in the wrong frame or the query
    is."""
    item = _item(bbox=(500000.0, 5000000.0, 501000.0, 5001000.0),
                 bbox4326=(9.0, 52.0, 9.02, 52.02))
    back = ii.record_to_item(ii.item_to_record(item))
    assert back.tile.bbox == (500000.0, 5000000.0, 501000.0, 5001000.0)
    assert back.bbox4326 == (9.0, 52.0, 9.02, 52.02)


# --- the answer --------------------------------------------------------------
def test_a_query_returns_the_tiles_whose_wgs84_bbox_intersects_the_aoi(tmp_path):
    root = _build(tmp_path, [
        _item("near", bbox4326=(9.00, 52.00, 9.02, 52.02)),
        _item("far", bbox4326=(11.00, 53.00, 11.02, 53.02)),
    ])
    index = ii.open_index("de_niedersachsen/dop20", root=root, now=NOW)
    got = index.search((8.99, 51.99, 9.01, 52.01))
    assert [t.tile_id for t in got] == ["near"]


def test_a_tile_that_only_TOUCHES_the_aoi_edge_is_returned(tmp_path):
    """Intersection, not containment: a service answers a bbox query with
    every item that overlaps it at all, and an item sharing only an edge with
    a 20 km bucket can still be the one that covers a crop on that edge."""
    root = _build(tmp_path, [_item("edge", bbox4326=(9.0, 52.0, 9.02, 52.02))])
    index = ii.open_index("de_niedersachsen/dop20", root=root, now=NOW)
    assert [t.tile_id for t in index.search((8.98, 51.98, 9.00, 52.00))] == ["edge"]


def test_a_query_over_empty_ground_returns_nothing_rather_than_guessing(tmp_path):
    root = _build(tmp_path, [_item("t", bbox4326=(9.0, 52.0, 9.02, 52.02))])
    index = ii.open_index("de_niedersachsen/dop20", root=root, now=NOW)
    assert index.search((0.0, 0.0, 0.1, 0.1)) == []


def test_a_query_spanning_several_index_bins_finds_tiles_in_all_of_them(tmp_path):
    """The index bins by whole degrees to keep a query cheap; a bucket that
    straddles a bin edge must still see both sides, or coverage silently stops
    at every integer degree."""
    root = _build(tmp_path, [
        _item("west", bbox4326=(8.90, 51.90, 8.95, 51.95)),
        _item("east", bbox4326=(9.05, 52.05, 9.10, 52.10)),
    ])
    index = ii.open_index("de_niedersachsen/dop20", root=root, now=NOW)
    assert sorted(t.tile_id for t in index.search((8.8, 51.8, 9.2, 52.2))) == \
        ["east", "west"]


def test_the_same_query_twice_returns_the_same_tiles_in_the_same_order(tmp_path):
    root = _build(tmp_path, [_item(f"t{i}", bbox4326=(9.0, 52.0, 9.5, 52.5))
                             for i in range(5)])
    index = ii.open_index("de_niedersachsen/dop20", root=root, now=NOW)
    first = [t.tile_id for t in index.search((9.0, 52.0, 9.4, 52.4))]
    assert first == [t.tile_id for t in index.search((9.0, 52.0, 9.4, 52.4))]
    assert first == ["t0", "t1", "t2", "t3", "t4"]


def test_an_answer_is_capped_at_limit_so_truncation_reads_the_same(tmp_path):
    """`driver_tile_resolver` calls an answer of exactly `limit` items
    truncated and drops those cells `index_truncated` rather than reporting a
    survey gap. A local index that ignored `limit` would silently change that
    judgement for every dense bucket."""
    root = _build(tmp_path, [_item(f"t{i}", bbox4326=(9.0, 52.0, 9.5, 52.5))
                             for i in range(10)])
    index = ii.open_index("de_niedersachsen/dop20", root=root, now=NOW)
    assert len(index.search((9.0, 52.0, 9.4, 52.4), limit=4)) == 4


def test_tiles_in_another_crs_are_returned_not_filtered(tmp_path):
    """NAIP is flown per UTM zone and `match_cells_to_tiles` is the one place
    a foreign-CRS tile is set aside, under its own counted reason. An index
    that filtered here would turn `tile_crs_mismatch` into `no_covering_item`
    - a wiring fault reported as a survey gap."""
    root = _build(tmp_path, [
        _item("z11", crs="EPSG:26911", bbox4326=(9.0, 52.0, 9.02, 52.02)),
        _item("z12", crs="EPSG:26912", bbox4326=(9.0, 52.0, 9.02, 52.02)),
    ])
    index = ii.open_index("de_niedersachsen/dop20", root=root, now=NOW)
    assert sorted(t.tile_crs for t in index.search((9.0, 52.0, 9.01, 52.01))) == \
        ["EPSG:26911", "EPSG:26912"]


# --- the cost ----------------------------------------------------------------
def test_a_search_makes_no_http_request_however_many_are_asked(tmp_path, monkeypatch):
    """Requirement 1. The fake session fails the test the moment anything
    reaches for it, so this cannot pass by being merely fast."""
    from data.aerial.drivers import http_session

    class NoNetwork:
        def get(self, *a, **k):
            raise AssertionError("went to the network")

        post = get

    monkeypatch.setattr(http_session, "session", lambda: NoNetwork())
    root = _build(tmp_path, [_item("t", bbox4326=(9.0, 52.0, 9.5, 52.5))])
    index = ii.open_index("de_niedersachsen/dop20", root=root, now=NOW)
    for i in range(500):
        index.search((9.0 + i * 1e-4, 52.0, 9.1 + i * 1e-4, 52.1))
    assert index.queries == 500
    assert index.http_requests == 0


# --- the vintage -------------------------------------------------------------
def test_a_vintage_narrower_than_the_snapshot_is_filtered_locally(tmp_path):
    root = _build(tmp_path, [
        _item("y2021", start=date(2021, 6, 1), end=date(2021, 6, 1),
              bbox4326=(9.0, 52.0, 9.02, 52.02)),
        _item("y2023", start=date(2023, 6, 1), end=date(2023, 6, 1),
              bbox4326=(9.0, 52.0, 9.02, 52.02)),
    ], vintage=(2021, 2024))
    index = ii.open_index("de_niedersachsen/dop20", root=root, now=NOW)
    got = index.search((9.0, 52.0, 9.01, 52.01), vintage=(2023, 2024))
    assert [t.tile_id for t in got] == ["y2023"]


def test_a_vintage_the_snapshot_does_not_cover_is_refused_not_answered(tmp_path):
    """The index was built for one date range. Answering a wider question from
    it would report 'no covering item' over ground the catalogue has imagery
    for - a silent starvation, and the seventh of its kind."""
    root = _build(tmp_path, [_item("t", bbox4326=(9.0, 52.0, 9.02, 52.02))],
                  vintage=(2021, 2024))
    index = ii.open_index("de_niedersachsen/dop20", root=root, now=NOW)
    with pytest.raises(ii.ItemIndexVintageMismatch):
        index.search((9.0, 52.0, 9.01, 52.01), vintage=(2015, 2024))


def test_asking_a_dated_index_for_EVERY_year_is_refused_in_words(tmp_path):
    """`vintage=None` means 'whatever the catalogue has', and a snapshot cut to
    2021-2024 does not have it. Found by running the real NAIP index: the
    refusal was right and the message formatting raised a TypeError over it,
    which would have reached the report as an unrelated crash."""
    root = _build(tmp_path, [_item("t", bbox4326=(9.0, 52.0, 9.02, 52.02))],
                  vintage=(2021, 2024))
    index = ii.open_index("de_niedersachsen/dop20", root=root, now=NOW)
    with pytest.raises(ii.ItemIndexVintageMismatch) as excinfo:
        index.search((9.0, 52.0, 9.01, 52.01), vintage=None)
    assert "every year" in str(excinfo.value)


def test_an_index_built_with_no_vintage_answers_any_vintage(tmp_path):
    root = _build(tmp_path, [
        _item("y2019", start=date(2019, 6, 1), end=date(2019, 6, 1),
              bbox4326=(9.0, 52.0, 9.02, 52.02))], vintage=None)
    index = ii.open_index("de_niedersachsen/dop20", root=root, now=NOW)
    assert [t.tile_id for t in
            index.search((9.0, 52.0, 9.01, 52.01), vintage=(2019, 2020))] == ["y2019"]


# --- the age -----------------------------------------------------------------
def test_an_index_past_its_max_age_refuses_to_open(tmp_path):
    """Requirement 3. A cached index is a snapshot of a LIVE catalogue: hrefs
    are withdrawn, surveys are republished. Age is the enforced control, and
    it fails closed."""
    root = _build(tmp_path, [_item("t")], fetched_at=NOW - timedelta(days=31),
                  max_age_days=30)
    with pytest.raises(ii.ItemIndexStale) as excinfo:
        ii.open_index("de_niedersachsen/dop20", root=root, now=NOW)
    assert "31" in str(excinfo.value)
    assert "fetch_item_indexes" in str(excinfo.value)


def test_an_index_inside_its_max_age_opens(tmp_path):
    root = _build(tmp_path, [_item("t")], fetched_at=NOW - timedelta(days=29),
                  max_age_days=30)
    assert ii.open_index("de_niedersachsen/dop20", root=root, now=NOW).items == 1


def test_a_stale_index_opens_when_the_caller_says_so_explicitly(tmp_path):
    """Explicit, not implicit: an operator may knowingly run against an old
    snapshot, and the lock's age is in the report when they do."""
    root = _build(tmp_path, [_item("t")], fetched_at=NOW - timedelta(days=99))
    index = ii.open_index("de_niedersachsen/dop20", root=root, now=NOW,
                          allow_stale=True)
    assert index.items == 1
    assert round(index.lock.age_days(NOW)) == 99


def test_max_age_is_a_property_of_the_LOCK_not_of_the_reader(tmp_path):
    """The snapshot records how long it may be trusted, so re-tuning the
    default in code cannot silently revalidate an index fetched under the old
    one."""
    root = _build(tmp_path, [_item("t")], fetched_at=NOW - timedelta(days=10),
                  max_age_days=7)
    with pytest.raises(ii.ItemIndexStale):
        ii.open_index("de_niedersachsen/dop20", root=root, now=NOW)


# --- the lock ----------------------------------------------------------------
def test_the_lock_records_what_was_fetched_and_what_it_cost(tmp_path):
    root = _build(tmp_path, [_item("a", bbox4326=(9.0, 52.0, 9.1, 52.1)),
                             _item("b", bbox4326=(9.2, 52.2, 9.3, 52.3))],
                  vintage=(2021, 2024), http_requests=7, seconds=12.5)
    lock = ii.load_locks(root)["de_niedersachsen/dop20"]
    assert lock.items == 2
    assert lock.vintage == (2021, 2024)
    assert lock.http_requests == 7
    assert lock.seconds == 12.5
    assert lock.bbox == (9.0, 52.0, 9.3, 52.3)
    assert lock.tile_crs == {"EPSG:25832": 2}
    assert lock.bytes == (root / ii.index_filename(
        "de_niedersachsen/dop20")).stat().st_size
    assert lock.fetched_at.endswith("Z")


def test_the_lock_survives_a_json_round_trip_unchanged(tmp_path):
    root = _build(tmp_path, [_item("a")], vintage=(2021, 2024))
    lock = ii.load_locks(root)["de_niedersachsen/dop20"]
    assert ii.IndexLock.from_json(json.loads(json.dumps(lock.to_json()))) == lock


def test_an_index_whose_bytes_do_not_match_the_lock_is_reported(tmp_path):
    """Resumability rests on this: a truncated download is the normal outcome
    of an interrupted transfer, and a lock entry alone would make it
    permanent."""
    key = "de_niedersachsen/dop20"
    root = _build(tmp_path, [_item("a"), _item("b")])
    path = root / ii.index_filename(key)
    path.write_bytes(path.read_bytes()[:-5])
    problems = ii.verify_lock(ii.load_locks(root)[key], path)
    assert problems and any("sha256" in p or "bytes" in p for p in problems)


def test_a_missing_index_file_is_reported_rather_than_read_as_empty(tmp_path):
    key = "de_niedersachsen/dop20"
    root = _build(tmp_path, [_item("a")])
    (root / ii.index_filename(key)).unlink()
    assert ii.verify_lock(ii.load_locks(root)[key], root / ii.index_filename(key))


def test_an_index_nobody_queries_is_never_parsed(tmp_path):
    """NAIP's index is 340,000 items. A national pass that draws no US cell -
    or any of the suite's AOI runs - must not pay to parse it, which is the
    same lazy rule Task 15 gave LINZ's catalogue."""
    root = _build(tmp_path, [_item("a"), _item("b")])
    index = ii.open_index("de_niedersachsen/dop20", root=root, now=NOW)
    assert index._loaded is False
    assert index.items == 2          # from the lock, without reading the file
    index.search((9.0, 52.0, 9.01, 52.01))
    assert index._loaded is True


def test_opening_an_index_nobody_fetched_says_so(tmp_path):
    with pytest.raises(ii.ItemIndexMissing):
        ii.open_index("us_naip/naip_pc", root=tmp_path, now=NOW)


def test_opening_an_index_whose_file_is_corrupt_refuses_rather_than_answers(tmp_path):
    key = "de_niedersachsen/dop20"
    root = _build(tmp_path, [_item("a"), _item("b")])
    path = root / ii.index_filename(key)
    path.write_bytes(path.read_bytes()[:-5])
    with pytest.raises(ii.ItemIndexCorrupt):
        ii.open_index(key, root=root, now=NOW)


def test_a_product_key_becomes_one_filename_and_no_directory(tmp_path):
    """`source/product` has a slash in it; a filename that kept it would write
    the index into a directory named after the source, which the lock does not
    describe."""
    name = ii.index_filename("us_naip/naip_pc")
    assert "/" not in name
    assert name.endswith(".jsonl.gz")


# --- open_indexes, the resolver's view ---------------------------------------
def test_open_indexes_returns_the_usable_ones_and_names_the_refused(tmp_path):
    """Requirement 5 one level up: a route whose index cannot be trusted is
    not quietly dropped from the mapping, it is returned with the reason."""
    root = _build(tmp_path, [_item("a")])
    ii.write_locks(root, {
        **{k: v for k, v in ii.load_locks(root).items()},
        "us_naip/naip_pc": ii.IndexLock.of(
            root / ii.index_filename("de_niedersachsen/dop20"),
            product_key="us_naip/naip_pc", endpoint="e", collection="naip",
            vintage=(2021, 2024), items=1,
            fetched_at=NOW - timedelta(days=400),
            max_age_days=30, http_requests=1, seconds=1.0,
            bbox=(9.0, 52.0, 9.1, 52.1), tile_crs={"EPSG:25832": 1}),
    })
    opened, refused = ii.open_indexes(root=root, now=NOW)
    assert set(opened) == {"de_niedersachsen/dop20"}
    assert set(refused) == {"us_naip/naip_pc"}
    reason, note = refused["us_naip/naip_pc"]
    assert reason == "index_stale"
    assert "400" in note


def test_open_indexes_on_a_root_that_does_not_exist_is_empty_not_an_error(tmp_path):
    """A checkout with no indexes fetched must still run - every route falls
    back to querying live, which is exactly the behaviour before this task."""
    opened, refused = ii.open_indexes(root=tmp_path / "nothing_here", now=NOW)
    assert opened == {} and refused == {}


# --- the cost of MAPPING an item ----------------------------------------------
def test_the_memoised_transform_is_bit_identical_to_rasterios():
    """`stac._bbox_in_tile_crs` reuses one PROJ pipeline per CRS instead of
    building a fresh one per item - 10.99 ms to 0.019 ms, measured on this
    host, which is 63 minutes of CPU on NAIP's 340,712 items.

    Speed is not what has to be proved. The bbox this returns IS a tile's
    identity: `identity.geo_identity` snaps it by the metre and parent S10's
    cross-provider dedup key is built from it, so a value that differed in the
    last place would move which crops are called the same ground. Bit-identical
    or the change is not safe."""
    from rasterio.warp import transform_bounds

    from data.aerial.drivers.discovery.stac import _bbox_in_tile_crs

    cases = [
        ((-119.5, 36.5, -119.4, 36.6), 26911),      # NAIP, NAD83 UTM 11N
        ((-76.55, 42.40, -76.45, 42.50), 26918),    # NAIP, NAD83 UTM 18N
        ((9.7346334, 52.3837859, 9.7643265, 52.4019514), 25832),   # DOP20
        ((8.4976126, 47.3598693, 8.5110292, 47.3689848), 2056),    # swisstopo
        ((167.884, -44.692, 168.010, -44.624), 2193),              # LINZ
    ]
    for bbox, epsg in cases:
        got, crs = _bbox_in_tile_crs(bbox, epsg)
        assert crs == f"EPSG:{epsg}"
        assert got == tuple(transform_bounds("EPSG:4326", f"EPSG:{epsg}", *bbox)), \
            f"EPSG:{epsg}"


def test_an_item_declaring_no_epsg_is_left_in_wgs84_and_never_transformed():
    from data.aerial.drivers.discovery.stac import _bbox_in_tile_crs

    bbox = (9.0, 52.0, 9.02, 52.02)
    assert _bbox_in_tile_crs(bbox, None) == (bbox, "EPSG:4326")


# --- harvesting a whole collection -------------------------------------------
#
# The index is built by the product's OWN discovery driver, through the same
# mapping its live `search` uses, so a cached tile and a live tile are the same
# object. What `harvest` adds is paging to exhaustion and a request counter.

class FakeSession:
    """Replays a scripted list of pages and counts the requests."""

    def __init__(self, pages):
        self.pages = list(pages)
        self.requests = 0

    def _next(self):
        self.requests += 1
        if not self.pages:
            raise AssertionError("harvest asked for more pages than exist")
        payload = self.pages.pop(0)

        class Resp:
            content = b""

            def raise_for_status(self):
                return None

            def json(self):
                return payload

        return Resp()

    def get(self, *a, **k):
        return self._next()

    def post(self, *a, **k):
        return self._next()


NAIP_ITEM = {
    "id": "ca_m_3611934_sw_11_060_20220525",
    "bbox": [-119.5, 36.5, -119.4, 36.6],
    "properties": {"datetime": "2022-05-25T00:00:00Z", "gsd": 0.6,
                   "proj:epsg": 26911},
    "assets": {"image": {"href": "https://naip.invalid/a.tif"}},
}

NDS_ITEM = {
    "id": "dop20rgbi_32_550_5804_2_ni_2025-03-06",
    "bbox": [9.7346334, 52.3837859, 9.7643265, 52.4019514],
    "properties": {"datetime": "2025-03-06T00:00:00Z", "bodenpixelgroesse": 20},
    "assets": {"dop20_rgb": {"href": "https://dop20-rgb.invalid/x.tif"}},
}


def _page(items, *, next_body=None, next_href=None):
    links = []
    if next_body is not None:
        links.append({"rel": "next", "href": "https://stac.invalid/search",
                      "method": "POST", "body": next_body})
    if next_href is not None:
        links.append({"rel": "next", "href": next_href})
    return {"type": "FeatureCollection", "features": items, "links": links}


def test_a_search_api_harvest_follows_next_until_the_pages_run_out(monkeypatch):
    from data.aerial.drivers import http_session
    from data.aerial.drivers.discovery.stac import StacDiscovery

    a = dict(NAIP_ITEM, id="a")
    b = dict(NAIP_ITEM, id="b")
    session = FakeSession([_page([a], next_body={"token": "t2"}),
                           _page([b])])
    monkeypatch.setattr(http_session, "session", lambda: session)
    driver = StacDiscovery(endpoint="https://stac.invalid", collections=["naip"],
                           source_id="us_naip", product_id="naip_pc",
                           asset_key="image")
    items = list(driver.harvest(vintage=(2021, 2024)))
    assert [i.tile.tile_id for i in items] == ["a", "b"]
    assert driver.http_requests == 2 == session.requests


def test_a_harvested_tile_is_the_same_object_the_live_search_returns(monkeypatch):
    """The whole property the cache rests on. If the two mapping paths could
    differ, the corpus would depend on which one drew it."""
    from data.aerial.drivers import http_session
    from data.aerial.drivers.discovery.stac import StacDiscovery

    driver = StacDiscovery(endpoint="https://stac.invalid", collections=["naip"],
                           source_id="us_naip", product_id="naip_pc",
                           asset_key="image")
    monkeypatch.setattr(http_session, "session",
                        lambda: FakeSession([_page([NAIP_ITEM])]))
    live = driver.search((-119.6, 36.4, -119.3, 36.7))
    monkeypatch.setattr(http_session, "session",
                        lambda: FakeSession([_page([NAIP_ITEM])]))
    harvested = list(driver.harvest())
    assert [h.tile for h in harvested] == live


def test_a_harvest_keeps_the_items_own_wgs84_bbox_beside_the_projected_one(
        monkeypatch):
    from data.aerial.drivers import http_session
    from data.aerial.drivers.discovery.stac import StacDiscovery

    monkeypatch.setattr(http_session, "session",
                        lambda: FakeSession([_page([NAIP_ITEM])]))
    driver = StacDiscovery(endpoint="https://stac.invalid", collections=["naip"],
                           source_id="us_naip", product_id="naip_pc",
                           asset_key="image")
    item = next(iter(driver.harvest()))
    assert item.bbox4326 == (-119.5, 36.5, -119.4, 36.6)
    assert item.tile.tile_crs == "EPSG:26911"
    assert item.tile.bbox != item.bbox4326


def test_an_items_api_harvest_follows_its_own_next_href(monkeypatch):
    from data.aerial.drivers import http_session
    from data.aerial.drivers.discovery.stac_items import StacItemsDiscovery

    a = dict(NDS_ITEM, id="a")
    b = dict(NDS_ITEM, id="b")
    session = FakeSession([_page([a], next_href="https://stac.invalid/p2"),
                           _page([b])])
    monkeypatch.setattr(http_session, "session", lambda: session)
    driver = StacItemsDiscovery(endpoint="https://stac.invalid", collection="DOP",
                                source_id="de_niedersachsen", product_id="dop20",
                                asset_key="dop20_rgb",
                                gsd_property="bodenpixelgroesse",
                                gsd_property_scale=0.01, tile_epsg=25832)
    items = list(driver.harvest())
    assert [i.tile.tile_id for i in items] == ["a", "b"]
    assert driver.http_requests == 2


def test_a_harvest_that_never_terminates_is_stopped_rather_than_run_forever(
        monkeypatch):
    """`max_pages` is a hard stop on the live driver for the same reason: a
    service returning a self-referential `next` link must not be able to hang
    a fetch that is meant to run unattended."""
    from data.aerial.drivers import http_session
    from data.aerial.drivers.discovery.stac_items import StacItemsDiscovery

    loop = _page([dict(NDS_ITEM, id="a")], next_href="https://stac.invalid/p")
    session = FakeSession([loop] * 10_000)
    monkeypatch.setattr(http_session, "session", lambda: session)
    driver = StacItemsDiscovery(endpoint="https://stac.invalid", collection="DOP",
                                source_id="de_niedersachsen", product_id="dop20",
                                asset_key="dop20_rgb",
                                gsd_property="bodenpixelgroesse",
                                gsd_property_scale=0.01, tile_epsg=25832,
                                max_harvest_pages=5)
    with pytest.raises(ii.ItemIndexHarvestOverrun):
        list(driver.harvest())
    assert session.requests == 5
