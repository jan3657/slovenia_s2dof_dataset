"""LINZ discovered through its ROOT CATALOGUE, not by walking items.

    python -m pytest data/aerial/tests/test_discovery_linz_catalog.py -v

`s3://nz-imagery` publishes no STAC API. Discovery used to answer "which item
covers this cell" by fetching item documents one at a time - measured
2026-08-02, 2,105 GETs (~10.7 min) against ONE of 823 collections, so LINZ
resolved nothing at national scale.

The catalogue already carries the answer. One GET of `catalog.json` lists all
823 collections as `rel: child` links whose HREF encodes region, survey years,
GSD and CRS; each `collection.json` then carries the authoritative bbox, the
temporal interval, the licensor and - in its item links - the Topo50 tile grid
those items sit on. A tile id decodes to EPSG:2193 bounds by closed-form
arithmetic, so no item document is ever read.

Every fixture below is a shape measured live on 2026-08-03 unless it is
deliberately malformed.
"""
from __future__ import annotations

from datetime import date

import pytest

from data.aerial.drivers import http_session

# Same reason as test_discovery_stac_static.py: the driver reaches the network
# through the process-wide pooled session, so that is what has to be stubbed.
_SESSION = http_session.session()

from data.aerial.drivers.discovery.linz_tile_grid import (
    TOPO50_ALPHABET, LinzTileIdError, parse_tile_id, tile_bounds, tile_ids_in,
)
from data.aerial.drivers.discovery.stac_static import (
    CollectionHref, StacStaticDiscovery, parse_collection_href,
)

ROOT_URL = "https://nz-imagery.s3.ap-southeast-2.amazonaws.com/catalog.json"


# ---------------------------------------------------------------------------
# The Topo50 tile grid: identifiers that carry their own geometry.
# ---------------------------------------------------------------------------

#: Bounds read live from the COGs themselves on 2026-08-03, via
#: `rasterio.open("/vsicurl/" + url).bounds`. These are the numbers the decode
#: has to reproduce; nothing here is derived from the formula under test.
LIVE_COG_BOUNDS = {
    "CB08_5000_0107": (1194400.0, 5042400.0, 1196800.0, 5046000.0),
    "BS24_5000_0703": (1568800.0, 5344800.0, 1571200.0, 5348400.0),
    "BQ29_2000_0409": (1691680.0, 5436240.0, 1692640.0, 5437680.0),
}


@pytest.mark.parametrize("tile_id,bounds", sorted(LIVE_COG_BOUNDS.items()))
def test_a_tile_id_decodes_to_the_bounds_its_own_cog_carries(tile_id, bounds):
    assert tile_bounds(tile_id) == pytest.approx(bounds, abs=1e-6)


def test_the_sheet_alphabet_skips_i_and_o():
    # The Topo50 sheet letters are a 24-letter alphabet. Using the full 26
    # shifts every sheet north of "H" by a whole sheet - 36 km of ground.
    assert "I" not in TOPO50_ALPHABET and "O" not in TOPO50_ALPHABET
    assert len(TOPO50_ALPHABET) == 24


def test_every_tile_the_grid_enumerates_decodes_back_to_the_box_asked_for():
    # `tile_ids_in` is the inverse of `tile_bounds`, and the two are the only
    # reason no item document has to be fetched. If they disagree, discovery
    # hands `fetch` a href for ground the crop is not on.
    box = (1194400.0, 5042400.0, 1201600.0, 5053200.0)
    ids = tile_ids_in(box, scale=5000)
    assert ids, "a box inside the survey grid must enumerate tiles"
    for tid in ids:
        b = tile_bounds(tid)
        assert not (b[2] <= box[0] or b[0] >= box[2] or b[3] <= box[1] or b[1] >= box[3])
    # and nothing that meets the box is missed: the box is 3 x 3 whole tiles
    assert len(ids) == 9
    assert "CB08_5000_0107" in ids


def test_a_one_metre_box_inside_a_tile_enumerates_exactly_that_tile():
    b = LIVE_COG_BOUNDS["CB08_5000_0107"]
    cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    assert tile_ids_in((cx - 1, cy - 1, cx + 1, cy + 1), scale=5000) == ["CB08_5000_0107"]


def test_a_tile_id_that_is_not_on_the_topo50_grid_is_refused():
    # Silence here would put a plausible-looking bbox on a crop whose pixels
    # are somewhere else entirely.
    for bad in ("CB08_5000", "CI08_5000_0107", "cb08_5000_0107", "CB08_5000_0107.tiff"):
        with pytest.raises(LinzTileIdError):
            parse_tile_id(bad)


def test_the_index_digit_width_follows_the_scale():
    # 1:500 packs 100 tiles per sheet edge and needs three digits per axis;
    # every coarser scale needs two. Reading 1:500 with two digits silently
    # shifts the tile by tens of kilometres.
    assert parse_tile_id("BP31_500_098091")[2] == "098091"
    assert tile_bounds("BP31_500_098091")[2] - tile_bounds("BP31_500_098091")[0] \
        == pytest.approx(240.0)
    assert tile_bounds("CB08_5000_0107")[2] - tile_bounds("CB08_5000_0107")[0] \
        == pytest.approx(2400.0)


# ---------------------------------------------------------------------------
# The catalogue: one GET to enumerate, one GET per candidate collection.
# ---------------------------------------------------------------------------

def _child(href, title=""):
    return {"rel": "child", "href": href, "title": title, "file:size": 4321}


CATALOG = {
    "stac_version": "1.0.0", "type": "Catalog", "id": "nz-imagery",
    "links": [
        _child("./southland/southland_2023_0.25m/rgb/2193/collection.json",
               "Southland 0.25m Rural Aerial Photos (2023-2024)"),
        _child("./canterbury/canterbury_2025_0.25m/rgb/2193/collection.json",
               "Canterbury 0.25m Rural Aerial Photos (2025)"),
        _child("./canterbury/canterbury_2022_0.3m/rgb/2193/collection.json",
               "Canterbury 0.3m Rural Aerial Photos (2022)"),
        _child("./auckland/auckland-central_2023_0.06m/rgb/2193/collection.json",
               "Auckland Central 0.06m Urban Aerial Photos (2023)"),
        _child("./southland/southland_2023_0.25m/rgbnir/2193/collection.json",
               "Southland 0.25m Rural Aerial Photos NIR (2023-2024)"),
        _child("./chatham-islands/chatham-islands_2014_0.4m/rgb/3793/collection.json",
               "Chatham Islands 0.4m Rural Aerial Photos (2014)"),
        _child("./north-island/north-island_20230220_10m/rgb/2193/collection.json",
               "North Island 10m Satellite Imagery (2023)"),
        _child("./LICENSE", "not a collection at all"),
    ],
}


def _collection(*, slug, region, gsd, start, end, licensor, items,
                category="rural-aerial-photos", bbox=None):
    return {
        "type": "Collection", "stac_version": "1.0.0", "id": slug.upper(),
        "title": slug, "license": "CC-BY-4.0", "gsd": gsd,
        "linz:region": region, "linz:slug": slug,
        "linz:geospatial_category": category, "linz:lifecycle": "completed",
        "providers": [{"name": "Aerial Surveys", "roles": ["producer"]},
                      {"name": licensor, "roles": ["licensor"]},
                      {"name": "Toitū Te Whenua Land Information New Zealand",
                       "roles": ["host", "processor"]}],
        "extent": {"spatial": {"bbox": [list(bbox or (166.0, -47.0, 179.0, -34.0))]},
                   "temporal": {"interval": [[start, end]]}},
        "links": ([{"rel": "root", "href": ROOT_URL},
                   {"rel": "self", "href": "./collection.json"}]
                  + [{"rel": "item", "href": f"./{i}.json"} for i in items]),
    }


# Two 0.25 m surveys that DO NOT overlap, plus one 0.3 m survey that overlaps
# canterbury_2025 exactly - the case that used to cost a cell its whole
# resolution through `too_many_source_tiles`.
SOUTHLAND_ITEMS = ["CB08_5000_0107", "CB08_5000_0108", "CB08_5000_0207", "CB08_5000_0208"]
CANTERBURY_ITEMS = ["BS24_5000_0703", "BS24_5000_0704", "BS24_5000_0803", "BS24_5000_0804"]

COLLECTIONS = {
    "./southland/southland_2023_0.25m/rgb/2193/collection.json": _collection(
        slug="southland_2023_0.25m", region="southland", gsd=0.25,
        start="2023-01-06T11:00:00Z", end="2024-04-13T12:00:00Z",
        licensor="Environment Southland", items=SOUTHLAND_ITEMS,
        bbox=(167.2876352, -46.6863264, 169.3028879, -44.6247872)),
    "./canterbury/canterbury_2025_0.25m/rgb/2193/collection.json": _collection(
        slug="canterbury_2025_0.25m", region="canterbury", gsd=0.25,
        start="2025-02-04T11:00:00Z", end="2025-04-08T12:00:00Z",
        licensor="Environment Canterbury", items=CANTERBURY_ITEMS,
        bbox=(171.7968923, -43.9939421, 174.1303787, -41.8176775)),
    "./canterbury/canterbury_2022_0.3m/rgb/2193/collection.json": _collection(
        slug="canterbury_2022_0.3m", region="canterbury", gsd=0.3,
        start="2021-12-31T11:00:00Z", end="2022-03-30T11:00:00Z",
        licensor="Environment Canterbury", items=CANTERBURY_ITEMS,
        bbox=(171.7968923, -43.9939421, 174.1303787, -41.8176775)),
    "./auckland/auckland-central_2023_0.06m/rgb/2193/collection.json": _collection(
        slug="auckland-central_2023_0.06m", region="auckland", gsd=0.06,
        start="2023-01-30T11:00:00Z", end="2023-02-01T12:00:00Z",
        licensor="Auckland Council", category="urban-aerial-photos",
        items=["AZ31_500_010001"], bbox=(174.0, -37.5, 176.0, -36.0)),
}

# The bbox of southland's four items, in EPSG:2193, plus a metre of slack.
SOUTHLAND_BOX_2193 = (1194401.0, 5039001.0, 1199199.0, 5045999.0)
CANTERBURY_BOX_2193 = (1568801.0, 5341801.0, 1573599.0, 5348399.0)


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class FakeSession:
    """Answers the catalogue and the collections, and records every URL. An
    item document request is a TEST FAILURE, not a slow path."""

    def __init__(self, catalog=None, collections=None):
        self.catalog = CATALOG if catalog is None else catalog
        self.collections = COLLECTIONS if collections is None else collections
        self.urls: list[str] = []

    def get(self, url, **kw):
        self.urls.append(url)
        if url == ROOT_URL:
            return FakeResponse(self.catalog)
        for href, doc in self.collections.items():
            if url.endswith(href[2:]):
                return FakeResponse(doc)
        raise AssertionError(
            f"discovery fetched {url!r}, which is neither the root catalogue nor a "
            f"collection document. Bounding the walk by COLLECTIONS is the whole "
            f"point of this route; an item GET is what made LINZ unresolvable.")

    @property
    def gets(self) -> int:
        return len(self.urls)


@pytest.fixture()
def session(monkeypatch):
    fake = FakeSession()
    monkeypatch.setattr(http_session, "session", lambda: fake)
    return fake


def _driver(**kw):
    kw.setdefault("catalog_index", True)
    kw.setdefault("collection_leaf", "rgb")
    kw.setdefault("collection_gsd_min_m", 0.25)
    kw.setdefault("collection_gsd_max_m", 0.25)
    kw.setdefault("collection_categories", ("rural-aerial-photos", "urban-aerial-photos"))
    kw.setdefault("min_tile_scale", 2000)
    kw.setdefault("tile_epsg", 2193)
    return StacStaticDiscovery(endpoint=ROOT_URL, source_id="nz_linz",
                               product_id="nz_imagery", asset_key="visual", **kw)


# --- requirement 1: the GET count is bounded by collections ----------------

def test_the_root_catalogue_is_read_once_and_no_item_document_is_ever_fetched(session):
    d = _driver()
    tiles = d.search(_wgs84(SOUTHLAND_BOX_2193), limit=50)
    assert tiles, "the southland box holds four real items"
    assert session.urls[0] == ROOT_URL
    assert session.urls.count(ROOT_URL) == 1
    # Two 0.25 m collections survive the href gate; nothing else is fetched.
    assert session.gets == 3, session.urls


def test_the_get_count_is_bounded_by_collections_not_by_items(session):
    d = _driver()
    d.search(_wgs84(SOUTHLAND_BOX_2193), limit=50)
    after_first = session.gets
    for _ in range(40):
        d.search(_wgs84(SOUTHLAND_BOX_2193), limit=50)
        d.search(_wgs84(CANTERBURY_BOX_2193), limit=50)
    assert session.gets == after_first, (
        "a static catalogue is immutable for a run; 80 further queries must "
        "cost zero further HTTP requests")


def test_the_walk_stats_account_for_every_child_link(session):
    d = _driver()
    d.search(_wgs84(SOUTHLAND_BOX_2193), limit=50)
    stats = d.last_walk_stats
    assert stats["children_total"] == len(CATALOG["links"])
    assert stats["selected"] + sum(stats["rejected"].values()) == stats["children_total"]
    assert stats["collection_gets"] == stats["selected"]


# --- requirement 2: parse the href, verify against the collection ----------

def test_the_href_names_region_years_gsd_and_crs():
    ref = parse_collection_href(
        "./southland/southland_2023_0.25m/rgb/2193/collection.json")
    assert ref == CollectionHref(region="southland", slug="southland_2023_0.25m",
                                 leaf="rgb", epsg=2193, years=(2023,), gsd_m=0.25)
    two = parse_collection_href(
        "./auckland/auckland-coast_2022-2023_0.05m/rgb/2193/collection.json")
    assert two.years == (2022, 2023) and two.gsd_m == 0.05
    # Historic film scans carry a full date where a year is expected.
    dated = parse_collection_href(
        "./bay-of-plenty/bay-of-plenty_sn8925_19880220_0.15m/rgb/2193/collection.json")
    assert dated.years == (1988,) and dated.gsd_m == 0.15
    assert parse_collection_href("./nonsense.json") is None


def test_where_the_href_and_the_collection_disagree_the_file_wins_and_it_is_counted(
        monkeypatch):
    # Measured live 2026-08-03: 57 of 685 RGB collections have a href years
    # token that does not match their own temporal interval. `canterbury_2022`
    # is one - it was flown from 2021-12-31.
    fake = FakeSession()
    monkeypatch.setattr(http_session, "session", lambda: fake)
    d = _driver(collection_gsd_min_m=0.3, collection_gsd_max_m=0.3)
    tiles = d.search(_wgs84(CANTERBURY_BOX_2193), limit=50)
    assert tiles
    assert {t.acquired_start for t in tiles} == {date(2021, 12, 31)}, (
        "the href says 2022; the collection says the flight opened 2021-12-31, "
        "and the file is what is authoritative")
    assert d.last_walk_stats["href_disagreements"] == {
        "canterbury_2022_0.3m": "href years (2022,) vs collection interval 2021-2022"}


# --- requirement 3: the gate, and selecting rather than taking everything ---

def test_a_collection_outside_the_gsd_band_is_dropped_with_a_counted_reason(session):
    d = _driver()
    d.search(_wgs84(CANTERBURY_BOX_2193), limit=50)
    rej = d.last_walk_stats["rejected"]
    # the 0.3 m and 0.06 m aerial surveys, and the 10 m satellite mosaic
    assert rej["gsd_out_of_band"] == 3, rej
    assert rej["leaf_not_selected"] == 1         # rgbnir
    assert rej["crs_not_native"] == 1            # the EPSG:3793 Chathams survey
    assert rej["href_unparsed"] == 1             # ./LICENSE, not a collection


def test_a_collection_whose_tiles_cannot_fill_a_crop_cell_is_dropped_counted(monkeypatch):
    # Measured: 1:500 tiles are 240 x 360 m, so a 1024 m crop cell needs up to
    # 24 of them and `MAX_TILES_PER_CROP` is 9. Such a collection can only ever
    # spend queries and then lose the cell to `too_many_source_tiles`; worse,
    # its tiles stack on top of a usable survey's and take the cell down too.
    fake = FakeSession()
    monkeypatch.setattr(http_session, "session", lambda: fake)
    d = _driver(collection_gsd_min_m=0.06, collection_gsd_max_m=0.06)
    d.search((174.6, -37.0, 175.0, -36.7), limit=50)
    assert d.last_walk_stats["rejected"]["tile_grid_too_fine"] == 1


def test_two_overlapping_surveys_do_not_stack_tiles_over_one_cell(monkeypatch):
    # canterbury_2025 (0.25 m) and canterbury_2022 (0.3 m) publish the SAME
    # four Topo50 tiles over the same ground. Returning both would hand
    # `crop_cells_covered` eight boxes for four tiles' worth of ground.
    fake = FakeSession()
    monkeypatch.setattr(http_session, "session", lambda: fake)
    d = _driver(collection_gsd_min_m=0.25, collection_gsd_max_m=0.3)
    tiles = d.search(_wgs84(CANTERBURY_BOX_2193), limit=50)
    assert len(tiles) == len(CANTERBURY_ITEMS)
    assert {t.native_gsd_m for t in tiles} == {0.25}, (
        "the finer survey wins the ground; the coarser one is not stacked on it")
    boxes = [t.bbox for t in tiles]
    assert len(set(boxes)) == len(boxes)


def test_a_tile_carries_its_collections_licensor_region_gsd_and_asset_href(session):
    d = _driver()
    tiles = sorted(d.search(_wgs84(SOUTHLAND_BOX_2193), limit=50), key=lambda t: t.tile_id)
    assert [t.tile_id for t in tiles] == [
        f"southland|southland_2023_0.25m/{i}" for i in sorted(SOUTHLAND_ITEMS)]
    t = tiles[0]
    assert t.tile_crs == "EPSG:2193"
    assert t.bbox == pytest.approx(LIVE_COG_BOUNDS["CB08_5000_0107"], abs=1e-6)
    assert t.native_gsd_m == 0.25
    assert t.href == ("https://nz-imagery.s3.ap-southeast-2.amazonaws.com/southland/"
                      "southland_2023_0.25m/rgb/2193/CB08_5000_0107.tiff")
    assert d.licensors_for("southland_2023_0.25m") == ("Environment Southland",)


# --- requirement 4: the survey cap key is (product x region x year) --------

def test_the_survey_cap_key_counts_a_region_flown_twice_as_two_surveys(session):
    from data.aerial.corpus.attribution import admin_region_for, survey_id_for

    d = _driver()
    south = d.search(_wgs84(SOUTHLAND_BOX_2193), limit=50)[0]
    cant = d.search(_wgs84(CANTERBURY_BOX_2193), limit=50)[0]
    keys = set()
    for t in (south, cant):
        region = admin_region_for("nz_linz", t, (0.0, 0.0), country="NZ")
        keys.add(survey_id_for("nz_imagery", region, t.acquired_start))
    assert keys == {"nz_imagery:NZ-southland:2023", "nz_imagery:NZ-canterbury:2025"}


def test_the_region_comes_from_the_collection_not_from_the_survey_name(monkeypatch):
    # `waimakariri_2024_0.25m` is a DISTRICT name; its collection declares
    # `linz:region: canterbury`. REQUIRED_GRANULARITY asks for the region, and
    # a district would split one region's cap across several keys.
    from data.aerial.corpus.attribution import admin_region_for

    href = "./canterbury/waimakariri_2024_0.25m/rgb/2193/collection.json"
    fake = FakeSession(
        catalog={"links": [_child(href)]},
        collections={href: _collection(
            slug="waimakariri_2024_0.25m", region="canterbury", gsd=0.25,
            start="2024-03-06T11:00:00Z", end="2024-03-07T12:00:00Z",
            licensor="Environment Canterbury", items=CANTERBURY_ITEMS,
            bbox=(171.7, -44.0, 174.2, -41.8))})
    monkeypatch.setattr(http_session, "session", lambda: fake)
    t = _driver().search(_wgs84(CANTERBURY_BOX_2193), limit=50)[0]
    assert admin_region_for("nz_linz", t, (0.0, 0.0), country="NZ") == "NZ-canterbury"


# --- the bonus: date precision, per collection, never blanket --------------

def test_a_same_day_collection_carries_day_precision_and_a_season_long_one_does_not(
        monkeypatch):
    fake = FakeSession()
    monkeypatch.setattr(http_session, "session", lambda: fake)
    d = _driver(collection_gsd_min_m=0.06, collection_gsd_max_m=0.25,
                min_tile_scale=500)
    # southland_2023 spans 463 days: range, exactly as it always was.
    south = d.search(_wgs84(SOUTHLAND_BOX_2193), limit=50)[0]
    assert (south.acquired_start, south.acquired_end, south.acquired_precision) == (
        date(2023, 1, 6), date(2024, 4, 13), "range")
    # auckland-central_2023 opens and closes inside 2 days but crosses
    # midnight, so it is still a range - a 2-day claim is not a day claim.
    b = tile_bounds("AZ31_500_010001")
    auck = d.search(_wgs84((b[0] + 1, b[1] + 1, b[2] - 1, b[3] - 1)), limit=50)[0]
    assert auck.acquired_precision == "range"
    assert auck.tile_id.endswith("/AZ31_500_010001")


def test_a_collection_flown_inside_one_day_is_allowed_to_say_so(monkeypatch):
    # Measured live 2026-08-03: 45 of the 284 modern RGB collections have an
    # interval that opens and closes on the SAME CALENDAR DAY. A blanket
    # `range` is pessimistic for those, and §8 season quotas may not be filled
    # from `range`.
    href = "./nelson/nelson_2022_0.25m/rgb/2193/collection.json"
    fake = FakeSession(
        catalog={"links": [_child(href)]},
        collections={href: _collection(
            slug="nelson_2022_0.25m", region="nelson", gsd=0.25,
            start="2022-12-28T11:00:00Z", end="2022-12-28T20:00:00Z",
            licensor="Nelson City Council", items=SOUTHLAND_ITEMS,
            bbox=(167.0, -47.0, 174.0, -40.0))})
    monkeypatch.setattr(http_session, "session", lambda: fake)
    t = _driver().search(_wgs84(SOUTHLAND_BOX_2193), limit=50)[0]
    assert (t.acquired_start, t.acquired_end, t.acquired_precision) == (
        date(2022, 12, 28), date(2022, 12, 28), "day")


def test_a_same_day_interval_that_its_own_href_contradicts_stays_conservative(monkeypatch):
    # `auckland_2010-2011_0.125m` declares a single instant on 2011-09-05
    # while its own slug says the survey ran 2010-2011. Four collections do
    # this. A date claim is never strengthened over a disagreement.
    href = "./auckland/auckland_2010-2011_0.125m/rgb/2193/collection.json"
    fake = FakeSession(
        catalog={"links": [_child(href)]},
        collections={href: _collection(
            slug="auckland_2010-2011_0.125m", region="auckland", gsd=0.125,
            start="2011-09-05T12:00:00Z", end="2011-09-05T12:00:00Z",
            licensor="Auckland Council", category="urban-aerial-photos",
            items=SOUTHLAND_ITEMS, bbox=(167.0, -47.0, 174.0, -40.0))})
    monkeypatch.setattr(http_session, "session", lambda: fake)
    d = _driver(collection_gsd_min_m=0.125, collection_gsd_max_m=0.125)
    t = d.search(_wgs84(SOUTHLAND_BOX_2193), limit=50)[0]
    assert t.acquired_precision == "range"
    assert "auckland_2010-2011_0.125m" in d.last_walk_stats["href_disagreements"]


# --- requirement 5: nothing is dropped in silence --------------------------

def test_a_collection_declaring_no_licensor_is_refused_not_attributed_to_the_host(
        monkeypatch):
    href = "./southland/southland_2023_0.25m/rgb/2193/collection.json"
    doc = _collection(slug="southland_2023_0.25m", region="southland", gsd=0.25,
                      start="2023-01-06T11:00:00Z", end="2024-04-13T12:00:00Z",
                      licensor="Environment Southland", items=SOUTHLAND_ITEMS)
    doc["providers"] = [p for p in doc["providers"] if "licensor" not in p["roles"]]
    fake = FakeSession(catalog={"links": [_child(href)]}, collections={href: doc})
    monkeypatch.setattr(http_session, "session", lambda: fake)
    d = _driver()
    assert d.search(_wgs84(SOUTHLAND_BOX_2193), limit=50) == []
    assert d.last_walk_stats["rejected"]["no_licensor"] == 1


def test_ground_no_selected_collection_covers_returns_nothing_rather_than_guessing(
        session):
    # The Tasman Sea, inside no collection's bbox.
    assert _driver().search((160.0, -50.0, 161.0, -49.0), limit=50) == []


def test_a_vintage_filters_on_the_collections_own_interval(session):
    d = _driver()
    assert d.search(_wgs84(CANTERBURY_BOX_2193), vintage=(2025, 2025), limit=50)
    assert d.search(_wgs84(CANTERBURY_BOX_2193), vintage=(2018, 2019), limit=50) == []


def test_the_item_walk_is_still_available_for_the_probes_two_aoi_check(monkeypatch):
    # `catalog_index=False` is the pre-existing behaviour, unchanged: the probe
    # harness still reads real item documents for two named surveys.
    from data.aerial.tests import test_discovery_stac_static as legacy

    assert legacy.CATALOG["links"][0]["rel"] == "child"
    d = StacStaticDiscovery(endpoint=ROOT_URL, source_id="nz_linz",
                            product_id="nz_imagery")
    assert d.catalog_index is False


def _wgs84(box_2193):
    from rasterio.warp import transform_bounds
    return tuple(transform_bounds("EPSG:2193", "EPSG:4326", *box_2193))
