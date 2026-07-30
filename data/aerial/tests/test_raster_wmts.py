"""WMTS tile driver tests. Tile maths is asserted against known values; the
mosaic path uses a stub transport returning synthetic JPEG tiles.

    python -m pytest data/aerial/tests/test_raster_wmts.py -v
"""
from __future__ import annotations

import io
import math

import numpy as np
import pytest
from PIL import Image

from data.aerial.drivers.raster.wmts_tile import (
    WmtsTileRaster, tile_range_for_bbox, webmercator_ground_res, webmercator_tile_xy,
)
from data.aerial.types import NativeRequest, SourceTile

TEMPLATE = ("https://maps.wien.gv.at/basemap/bmaporthofoto30cm/{Style}/"
            "{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.jpeg")


class _TileTransport:
    name = "stub"

    def __init__(self):
        self.urls = []

    def get(self, href, *, byte_range=None, timeout=60.0):
        self.urls.append(href)
        buf = io.BytesIO()
        Image.fromarray(np.full((256, 256, 3), 128, np.uint8)).save(buf, format="JPEG")
        return buf.getvalue()

    def open_path(self, href):
        return href


def test_tile_xy_matches_the_known_vienna_z19_tile():
    """Same formula used for the 2026-07-29 Austria probe (design §5.7).
    Verified: (48.2082, 16.3738) @ z19 -> col 285990, row 181796."""
    x, y = webmercator_tile_xy(48.2082, 16.3738, 19)
    assert (x, y) == (285990, 181796)


def test_tile_xy_column_doubles_between_zoom_levels():
    x18, y18 = webmercator_tile_xy(48.2082, 16.3738, 18)
    x19, y19 = webmercator_tile_xy(48.2082, 16.3738, 19)
    assert x19 // 2 == x18 and y19 // 2 == y18


def test_ground_resolution_at_z19_vienna_is_about_20cm():
    res = webmercator_ground_res(48.2082, 19)
    assert 0.198 < res < 0.201


def test_ground_resolution_halves_per_zoom_level():
    a = webmercator_ground_res(48.0, 18)
    b = webmercator_ground_res(48.0, 19)
    assert math.isclose(a / b, 2.0, rel_tol=1e-9)


def test_tile_range_covers_the_requested_bbox():
    # A ~500 m box in Web Mercator near Vienna at z19.
    bbox = (1822000.0, 6141000.0, 1822500.0, 6141500.0)
    x0, y0, x1, y1 = tile_range_for_bbox(bbox, 19)
    assert x1 >= x0 and y1 >= y0
    assert (x1 - x0 + 1) * (y1 - y0 + 1) >= 4


def test_read_native_mosaics_tiles_into_one_array():
    tile = SourceTile(source_id="at_basemap", product_id="bmaporthofoto30cm",
                      tile_id="z19", bbox=(1822000.0, 6141000.0, 1822256.0, 6141256.0),
                      tile_crs="EPSG:3857", native_gsd_m=0.29, acquired_start=None,
                      acquired_end=None, acquired_precision="range", href=TEMPLATE)
    req = NativeRequest(tile=tile, bbox_native=(1822000.0, 6141000.0, 1822256.0, 6141256.0),
                        delivered_gsd_m=0.2986, level=19)
    read = WmtsTileRaster(template=TEMPLATE, level=19).read_native(req, transport=_TileTransport())
    assert read.pixels.ndim == 3 and read.pixels.shape[2] == 3
    assert np.all(read.pixels[read.valid] == 128)


def test_read_native_flags_the_route_as_rendered():
    tile = SourceTile(source_id="at_basemap", product_id="bmaporthofoto30cm",
                      tile_id="z19", bbox=(1822000.0, 6141000.0, 1822256.0, 6141256.0),
                      tile_crs="EPSG:3857", native_gsd_m=0.29, acquired_start=None,
                      acquired_end=None, acquired_precision="range", href=TEMPLATE)
    req = NativeRequest(tile=tile, bbox_native=(1822000.0, 6141000.0, 1822256.0, 6141256.0),
                        delivered_gsd_m=0.2986, level=19)
    read = WmtsTileRaster(template=TEMPLATE, level=19).read_native(req, transport=_TileTransport())
    assert read.provenance.route_rendered is True
    assert read.provenance.level == 19


def test_read_native_substitutes_every_template_placeholder():
    tile = SourceTile(source_id="at_basemap", product_id="bmaporthofoto30cm",
                      tile_id="z19", bbox=(1822000.0, 6141000.0, 1822256.0, 6141256.0),
                      tile_crs="EPSG:3857", native_gsd_m=0.29, acquired_start=None,
                      acquired_end=None, acquired_precision="range", href=TEMPLATE)
    req = NativeRequest(tile=tile, bbox_native=(1822000.0, 6141000.0, 1822256.0, 6141256.0),
                        delivered_gsd_m=0.2986, level=19)
    t = _TileTransport()
    WmtsTileRaster(template=TEMPLATE, level=19).read_native(req, transport=t)
    assert t.urls, "no tiles requested"
    for url in t.urls:
        assert "{" not in url, f"unsubstituted placeholder in {url}"
        assert "/19/" in url


# --- Fix round 1 additions (review findings) -------------------------------
#
# All expected values below are derived by hand from the tile_range_for_bbox
# arithmetic (xmin,ymin,xmax,ymax) -> (x0,y0,x1,y1) with
# EARTH_CIRCUMFERENCE = 2*pi*6378137.0 = 40075016.68557849,
# ORIGIN = EARTH_CIRCUMFERENCE / 2 = 20037508.342789244,
# span(z) = EARTH_CIRCUMFERENCE / 2**z,
# x0 = floor((xmin+ORIGIN)/span), x1 = floor((xmax+ORIGIN)/span),
# y0 = floor((ORIGIN-ymax)/span), y1 = floor((ORIGIN-ymin)/span).
# They were computed with an independent calculator script, never by calling
# the driver and recording what it produced.

_MOSAIC_BBOX = (1822000.0, 6141000.0, 1822256.0, 6141256.0)
# span(19) = 40075016.68557849 / 2**19 = 76.43702828517625
# x0 = floor((1822000.0+20037508.342789244)/76.43702828517625) = floor(285980.6148...) = 285980
# x1 = floor((1822256.0+20037508.342789244)/76.43702828517625) = floor(285983.9639...) = 285983
# y0 = floor((20037508.342789244-6141256.0)/76.43702828517625) = floor(181800.0078...) = 181800
# y1 = floor((20037508.342789244-6141000.0)/76.43702828517625) = floor(181803.3570...) = 181803
_MOSAIC_X0, _MOSAIC_X1 = 285980, 285983
_MOSAIC_Y0, _MOSAIC_Y1 = 181800, 181803


def _mosaic_req():
    tile = SourceTile(source_id="at_basemap", product_id="bmaporthofoto30cm",
                      tile_id="z19", bbox=_MOSAIC_BBOX, tile_crs="EPSG:3857",
                      native_gsd_m=0.29, acquired_start=None, acquired_end=None,
                      acquired_precision="range", href=TEMPLATE)
    return NativeRequest(tile=tile, bbox_native=_MOSAIC_BBOX,
                          delivered_gsd_m=0.2986, level=19)


class _DistinctTileTransport:
    """Stub whose tiles encode their own absolute (col=x, row=y) tile index
    into pixel content (R=x%256, G=y%256), so a transposed or off-by-one
    mosaic produces detectably wrong content instead of passing by accident
    (every tile in _TileTransport above is identical, which can't catch
    that class of bug)."""
    name = "stub"

    def __init__(self):
        self.urls = []

    def get(self, href, *, byte_range=None, timeout=60.0):
        self.urls.append(href)
        path = href.rsplit(".jpeg", 1)[0]
        parts = path.split("/")
        col, row = int(parts[-1]), int(parts[-2])  # {TileRow}/{TileCol}.jpeg
        px = np.zeros((256, 256, 3), np.uint8)
        px[..., 0] = col % 256
        px[..., 1] = row % 256
        buf = io.BytesIO()
        # PNG (lossless) so the encoded identity round-trips exactly.
        Image.fromarray(px).save(buf, format="PNG")
        return buf.getvalue()

    def open_path(self, href):
        return href


def test_native_window_is_pixel_geometry_matching_the_pixel_array():
    """native_window must match sibling drivers' (col_off, row_off, width_px,
    height_px) contract in pixel units, not tile-grid indices/counts, so a
    generic consumer can recover the array shape from it."""
    read = WmtsTileRaster(template=TEMPLATE, level=19).read_native(
        _mosaic_req(), transport=_TileTransport())
    col_off, row_off, width_px, height_px = read.provenance.native_window
    # Hand-derived: cols = 285983-285980+1 = 4, rows = 181803-181800+1 = 4,
    # tile_size = 256 -> width_px = 4*256 = 1024, height_px = 4*256 = 1024,
    # col_off = 285980*256 = 73210880, row_off = 181800*256 = 46540800.
    assert (col_off, row_off, width_px, height_px) == (73210880, 46540800, 1024, 1024)
    assert (width_px, height_px) == read.pixels.shape[1::-1]  # (W, H)


def test_licence_ref_defaults_to_the_not_recorded_empty_string():
    read = WmtsTileRaster(template=TEMPLATE, level=19).read_native(
        _mosaic_req(), transport=_TileTransport())
    assert read.provenance.licence_ref == ""


def test_licence_ref_is_plumbed_through_when_supplied():
    read = WmtsTileRaster(template=TEMPLATE, level=19,
                          licence_ref="cc-by-4.0-basemap-at-2024").read_native(
        _mosaic_req(), transport=_TileTransport())
    assert read.provenance.licence_ref == "cc-by-4.0-basemap-at-2024"


def test_tile_range_for_bbox_matches_the_hand_derived_exact_tile_indices():
    x0, y0, x1, y1 = tile_range_for_bbox(_MOSAIC_BBOX, 19)
    assert (x0, y0, x1, y1) == (_MOSAIC_X0, _MOSAIC_Y0, _MOSAIC_X1, _MOSAIC_Y1)


def test_tile_range_over_fetches_by_one_tile_when_bbox_edges_are_grid_aligned():
    """Known property, not a bug (see comment in tile_range_for_bbox): a bbox
    whose edges land exactly on tile grid lines resolves the far edge to the
    *next* tile index, so a bbox that is conceptually exactly one tile
    wide/tall returns a 2x2 range. This errs toward over-fetch, never data
    loss, and is pinned here so it stays a known, intentional property.

    Constructed by hand for z=10, tile (x=500, y=500):
    span(10) = 40075016.68557849 / 2**10 = 39135.75848201024
    xmin = 500*span - ORIGIN = -469629.10178412125
    xmax = 501*span - ORIGIN = -430493.3433021121
    ymax = ORIGIN - 500*span = 469629.10178412125
    ymin = ORIGIN - 501*span = 430493.3433021121
    """
    bbox = (-469629.10178412125, 430493.3433021121, -430493.3433021121, 469629.10178412125)
    x0, y0, x1, y1 = tile_range_for_bbox(bbox, 10)
    assert (x0, y0, x1, y1) == (500, 500, 501, 501)


def test_read_native_places_each_tile_at_its_hand_derived_mosaic_offset():
    """Regression guard for a shifted/transposed mosaic: each tile's encoded
    (col, row) identity must land at the pixel block that its position in
    the hand-derived tile range implies."""
    read = WmtsTileRaster(template=TEMPLATE, level=19).read_native(
        _mosaic_req(), transport=_DistinctTileTransport())
    cols = _MOSAIC_X1 - _MOSAIC_X0 + 1
    rows = _MOSAIC_Y1 - _MOSAIC_Y0 + 1
    assert read.pixels.shape == (rows * 256, cols * 256, 3)
    for j in range(rows):
        for i in range(cols):
            block = read.pixels[j * 256:(j + 1) * 256, i * 256:(i + 1) * 256]
            expected_col = (_MOSAIC_X0 + i) % 256
            expected_row = (_MOSAIC_Y0 + j) % 256
            assert np.all(block[..., 0] == expected_col), (
                f"tile at mosaic position (col={i}, row={j}) has wrong R "
                f"(expected col-index {expected_col})")
            assert np.all(block[..., 1] == expected_row), (
                f"tile at mosaic position (col={i}, row={j}) has wrong G "
                f"(expected row-index {expected_row})")


# --- Wave A, Task 11: non-Mercator tile matrix sets ---------------------------

from data.aerial.drivers.raster.wmts_tile import (  # noqa: E402
    EARTH_CIRCUMFERENCE, ORIGIN, OGC_PIXEL_SIZE_M, TileMatrix,
    matrix_from_scale_denominator, tile_range_for_matrix,
)

# The EPSG:28992 (Amersfoort / RD New) matrix PDOK publishes, read from the
# live capabilities on 2026-07-30: every level shares TopLeftCorner
# "-285401.92 903401.92" and 256x256 tiles; level 13's scaleDenominator is
# 1500.0.
RD_LEVEL_13 = matrix_from_scale_denominator(
    "EPSG:28992", -285401.92, 903401.92, 1500.0)


def test_ogc_pixel_size_turns_a_scale_denominator_into_metres_per_pixel():
    """OGC 07-057r7 fixes the standardised rendering pixel at 0.28 mm, which
    is the only reason 1500.0 means 0.42 m/px. Hard-coding 0.42 would hide
    that; deriving it means the other 19 levels come out right too."""
    assert OGC_PIXEL_SIZE_M == 0.00028
    assert RD_LEVEL_13.resolution == pytest.approx(0.42)
    assert RD_LEVEL_13.crs == "EPSG:28992"
    assert RD_LEVEL_13.tile_size == 256
    assert matrix_from_scale_denominator(
        "EPSG:28992", -285401.92, 903401.92, 750.0).resolution == pytest.approx(0.21)


def test_tile_range_for_matrix_reproduces_the_web_mercator_path_exactly():
    """The generalisation must not change basemap.at's behaviour. Web
    Mercator is just the matrix with origin (-ORIGIN, +ORIGIN) and
    resolution span/tile_size, so both paths must agree everywhere."""
    for z in (10, 15, 17, 19, 20):
        span = EARTH_CIRCUMFERENCE / 2 ** z
        merc = TileMatrix(crs="EPSG:3857", origin_x=-ORIGIN, origin_y=ORIGIN,
                          resolution=span / 256, tile_size=256)
        for bbox in ((1_800_000.0, 6_100_000.0, 1_800_500.0, 6_100_500.0),
                     (-100.0, -100.0, 100.0, 100.0),
                     (1_820_000.0, 6_140_000.0, 1_821_000.0, 6_141_000.0)):
            assert tile_range_for_matrix(bbox, merc) == tile_range_for_bbox(bbox, z)


def test_tile_range_for_matrix_indexes_the_rd_grid_from_its_own_origin():
    """Amsterdam, RD (122096.8, 486744.9), level 13. Hand-computed from the
    published origin: col = floor((x + 285401.92) / (256*0.42)) = 3789,
    row = floor((903401.92 - y) / (256*0.42)) = 3875 - the indices that
    returned a real 16,067-byte JPEG from the live service."""
    x, y = 122096.8, 486744.9
    x0, y0, x1, y1 = tile_range_for_matrix((x, y, x + 1.0, y + 1.0), RD_LEVEL_13)
    assert (x0, y0) == (3789, 3875)
    assert (x1, y1) == (3789, 3875)


def test_a_matrix_read_stamps_the_matrix_crs_not_web_mercator():
    """The bug this prevents: an EPSG:28992 route whose every Provenance
    says EPSG:3857, which would silently corrupt every downstream re-fetch
    and every crop footprint."""
    import numpy as np
    from data.aerial.types import SourceTile
    from data.aerial.drivers.raster.wmts_tile import WmtsTileRaster
    from data.aerial.types import NativeRequest
    import io
    from PIL import Image

    class T:
        def get(self, href, *, byte_range=None, timeout=60.0):
            buf = io.BytesIO()
            Image.fromarray(np.full((256, 256, 3), 90, np.uint8)).save(buf, format="JPEG")
            return buf.getvalue()

    span = RD_LEVEL_13.tile_size * RD_LEVEL_13.resolution
    xmin = -285401.92 + 3789 * span
    ymax = 903401.92 - 3875 * span
    tile = SourceTile(source_id="nl_pdok", product_id="ortho25", tile_id="t",
                      bbox=(xmin, ymax - span, xmin + span, ymax), tile_crs="EPSG:28992",
                      native_gsd_m=0.25, acquired_start=None, acquired_end=None,
                      acquired_precision="year", href="https://example.invalid/x")
    reader = WmtsTileRaster(
        template=("https://example.invalid/{TileMatrixSet}/{TileMatrix}/"
                  "{TileCol}/{TileRow}.jpeg"),
        level=13, tms="EPSG:28992", matrix=RD_LEVEL_13, band_order=("R", "G", "B"))
    read = reader.read_native(
        NativeRequest(tile=tile, bbox_native=tile.bbox, delivered_gsd_m=0.42, level=None),
        transport=T())
    assert read.provenance.crs == "EPSG:28992"
    assert read.provenance.transform[0] == pytest.approx(0.42)
    assert read.provenance.transform[2] == pytest.approx(xmin)
    assert read.provenance.transform[5] == pytest.approx(ymax)


def test_a_matrix_read_refuses_a_level_that_is_not_the_matrixs_level():
    """`req.level` overrides `self.level` on the Mercator path, where every
    level is derivable. With an explicit matrix that would fetch level N's
    tiles and georeference them with level M's resolution. Refuse it."""
    from data.aerial.drivers.raster.wmts_tile import WmtsTileRaster
    from data.aerial.types import NativeRequest, SourceTile
    tile = SourceTile(source_id="nl_pdok", product_id="ortho25", tile_id="t",
                      bbox=(0.0, 0.0, 1.0, 1.0), tile_crs="EPSG:28992", native_gsd_m=0.25,
                      acquired_start=None, acquired_end=None, acquired_precision="year",
                      href="https://example.invalid/x")
    reader = WmtsTileRaster(template="https://example.invalid/{TileMatrix}.jpeg",
                            level=13, tms="EPSG:28992", matrix=RD_LEVEL_13)
    with pytest.raises(ValueError, match="matrix is pinned to level 13"):
        reader.read_native(
            NativeRequest(tile=tile, bbox_native=tile.bbox, delivered_gsd_m=0.42, level=14),
            transport=object())
