"""`tile_index`: rasters addressed by a filename computed from a grid.

Seven of the shortlist sources publish no index at all - no STAC, no WFS, no
listable prefix. What they have is a regular grid and a filename convention,
both stated by the publisher:

    AT BEV     DOP_CRS3035RES50000mN2700000E4450000_20220128.tif   EPSG:3035, 50 km
    DE Bayern  32667_5404.tif                                      EPSG:25832, 1 km
    DE RLP     dop20rgb_32_292_5548_2_rp_2025.jp2                  EPSG:25832, 1 km

So discovery here is arithmetic, not a network call. That is the point: it
costs nothing, and it is the only route into these sources.

The rule these tests defend is that the grid is DECLARED, never inferred. A
template that silently produced a plausible-but-wrong filename would surface as
a 404 storm that looks exactly like an unreachable host.
"""
from __future__ import annotations

import pytest

from data.aerial.drivers.discovery.tile_index import TileIndexDiscovery


def _bev(**kw):
    """AT BEV DOP: EPSG:3035, 50 km tiles, origin at the CRS origin."""
    base = dict(
        endpoint="https://data.bev.gv.at/download/DOP/20220128",
        source_id="at_bev", product_id="dop_rgb",
        grid={"crs": "EPSG:3035", "origin_e": 0, "origin_n": 0,
              "tile_w_m": 50000, "tile_h_m": 50000},
        template="DOP_CRS3035RES50000mN{n}E{e}_20220128.tif",
        native_gsd_m=0.2)
    base.update(kw)
    return TileIndexDiscovery(**base)


def test_tile_origin_is_snapped_down_to_the_grid():
    """A point inside a tile must name that tile, not the nearest corner."""
    d = _bev()
    tiles = d.tiles_for_bounds_native((4460000, 2710000, 4461000, 2711000))
    assert len(tiles) == 1
    assert tiles[0].href.endswith("DOP_CRS3035RES50000mN2700000E4450000_20220128.tif")


def test_exact_published_filename_is_reproduced():
    """Reproduces a filename the host itself publishes - the whole contract."""
    d = _bev()
    tiles = d.tiles_for_bounds_native((4450000, 2700000, 4450001, 2700001))
    assert tiles[0].href == (
        "https://data.bev.gv.at/download/DOP/20220128/"
        "DOP_CRS3035RES50000mN2700000E4450000_20220128.tif")


def test_bounds_spanning_a_seam_return_every_covering_tile():
    d = _bev()
    tiles = d.tiles_for_bounds_native((4449000, 2699000, 4451000, 2701000))
    assert len(tiles) == 4
    corners = {(t.bbox[0], t.bbox[1]) for t in tiles}
    assert corners == {(4400000, 2650000), (4450000, 2650000),
                       (4400000, 2700000), (4450000, 2700000)}


def test_kilometre_template_fields():
    """Bayern names tiles in kilometres with a zone prefix, not in metres."""
    d = TileIndexDiscovery(
        endpoint="https://download1.bayernwolke.de/a/dop20/data",
        source_id="de_bayern", product_id="dop20",
        grid={"crs": "EPSG:25832", "origin_e": 0, "origin_n": 0,
              "tile_w_m": 1000, "tile_h_m": 1000},
        template="{zone}{e_km}_{n_km}.tif",
        template_vars={"zone": "32"}, native_gsd_m=0.2)
    tiles = d.tiles_for_bounds_native((667500, 5404500, 667600, 5404600))
    assert tiles[0].href.endswith("/32667_5404.tif")


def test_tile_bbox_is_the_grid_cell_not_the_query():
    d = _bev()
    t = d.tiles_for_bounds_native((4460000, 2710000, 4461000, 2711000))[0]
    assert t.bbox == (4450000, 2700000, 4500000, 2750000)
    assert t.tile_crs == "EPSG:3035"


def test_declared_gsd_is_carried_not_guessed():
    t = _bev().tiles_for_bounds_native((4460000, 2710000, 4460001, 2710001))[0]
    assert t.native_gsd_m == 0.2


def test_no_acquisition_date_is_invented():
    """A computed filename carries no acquisition metadata. Absence is
    recorded, never filled in (design §9) - and it is spelled `range`, the
    same way `s3_prefix_listing` spells it, because the precision enum has no
    'none' and inventing one here would fork the vocabulary."""
    t = _bev().tiles_for_bounds_native((4460000, 2710000, 4460001, 2710001))[0]
    assert t.acquired_start is None and t.acquired_end is None
    assert t.acquired_precision == "range"


def test_unknown_template_field_is_refused_loudly():
    """A typo'd field must not render as an empty string - that produces a
    plausible URL that 404s, which reads as an unreachable host."""
    d = _bev(template="DOP_{nope}.tif")
    with pytest.raises(KeyError, match="nope"):
        d.tiles_for_bounds_native((4460000, 2710000, 4460001, 2710001))


def test_grid_must_declare_a_positive_tile_size():
    with pytest.raises(ValueError, match="tile_w_m"):
        TileIndexDiscovery(
            endpoint="https://x", source_id="s", product_id="p",
            grid={"crs": "EPSG:3035", "origin_e": 0, "origin_n": 0,
                  "tile_w_m": 0, "tile_h_m": 50000},
            template="{e}.tif")


def test_a_huge_query_is_refused_rather_than_expanded():
    """A bounds/tile-size mismatch would otherwise enumerate millions of
    tiles and look like a hang."""
    d = _bev(grid={"crs": "EPSG:3035", "origin_e": 0, "origin_n": 0,
                   "tile_w_m": 10, "tile_h_m": 10})
    with pytest.raises(ValueError, match="too many tiles"):
        d.tiles_for_bounds_native((4450000, 2700000, 4500000, 2750000))
