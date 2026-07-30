"""Radius queries used by the 2 km separation cap and the 10 km split buffer.

Bucketing here is an OPTIMISATION, never an approximation. The decisive test
is `test_bucketed_index_agrees_with_brute_force_everywhere`: on random point
sets, at ordinary and polar latitudes and across the antimeridian, the index
must return exactly what an O(n^2) haversine scan returns.

    python -m pytest data/aerial/tests/test_corpus_proximity.py -v
"""
from __future__ import annotations

import math
import random

import pytest

from data.aerial.corpus.proximity import EARTH_RADIUS_M, SpatialIndex, haversine_m

DEG_M = math.pi * EARTH_RADIUS_M / 180.0


def test_haversine_matches_a_known_distance():
    # One degree of latitude on the WorldCover sphere.
    d = haversine_m(15.0, 46.0, 15.0, 47.0)
    assert d == pytest.approx(DEG_M, rel=1e-9)


def test_haversine_is_symmetric_and_zero_on_itself():
    assert haversine_m(15.0, 46.0, 15.0, 46.0) == pytest.approx(0.0, abs=1e-9)
    assert haversine_m(15.0, 46.0, 15.1, 46.1) == pytest.approx(
        haversine_m(15.1, 46.1, 15.0, 46.0), rel=1e-12)


def test_point_just_inside_the_radius_is_found():
    idx = SpatialIndex(2_000.0)
    idx.add("a", 15.0, 46.0)
    assert idx.any_within(15.0, 46.0 + 1_900.0 / DEG_M) == "a"


def test_point_just_outside_the_radius_is_not_found():
    idx = SpatialIndex(2_000.0)
    idx.add("a", 15.0, 46.0)
    assert idx.any_within(15.0, 46.0 + 2_100.0 / DEG_M) is None


def test_east_west_neighbours_are_found_at_high_latitude():
    """Longitude degrees shrink with latitude; a fixed-degree bucket grid
    would miss these."""
    idx = SpatialIndex(2_000.0)
    idx.add("a", 20.0, 70.0)
    dlon = 1_500.0 / (DEG_M * math.cos(math.radians(70.0)))
    assert idx.any_within(20.0 + dlon, 70.0) == "a"


def test_antimeridian_neighbours_are_found():
    idx = SpatialIndex(2_000.0)
    idx.add("a", 179.995, -45.0)
    assert idx.any_within(-179.995, -45.0) == "a"


def test_polar_neighbours_across_the_pole_are_found():
    """At 89.99 N two points half the world apart in longitude are 2 km apart
    on the ground. A longitude grid cannot separate them, so the band must
    collapse to a single cell."""
    idx = SpatialIndex(5_000.0)
    idx.add("a", 0.0, 89.99)
    assert idx.any_within(180.0, 89.99) == "a"


def test_removed_points_are_gone():
    idx = SpatialIndex(2_000.0)
    idx.add("a", 15.0, 46.0)
    idx.remove("a")
    assert idx.any_within(15.0, 46.0) is None
    assert len(idx) == 0
    assert "a" not in idx


def test_removing_an_unknown_key_raises():
    idx = SpatialIndex(2_000.0)
    with pytest.raises(KeyError):
        idx.remove("nope")


def test_exclude_ignores_the_named_key():
    idx = SpatialIndex(2_000.0)
    idx.add("a", 15.0, 46.0)
    assert idx.any_within(15.0, 46.0, exclude="a") is None


def test_accept_predicate_filters_hits():
    idx = SpatialIndex(10_000.0)
    idx.add("train_1", 15.0, 46.0)
    assert idx.any_within(15.0, 46.0, accept=lambda k: k.startswith("val")) is None
    assert idx.any_within(15.0, 46.0, accept=lambda k: k.startswith("train")) == "train_1"


def test_neighbours_returns_exact_distances_sorted():
    idx = SpatialIndex(10_000.0)
    idx.add("far", 15.0, 46.0 + 8_000.0 / DEG_M)
    idx.add("near", 15.0, 46.0 + 3_000.0 / DEG_M)
    hits = idx.neighbours(15.0, 46.0)
    assert [k for k, _ in hits] == ["near", "far"]
    assert hits[0][1] == pytest.approx(3_000.0, rel=1e-3)


def test_adding_a_duplicate_key_is_refused():
    idx = SpatialIndex(2_000.0)
    idx.add("a", 15.0, 46.0)
    with pytest.raises(ValueError, match="already indexed"):
        idx.add("a", 16.0, 46.0)


def test_a_non_positive_radius_is_refused():
    with pytest.raises(ValueError, match="radius_m must be positive"):
        SpatialIndex(0.0)


# -- the decisive property ------------------------------------------------
def _brute_force(points, lon, lat, radius, *, exclude=None):
    out = []
    for key, (plon, plat) in points.items():
        if key == exclude:
            continue
        d = haversine_m(lon, lat, plon, plat)
        if d <= radius:
            out.append((key, d))
    out.sort(key=lambda kv: (kv[1], kv[0]))
    return out


@pytest.mark.parametrize(
    "lat0,lon0,span,radius",
    [
        (46.0, 15.0, 0.5, 2_000.0),      # the si_neighbours case
        (46.0, 15.0, 0.5, 10_000.0),     # the split-buffer radius
        (70.0, 20.0, 0.5, 2_000.0),      # longitude degrees shrunk by cos(lat)
        (-45.0, 179.9, 0.5, 10_000.0),   # straddling the antimeridian
        (89.5, 0.0, 0.4, 20_000.0),      # polar, where a longitude grid folds
        (0.0, 0.0, 0.5, 2_000.0),        # the equator and the prime meridian
    ],
)
def test_bucketed_index_agrees_with_brute_force_everywhere(lat0, lon0, span, radius):
    """Bucketing is an optimisation, not an approximation. Every hit the
    index returns, and every hit it withholds, must match an exact O(n^2)
    haversine scan - otherwise the 2 km cap and the 10 km buffer are decided
    by a bucketing artefact rather than by distance."""
    rng = random.Random(20260730)
    idx = SpatialIndex(radius)
    points: dict[str, tuple[float, float]] = {}
    for i in range(400):
        lat = max(-89.999, min(89.999, lat0 + rng.uniform(-span, span)))
        lon = ((lon0 + rng.uniform(-span, span) + 180.0) % 360.0) - 180.0
        key = f"p{i:04d}"
        idx.add(key, lon, lat)
        points[key] = (lon, lat)

    for _ in range(120):
        lat = max(-89.999, min(89.999, lat0 + rng.uniform(-span, span)))
        lon = ((lon0 + rng.uniform(-span, span) + 180.0) % 360.0) - 180.0
        expected = _brute_force(points, lon, lat, radius)
        actual = idx.neighbours(lon, lat)
        assert [k for k, _ in actual] == [k for k, _ in expected]
        for (_, a), (_, e) in zip(actual, expected):
            assert a == pytest.approx(e, rel=1e-12)


def test_brute_force_agreement_survives_interleaved_removal():
    """The allocator adds and drops selected crops as it fills, so the index
    must stay exact under mutation, not just after a bulk load."""
    rng = random.Random(7)
    radius = 3_000.0
    idx = SpatialIndex(radius)
    points: dict[str, tuple[float, float]] = {}
    for i in range(300):
        lat = 46.0 + rng.uniform(-0.3, 0.3)
        lon = 15.0 + rng.uniform(-0.3, 0.3)
        key = f"q{i:04d}"
        idx.add(key, lon, lat)
        points[key] = (lon, lat)
        if i % 3 == 2:
            victim = rng.choice(sorted(points))
            idx.remove(victim)
            del points[victim]
        if i % 5 == 4:
            qlon = 15.0 + rng.uniform(-0.3, 0.3)
            qlat = 46.0 + rng.uniform(-0.3, 0.3)
            assert ([k for k, _ in idx.neighbours(qlon, qlat)]
                    == [k for k, _ in _brute_force(points, qlon, qlat, radius)])
    assert len(idx) == len(points)


def test_any_within_matches_brute_force_including_self_exclusion():
    rng = random.Random(11)
    radius = 2_000.0
    idx = SpatialIndex(radius)
    points: dict[str, tuple[float, float]] = {}
    for i in range(200):
        lat = 46.0 + rng.uniform(-0.2, 0.2)
        lon = 15.0 + rng.uniform(-0.2, 0.2)
        key = f"r{i:04d}"
        idx.add(key, lon, lat)
        points[key] = (lon, lat)
    for key, (lon, lat) in points.items():
        expected = _brute_force(points, lon, lat, radius, exclude=key)
        got = idx.any_within(lon, lat, exclude=key)
        assert got == (expected[0][0] if expected else None)
