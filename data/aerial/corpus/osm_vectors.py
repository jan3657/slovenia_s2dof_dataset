"""OSM vector slots: roads, buildings, water, orientation (plan V2.4 §5).

The gold-label study put roads and building footprints at the top of the
enrichment order: about 41% of the object facts a human sees and the pipeline
missed are of those two kinds, and both are the reason the settlement bin
skews low - a dense suburb under tree canopy reads as rural to a cover map.

**Orientation moves here from HR texture**, which is the other thing the gold
study forced. `hr_texture`'s orientation atom was wrong on 18% of its firings
and always in the same direction: real street grids, orchard rows and strip
fields captioned "organic, irregular layout", because whole-crop gradient
coherence averages over block-scale structure and sees none. A length-weighted
road-bearing histogram sees it directly, is deploy-reproducible from
geolocation alone, and - unlike a texture statistic - can be checked against
synthetic geometry with a known answer.

Two rules carried forward from `captions_v2.3` and not negotiable here:

  * **positive detections only.** `grid_detection` returns `regular_grid`,
    `aligned` or `None`. Low bearing concentration is *absence of detected
    structure*, never evidence of irregularity.
  * **no absence claims.** Zero measured road is reported as `0.0`, which is
    a measurement; it never becomes a noun, and the renderer may not turn it
    into "there are no roads".

**Scale note (flagged, not solved).** Overpass is the right instrument for a
400-crop pilot and the wrong one for a million crops: it is a shared, rate-
limited public service. The scalable path is regional extracts with a local
spatial index, which is a scale-round engineering task, not a schema change -
the measurements and interpretations below are identical either way.
"""
from __future__ import annotations

import json
import math
import os
import urllib.parse
import urllib.request
from collections import defaultdict
from typing import Iterable, Mapping, Sequence

OVERPASS_ENDPOINT = os.environ.get(
    "OVERPASS_ENDPOINT", "https://overpass.kumi.systems/api/interpreter")
OVERPASS_TIMEOUT_S = 180
OSM_SNAPSHOT_NOTE = "overpass_live"     # a live query has no frozen snapshot
OSM_LOCAL_SNAPSHOT = "geofabrik_extract"


def local_store_available() -> bool:
    from data.aerial.corpus.osm_local import store_is_populated

    return store_is_populated()


def local_elements(bbox_lonlat):
    from data.aerial.corpus.osm_local import load_elements

    return load_elements(bbox_lonlat)

BEARING_BINS = 18                       # 10 degrees each, modulo 180
GRID_ORTHOGONALITY_TOL_DEG = 15.0
GRID_TWO_AXIS_SHARE = 0.45              # the two axes together
GRID_SECOND_AXIS_SHARE = 0.15           # the weaker axis on its own
ALIGNED_SINGLE_AXIS_SHARE = 0.35

# a class needs this much length inside the crop before it earns a noun
ROAD_NOUN_MIN_LENGTH_M = 60.0
WATER_LINE_MIN_LENGTH_M = 40.0
WATER_POLYGON_MIN_AREA_M2 = 400.0

BUILDING_ALIGNMENT_MIN_COUNT = 8
SMALL_BUILDING_MAX_M2 = 250.0
LARGE_BUILDING_MIN_M2 = 800.0

ROAD_DENSITY_BINS = (("no_road_network", 200.0), ("sparse_roads", 2000.0),
                     ("moderate_road_network", 8000.0),
                     ("dense_road_network", float("inf")))
BUILDING_COUNT_BINS = (("a_few_buildings", 8), ("several_buildings", 40),
                       ("many_buildings", 200),
                       ("very_many_buildings", 10 ** 9))

WATER_LINE_CLASSES = ("river", "stream", "canal", "ditch", "drain")
WATER_POLYGON_CLASSES = ("lake", "reservoir", "pond", "basin", "lagoon",
                         "river", "water")


# ---------------------------------------------------------------------------
# fetching
# ---------------------------------------------------------------------------
def overpass_query(bbox_lonlat: Sequence[float]) -> str:
    west, south, east, north = bbox_lonlat
    area = f"({south},{west},{north},{east})"
    return (f"[out:json][timeout:{OVERPASS_TIMEOUT_S}];"
            f"(way[\"highway\"]{area};way[\"railway\"]{area};"
            f"way[\"building\"]{area};way[\"waterway\"]{area};"
            f"way[\"natural\"=\"water\"]{area};way[\"landuse\"=\"reservoir\"]{area};"
            f"way[\"landuse\"=\"vineyard\"]{area};way[\"landuse\"=\"orchard\"]{area};"
            f");out geom;")


def fetch_overpass(bbox_lonlat: Sequence[float], *,
                   endpoint: str = OVERPASS_ENDPOINT) -> list[dict]:
    request = urllib.request.Request(
        endpoint,
        data=urllib.parse.urlencode(
            {"data": overpass_query(bbox_lonlat)}).encode("utf-8"))
    with urllib.request.urlopen(request, timeout=OVERPASS_TIMEOUT_S) as handle:
        return json.load(handle).get("elements", [])


def to_geometries(elements: Iterable[Mapping], crs: str) -> list[dict]:
    """Overpass geometry (lon/lat) projected into the crop CRS.

    A closed way becomes a polygon, an open way a line. Registration is
    geolocation-only: nothing here consults a pixel.
    """
    from pyproj import Transformer
    from shapely.geometry import LineString, Polygon

    transformer = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    out = []
    for element in elements:
        points = element.get("geometry") or []
        if len(points) < 2:
            continue
        xs, ys = transformer.transform([p["lon"] for p in points],
                                       [p["lat"] for p in points])
        coords = list(zip(xs, ys))
        closed = len(coords) >= 4 and (
            abs(coords[0][0] - coords[-1][0]) < 1e-6
            and abs(coords[0][1] - coords[-1][1]) < 1e-6)
        try:
            geom = Polygon(coords) if closed else LineString(coords)
        except Exception:
            continue
        if closed and not geom.is_valid:
            geom = geom.buffer(0)
        out.append({"tags": element.get("tags") or {}, "geom": geom,
                    "id": element.get("id")})
    return out


# ---------------------------------------------------------------------------
# bearings and grids
# ---------------------------------------------------------------------------
def _segments(geom):
    coords = list(getattr(geom, "coords", []))
    for a, b in zip(coords, coords[1:]):
        yield a, b


def bearing_histogram(weighted_geoms) -> list[float]:
    """Length-weighted bearings modulo 180 degrees, in 10-degree bins.

    Modulo 180 because a road has an axis, not a direction: a way digitised
    south-west to north-east and the same way digitised the other way are one
    bearing, and a histogram that disagreed would make grid detection depend
    on how a mapper walked the street.
    """
    hist = [0.0] * BEARING_BINS
    for geom, _weight in weighted_geoms:
        for (x0, y0), (x1, y1) in _segments(geom):
            dx, dy = x1 - x0, y1 - y0
            length = math.hypot(dx, dy)
            if length <= 0:
                continue
            bearing = math.degrees(math.atan2(dx, dy)) % 180.0
            hist[min(int(bearing / (180.0 / BEARING_BINS)),
                     BEARING_BINS - 1)] += length
    return hist


def bearing_entropy_bits(hist: Sequence[float]) -> float | None:
    total = sum(hist)
    if total <= 0:
        return None
    entropy = 0.0
    for value in hist:
        if value > 0:
            p = value / total
            entropy -= p * math.log2(p)
    return round(entropy, 4)


def _bin_centre_deg(index: int) -> float:
    return (index + 0.5) * (180.0 / BEARING_BINS)


def _axis_share(hist: Sequence[float], index: int) -> float:
    """One axis is its bin plus the two neighbours, because a real grid is
    never exactly on a bin edge."""
    total = sum(hist)
    if total <= 0:
        return 0.0
    neighbours = [(index - 1) % BEARING_BINS, index,
                  (index + 1) % BEARING_BINS]
    return sum(hist[i] for i in neighbours) / total


def grid_detection(hist: Sequence[float]) -> str | None:
    """`regular_grid`, `aligned`, or nothing. Positive detections only."""
    total = sum(hist)
    if total <= 0:
        return None
    order = sorted(range(BEARING_BINS), key=lambda i: hist[i], reverse=True)
    primary = order[0]
    primary_share = _axis_share(hist, primary)

    for candidate in order[1:]:
        if abs(candidate - primary) <= 1 or \
                abs(candidate - primary) >= BEARING_BINS - 1:
            continue                     # part of the same axis
        separation = abs(_bin_centre_deg(candidate) - _bin_centre_deg(primary))
        separation = min(separation, 180.0 - separation)
        if abs(separation - 90.0) > GRID_ORTHOGONALITY_TOL_DEG:
            continue
        secondary_share = _axis_share(hist, candidate)
        if (primary_share + secondary_share >= GRID_TWO_AXIS_SHARE
                and secondary_share >= GRID_SECOND_AXIS_SHARE):
            return "regular_grid"
        break

    return "aligned" if primary_share >= ALIGNED_SINGLE_AXIS_SHARE else None


# ---------------------------------------------------------------------------
# measurements
# ---------------------------------------------------------------------------
def _clip_lines(ways, crop_poly, predicate):
    out = []
    for way in ways:
        geom = way["geom"]
        if geom.geom_type not in ("LineString", "MultiLineString"):
            continue
        label = predicate(way["tags"])
        if label is None:
            continue
        clipped = geom.intersection(crop_poly)
        if clipped.is_empty:
            continue
        parts = getattr(clipped, "geoms", [clipped])
        for part in parts:
            if part.geom_type == "LineString" and part.length > 0:
                out.append((label, part))
    return out


def _road_class(tags: Mapping) -> str | None:
    if tags.get("railway") in ("rail", "light_rail", "subway", "tram",
                               "narrow_gauge"):
        return "railway"
    highway = tags.get("highway")
    if not highway:
        return None
    return {"motorway_link": "motorway", "trunk_link": "trunk",
            "primary_link": "primary", "secondary_link": "secondary",
            "tertiary_link": "tertiary"}.get(highway, highway)


def road_measurement(ways, crop_poly) -> dict:
    clipped = _clip_lines(ways, crop_poly, _road_class)
    lengths: dict[str, float] = defaultdict(float)
    for label, part in clipped:
        lengths[label] += part.length
    hist = bearing_histogram([(part, part.length) for _, part in clipped])
    area_km2 = crop_poly.area / 1e6
    total = sum(lengths.values())
    return {
        "class_length_m": {k: round(v, 2) for k, v in
                           sorted(lengths.items()) if v > 0},
        "total_length_m": round(total, 2),
        "length_density_m_per_km2": round(total / area_km2, 2)
        if area_km2 else None,
        "n_ways": len(clipped),
        "bearing_histogram": [round(v, 3) for v in hist],
        "bearing_entropy_bits": bearing_entropy_bits(hist),
    }


def _bin(value, bins):
    for name, upper in bins:
        if value < upper:
            return name
    return bins[-1][0]


def interpret_roads(stats: Mapping) -> dict:
    nouns = [name for name, length in
             (stats.get("class_length_m") or {}).items()
             if length >= ROAD_NOUN_MIN_LENGTH_M]
    return {"road_nouns": sorted(nouns),
            "density_bin": _bin(stats.get("length_density_m_per_km2") or 0.0,
                                ROAD_DENSITY_BINS)
            if stats.get("total_length_m") else None}


def _oriented_bearing(poly) -> float | None:
    """The bearing of the long side of the minimum rotated rectangle - a
    building's own axis, independent of how its outline was digitised."""
    try:
        rect = poly.minimum_rotated_rectangle
        coords = list(rect.exterior.coords)[:-1]
    except Exception:
        return None
    if len(coords) < 4:
        return None
    edges = [(coords[i], coords[(i + 1) % len(coords)])
             for i in range(len(coords))]
    (x0, y0), (x1, y1) = max(
        edges, key=lambda e: math.hypot(e[1][0] - e[0][0], e[1][1] - e[0][1]))
    return math.degrees(math.atan2(x1 - x0, y1 - y0)) % 180.0


def building_measurement(polys, crop_poly) -> dict:
    kept, areas, bearings = [], [], []
    for way in polys:
        if "building" not in (way["tags"] or {}):
            continue
        geom = way["geom"]
        if geom.geom_type not in ("Polygon", "MultiPolygon"):
            continue
        if not geom.intersects(crop_poly):
            continue
        clipped = geom.intersection(crop_poly)
        if clipped.is_empty or clipped.area <= 0:
            continue
        kept.append(clipped)
        areas.append(clipped.area)
        bearing = _oriented_bearing(geom)
        if bearing is not None:
            bearings.append((bearing, clipped.area))
    if not kept:
        return {"count": 0, "footprint_area_m2": 0.0,
                "footprint_fraction": 0.0, "area_p50_m2": None,
                "area_p90_m2": None, "area_max_m2": None,
                "small_share": None, "large_share": None,
                "bearing_histogram": [0.0] * BEARING_BINS,
                "bearing_entropy_bits": None,
                "nn_distance_p50_m": None}

    areas.sort()
    total = sum(areas)
    hist = [0.0] * BEARING_BINS
    for bearing, weight in bearings:
        hist[min(int(bearing / (180.0 / BEARING_BINS)),
                 BEARING_BINS - 1)] += weight
    centroids = [g.centroid for g in kept]
    nn = []
    for i, a in enumerate(centroids):
        best = min((a.distance(b) for j, b in enumerate(centroids) if i != j),
                   default=None)
        if best is not None:
            nn.append(best)
    nn.sort()
    return {
        "count": len(kept),
        "footprint_area_m2": round(total, 2),
        "footprint_fraction": round(total / crop_poly.area, 6),
        "area_p50_m2": round(areas[len(areas) // 2], 2),
        "area_p90_m2": round(areas[int(len(areas) * 0.9) - 1], 2),
        "area_max_m2": round(areas[-1], 2),
        "small_share": round(sum(1 for a in areas
                                 if a <= SMALL_BUILDING_MAX_M2) / len(areas), 4),
        "large_share": round(sum(1 for a in areas
                                 if a >= LARGE_BUILDING_MIN_M2) / len(areas), 4),
        "bearing_histogram": [round(v, 3) for v in hist],
        "bearing_entropy_bits": bearing_entropy_bits(hist),
        "nn_distance_p50_m": round(nn[len(nn) // 2], 2) if nn else None,
    }


def interpret_buildings(stats: Mapping) -> dict:
    count = int(stats.get("count") or 0)
    if count == 0:
        return {"count_bin": None, "size_mix": None, "alignment": None,
                "large_present": None}
    small, large = stats.get("small_share"), stats.get("large_share")
    if small is not None and large is not None:
        if large >= 0.15 and small >= 0.15:
            mix = "mixed"
        elif large >= 0.5:
            mix = "large_footprints"
        elif small >= 0.7:
            mix = "small_footprints"
        else:
            mix = None
    else:
        mix = None
    alignment = grid_detection(stats.get("bearing_histogram") or []) \
        if count >= BUILDING_ALIGNMENT_MIN_COUNT else None
    return {"count_bin": _bin(count, BUILDING_COUNT_BINS),
            "size_mix": mix, "alignment": alignment,
            # a single hall among houses is a real fact the size mix averages
            # away; the gold captions name it, so the slot carries it
            "large_present": bool((stats.get("area_max_m2") or 0.0)
                                  >= LARGE_BUILDING_MIN_M2)}


def _water_line_class(tags: Mapping) -> str | None:
    waterway = tags.get("waterway")
    return waterway if waterway in WATER_LINE_CLASSES else None


def water_measurement(ways, crop_poly) -> dict:
    lines = _clip_lines(ways, crop_poly, _water_line_class)
    lengths: dict[str, float] = defaultdict(float)
    for label, part in lines:
        lengths[label] += part.length

    areas: dict[str, float] = defaultdict(float)
    for way in ways:
        tags = way["tags"] or {}
        geom = way["geom"]
        if geom.geom_type not in ("Polygon", "MultiPolygon"):
            continue
        if tags.get("natural") == "water" or \
                tags.get("landuse") == "reservoir" or "waterway" in tags:
            label = (tags.get("water") or tags.get("waterway")
                     or ("reservoir" if tags.get("landuse") == "reservoir"
                         else "water"))
            if label not in WATER_POLYGON_CLASSES:
                label = "water"
            clipped = geom.intersection(crop_poly)
            if not clipped.is_empty and clipped.area > 0:
                areas[label] += clipped.area
    return {
        "line_length_m": {k: round(v, 2) for k, v in sorted(lengths.items())},
        "polygon_area_m2": {k: round(v, 2) for k, v in sorted(areas.items())},
        "water_fraction": round(sum(areas.values()) / crop_poly.area, 6)
        if crop_poly.area else None,
    }


def interpret_water(stats: Mapping) -> dict:
    nouns = [k for k, v in (stats.get("line_length_m") or {}).items()
             if v >= WATER_LINE_MIN_LENGTH_M]
    nouns += [k for k, v in (stats.get("polygon_area_m2") or {}).items()
              if v >= WATER_POLYGON_MIN_AREA_M2]
    return {"water_nouns": sorted(set(nouns))}


def interpret_orientation(road_stats: Mapping,
                          building_stats: Mapping) -> dict:
    """Road bearings first, footprints as the fallback: a street grid is the
    stronger and more common evidence, and footprints alone can be aligned
    inside a scene that has no grid at all."""
    detected = grid_detection(road_stats.get("bearing_histogram") or [])
    source = "roads"
    if detected is None and (building_stats.get("count") or 0) >= \
            BUILDING_ALIGNMENT_MIN_COUNT:
        detected = grid_detection(building_stats.get("bearing_histogram") or [])
        source = "buildings"
    return {"structure": detected,
            "evidence": source if detected else None}


# ---------------------------------------------------------------------------
# slots
# ---------------------------------------------------------------------------
# Footprint fraction -> settlement density. Calibrated against the 100 gold
# density judgements (reports/settlement_calibration/), fitted on a seeded
# half and reported on the other. This is the slot that fixes the canopy-
# occlusion skew: the gold study found the WorldCover-derived bin low by two
# steps on a dense suburb whose roofs were under tree canopy, because a cover
# map sees canopy and a footprint layer sees the houses beneath it.
SETTLEMENT_BINS = (("rural", 0.008), ("low_density", 0.06),
                   ("dense", float("inf")))
SETTLEMENT_GOLD_BINS = (("sparse", 0.008), ("moderately dense", 0.06),
                        ("dense", float("inf")))


def _crop_polygon(crop_meta):
    from shapely.geometry import box

    left, bottom, right, top = (float(v) for v in crop_meta["bbox"])
    return box(left, bottom, right, top)


def osm_slots(crop_meta, elements=None, *, fetch=None) -> dict:
    """Every vector-derived slot for one crop, as ccr_v3 slots.

    `elements` lets a caller pass a cached Overpass response; otherwise the
    query is made here. A fetch failure returns honest gaps for every slot
    rather than zeros, because "OSM said there is nothing" and "we could not
    ask OSM" are different facts and only the first may be rendered.
    """
    from data.aerial.corpus.ccr_v3 import slot
    from data.aerial.corpus.s2in_io import lonlat_bbox

    use_local = elements is None and fetch is None and local_store_available()
    source = {"product": "openstreetmap",
              "version": "geofabrik" if use_local else "overpass",
              "epoch": "extract" if use_local else "live",
              "snapshot": OSM_LOCAL_SNAPSHOT if use_local
              else OSM_SNAPSHOT_NOTE}
    deploy = {"reproducible": "conditional", "requires": ["geolocation"]}
    lag = {"crop_window": [crop_meta.get("acquired_start"),
                           crop_meta.get("acquired_end")],
           "lag_class": "unknown"}

    if elements is None:
        try:
            reader = fetch or (local_elements if use_local else fetch_overpass)
            elements = reader(lonlat_bbox(crop_meta))
        except Exception as error:
            gap = f"osm_fetch_failed:{type(error).__name__}"
            return {name: slot(measurement=None, interpretation=None,
                               source=source, method="osm_vectors@v1",
                               evidence_class=cls, deploy=deploy,
                               epoch_lag=lag, missing_reason=gap)
                    for name, cls in (("roads", "external_vector"),
                                      ("buildings", "external_vector"),
                                      ("water_vector", "external_vector"),
                                      ("orientation_morphology",
                                       "external_vector"),
                                      ("settlement", "external_vector"))}

    crop_poly = _crop_polygon(crop_meta)
    geoms = to_geometries(elements, crop_meta["crs"])
    roads = road_measurement(geoms, crop_poly)
    buildings = building_measurement(geoms, crop_poly)
    water = water_measurement(geoms, crop_poly)

    def make(measurement, interpretation):
        return slot(measurement=measurement, interpretation=interpretation,
                    source=source, method="osm_vectors@v1",
                    evidence_class="external_vector", deploy=deploy,
                    epoch_lag=lag)

    return {
        "roads": make(roads, interpret_roads(roads)),
        "buildings": make(buildings, interpret_buildings(buildings)),
        "water_vector": make(water, interpret_water(water)),
        "orientation_morphology": make(
            {"road_bearing_histogram": roads["bearing_histogram"],
             "road_bearing_entropy_bits": roads["bearing_entropy_bits"],
             "building_bearing_histogram": buildings["bearing_histogram"],
             "building_bearing_entropy_bits":
                 buildings["bearing_entropy_bits"],
             "n_road_ways": roads["n_ways"],
             "n_buildings": buildings["count"]},
            interpret_orientation(roads, buildings)),
        "settlement": make(
            {"footprint_fraction": buildings["footprint_fraction"],
             "building_count": buildings["count"],
             "footprint_area_m2": buildings["footprint_area_m2"],
             "nn_distance_p50_m": buildings["nn_distance_p50_m"],
             "area_p50_m2": buildings["area_p50_m2"]},
            {"density_bin": _bin(buildings["footprint_fraction"],
                                 SETTLEMENT_BINS)}),
    }
