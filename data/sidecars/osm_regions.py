"""Assign each crop to the most specific Geofabrik region containing its
centre.

"Most specific" is scored by polygon area (smallest wins), not by walking
the index's `parent` chain: real Geofabrik data (unlike the depth-nested
fixture in tests) often parents a subdivision directly to its continent —
e.g. every `us/<state>` feature has `parent: "north-america"`, not
`parent: "us"` — so a parent-chain depth count ties every US state with the
whole-country "us" region and can leave the correct, smaller state region
unpicked. Area-based scoring is robust to that flat/irregular parenting
because it only depends on each region's own geometry.
"""
from __future__ import annotations

import pandas as pd
from shapely.geometry import Point, shape
from shapely.prepared import prep


def assign_regions(crops: pd.DataFrame, index_geojson: dict) -> pd.DataFrame:
    feats = [f for f in index_geojson["features"]
             if f["properties"].get("urls", {}).get("pbf")]
    geoms = [(f["properties"], shape(f["geometry"])) for f in feats]
    regions = sorted(
        ((props, prep(geom), geom.area) for props, geom in geoms),
        key=lambda t: t[2])           # smallest area first -> first hit wins
    rows = []
    for c in crops.itertuples():
        pt = Point(c.lon, c.lat)
        hit = next((p for p, geom, _ in regions if geom.contains(pt)), None)
        rows.append({"crop_id": c.crop_id,
                     "region_id": hit["id"] if hit else "",
                     "pbf_url": hit["urls"]["pbf"] if hit else ""})
    return pd.DataFrame(rows)
