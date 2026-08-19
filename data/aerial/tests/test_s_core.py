"""s_core_v3.0 rasterizer: geometry lands on exact pixels, classes land in
their channels, and nothing but OSM geometry is consulted (spec §6, §15).

The synthetic crop is a real export footprint (EPSG:3794, 1024 m square)
and elements are built by inverse-projecting metric coordinates, so every
assertion about pixel indices is an assertion about the affine convention
— the §15 "within 0.5 HR pixel" guarantee is enforced here, by
construction, not estimated later.
"""
from __future__ import annotations

import numpy as np
import pytest
from pyproj import Transformer

from data.aerial.corpus.s_core import (
    CHANNELS, GRID, S_CORE_VERSION, channel_stats, query_bbox, rasterize_crop,
)

CRS = "EPSG:3794"
WEST, SOUTH = 380928.0, 121856.0
EAST, NORTH = WEST + 1024.0, SOUTH + 1024.0

_TO_WGS84 = Transformer.from_crs(CRS, "EPSG:4326", always_xy=True)


class Row:
    crs = CRS
    bbox_west, bbox_south, bbox_east, bbox_north = WEST, SOUTH, EAST, NORTH


def element(tags, coords_m, close=False):
    """An Overpass-shaped element from metric (dx, dy) offsets into the crop."""
    pts = [(WEST + dx, SOUTH + dy) for dx, dy in coords_m]
    if close and pts[0] != pts[-1]:
        pts.append(pts[0])
    lons, lats = _TO_WGS84.transform([p[0] for p in pts], [p[1] for p in pts])
    return {"id": 1, "tags": tags,
            "geometry": [{"lon": lo, "lat": la} for lo, la in zip(lons, lats)]}


def rows_for(y_lo: float, y_hi: float) -> slice:
    """Raster rows whose 1 m pixels lie inside metric y-range [y_lo, y_hi]."""
    return slice(int(1024 - y_hi), int(1024 - y_lo))


def test_channel_names_and_shape():
    arr = rasterize_crop(Row(), [])
    assert arr.shape == (6, GRID, GRID)
    assert arr.dtype == np.uint8
    assert CHANNELS == ("buildings", "roads_major", "roads_minor",
                       "railways", "water", "structure_distance")
    assert S_CORE_VERSION == "s_core_v3.0"


def test_building_square_exact_pixels():
    el = element({"building": "house"},
                 [(10, 10), (20, 10), (20, 20), (10, 20)], close=True)
    arr = rasterize_crop(Row(), [el])
    block = arr[0][rows_for(10, 20), 10:20]
    assert (block == 255).all()
    assert arr[0].sum() == block.size * 255      # nothing outside the block
    for ch in (1, 2, 3, 4):
        assert arr[ch].sum() == 0


def test_building_no_is_not_a_building():
    el = element({"building": "no"},
                 [(10, 10), (20, 10), (20, 20), (10, 20)], close=True)
    assert rasterize_crop(Row(), [el])[0].sum() == 0


def test_primary_road_is_major_and_class_buffered():
    el = element({"highway": "primary"}, [(-50, 512), (1074, 512)])
    arr = rasterize_crop(Row(), [el])
    cols = arr[1][:, 500]
    width = int((cols == 255).sum())
    assert 13 <= width <= 15                      # half-width 7 m
    assert arr[1][rows_for(506, 518), :].all()    # corridor rows solid
    assert arr[2].sum() == 0


def test_residential_road_is_minor():
    el = element({"highway": "residential"}, [(-50, 512), (1074, 512)])
    arr = rasterize_crop(Row(), [el])
    width = int((arr[2][:, 500] == 255).sum())
    assert 7 <= width <= 9                        # half-width 4 m
    assert arr[1].sum() == 0


def test_unknown_highway_class_is_skipped():
    el = element({"highway": "proposed"}, [(-50, 512), (1074, 512)])
    arr = rasterize_crop(Row(), [el])
    assert arr[1].sum() == 0 and arr[2].sum() == 0


def test_tunnel_and_covered_are_invisible():
    for tags in ({"highway": "motorway", "tunnel": "yes"},
                 {"highway": "residential", "covered": "yes"},
                 {"railway": "rail", "tunnel": "yes"},
                 {"waterway": "stream", "tunnel": "culvert"}):
        arr = rasterize_crop(Row(), [element(tags, [(-50, 512), (1074, 512)])])
        assert arr[:5].sum() == 0, tags


def test_railway_channel():
    el = element({"railway": "rail"}, [(-50, 512), (1074, 512)])
    arr = rasterize_crop(Row(), [el])
    width = int((arr[3][:, 500] == 255).sum())
    assert 6 <= width <= 8                        # half-width 3.5 m
    assert arr[1].sum() == 0 and arr[2].sum() == 0


def test_water_polygon_filled_and_stream_buffered():
    lake = element({"natural": "water"},
                   [(100, 100), (200, 100), (200, 200), (100, 200)],
                   close=True)
    stream = element({"waterway": "stream"}, [(-50, 900), (1074, 900)])
    arr = rasterize_crop(Row(), [lake, stream])
    assert (arr[4][rows_for(100, 200), 100:200] == 255).all()
    width = int((arr[4][:, 500] == 255).sum())
    assert 2 <= width <= 4                        # half-width 1.5 m
    assert arr[0].sum() == 0


def test_reservoir_polygon_is_water():
    el = element({"landuse": "reservoir"},
                 [(100, 100), (200, 100), (200, 200), (100, 200)], close=True)
    arr = rasterize_crop(Row(), [el])
    assert (arr[4][rows_for(100, 200), 100:200] == 255).all()


def test_vineyard_is_not_structure():
    el = element({"landuse": "vineyard"},
                 [(100, 100), (300, 100), (300, 300), (100, 300)], close=True)
    arr = rasterize_crop(Row(), [el])
    assert arr[:5].sum() == 0


def test_closed_residential_loop_is_a_ring_not_a_disk():
    el = element({"highway": "residential"},
                 [(300, 300), (700, 300), (700, 700), (300, 700)], close=True)
    arr = rasterize_crop(Row(), [el])
    assert arr[2][724, 500] == 255                # on the ring (y ~ 300 edge)
    assert arr[2][324, 500] == 255                # on the ring (y ~ 700 edge)
    assert arr[2][512, 512] == 0                  # interior stays empty


def test_pedestrian_area_is_filled():
    el = element({"highway": "pedestrian", "area": "yes"},
                 [(400, 400), (600, 400), (600, 600), (400, 600)], close=True)
    arr = rasterize_crop(Row(), [el])
    assert arr[2][rows_for(450, 550), 450:550].all()


def test_distance_transform_clipped():
    el = element({"building": "yes"},
                 [(510, 510), (514, 510), (514, 514), (510, 514)], close=True)
    arr = rasterize_crop(Row(), [el])
    assert arr[5][rows_for(510, 514), 510:514].max() == 0
    # 100 px straight down the column from the block's edge -> distance 100
    assert abs(int(arr[5][rows_for(614, 615), 512][0]) - 100) <= 1
    assert arr[5][0, 0] == 255                    # far corner clips at 255


def test_distance_is_255_when_empty():
    arr = rasterize_crop(Row(), [])
    assert (arr[5] == 255).all()
    assert arr[:5].sum() == 0


def test_determinism():
    els = [element({"building": "yes"},
                   [(10, 10), (20, 10), (20, 20), (10, 20)], close=True),
           element({"highway": "primary"}, [(-50, 512), (1074, 512)])]
    a = rasterize_crop(Row(), els)
    b = rasterize_crop(Row(), els)
    assert a.tobytes() == b.tobytes()


def test_query_bbox_padded():
    west, south, east, north = query_bbox(Row())
    lon_w, lat_s = _TO_WGS84.transform(WEST, SOUTH)
    lon_e, lat_n = _TO_WGS84.transform(EAST, NORTH)
    assert west < lon_w and south < lat_s
    assert east > lon_e and north > lat_n
    # the pad is metres, so in degrees it is small but real
    assert (lat_s - south) * 111_000 == pytest.approx(32.0, rel=0.3)


def test_channel_stats_fractions():
    el = element({"building": "yes"},
                 [(0, 0), (512, 0), (512, 1024), (0, 1024)], close=True)
    stats = channel_stats(rasterize_crop(Row(), [el]))
    assert stats["frac_buildings"] == pytest.approx(0.5, abs=0.01)
    assert stats["frac_water"] == 0.0


def test_write_npz_roundtrip_and_determinism(tmp_path):
    from data.aerial.corpus.s_core import write_npz

    el = element({"building": "yes"},
                 [(10, 10), (20, 10), (20, 20), (10, 20)], close=True)
    arr = rasterize_crop(Row(), [el])
    sha_a = write_npz(tmp_path / "a.npz", arr)
    sha_b = write_npz(tmp_path / "b.npz", arr)
    assert sha_a == sha_b                        # byte-identical payloads
    loaded = np.load(tmp_path / "a.npz")
    assert (loaded["s_core"] == arr).all()
    assert list(loaded["channels"]) == list(CHANNELS)
    assert not list(tmp_path.glob("*.tmp"))      # tmp renamed away


def test_coastline_fills_sea_side():
    # coastline runs south->north at x=300; OSM puts water on the RIGHT of
    # the direction of travel -> the eastern side of this crop is sea
    el = element({"natural": "coastline"}, [(300, -50), (300, 1074)])
    arr = rasterize_crop(Row(), [el])
    assert (arr[4][:, 320:] == 255).all()
    assert (arr[4][:, :280] == 0).all()
    assert arr[:4].sum() == 0                     # sea is water, not structure


def test_coastline_reversed_direction_flips_sea():
    el = element({"natural": "coastline"}, [(300, 1074), (300, -50)])
    arr = rasterize_crop(Row(), [el])
    assert (arr[4][:, :280] == 255).all()
    assert (arr[4][:, 320:] == 0).all()


def test_island_ring_is_land_in_sea():
    # a counter-clockwise closed coastline is an island: land inside,
    # open sea everywhere outside
    el = element({"natural": "coastline"},
                 [(400, 400), (600, 400), (600, 600), (400, 600)], close=True)
    arr = rasterize_crop(Row(), [el])
    assert arr[4][512, 512] == 0
    assert arr[4][100, 100] == 255
    assert arr[4][900, 900] == 255


def test_offshore_crop_with_distant_coastline_fills_fully():
    # the coastline lies west of the crop entirely; the crop is on its
    # right (sea) side, so the whole window is water
    el = element({"natural": "coastline"}, [(-200, -50), (-200, 1074)])
    arr = rasterize_crop(Row(), [el])
    assert (arr[4] == 255).all()


def test_water_polygon_and_coastline_compose():
    lake = element({"natural": "water"},
                   [(100, 100), (200, 100), (200, 200), (100, 200)],
                   close=True)
    coast = element({"natural": "coastline"}, [(800, -50), (800, 1074)])
    arr = rasterize_crop(Row(), [lake, coast])
    assert (arr[4][rows_for(100, 200), 100:200] == 255).all()
    assert (arr[4][:, 820:] == 255).all()


def test_relation_water_outer_ring_fills():
    el = element({"natural": "water", "s_core_ring": "outer"},
                 [(200, 200), (600, 200), (600, 600), (200, 600)], close=True)
    arr = rasterize_crop(Row(), [el])
    assert (arr[4][rows_for(250, 550), 250:550] == 255).all()


def test_relation_water_inner_ring_carves_island():
    outer = element({"natural": "water", "s_core_ring": "outer"},
                    [(200, 200), (600, 200), (600, 600), (200, 600)],
                    close=True)
    inner = element({"s_core_ring": "inner"},
                    [(350, 350), (450, 350), (450, 450), (350, 450)],
                    close=True)
    arr = rasterize_crop(Row(), [outer, inner])
    assert (arr[4][rows_for(360, 440), 360:440] == 0).all()   # the island
    assert arr[4][rows_for(210, 211), 400][0] == 255          # still water
    # the island is land, so distance grows away from the water's edge
    assert arr[5][rows_for(399, 401), 400][0] > 0


def test_inner_ring_alone_is_nothing():
    inner = element({"s_core_ring": "inner"},
                    [(350, 350), (450, 350), (450, 450), (350, 450)],
                    close=True)
    arr = rasterize_crop(Row(), [inner])
    assert arr[:5].sum() == 0
