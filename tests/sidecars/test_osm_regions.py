import pandas as pd

from data.sidecars.osm_regions import assign_regions


def _index():
    # europe covers lon 0..30, lat 40..60; slovenia (child) covers 13..17/45..47
    def poly(w, s, e, n):
        return {"type": "MultiPolygon",
                "coordinates": [[[[w, s], [e, s], [e, n], [w, n], [w, s]]]]}
    return {"features": [
        {"properties": {"id": "europe",
                        "urls": {"pbf": "https://x/europe.pbf"}},
         "geometry": poly(0, 40, 30, 60)},
        {"properties": {"id": "slovenia", "parent": "europe",
                        "urls": {"pbf": "https://x/slovenia.pbf"}},
         "geometry": poly(13, 45, 17, 47)},
    ]}


def _crops():
    return pd.DataFrame({
        "crop_id": ["in_child", "in_parent_only", "nowhere"],
        "lon": [14.5, 5.0, -100.0],
        "lat": [46.0, 50.0, 40.0],
    })


def test_deepest_region_wins():
    out = assign_regions(_crops(), _index())
    got = dict(zip(out.crop_id, out.region_id))
    assert got["in_child"] == "slovenia"
    assert got["in_parent_only"] == "europe"
    assert got["nowhere"] == ""


def test_pbf_url_carried():
    out = assign_regions(_crops(), _index())
    row = out[out.crop_id == "in_child"].iloc[0]
    assert row.pbf_url == "https://x/slovenia.pbf"
