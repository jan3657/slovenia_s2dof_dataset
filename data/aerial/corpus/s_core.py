"""s_core_v3.0: the 6-channel structural conditioning raster (spec §6).

Channels, in stored order: buildings, major roads, minor roads, railways,
water, and a clipped distance transform to the nearest pixel of the first
five. Everything is rasterised from OSM way geometry onto the crop's own
HR grid — CRS and affine come from metadata.parquet, never from pixels —
so alignment to the HR footprint is exact by construction.

Roads and waterways are centrelines in OSM, so each class carries a
half-width (metres) that turns the line into the corridor a 1 m raster
can actually condition on. Tunnels and covered ways are excluded: a
conditioning channel describes the visible surface, and a motorway under
a mountain is not part of the scene above it.
"""
from __future__ import annotations

import numpy as np

from data.aerial.corpus.osm_vectors import to_geometries

S_CORE_VERSION = "s_core_v3.0"
GRID = 1024
CHANNELS = ("buildings", "roads_major", "roads_minor", "railways", "water",
            "structure_distance")

DIST_CLIP_M = 255.0
QUERY_PAD_M = 32.0        # widest class buffer + margin, so a feature just
                          # outside the crop still paints its corridor inside

MAJOR_HALF = {"motorway": 12.0, "trunk": 10.0, "primary": 7.0,
              "secondary": 6.0, "motorway_link": 5.0, "trunk_link": 5.0,
              "primary_link": 5.0, "secondary_link": 5.0}
MINOR_HALF = {"tertiary": 5.0, "tertiary_link": 4.0, "unclassified": 4.0,
              "residential": 4.0, "living_street": 4.0, "road": 4.0,
              "busway": 4.0, "pedestrian": 3.0, "service": 2.5, "track": 2.0,
              "footway": 1.5, "path": 1.5, "cycleway": 1.5, "bridleway": 1.5,
              "steps": 1.5}
RAIL_HALF = {"rail": 3.5, "light_rail": 3.5, "subway": 3.5,
             "narrow_gauge": 3.0, "tram": 3.0, "funicular": 3.0}
WATERWAY_HALF = {"river": 6.0, "canal": 4.0, "stream": 1.5, "ditch": 1.0,
                 "drain": 1.0}


def _hidden(tags) -> bool:
    return (tags.get("tunnel") in ("yes", "building_passage", "culvert")
            or tags.get("covered") == "yes")


def _as_line(geom):
    """A closed way digitised as a polygon is still a centreline feature
    (a roundabout, a looped street): its ring is the line."""
    if geom.geom_type == "Polygon":
        return geom.exterior
    return geom


def query_bbox(row) -> tuple[float, float, float, float]:
    """The crop's WGS84 bbox padded by QUERY_PAD_M, for the store lookup."""
    from pyproj import Transformer

    tr = Transformer.from_crs(row.crs, "EPSG:4326", always_xy=True)
    w, s = row.bbox_west - QUERY_PAD_M, row.bbox_south - QUERY_PAD_M
    e, n = row.bbox_east + QUERY_PAD_M, row.bbox_north + QUERY_PAD_M
    lons, lats = tr.transform([w, e, w, e], [s, s, n, n])
    return min(lons), min(lats), max(lons), max(lats)


def _nearest_segment(lines, point):
    """The (a, b) segment of `lines` closest to `point`."""
    best, best_d = None, float("inf")
    for line in getattr(lines, "geoms", [lines]):
        coords = list(line.coords)
        for a, b in zip(coords, coords[1:]):
            mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
            # distance to the segment, cheap form: point-to-endpoints/midpoint
            d = min((point.x - a[0]) ** 2 + (point.y - a[1]) ** 2,
                    (point.x - b[0]) ** 2 + (point.y - b[1]) ** 2,
                    (point.x - mx) ** 2 + (point.y - my) ** 2)
            if d < best_d:
                best, best_d = (a, b), d
    return best


def _sea_side(segment, point) -> bool:
    """OSM draws coastline with land on the left, water on the right of the
    digitisation direction — so a negative cross product means sea."""
    (ax, ay), (bx, by) = segment
    return (bx - ax) * (point.y - ay) - (by - ay) * (point.x - ax) < 0


def _ocean_polygon(coastlines, crop_box):
    """The sea area a set of coastline ways implies for one crop window.

    The window is split along the coastline into faces and each face is
    classified by the side rule against its nearest segment. A coastline
    that misses the window entirely still classifies the whole window
    (an offshore crop is all sea, a just-inland crop is all land).
    """
    from shapely.ops import unary_union

    lines = unary_union(coastlines)
    clipped = lines.intersection(crop_box.buffer(4.0))
    if clipped.is_empty:
        centre = crop_box.centroid
        seg = _nearest_segment(lines, centre)
        return crop_box if seg and _sea_side(seg, centre) else None
    faces = crop_box.difference(clipped.buffer(0.05))
    water = [face for face in getattr(faces, "geoms", [faces])
             if _sea_side(_nearest_segment(clipped, face.representative_point()),
                          face.representative_point())]
    if not water:
        return None
    # re-cover the hairline seam the face split ate along the coastline
    return unary_union(water).buffer(0.06).intersection(crop_box)


def _classify(way) -> tuple[int, object] | None:
    """(channel index, geometry-to-burn) for one projected way, or None."""
    tags, geom = way["tags"] or {}, way["geom"]

    building = tags.get("building")
    if building and building != "no":
        if geom.geom_type in ("Polygon", "MultiPolygon"):
            return 0, geom
        return None

    highway = tags.get("highway")
    if highway:
        table = MAJOR_HALF if highway in MAJOR_HALF else MINOR_HALF
        if highway not in table or _hidden(tags):
            return None
        channel = 1 if highway in MAJOR_HALF else 2
        if geom.geom_type in ("Polygon", "MultiPolygon") and \
                tags.get("area") == "yes":
            return channel, geom
        return channel, _as_line(geom).buffer(table[highway])

    railway = tags.get("railway")
    if railway in RAIL_HALF and not _hidden(tags):
        return 3, _as_line(geom).buffer(RAIL_HALF[railway])

    waterway = tags.get("waterway")
    if tags.get("natural") == "water" or tags.get("landuse") == "reservoir" \
            or (waterway and geom.geom_type in ("Polygon", "MultiPolygon")):
        if geom.geom_type in ("Polygon", "MultiPolygon"):
            return 4, geom
        return None
    if waterway in WATERWAY_HALF and not _hidden(tags):
        return 4, _as_line(geom).buffer(WATERWAY_HALF[waterway])

    return None


def rasterize_crop(row, elements) -> np.ndarray:
    """The (6, 1024, 1024) uint8 s_core raster for one metadata row.

    `elements` are Overpass-shaped ways (the store's `load_elements`
    output). Binary channels are 0/255; the distance channel is metres to
    the nearest structure pixel, clipped at 255. Pure and deterministic —
    the same row and elements always produce the same bytes.
    """
    from affine import Affine
    from rasterio.features import rasterize
    from scipy.ndimage import distance_transform_edt

    from shapely.geometry import box

    transform = Affine(1.0, 0.0, float(row.bbox_west),
                       0.0, -1.0, float(row.bbox_north))
    shapes: list[list] = [[] for _ in range(5)]
    coastlines = []
    holes = []
    for way in to_geometries(elements, row.crs):
        tags = way["tags"] or {}
        if tags.get("natural") == "coastline":
            coastlines.append(_as_line(way["geom"]))
            continue
        # inner rings of relation-assembled water: islands carved back out
        if tags.get("s_core_ring") == "inner":
            if way["geom"].geom_type in ("Polygon", "MultiPolygon"):
                holes.append(way["geom"])
            continue
        hit = _classify(way)
        if hit is None:
            continue
        channel, geom = hit
        if not geom.is_empty:
            shapes[channel].append(geom)
    if coastlines:
        ocean = _ocean_polygon(coastlines, box(
            float(row.bbox_west), float(row.bbox_south),
            float(row.bbox_east), float(row.bbox_north)))
        if ocean is not None and not ocean.is_empty:
            shapes[4].append(ocean)

    arr = np.zeros((6, GRID, GRID), dtype=np.uint8)
    for channel, geoms in enumerate(shapes):
        if geoms:
            arr[channel] = rasterize(
                [(g, 255) for g in geoms], out_shape=(GRID, GRID),
                transform=transform, fill=0, dtype="uint8")
    if holes:
        island = rasterize([(g, 1) for g in holes], out_shape=(GRID, GRID),
                           transform=transform, fill=0, dtype="uint8")
        arr[4][island > 0] = 0

    structure = arr[:5].max(axis=0) > 0
    if structure.any():
        dist = distance_transform_edt(~structure)
        arr[5] = np.minimum(dist, DIST_CLIP_M).astype(np.uint8)
    else:
        arr[5] = 255
    return arr


def build_config() -> dict:
    """Every constant the raster depends on — the contract's
    build_config_hash input, so a changed buffer width is a changed build."""
    return {"version": S_CORE_VERSION, "grid": GRID,
            "dist_clip_m": DIST_CLIP_M, "query_pad_m": QUERY_PAD_M,
            "channels": list(CHANNELS), "major_half": MAJOR_HALF,
            "minor_half": MINOR_HALF, "rail_half": RAIL_HALF,
            "waterway_half": WATERWAY_HALF,
            "hidden": ["tunnel=yes", "tunnel=building_passage",
                       "tunnel=culvert", "covered=yes"],
            "coastline": "sea filled on the right of natural=coastline "
                         "ways (OSM convention), window split into faces",
            "relation_water": "relation-assembled water rings from the "
                              "store: s_core_ring=outer fills, inner "
                              "carves islands"}


def write_npz(path, arr: np.ndarray) -> str:
    """Write the compressed payload atomically; return its sha256.

    np.savez_compressed stamps fixed zip timestamps, so the same array
    always produces the same bytes — the §15 determinism requirement
    holds at the file level, and the checksum can double as an identity.
    """
    import hashlib
    from pathlib import Path

    path = Path(path)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "wb") as handle:
        np.savez_compressed(handle, s_core=arr,
                            channels=np.array(CHANNELS))
    digest = hashlib.sha256(tmp.read_bytes()).hexdigest()
    tmp.replace(path)
    return digest


def channel_stats(arr: np.ndarray) -> dict:
    """Per-channel occupied fractions (the index rows the census reads)."""
    return {f"frac_{name}": round(float((arr[i] > 0).mean()), 6)
            for i, name in enumerate(CHANNELS[:5])}
