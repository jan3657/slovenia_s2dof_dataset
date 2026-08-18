import datetime as dt
from types import SimpleNamespace

from data.sidecars import s2stack_fetch as fetch


def item(datetime_iso, orbit=122, epsg=32633, tile="33TVM", baseline="05.10",
         geometry=None):
    return SimpleNamespace(
        id=f"S2X_{tile}_{datetime_iso[:10]}_{orbit}",
        properties={"datetime": datetime_iso,
                    "sat:relative_orbit": orbit,
                    "proj:code": f"EPSG:{epsg}",
                    "s2:mgrs_tile": tile,
                    "s2:processing_baseline": baseline},
        geometry=geometry,
        assets={})


def square(w, s, e, n):
    return {"type": "Polygon",
            "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}


class TestSearchWindow:
    def test_union_of_burst_window_and_reference_year(self):
        start, end = fetch.search_range(dt.date(2023, 7, 2))
        assert start == dt.date(2022, 10, 5)          # ref - 270 d
        assert end == dt.date(2024, 3, 28)            # ref + 270 d

    def test_reference_year_always_included(self):
        start, end = fetch.search_range(dt.date(2023, 1, 5))
        assert start <= dt.date(2022, 4, 10)
        assert end >= dt.date(2023, 12, 31)           # anchors need Dec

    def test_never_before_epoch_or_into_this_week(self):
        start, _ = fetch.search_range(dt.date(2015, 7, 15))
        assert start == dt.date(2015, 6, 27)
        _, end = fetch.search_range(dt.date.today())
        assert end <= dt.date.today() - dt.timedelta(days=7)


class TestGroupCandidates:
    def test_same_day_same_orbit_tiles_merge(self):
        items = [item("2023-06-01T10:00:00Z", tile="33TVM"),
                 item("2023-06-01T10:00:10Z", tile="33TVL")]
        cands, epsg, dropped = fetch.group_candidates(items)
        assert len(cands) == 1 and dropped == 0
        assert epsg == 32633
        assert len(cands[0]["items"]) == 2
        assert cands[0]["date"] == dt.date(2023, 6, 1)

    def test_different_orbits_stay_separate(self):
        items = [item("2023-06-01T10:00:00Z", orbit=122),
                 item("2023-06-01T10:00:00Z", orbit=65)]
        cands, _, _ = fetch.group_candidates(items)
        assert len(cands) == 2

    def test_minority_crs_dropped_and_counted(self):
        items = [item("2023-06-01T10:00:00Z"),
                 item("2023-06-06T10:00:00Z"),
                 item("2023-06-11T10:00:00Z", epsg=32634, tile="34TCS")]
        cands, epsg, dropped = fetch.group_candidates(items)
        assert epsg == 32633 and dropped == 1 and len(cands) == 2

    def test_zone_boundary_same_day_mixed_crs(self):
        # A crop on a UTM zone boundary: every day+orbit delivers one tile
        # per zone. The majority CRS wins per ITEM; groups still form for
        # every day and never contain the other zone's tiles. This exact
        # shape (id-sort putting the minority tile first) used to drop
        # every candidate.
        items = []
        for d in ("01", "06", "11"):
            items.append(item(f"2023-06-{d}T10:00:00Z", epsg=32759,
                              tile="59GQM"))
            items.append(item(f"2023-06-{d}T10:00:10Z", epsg=32760,
                              tile="60GTU"))
        items.append(item("2023-06-16T10:00:00Z", epsg=32760, tile="60GTU"))
        cands, epsg, dropped = fetch.group_candidates(items)
        assert epsg == 32760 and dropped == 3
        assert len(cands) == 4
        assert all(fetch._epsg(it) == 32760
                   for c in cands for it in c["items"])

    def test_empty(self):
        cands, epsg, dropped = fetch.group_candidates([])
        assert cands == [] and epsg is None and dropped == 0

    def test_candidate_carries_selection_keys(self):
        cands, _, _ = fetch.group_candidates([item("2023-06-01T10:00:00Z")])
        c = cands[0]
        assert c["key"] == ("2023-06-01", 122)
        assert c["orbit"] == 122 and c["tile_ids"] == ["33TVM"]
        assert c["baseline"] == "05.10"
        assert c["datetime"] == "2023-06-01T10:00:00Z"


class TestChooseEpsg:
    def test_coverage_beats_item_count(self):
        # crop bbox at a zone boundary: zone 32 has MORE items but its
        # tiles cover a 41% sliver; zone 31's single tile covers fully.
        bbox = (6.08, 51.93, 6.10, 51.94)
        sliver = square(6.087, 51.0, 7.2, 52.9)      # eastern sliver only
        full = square(5.0, 51.0, 6.4, 52.9)
        items = []
        for d in ("01", "06", "11"):
            items.append(item(f"2023-06-{d}T10:00:00Z", epsg=32631,
                              tile="31UGT", geometry=full))
            items.append(item(f"2023-06-{d}T10:00:10Z", epsg=32632,
                              tile="32ULC", geometry=sliver))
            items.append(item(f"2023-06-{d}T10:00:20Z", epsg=32632,
                              tile="32ULB", geometry=sliver))
        cands, epsg, dropped = fetch.group_candidates(items, bbox)
        assert epsg == 32631 and dropped == 6 and len(cands) == 3

    def test_no_bbox_falls_back_to_count(self):
        items = [item("2023-06-01T10:00:00Z"),
                 item("2023-06-06T10:00:00Z"),
                 item("2023-06-11T10:00:00Z", epsg=32634, tile="34TCS")]
        _, epsg, _ = fetch.group_candidates(items)
        assert epsg == 32633
