"""OSM vector statistics: roads, buildings, water, orientation.

    python -m pytest data/aerial/tests/test_osm_vectors.py -v

Every statistic here is computed on synthetic geometry with a known answer,
because the point of moving orientation off HR texture and onto vector
geometry was that the vector answer is *checkable*. The gold study measured
the HR texture orientation atom wrong on 18% of its firings - always in the
same direction, real street grids read as "organic, irregular" - because
whole-crop gradient coherence cannot see block-scale structure. A road
bearing histogram can, and this file pins that it does.
"""
from __future__ import annotations

import math
import os

import pytest
from shapely.geometry import LineString, Polygon, box

from data.aerial.corpus.osm_vectors import (
    GRID_ORTHOGONALITY_TOL_DEG, bearing_histogram, building_measurement,
    grid_detection, interpret_buildings, interpret_roads, interpret_water,
    road_measurement, water_measurement,
)

CROP = box(0, 0, 1024, 1024)
KM2 = 1024 * 1024 / 1e6


def grid_roads(spacing: int = 128) -> list[dict]:
    ways = []
    for offset in range(0, 1025, spacing):
        ways.append({"tags": {"highway": "residential"},
                     "geom": LineString([(offset, 0), (offset, 1024)])})
        ways.append({"tags": {"highway": "residential"},
                     "geom": LineString([(0, offset), (1024, offset)])})
    return ways


def square(x: float, y: float, size: float = 10.0,
           rotation_deg: float = 0.0) -> Polygon:
    poly = Polygon([(x, y), (x + size, y), (x + size, y + size),
                    (x, y + size)])
    if rotation_deg:
        from shapely import affinity
        poly = affinity.rotate(poly, rotation_deg, origin="centroid")
    return poly


# --------------------------------------------------------------------------
# bearings
# --------------------------------------------------------------------------
def test_a_due_north_line_bears_zero():
    hist = bearing_histogram([(LineString([(0, 0), (0, 100)]), 100.0)])
    assert hist.index(max(hist)) == 0


def test_a_due_east_line_bears_ninety():
    hist = bearing_histogram([(LineString([(0, 0), (100, 0)]), 100.0)])
    assert hist.index(max(hist)) == 9        # 90 degrees / 10-degree bins


def test_bearings_are_modulo_one_eighty():
    """A road is not directed: north-east and south-west are one bearing."""
    up = bearing_histogram([(LineString([(0, 0), (100, 100)]), 141.0)])
    down = bearing_histogram([(LineString([(100, 100), (0, 0)]), 141.0)])
    assert up == down


def test_the_histogram_is_length_weighted():
    short = LineString([(0, 0), (0, 10)])
    long = LineString([(0, 0), (100, 0)])
    hist = bearing_histogram([(short, 10.0), (long, 100.0)])
    assert hist[9] > hist[0]


# --------------------------------------------------------------------------
# grid detection - the atom that HR texture got wrong
# --------------------------------------------------------------------------
def test_a_street_grid_is_detected_as_a_grid():
    stats = road_measurement(grid_roads(), CROP)
    assert grid_detection(stats["bearing_histogram"]) == "regular_grid"


def test_a_grid_is_still_a_grid_when_it_is_rotated():
    from shapely import affinity

    rotated = [{"tags": w["tags"],
                "geom": affinity.rotate(w["geom"], 37, origin=(512, 512))}
               for w in grid_roads()]
    stats = road_measurement(rotated, CROP)
    assert grid_detection(stats["bearing_histogram"]) == "regular_grid"


def test_parallel_roads_without_a_cross_axis_are_aligned_not_gridded():
    ways = [{"tags": {"highway": "track"},
             "geom": LineString([(x, 0), (x, 1024)])}
            for x in range(0, 1025, 100)]
    stats = road_measurement(ways, CROP)
    assert grid_detection(stats["bearing_histogram"]) == "aligned"


def test_a_winding_network_detects_nothing():
    """Absence of detected structure is silence, not a claim of
    irregularity - the captions_v2.3 ruling, carried into the vector slot."""
    ways = []
    for i in range(24):
        angle = i * 7.5
        ways.append({"tags": {"highway": "residential"},
                     "geom": LineString([
                         (512, 512),
                         (512 + 400 * math.cos(math.radians(angle)),
                          512 + 400 * math.sin(math.radians(angle)))])})
    assert grid_detection(road_measurement(ways, CROP)
                          ["bearing_histogram"]) is None


def test_an_empty_network_detects_nothing():
    assert grid_detection([0.0] * 18) is None


def test_two_axes_that_are_not_orthogonal_are_not_a_grid():
    ways = ([{"tags": {"highway": "track"},
              "geom": LineString([(x, 0), (x, 1024)])} for x in
             range(0, 1025, 100)]
            + [{"tags": {"highway": "track"},
                "geom": LineString([(0, y), (1024, y + 700)])} for y in
               range(0, 1025, 100)])
    stats = road_measurement(ways, CROP)
    detected = grid_detection(stats["bearing_histogram"])
    assert detected != "regular_grid"


def test_the_orthogonality_tolerance_is_declared_not_hidden():
    assert 5 <= GRID_ORTHOGONALITY_TOL_DEG <= 25


# --------------------------------------------------------------------------
# roads
# --------------------------------------------------------------------------
def test_road_length_is_measured_only_inside_the_crop():
    ways = [{"tags": {"highway": "primary"},
             "geom": LineString([(-500, 512), (1524, 512)])}]
    stats = road_measurement(ways, CROP)
    assert stats["total_length_m"] == pytest.approx(1024.0, abs=1.0)


def test_road_classes_are_inventoried_by_length():
    ways = [{"tags": {"highway": "motorway"},
             "geom": LineString([(0, 100), (1024, 100)])},
            {"tags": {"highway": "track"},
             "geom": LineString([(0, 200), (512, 200)])}]
    stats = road_measurement(ways, CROP)
    assert stats["class_length_m"]["motorway"] > stats["class_length_m"]["track"]


def test_road_density_is_per_square_kilometre():
    ways = [{"tags": {"highway": "primary"},
             "geom": LineString([(0, 512), (1024, 512)])}]
    stats = road_measurement(ways, CROP)
    assert stats["length_density_m_per_km2"] == pytest.approx(1024 / KM2,
                                                              rel=0.01)


def test_a_crop_with_no_roads_reports_zero_not_null():
    """Zero measured road is a measurement; the renderer's no-absence-claims
    rule is what stops it becoming the sentence 'there are no roads'."""
    stats = road_measurement([], CROP)
    assert stats["total_length_m"] == 0.0
    assert stats["class_length_m"] == {}


def test_road_nouns_name_only_classes_that_are_present():
    stats = road_measurement(
        [{"tags": {"highway": "motorway"},
          "geom": LineString([(0, 100), (1024, 100)])}], CROP)
    got = interpret_roads(stats)
    assert "motorway" in got["road_nouns"]
    assert "railway" not in got["road_nouns"]


def test_a_trivial_length_of_a_class_does_not_earn_a_noun():
    """A five-metre clipped corner of a motorway is not 'a motorway crosses
    the scene'."""
    stats = road_measurement(
        [{"tags": {"highway": "residential"},
          "geom": LineString([(0, 100), (1024, 100)])},
         {"tags": {"highway": "motorway"},
          "geom": LineString([(0, 0), (5, 0)])}], CROP)
    assert "motorway" not in interpret_roads(stats)["road_nouns"]


# --------------------------------------------------------------------------
# buildings
# --------------------------------------------------------------------------
def test_building_count_and_area_are_measured():
    polys = [{"tags": {"building": "yes"}, "geom": square(x, y)}
             for x in range(0, 200, 50) for y in range(0, 200, 50)]
    stats = building_measurement(polys, CROP)
    assert stats["count"] == 16
    assert stats["footprint_area_m2"] == pytest.approx(16 * 100.0, rel=0.01)


def test_building_footprint_fraction_is_of_the_crop():
    polys = [{"tags": {"building": "yes"}, "geom": box(0, 0, 512, 512)}]
    stats = building_measurement(polys, CROP)
    assert stats["footprint_fraction"] == pytest.approx(0.25, rel=0.01)


def test_a_building_outside_the_crop_is_not_counted():
    polys = [{"tags": {"building": "yes"}, "geom": square(2000, 2000)}]
    assert building_measurement(polys, CROP)["count"] == 0


def test_aligned_buildings_are_detected_as_aligned():
    polys = [{"tags": {"building": "yes"}, "geom": square(x, y, 20)}
             for x in range(0, 900, 60) for y in range(0, 900, 60)]
    stats = building_measurement(polys, CROP)
    assert interpret_buildings(stats)["alignment"] in ("aligned",
                                                       "regular_grid")


def test_randomly_rotated_buildings_claim_no_alignment():
    import random

    rng = random.Random(7)
    polys = [{"tags": {"building": "yes"},
              "geom": square(x, y, 20, rng.uniform(0, 90))}
             for x in range(0, 900, 60) for y in range(0, 900, 60)]
    stats = building_measurement(polys, CROP)
    assert interpret_buildings(stats)["alignment"] is None


def test_a_village_of_houses_around_one_hall_reads_as_small_with_a_large_one():
    """15 houses and a single warehouse is not a "mixed" size distribution -
    but "a large building among small ones" is exactly the fact the gold
    captions carry, so it gets its own flag rather than being averaged away."""
    polys = ([{"tags": {"building": "house"}, "geom": square(x, 0, 10)}
              for x in range(0, 300, 20)]
             + [{"tags": {"building": "industrial"},
                 "geom": square(400, 400, 80)}])
    got = interpret_buildings(building_measurement(polys, CROP))
    assert got["size_mix"] == "small_footprints"
    assert got["large_present"] is True


def test_a_genuine_size_mix_reads_as_mixed():
    polys = ([{"tags": {"building": "house"}, "geom": square(x, 0, 10)}
              for x in range(0, 100, 20)]
             + [{"tags": {"building": "industrial"},
                 "geom": square(400, 100 * i, 40)} for i in range(5)])
    assert interpret_buildings(building_measurement(polys, CROP))["size_mix"] \
        == "mixed"


def test_a_scene_of_only_small_buildings_flags_no_large_one():
    polys = [{"tags": {"building": "house"}, "geom": square(x, 0, 10)}
             for x in range(0, 300, 20)]
    assert interpret_buildings(building_measurement(polys, CROP))\
        ["large_present"] is False


def test_no_buildings_yields_no_count_bin():
    assert interpret_buildings(building_measurement([], CROP))["count_bin"] \
        is None


# --------------------------------------------------------------------------
# water
# --------------------------------------------------------------------------
def test_a_waterway_line_is_measured_by_length():
    ways = [{"tags": {"waterway": "river"},
             "geom": LineString([(0, 512), (1024, 512)])}]
    stats = water_measurement(ways, CROP)
    assert stats["line_length_m"]["river"] == pytest.approx(1024.0, abs=1.0)


def test_a_water_polygon_is_measured_by_area():
    ways = [{"tags": {"natural": "water", "water": "lake"},
             "geom": box(0, 0, 200, 200)}]
    stats = water_measurement(ways, CROP)
    assert stats["polygon_area_m2"]["lake"] == pytest.approx(40000.0, rel=0.01)


def test_water_nouns_come_from_what_was_measured():
    ways = [{"tags": {"waterway": "river"},
             "geom": LineString([(0, 512), (1024, 512)])},
            {"tags": {"natural": "water", "water": "pond"},
             "geom": box(0, 0, 40, 40)}]
    got = interpret_water(water_measurement(ways, CROP))
    assert "river" in got["water_nouns"]


def test_a_puddle_sized_polygon_earns_no_noun():
    ways = [{"tags": {"natural": "water", "water": "pond"},
             "geom": box(0, 0, 3, 3)}]
    assert interpret_water(water_measurement(ways, CROP))["water_nouns"] == []


def test_no_water_yields_no_nouns_and_no_denial():
    got = interpret_water(water_measurement([], CROP))
    assert got["water_nouns"] == []


# --------------------------------------------------------------------------
# where the elements come from
# --------------------------------------------------------------------------
def test_the_local_store_is_preferred_when_it_is_populated(tmp_path,
                                                           monkeypatch):
    """Overpass answers about three crops a minute. When the local index
    exists it must be the source, or the scale round quietly becomes a
    three-day queue against a shared public service."""
    import data.aerial.corpus.osm_vectors as osm

    called = []
    monkeypatch.setattr(osm, "fetch_overpass",
                        lambda *a, **k: called.append("overpass") or [])
    monkeypatch.setattr(osm, "local_elements",
                        lambda *a, **k: called.append("local") or [])
    monkeypatch.setattr(osm, "local_store_available", lambda: True)
    osm.osm_slots({"crop_id": "c", "crs": "EPSG:3794",
                   "bbox": [500000.0, 100000.0, 501024.0, 101024.0]})
    assert called == ["local"]


def test_overpass_is_used_when_there_is_no_local_store(tmp_path, monkeypatch):
    import data.aerial.corpus.osm_vectors as osm

    called = []
    monkeypatch.setattr(osm, "fetch_overpass",
                        lambda *a, **k: called.append("overpass") or [])
    monkeypatch.setattr(osm, "local_store_available", lambda: False)
    osm.osm_slots({"crop_id": "c", "crs": "EPSG:3794",
                   "bbox": [500000.0, 100000.0, 501024.0, 101024.0]})
    assert called == ["overpass"]


def test_the_source_is_recorded_on_every_slot(monkeypatch):
    """Two sources with different snapshot semantics - a live query has no
    frozen snapshot, an extract does - so the record says which it was."""
    import data.aerial.corpus.osm_vectors as osm

    monkeypatch.setattr(osm, "local_store_available", lambda: True)
    monkeypatch.setattr(osm, "local_elements", lambda *a, **k: [])
    slots = osm.osm_slots({"crop_id": "c", "crs": "EPSG:3794",
                           "bbox": [500000.0, 100000.0, 501024.0, 101024.0]})
    assert slots["roads"]["source"]["snapshot"] == osm.OSM_LOCAL_SNAPSHOT


# --------------------------------------------------------------------------
# live
# --------------------------------------------------------------------------
live = pytest.mark.skipif(os.environ.get("OSM_LIVE") != "1",
                          reason="set OSM_LIVE=1 to reach Overpass")


@live
def test_overpass_returns_tagged_geometry_for_a_known_settlement():
    from data.aerial.corpus.osm_vectors import fetch_overpass

    elements = fetch_overpass((14.50, 46.00, 14.51, 46.01))
    assert elements
    assert any("building" in e.get("tags", {}) for e in elements)
