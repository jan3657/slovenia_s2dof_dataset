"""A local OSM store, so enrichment scales past a shared public API.

`osm_vectors.fetch_overpass` is correct and far too slow to be the only
option: Overpass answers about 3 crops a minute politely, which is a day for
2,000 crops and 40 years for a million. This module is the same evidence from
Geofabrik country extracts, indexed once and read locally.

The store is partitioned into 0.25-degree cells, one GeoParquet each, holding
only the ways the slot builders read (highway, railway, building, waterway,
natural=water, reservoir, vineyard, orchard). A crop window touches one or two
cells, so a lookup is a small parquet read rather than a scan.

`load_elements` returns the **Overpass element shape** - `{"tags": ...,
"geometry": [{"lon", "lat"}, ...]}` - so `osm_vectors.osm_slots` consumes it
unchanged and the pilot's Overpass measurements and the scale round's local
measurements are the same numbers by construction, not by inspection.
"""
from __future__ import annotations

import math
import os
from pathlib import Path

# A crop window is 1.28 km, about 0.0115 degrees of latitude. At 0.25 degrees
# a cell was 28 x 20 km - five hundred times the crop - so indexing "the cells
# the corpus touches" pulled in most of a country: 800,000 Slovenian ways
# before the file was half read. At 0.02 degrees a cell is roughly crop-sized,
# a crop touches at most four of them, and the store holds what the crops
# actually need.
CELL_DEG = 0.02
WANTED_KEYS = ("highway", "railway", "building", "waterway", "natural",
               "landuse")
WANTED_VALUES = {"natural": {"water"},
                 "landuse": {"reservoir", "vineyard", "orchard"}}
KEEP_TAGS = ("highway", "railway", "building", "waterway", "natural",
             "landuse", "water", "name", "bridge", "tunnel")

OSM_STORE = Path(os.environ.get(
    "OSM_STORE", "/ceph/hpc/data/s26t09-02-users/corpus/osm_store"))


def wanted(tags) -> bool:
    for key in WANTED_KEYS:
        value = tags.get(key)
        if value is None:
            continue
        allowed = WANTED_VALUES.get(key)
        if allowed is None or value in allowed:
            return True
    return False


def cell_of(lon: float, lat: float) -> tuple[int, int]:
    return (math.floor(lon / CELL_DEG), math.floor(lat / CELL_DEG))


def cells_spanned(west: float, south: float, east: float,
                  north: float) -> list[tuple[int, int]]:
    """Every cell an extent touches. A way is stored in all of them, because
    a long way belongs to every crop it crosses and not only to the one
    nearest its midpoint."""
    x0, y0 = cell_of(west, south)
    x1, y1 = cell_of(east, north)
    return [(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]


def cells_for(bbox_lonlat) -> list[tuple[int, int]]:
    west, south, east, north = bbox_lonlat
    x0, y0 = cell_of(west, south)
    x1, y1 = cell_of(east, north)
    return [(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]


def cell_path(store: Path, cell) -> Path:
    x, y = cell
    return store / f"x{x:+05d}" / f"y{y:+05d}.parquet"


def load_elements(bbox_lonlat, *, store: Path = None) -> list[dict]:
    """Every stored way whose geometry touches `bbox_lonlat`, in the Overpass
    element shape. Missing cells contribute nothing - an area the extract
    never covered is an absence of evidence, and `osm_slots` records it as
    zero measured road rather than as a fact about the ground."""
    import pandas as pd

    store = store or OSM_STORE
    west, south, east, north = bbox_lonlat
    out = []
    for cell in cells_for(bbox_lonlat):
        path = cell_path(store, cell)
        if not path.exists():
            continue
        frame = pd.read_parquet(path)
        if frame.empty:
            continue
        touching = frame[(frame.maxx >= west) & (frame.minx <= east)
                         & (frame.maxy >= south) & (frame.miny <= north)]
        for row in touching.itertuples():
            lons, lats = row.lons, row.lats
            out.append({
                "id": row.osm_id,
                "tags": {k: v for k, v in zip(row.tag_keys, row.tag_values)},
                "geometry": [{"lon": float(a), "lat": float(b)}
                             for a, b in zip(lons, lats)],
            })
    return out


def store_is_populated(store: Path = None) -> bool:
    store = store or OSM_STORE
    return store.exists() and any(store.glob("x*/y*.parquet"))
