"""WMS GetMap raster driver.

Server-rendered output. `route_rendered` is set on every read so rendered
crops can be ablated later (design §8.5) - the flag is metadata, not a
demotion.

A WMS will not render an arbitrarily large image. When the crop needs more
pixels than the route's measured ceiling, this driver splits the GetMap into a
grid of sub-requests in the SAME CRS and assembles them; the ceiling itself is
declared per route in registry.yaml (`raster.max_request_px`) rather than
hardcoded, because it differs per service and is a measurement, not a
convention. See `tile_request_grid` for the arithmetic and
`data/aerial/tests/test_raster_wms_tiled.py` for the measured ceilings.
"""
from __future__ import annotations

from urllib.parse import urlencode

import numpy as np
from rasterio.crs import CRS
from rasterio.io import MemoryFile

from data.aerial.drivers.raster.footprint import split_footprint
from data.aerial.types import NativeRead, NativeRequest, Provenance, Radiometry

# Blank-response thresholds, identical to the ones probe/measure_it_fvg.py and
# probe/measure_es_pnoa.py apply to their gating checks. A blank response
# measures exactly std 0.0 / mean 255.0 on every band; the lowest per-band std
# measured over any real AOI on either route was 36.08. The two conditions are
# ANDed, so this fires only on the flat-and-bright signature a refusal-shaped-
# as-an-image has, never on genuinely low-contrast dark ground such as water.
MIN_BAND_STD = 5.0
MAX_BAND_MEAN = 250.0


class WmsServiceExceptionError(ValueError):
    """The server answered HTTP 200 with an OGC ServiceExceptionReport.

    A WMS reports refusals in-band: exceeded WIDTH/HEIGHT limits, an unknown
    LAYERS value and an unsupported CRS all come back as XML with a 200
    status. Handing that XML to rasterio produced "not recognized as being in
    a supported file format", which ingest recorded as `read_failed` - an
    unreadable raster - hiding a message that names both the service and the
    reason. Measured 2026-07-30, `it_fvg/trueorto_1720` answers a
    5120 x 5120 px request (the size a 1024 m crop needs at its declared
    0.2 m delivered GSD) with exactly that report.
    """


class WmsBlankResponseError(ValueError):
    """The server answered with a well-formed image carrying no imagery.

    Both `it_fvg` and `es_pnoa` return HTTP 200 and a pure white raster of the
    requested size when the BBOX axis order is wrong for the CRS - and FVG's
    blank carries FOUR bands with alpha 255 everywhere, so it survives
    `split_footprint` as a well-formed three-band image with a fully-valid
    mask. Nothing but pixel statistics separates it from real ground, so the
    statistics are checked here rather than left to a probe: a tiled read
    multiplies the number of responses that would have to be trusted.
    """


class WmsTileAssemblyError(ValueError):
    """A sub-response cannot be pasted into the mosaic as requested.

    Raised when a sub-response's size, band count, CRS, pixel size or ORIGIN
    disagrees with what the sub-request asked for. The origin check is the
    seam guard: a server that quietly snaps a sub-request's bbox produces four
    individually valid images that do not line up, and the only symptom in the
    finished crop is a seam that QC may or may not catch.
    """


def raise_for_service_exception(blob: bytes, url: str) -> None:
    """Refuse an XML error document before it reaches the raster decoder.

    Sniffed on the leading bytes only. Every raster format this driver can
    receive (TIFF `II*`/`MM\\0*`, PNG, JPEG) has a binary magic number that
    cannot begin with an XML prolog or an element open, so this cannot
    misfire on a real image.
    """
    head = blob[:512].lstrip()
    if not head.startswith(b"<?xml") and not head.startswith(b"<"):
        return
    text = blob[:4096].decode("utf-8", errors="replace")
    raise WmsServiceExceptionError(
        f"WMS GetMap to {url} returned XML, not an image - the service refused "
        f"the request in-band with HTTP 200. Server said: {text.strip()}")


def raise_for_blank_response(pixels: np.ndarray, url: str) -> None:
    """Refuse the flat, bright raster a WMS returns instead of an error.

    `pixels` is the RAW response, before the footprint fold: on `it_fvg` the
    blank's fourth band is alpha 255 everywhere and folding it away first
    would discard the very evidence that the response is blank.
    """
    stds = [float(pixels[:, :, i].std()) for i in range(pixels.shape[2])]
    means = [float(pixels[:, :, i].mean()) for i in range(pixels.shape[2])]
    if all(s < MIN_BAND_STD for s in stds) and all(m > MAX_BAND_MEAN for m in means):
        raise WmsBlankResponseError(
            f"WMS GetMap to {url} returned a blank image - per-band std {stds} "
            f"below the {MIN_BAND_STD} floor and per-band mean {means} above the "
            f"{MAX_BAND_MEAN} ceiling. That is the measured signature of a "
            f"refusal rendered as an image (e.g. a BBOX in the wrong axis "
            f"order), not of ground.")


def tile_request_grid(width: int, height: int,
                      max_request_px: int) -> list[tuple[int, int, int, int]]:
    """Split a `width` x `height` GetMap into sub-requests of at most
    `max_request_px` on either axis, as `(col0, row0, col1, row1)` pixel
    windows in row-major order from the north-west.

    THE BOUNDARIES ARE INTEGERS AND SHARED. Each axis is cut into `ceil(n /
    max)` near-equal pieces at `round(i * n / pieces)`, so consecutive windows
    meet exactly - one window's `col1` IS its neighbour's `col0`. The ground
    bboxes are then derived from those same integers (see `_sub_bbox`), which
    is what makes the seam exact instead of approximately exact: both sides of
    a join evaluate the identical expression and produce the identical float,
    and therefore the identical six-decimal BBOX string in the URL.

    Near-equal pieces rather than "fill to the cap then leave a remainder":
    5120 px at a 4096 cap becomes 2560 + 2560, not 4096 + 1024, so the
    response sizes - and the render load asked of a public service - are
    even.
    """
    if max_request_px <= 0:
        raise ValueError(f"max_request_px must be positive (got {max_request_px})")

    def cuts(n: int) -> list[int]:
        pieces = -(-n // max_request_px)          # ceil
        return [round(i * n / pieces) for i in range(pieces + 1)]

    xs, ys = cuts(width), cuts(height)
    return [(xs[j], ys[i], xs[j + 1], ys[i + 1])
            for i in range(len(ys) - 1) for j in range(len(xs) - 1)]


def _sub_bbox(bbox: tuple[float, float, float, float], width: int, height: int,
              window: tuple[int, int, int, int]) -> tuple[float, float, float, float]:
    """The ground extent of a pixel window inside `bbox`.

    Computed from the parent bbox and INTEGER pixel indices, never by
    accumulating a per-tile offset: accumulation drifts, and drift at a join
    is a seam.
    """
    xmin, ymin, xmax, ymax = bbox
    c0, r0, c1, r1 = window
    sx = (xmax - xmin) / width
    sy = (ymax - ymin) / height
    return (xmin + c0 * sx, ymax - r1 * sy, xmin + c1 * sx, ymax - r0 * sy)


class WmsGetMapRaster:
    name = "wms_getmap"

    def __init__(self, layer: str = "", version: str = "1.3.0",
                 image_format: str = "image/tiff",
                 band_order: tuple[str, ...] = ("R", "G", "B"),
                 max_request_px: int | None = None) -> None:
        """`band_order` is the product's DECLARED band order, from the registry.

        Band identity is never inferred from position. An earlier version
        sliced a fixed ("R","G","B","N") tuple by the response's band count,
        so any 4-band response was labelled as carrying NIR. SI GURS DOF
        returns exactly that shape over image/tiff, and its 4th band is a
        data-footprint mask taking only {0, 255} - a coverage channel landing
        in a NIR slot, in a project with a real NIR branch. One extra band is
        now read as the footprint/alpha channel it is and drives `valid`;
        any other mismatch is refused rather than guessed at. That rule lives
        in `drivers/raster/footprint.split_footprint`, shared with the COG
        driver rather than reimplemented here.

        `max_request_px` is the largest WIDTH or HEIGHT this service will
        render in one GetMap, from the route's `raster.max_request_px`.
        `None` means no ceiling has been MEASURED for the route, and the
        driver then behaves exactly as it always did - one request, whatever
        its size. It is deliberately not defaulted to a plausible number:
        4096 is a measurement on two services, not a WMS convention (FVG's
        real ceiling is a 22.4-megapixel memory budget with no per-axis cap at
        all), and defaulting it would assert a fact about every other route.
        """
        self.layer = layer
        self.version = version
        self.image_format = image_format
        self.band_order = tuple(band_order)
        if max_request_px is not None and max_request_px <= 0:
            raise ValueError(f"max_request_px must be positive (got {max_request_px})")
        self.max_request_px = max_request_px
        # Sub-requests multiply request count, so the count is reported rather
        # than left to be inferred from a log: a 50k-crop run over a tiled
        # route costs `crops x last_request_count` GetMaps at the service.
        self.last_request_count = 0
        self.request_count = 0

    def build_getmap_url(self, endpoint: str, layer: str,
                         bbox: tuple[float, float, float, float], width: int, height: int,
                         crs: str, version: str, image_format: str) -> str:
        xmin, ymin, xmax, ymax = bbox
        # WMS 1.3.0 mandates the authority's axis order in BBOX; for geographic
        # CRSs (e.g. EPSG:4326) that is northing,easting. 1.1.1 always uses
        # easting,northing regardless of CRS, and projected CRSs (e.g. our
        # EPSG:3794 routes) keep easting,northing in both versions.
        geographic = False
        try:
            geographic = CRS.from_string(crs).is_geographic
        except Exception:
            geographic = False
        if version == "1.3.0" and geographic:
            bbox_order = (ymin, xmin, ymax, xmax)
        else:
            bbox_order = (xmin, ymin, xmax, ymax)
        params = {
            "SERVICE": "WMS", "REQUEST": "GetMap", "VERSION": version,
            "LAYERS": layer, "STYLES": "", "FORMAT": image_format,
            "WIDTH": str(width), "HEIGHT": str(height),
            "BBOX": ",".join(f"{v:.6f}" for v in bbox_order), "TRANSPARENT": "FALSE",
        }
        params["CRS" if version == "1.3.0" else "SRS"] = crs
        sep = "&" if "?" in endpoint else "?"
        return f"{endpoint}{sep}{urlencode(params)}"

    def _fetch_window(self, req: NativeRequest, bbox: tuple[float, float, float, float],
                      width: int, height: int, *, transport, exact_size: bool):
        """One GetMap. Returns `(pixels HWC, nodata, crs, transform)`.

        `exact_size` is asserted only for a TILED read. A single-request read
        has always taken whatever size the server chose to return, recording
        the response's own transform with it, and that is still what a route
        with no declared ceiling does. A sub-response is different: it is
        pasted at a fixed pixel offset inside a mosaic, so a size the caller
        did not ask for cannot be placed without inventing a resampling.
        """
        url = self.build_getmap_url(req.tile.href, self.layer, bbox, width, height,
                                    req.tile.tile_crs, self.version, self.image_format)
        blob = transport.get(url)
        raise_for_service_exception(blob, url)
        with MemoryFile(blob) as mem, mem.open() as src:
            pixels = np.transpose(src.read(), (1, 2, 0))
            nodata = src.nodata
            # Prefer what the server actually delivered: a response with real
            # georeferencing carries its own (possibly resampled/snapped)
            # transform, which is what a re-fetch must be keyed on. Only a
            # response with no CRS at all falls back to the request-derived
            # transform (best-effort, not a measurement).
            if src.crs is not None:
                crs = str(src.crs)
                t = src.transform
                transform = (t.a, t.b, t.c, t.d, t.e, t.f)
            else:
                crs = None
                transform = None
        raise_for_blank_response(pixels, url)
        if exact_size and (pixels.shape[0], pixels.shape[1]) != (height, width):
            raise WmsTileAssemblyError(
                f"WMS GetMap to {url} returned size {pixels.shape[1]}x{pixels.shape[0]}, "
                f"but {width}x{height} was requested; it cannot be placed in the "
                f"mosaic without inventing a resampling")
        return pixels, nodata, crs, transform

    def read_native(self, req: NativeRequest, *, transport) -> NativeRead:
        xmin, ymin, xmax, ymax = req.bbox_native
        width = int(round((xmax - xmin) / req.delivered_gsd_m))
        height = int(round((ymax - ymin) / req.delivered_gsd_m))

        if self.max_request_px is None:
            windows = [(0, 0, width, height)]
        else:
            windows = tile_request_grid(width, height, self.max_request_px)

        tiled = len(windows) > 1
        raw = None
        nodata = ref_crs = ref_transform = None
        # Sequential on purpose. A tiled crop is four to sixteen renders of a
        # public service; issuing them one at a time keeps this a polite
        # client, and the ingest pool already runs several crops in parallel,
        # so the concurrency that matters is applied where it is bounded.
        for i, win in enumerate(windows):
            c0, r0, c1, r1 = win
            sub_bbox = _sub_bbox(req.bbox_native, width, height, win)
            pixels, sub_nodata, sub_crs, sub_transform = self._fetch_window(
                req, sub_bbox, c1 - c0, r1 - r0, transport=transport, exact_size=tiled)
            if not tiled:
                raw, nodata, ref_crs, ref_transform = (
                    pixels, sub_nodata, sub_crs, sub_transform)
                break
            if raw is None:
                raw = np.empty((height, width, pixels.shape[2]), pixels.dtype)
                nodata, ref_crs, ref_transform = sub_nodata, sub_crs, sub_transform
            else:
                self._check_consistent(i, win, raw, pixels, sub_nodata, sub_crs,
                                       sub_transform, nodata, ref_crs, ref_transform)
            raw[r0:r1, c0:c1, :] = pixels
        self.last_request_count = len(windows)
        self.request_count += len(windows)

        if ref_crs is None or ref_transform is None:
            crs = req.tile.tile_crs
            transform = (req.delivered_gsd_m, 0.0, xmin, 0.0, -req.delivered_gsd_m, ymax)
        else:
            crs, transform = ref_crs, ref_transform

        pixels, valid = split_footprint(raw, self.band_order)
        if nodata is not None:
            valid &= ~np.all(pixels == nodata, axis=2)
        prov = Provenance(
            source_id=req.tile.source_id, product_id=req.tile.product_id,
            route_id="wms_getmap", tile_id=req.tile.tile_id,
            native_window=(0, 0, width, height), level=None,
            transform=transform,
            crs=crs, source_file_sha256=None, licence_ref="",
            route_rendered=True, delivered_gsd_m=req.delivered_gsd_m)
        rad = Radiometry(dtype=str(pixels.dtype), bit_depth=8 * pixels.dtype.itemsize,
                         nodata=nodata, band_order=self.band_order,
                         colour_space="sRGB", scale=(1.0,) * len(self.band_order),
                         offset=(0.0,) * len(self.band_order), codec="wms")
        return NativeRead(pixels=pixels, valid=valid, radiometry=rad, provenance=prov)

    @staticmethod
    def _check_consistent(index, window, raw, pixels, sub_nodata, sub_crs, sub_transform,
                          nodata, ref_crs, ref_transform) -> None:
        """Every sub-response must be placeable at the pixel offset it was
        asked for, in the same frame as the first.

        The origin check is the seam guard. A server is free to snap a
        requested bbox to its own grid, and four individually valid responses
        that each moved a fraction of a pixel assemble into a crop with a
        visible join and no other symptom. Half a pixel is the tightest
        tolerance that cannot fire on float formatting of the bbox itself.
        """
        c0, r0, c1, r1 = window
        if pixels.shape[2] != raw.shape[2]:
            raise WmsTileAssemblyError(
                f"sub-request {index} returned {pixels.shape[2]} bands but the first "
                f"returned {raw.shape[2]}; the mosaic would mix band identities")
        if pixels.dtype != raw.dtype:
            raise WmsTileAssemblyError(
                f"sub-request {index} returned dtype {pixels.dtype} but the first "
                f"returned {raw.dtype}")
        if sub_nodata != nodata:
            raise WmsTileAssemblyError(
                f"sub-request {index} declares nodata {sub_nodata} but the first "
                f"declared {nodata}; the valid mask would mean two things")
        if (sub_crs is None) != (ref_crs is None) or (sub_crs != ref_crs):
            raise WmsTileAssemblyError(
                f"sub-request {index} came back in {sub_crs} but the first came back "
                f"in {ref_crs}")
        if ref_transform is None or sub_transform is None:
            return
        px_x, px_y = ref_transform[0], ref_transform[4]
        if (abs(sub_transform[0] - px_x) > 1e-6 * abs(px_x)
                or abs(sub_transform[4] - px_y) > 1e-6 * abs(px_y)):
            raise WmsTileAssemblyError(
                f"sub-request {index} came back at pixel size "
                f"({sub_transform[0]}, {sub_transform[4]}) but the first came back at "
                f"({px_x}, {px_y}); the mosaic would be built from two grids")
        want_x = ref_transform[2] + c0 * px_x
        want_y = ref_transform[5] + r0 * px_y
        if (abs(sub_transform[2] - want_x) > 0.5 * abs(px_x)
                or abs(sub_transform[5] - want_y) > 0.5 * abs(px_y)):
            raise WmsTileAssemblyError(
                f"sub-request {index} came back with origin "
                f"({sub_transform[2]}, {sub_transform[5]}) but pixel offset "
                f"({c0}, {r0}) puts it at ({want_x}, {want_y}); the server moved the "
                f"window and pasting it would put a seam in the crop")
