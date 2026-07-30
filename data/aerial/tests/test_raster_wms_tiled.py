"""Tiled WMS GetMap: a crop bigger than the service will render in one request.

    python -m pytest data/aerial/tests/test_raster_wms_tiled.py -v

MEASURED CEILINGS (2026-07-30, live)

  es_pnoa / OI.OrthoimageCoverage  https://www.ign.es/wms-inspire/pnoa-ma
      GetCapabilities declares <MaxWidth>4096</MaxWidth><MaxHeight>4096</MaxHeight>.
      Confirmed: 4096x4096 -> HTTP 200, image/tiff, 50,364,884 bytes.
                 4097x4097 -> HTTP 200, text/xml, ServiceExceptionReport
                 "msWMSLoadGetMapParams(): WMS server error. Image size out of
                  range, WIDTH and HEIGHT must be between 1 and 4096 pixels."
      A HARD PER-AXIS CAP.

  it_fvg / trueorto_FVG_1720  https://irdat-ortofoto.regione.fvg.it/geoserver/ortofoto/ows
      GetCapabilities declares NO MaxWidth/MaxHeight at all. The real ceiling
      is GeoServer's render-memory budget:
                 4096x4096 -> HTTP 200, image/geotiff, 50,336,124 bytes
                 4729x4729 -> HTTP 200, image/geotiff, 67,095,439 bytes
                 4730x4730 -> ServiceException code="MaxMemoryExceeded",
                     "Rendering request would use 65545KB, whilst the maximum
                      memory allowed is 65536KB"
                 5120x5120 -> "would use 76800KB" (the live blocker)
                 8192x2048 -> HTTP 200, image/geotiff, 50,334,076 bytes
      So it is a TOTAL-PIXEL budget (65536 KB / 3 bytes per pixel =
      22,369,621 px), not a per-axis cap: 8192 on one axis is fine. 4096 is
      declared as this route's per-axis limit because 4096x4096 = 49,152 KB
      sits comfortably inside the budget and was measured to work.

WHY THE SUB-REQUESTS ARE ARITHMETIC, NOT GEOMETRY. Two adjacent sub-requests
must agree on their shared edge to the last bit, or the assembled crop carries
a seam. Every boundary here is `xmin + col * (xmax - xmin) / width` for an
INTEGER col, so the right edge of one tile and the left edge of the next are
the same float and therefore the same six-decimal BBOX string.
"""
from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import numpy as np
import pytest
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

from data.aerial.drivers.raster.wms_getmap import (
    WmsBlankResponseError, WmsGetMapRaster, WmsTileAssemblyError, tile_request_grid,
)
from data.aerial.types import NativeRequest, SourceTile

ENDPOINT = "https://irdat-ortofoto.regione.fvg.it/geoserver/ortofoto/ows"
LAYER = "trueorto_FVG_1720"
CRS = "EPSG:32633"

# The live blocker, exactly: a 1024 m crop at the route's declared 0.2 m.
CROP_XMIN, CROP_YMIN = 404480.0, 5055488.0
CROP_M = 1024.0
GSD = 0.2


def _req(xmin=CROP_XMIN, ymin=CROP_YMIN, size_m=CROP_M, gsd=GSD, crs=CRS):
    tile = SourceTile(source_id="it_fvg", product_id="trueorto_1720", tile_id="t",
                      bbox=(xmin, ymin, xmin + size_m, ymin + size_m), tile_crs=crs,
                      native_gsd_m=gsd, acquired_start=None, acquired_end=None,
                      acquired_precision="range", href=ENDPOINT)
    return NativeRequest(tile=tile, bbox_native=tile.bbox, delivered_gsd_m=gsd,
                         level=None)


def _ramp(rows: np.ndarray, cols: np.ndarray, band: int) -> np.ndarray:
    """A value that is a function of GLOBAL pixel index, so a sub-request
    pasted one pixel off produces a value that is provably wrong rather than
    merely plausible. Co-prime multipliers and a prime modulus keep the ramp
    from repeating anywhere inside a test image."""
    return ((cols[None, :] * 7 + rows[:, None] * 13 + band * 29) % 251).astype(np.uint8)


class _RampTransport:
    """Renders the requested BBOX from a single global ramp keyed on ground
    coordinates. Any sub-request whose BBOX is off by a pixel therefore comes
    back with the WRONG PIXELS, not merely the wrong shape."""
    name = "ramp"

    def __init__(self, *, origin=(CROP_XMIN, CROP_YMIN + CROP_M), gsd=GSD, bands=3,
                 georeference=True, footprint_hole_in=None):
        self.origin = origin          # global (x_left, y_top)
        self.gsd = gsd
        self.bands = bands
        self.georeference = georeference
        self.footprint_hole_in = footprint_hole_in   # sub-request index, or None
        self.urls: list[str] = []

    def get(self, href, *, byte_range=None, timeout=60.0):
        idx = len(self.urls)
        self.urls.append(href)
        q = parse_qs(urlsplit(href).query)
        w, h = int(q["WIDTH"][0]), int(q["HEIGHT"][0])
        xmin, ymin, xmax, ymax = (float(v) for v in q["BBOX"][0].split(","))
        c0 = int(round((xmin - self.origin[0]) / self.gsd))
        r0 = int(round((self.origin[1] - ymax) / self.gsd))
        cols = np.arange(c0, c0 + w)
        rows = np.arange(r0, r0 + h)
        with MemoryFile() as mem:
            kw = dict(driver="GTiff", height=h, width=w, count=self.bands,
                      dtype="uint8")
            if self.georeference:
                kw.update(crs=CRS, transform=from_origin(xmin, ymax, self.gsd, self.gsd))
            with mem.open(**kw) as dst:
                for b in range(self.bands):
                    if b == 3:
                        mask = np.full((h, w), 255, np.uint8)
                        if self.footprint_hole_in == idx:
                            mask[:] = 0
                        dst.write(mask, 4)
                    else:
                        dst.write(_ramp(rows, cols, b), b + 1)
            return mem.read()

    def open_path(self, href):
        return href


class _BlankSubTileTransport(_RampTransport):
    """One sub-request comes back as the pure white raster the axis-order trap
    produces - four bands, alpha 255 everywhere, so it survives the footprint
    fold as a well-formed three-band image."""

    def __init__(self, blank_index=1, **kw):
        super().__init__(**kw)
        self.blank_index = blank_index

    def get(self, href, *, byte_range=None, timeout=60.0):
        idx = len(self.urls)
        if idx != self.blank_index:
            return super().get(href, byte_range=byte_range, timeout=timeout)
        self.urls.append(href)
        q = parse_qs(urlsplit(href).query)
        w, h = int(q["WIDTH"][0]), int(q["HEIGHT"][0])
        xmin, ymin, xmax, ymax = (float(v) for v in q["BBOX"][0].split(","))
        with MemoryFile() as mem:
            with mem.open(driver="GTiff", height=h, width=w, count=4, dtype="uint8",
                          crs=CRS, transform=from_origin(xmin, ymax, self.gsd,
                                                         self.gsd)) as dst:
                for b in range(1, 5):
                    dst.write(np.full((h, w), 255, np.uint8), b)
            return mem.read()


class _SnappedBboxTransport(_RampTransport):
    """A server that quietly snaps one sub-request's origin half a pixel. The
    assembled crop would carry a real, sub-pixel seam - the failure mode that
    an output-shape assertion cannot see."""

    def __init__(self, snap_index=1, snap_px=1.0, **kw):
        super().__init__(**kw)
        self.snap_index = snap_index
        self.snap_px = snap_px

    def get(self, href, *, byte_range=None, timeout=60.0):
        idx = len(self.urls)
        blob = super().get(href, byte_range=byte_range, timeout=timeout)
        if idx != self.snap_index:
            return blob
        q = parse_qs(urlsplit(href).query)
        w, h = int(q["WIDTH"][0]), int(q["HEIGHT"][0])
        xmin, ymin, xmax, ymax = (float(v) for v in q["BBOX"][0].split(","))
        with MemoryFile(blob) as mem, mem.open() as src:
            arr = src.read()
        with MemoryFile() as mem:
            with mem.open(driver="GTiff", height=h, width=w, count=arr.shape[0],
                          dtype="uint8", crs=CRS,
                          transform=from_origin(xmin + self.snap_px * self.gsd, ymax,
                                                self.gsd, self.gsd)) as dst:
                dst.write(arr)
            return mem.read()


# ── the pure splitting arithmetic ────────────────────────────────────────────
def test_a_request_inside_the_limit_is_a_single_sub_request():
    assert tile_request_grid(4096, 4096, 4096) == [(0, 0, 4096, 4096)]


def test_the_live_blocker_splits_into_a_two_by_two_grid():
    """5120x5120 at it_fvg's 4096 per-axis limit."""
    grid = tile_request_grid(5120, 5120, 4096)
    assert grid == [(0, 0, 2560, 2560), (2560, 0, 5120, 2560),
                    (0, 2560, 2560, 5120), (2560, 2560, 5120, 5120)]


def test_sub_requests_tile_the_full_extent_without_gap_or_overlap():
    for w, h, cap in [(5120, 5120, 4096), (160, 160, 64), (4097, 1, 4096),
                      (10000, 3000, 4096), (1, 1, 4096)]:
        covered = np.zeros((h, w), np.int32)
        for c0, r0, c1, r1 in tile_request_grid(w, h, cap):
            assert 0 < c1 - c0 <= cap and 0 < r1 - r0 <= cap
            covered[r0:r1, c0:c1] += 1
        assert covered.min() == 1 and covered.max() == 1


def test_a_non_positive_limit_is_refused():
    with pytest.raises(ValueError, match="max_request_px"):
        tile_request_grid(10, 10, 0)


# ── URL generation (no network; the transport is stubbed) ────────────────────
def test_the_live_blocker_becomes_four_sub_requests_none_over_the_limit():
    """it_fvg answers 5120x5120 with a MaxMemoryExceeded ServiceException. The
    route's declared limit must turn that one refused request into four the
    service will serve."""
    t = _RampTransport()
    d = WmsGetMapRaster(layer=LAYER, image_format="image/geotiff",
                        band_order=("R", "G", "B"), max_request_px=4096)
    d.read_native(_req(), transport=t)
    assert len(t.urls) == 4
    for u in t.urls:
        q = parse_qs(urlsplit(u).query)
        assert int(q["WIDTH"][0]) <= 4096 and int(q["HEIGHT"][0]) <= 4096
        assert q["LAYERS"] == [LAYER] and q["CRS"] == [CRS]


def test_sub_request_bboxes_are_exact_and_share_their_edges_bit_for_bit():
    """The seam test at the URL layer: the right edge of a tile and the left
    edge of its neighbour must be the SAME SIX-DECIMAL STRING, and the four
    bboxes must reconstruct the parent exactly."""
    t = _RampTransport()
    WmsGetMapRaster(layer=LAYER, max_request_px=4096).read_native(_req(), transport=t)
    boxes = [tuple(v for v in parse_qs(urlsplit(u).query)["BBOX"][0].split(","))
             for u in t.urls]
    # 2x2 grid, row-major from the top-left (north-west).
    nw, ne, sw, se = boxes
    assert nw[2] == ne[0] and sw[2] == se[0]        # shared vertical edge
    assert sw[3] == nw[1] and se[3] == ne[1]        # shared horizontal edge
    assert nw[0] == sw[0] == f"{CROP_XMIN:.6f}"
    assert ne[2] == se[2] == f"{CROP_XMIN + CROP_M:.6f}"
    assert sw[1] == se[1] == f"{CROP_YMIN:.6f}"
    assert nw[3] == ne[3] == f"{CROP_YMIN + CROP_M:.6f}"
    assert nw[2] == f"{CROP_XMIN + CROP_M / 2:.6f}"
    assert nw[1] == f"{CROP_YMIN + CROP_M / 2:.6f}"


def test_each_sub_requests_pixel_count_matches_its_ground_extent():
    t = _RampTransport()
    WmsGetMapRaster(layer=LAYER, max_request_px=4096).read_native(_req(), transport=t)
    for u in t.urls:
        q = parse_qs(urlsplit(u).query)
        xmin, ymin, xmax, ymax = (float(v) for v in q["BBOX"][0].split(","))
        assert int(q["WIDTH"][0]) == round((xmax - xmin) / GSD)
        assert int(q["HEIGHT"][0]) == round((ymax - ymin) / GSD)


def test_a_request_that_fits_still_issues_exactly_one_sub_request():
    t = _RampTransport(origin=(CROP_XMIN, CROP_YMIN + 128.0))
    d = WmsGetMapRaster(layer=LAYER, max_request_px=4096)
    d.read_native(_req(size_m=128.0), transport=t)   # 640 px
    assert len(t.urls) == 1


def test_no_declared_limit_means_no_tiling():
    """A route that has not measured a ceiling must behave exactly as before -
    one request, whatever its size."""
    t = _RampTransport()
    WmsGetMapRaster(layer=LAYER).read_native(_req(), transport=t)
    assert len(t.urls) == 1
    assert parse_qs(urlsplit(t.urls[0]).query)["WIDTH"] == ["5120"]


# ── assembly: the pixels themselves ──────────────────────────────────────────
def _small_req(px=160, gsd=1.0):
    size_m = px * gsd
    return _req(size_m=size_m, gsd=gsd)


def test_assembled_pixels_equal_the_untiled_image_pixel_for_pixel():
    """3x3 grid with UNEVEN tile widths (54/53/53), so an off-by-one anywhere
    in the arithmetic changes the assembled values."""
    t = _RampTransport(origin=(CROP_XMIN, CROP_YMIN + 160.0), gsd=1.0)
    d = WmsGetMapRaster(layer=LAYER, max_request_px=64)
    read = d.read_native(_small_req(), transport=t)
    assert len(t.urls) == 9
    assert read.pixels.shape == (160, 160, 3)
    rows, cols = np.arange(160), np.arange(160)
    for b in range(3):
        np.testing.assert_array_equal(read.pixels[:, :, b], _ramp(rows, cols, b))


def test_pixel_values_are_continuous_across_every_seam():
    """Explicitly at the joins, not just in aggregate: the ramp steps by a
    known amount per column and per row, so a duplicated or dropped pixel
    column at a tile boundary is arithmetically detectable."""
    t = _RampTransport(origin=(CROP_XMIN, CROP_YMIN + 160.0), gsd=1.0)
    read = WmsGetMapRaster(layer=LAYER, max_request_px=64).read_native(
        _small_req(), transport=t)
    px = read.pixels[:, :, 0].astype(np.int32)
    for seam_col in (53, 107):                      # the two vertical joins
        left, right = px[:, seam_col - 1], px[:, seam_col]
        assert np.all((right - left) % 251 == 7)
    for seam_row in (53, 107):                      # the two horizontal joins
        above, below = px[seam_row - 1, :], px[seam_row, :]
        assert np.all((below - above) % 251 == 13)


def test_the_assembled_transform_is_the_north_west_sub_tiles_own():
    t = _RampTransport(origin=(CROP_XMIN, CROP_YMIN + 160.0), gsd=1.0)
    read = WmsGetMapRaster(layer=LAYER, max_request_px=64).read_native(
        _small_req(), transport=t)
    assert read.provenance.transform == (1.0, 0.0, CROP_XMIN, 0.0, -1.0,
                                         CROP_YMIN + 160.0)
    assert read.provenance.crs == CRS
    assert read.provenance.native_window == (0, 0, 160, 160)


def test_a_footprint_hole_in_one_sub_tile_lands_in_that_quadrant_of_valid():
    """The valid mask travels with the pixels through assembly, or partial
    coverage silently becomes fully-valid black."""
    t = _RampTransport(origin=(CROP_XMIN, CROP_YMIN + 160.0), gsd=1.0, bands=4,
                       footprint_hole_in=0)
    read = WmsGetMapRaster(layer=LAYER, band_order=("R", "G", "B"),
                           max_request_px=64).read_native(_small_req(), transport=t)
    assert read.pixels.shape == (160, 160, 3)
    # 160 px at a 64 px cap cuts at [0, 53, 107, 160], so the north-west
    # sub-tile is 53x53 - the hole must land on exactly that, not on a
    # rounded-up 54.
    assert not read.valid[:53, :53].any()
    assert read.valid[:53, 53:].all()
    assert read.valid[53:, :].all()


def test_a_blank_sub_response_is_refused_by_name():
    """The axis-order trap is live on both these endpoints and a tiled read
    multiplies the chances of hitting it. A pure-white sub-tile must fail the
    crop, not be pasted in."""
    t = _BlankSubTileTransport(blank_index=1, origin=(CROP_XMIN, CROP_YMIN + 160.0),
                               gsd=1.0)
    d = WmsGetMapRaster(layer=LAYER, band_order=("R", "G", "B"), max_request_px=64)
    with pytest.raises(WmsBlankResponseError) as exc:
        d.read_native(_small_req(), transport=t)
    assert "blank" in str(exc.value).lower()


def test_a_sub_response_the_server_snapped_is_refused_not_pasted():
    t = _SnappedBboxTransport(snap_index=1, snap_px=1.0,
                              origin=(CROP_XMIN, CROP_YMIN + 160.0), gsd=1.0)
    d = WmsGetMapRaster(layer=LAYER, max_request_px=64)
    with pytest.raises(WmsTileAssemblyError, match="origin"):
        d.read_native(_small_req(), transport=t)


def test_a_sub_response_of_the_wrong_size_is_refused():
    class _WrongSize(_RampTransport):
        def get(self, href, *, byte_range=None, timeout=60.0):
            idx = len(self.urls)
            blob = super().get(href, byte_range=byte_range, timeout=timeout)
            if idx != 2:
                return blob
            with MemoryFile() as mem:
                with mem.open(driver="GTiff", height=7, width=7, count=3,
                              dtype="uint8", crs=CRS,
                              transform=from_origin(CROP_XMIN, CROP_YMIN + 160.0,
                                                    1.0, 1.0)) as dst:
                    dst.write(np.zeros((3, 7, 7), np.uint8))
                return mem.read()

    t = _WrongSize(origin=(CROP_XMIN, CROP_YMIN + 160.0), gsd=1.0)
    with pytest.raises(WmsTileAssemblyError, match="size"):
        WmsGetMapRaster(layer=LAYER, max_request_px=64).read_native(
            _small_req(), transport=t)


# ── cost ─────────────────────────────────────────────────────────────────────
def test_the_driver_reports_how_many_requests_the_crop_cost():
    """Sub-requests multiply request count; a 50k run has to be costable."""
    d = WmsGetMapRaster(layer=LAYER, max_request_px=4096)
    t = _RampTransport()
    d.read_native(_req(), transport=t)
    assert d.last_request_count == 4
    assert d.request_count == 4
    d.read_native(_req(), transport=t)
    assert d.last_request_count == 4
    assert d.request_count == 8


def test_sub_requests_are_issued_one_at_a_time():
    """Politeness: a tiled read must not fan four concurrent connections at a
    public service. The stub records the order it was called in, and the
    driver must have issued each request only after the previous returned."""
    order: list[str] = []

    class _Sequential(_RampTransport):
        def get(self, href, *, byte_range=None, timeout=60.0):
            order.append("start")
            blob = super().get(href, byte_range=byte_range, timeout=timeout)
            order.append("end")
            return blob

    WmsGetMapRaster(layer=LAYER, max_request_px=4096).read_native(
        _req(), transport=_Sequential())
    assert order == ["start", "end"] * 4
