"""WCS 2.0.1 GetCoverage subsets: pay for the pixels you keep.

Every other raster route here reads native pixels and discards most of them.
A range-read COG over Niedersachsen's 0.2 m DOP costs 26.2 Mpx to produce one
1024 m crop at 0.5 m. A WCS subset is requested at the window you want, so the
cost is the output, not the source - which makes fine-GSD sources affordable
rather than expensive, the one place in this pipeline where that is true.

The cost moves rather than disappearing: it lands on the publisher's CPU, and
these are government services. So concurrency against a `wcs_subset` route is a
politeness limit, and this is deliberately never the default route for a source
that also offers a file.

Three facts about the class, all measured rather than assumed (sibling survey,
re-probed 2026-08-11 through the proxy against HR DGU and FI HSY):

* the server answers **200 and ignores `Range`**. Sending a Range header and
  then trusting the 200 as a partial response would silently truncate the
  raster, so this driver never sends one.
* the subset window is built from the host's own `DescribeCoverage` envelope,
  so the URL is CONSTRUCTED, not listed. `last_fetch["href"]` records the exact
  URL issued, because a constructed request that is not recorded cannot be
  re-fetched.
* axis labels are per-coverage (`E`/`N` here, `x`/`y` or `Long`/`Lat`
  elsewhere) and are declared in the registry. Guessing them returns a 400,
  which at a distance reads as a dead endpoint rather than as a bad request.

Band identity comes from the product's declared `band_order`, threaded in by
`registry.raster_for_route`, and goes to `split_footprint` - the one place that
rule lives. It matters here specifically: HR DGU and FI HSY both return four
bands whose fourth is **alpha**, a footprint mask, while the publisher declares
only RGB. Reading that as NIR would fabricate a band.
"""
from __future__ import annotations

import hashlib
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import numpy as np
from rasterio.io import MemoryFile
from data.aerial.drivers.raster.affine_window import window_from_bounds

from data.aerial.drivers.raster.footprint import split_footprint
from data.aerial.types import NativeRead, NativeRequest, Provenance, Radiometry


def _coord(v: float) -> str:
    """A coordinate as plain decimal, never in scientific notation.

    `%g` renders 5000000 as `5e+06`. Every northing in a projected CRS is above
    1e6, so that formatting would have malformed EVERY subset this driver ever
    sent - a 400 from the server that reads like a dead endpoint. Trailing
    zeros are trimmed so whole metres stay whole.
    """
    s = f"{float(v):.3f}".rstrip("0").rstrip(".")
    return s or "0"


def build_getcoverage_url(endpoint: str, coverage_id: str,
                          bbox_native: tuple[float, float, float, float],
                          *, axis_labels: tuple[str, str],
                          fmt: str = "image/tiff",
                          version: str = "2.0.1") -> str:
    """A GetCoverage KVP URL for one window, preserving the endpoint's own query.

    HSY's endpoint is a GeoServer path that can already carry parameters (an
    auth key, a workspace); replacing the query outright changes which service
    answers, so existing pairs are kept and only ours are added.
    """
    minx, miny, maxx, maxy = (float(v) for v in bbox_native)
    if maxx <= minx or maxy <= miny:
        raise ValueError(
            f"degenerate subset window {bbox_native}: a zero-width or inverted "
            "subset is answered by some WCS servers with the ENTIRE coverage, "
            "which is a multi-GB surprise rather than an error")

    parts = urlsplit(endpoint)
    params = dict(parse_qsl(parts.query, keep_blank_values=True))
    params.update({"service": "WCS", "version": version,
                   "request": "GetCoverage", "coverageId": coverage_id,
                   "format": fmt})
    # `subset` appears twice, once per axis, so it cannot live in the dict.
    query = urlencode(params)
    x_label, y_label = axis_labels
    query += (f"&subset={x_label}({_coord(minx)},{_coord(maxx)})"
              f"&subset={y_label}({_coord(miny)},{_coord(maxy)})")
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


class WcsSubsetRaster:
    name = "wcs_subset"

    def __init__(self, endpoint: str = "", coverage_id: str = "",
                 axis_labels: tuple[str, str] = ("E", "N"),
                 band_order: tuple[str, ...] = ("R", "G", "B"),
                 fmt: str = "image/tiff", version: str = "2.0.1",
                 timeout: float = 300.0) -> None:
        self.endpoint = endpoint
        self.coverage_id = coverage_id
        self.axis_labels = tuple(axis_labels)
        self.band_order = tuple(band_order)
        self.fmt = fmt
        self.version = version
        self.timeout = timeout
        self.last_fetch: dict = {}

    def read_native(self, req: NativeRequest, *, transport) -> NativeRead:
        url = build_getcoverage_url(
            self.endpoint or req.tile.href, self.coverage_id, req.bbox_native,
            axis_labels=self.axis_labels, fmt=self.fmt, version=self.version)

        t0 = time.monotonic()
        # No byte_range, ever: see the module docstring. The server answers 200
        # and ignores it, so a Range here would buy nothing and risk a silent
        # truncation if the response were ever believed to be partial.
        blob = transport.get(url, timeout=self.timeout)
        digest = hashlib.sha256(blob).hexdigest()
        self.last_fetch = {"href": url, "bytes": len(blob),
                           "seconds": time.monotonic() - t0, "sha256": digest}

        with MemoryFile(blob) as mem, mem.open() as src:
            # The server honours the window, so the response IS the crop. It is
            # still cut against the file's own transform rather than assumed,
            # because a server free to round the envelope to its native grid
            # returns a slightly larger extent than asked for.
            # Orientation-agnostic: AT BEV's rasters are stored south-up
            # and rasterio's from_bounds refuses them outright.
            window = window_from_bounds(req.bbox_native, src.transform)
            arr = src.read(window=window, boundless=True, fill_value=0)
            pixels = np.transpose(arr, (1, 2, 0))
            nodata = src.nodata
            crs = str(src.crs) if src.crs is not None else req.tile.tile_crs
            win_transform = src.window_transform(window)
            transform = (win_transform.a, win_transform.b, win_transform.c,
                         win_transform.d, win_transform.e, win_transform.f)
            codec = str(src.profile.get("compress") or "none")
            col_off, row_off = int(window.col_off), int(window.row_off)
            win_w, win_h = int(round(window.width)), int(round(window.height))

        pixels, valid = split_footprint(pixels, self.band_order)
        if nodata is not None:
            valid &= ~np.all(pixels == nodata, axis=2)

        prov = Provenance(
            source_id=req.tile.source_id, product_id=req.tile.product_id,
            route_id="wcs_subset", tile_id=req.tile.tile_id,
            native_window=(col_off, row_off, win_w, win_h), level=req.level,
            transform=transform, crs=crs,
            # The whole response is in hand, so its digest is meaningful - the
            # re-fetch record pairs it with the constructed URL above.
            source_file_sha256=digest, licence_ref="",
            # A WCS subset is a server-side cut of the coverage, not a
            # re-rendering to a display pyramid.
            route_rendered=False, delivered_gsd_m=req.delivered_gsd_m)
        rad = Radiometry(dtype=str(pixels.dtype), bit_depth=8 * pixels.dtype.itemsize,
                         nodata=nodata, band_order=self.band_order, colour_space="sRGB",
                         scale=(1.0,) * len(self.band_order),
                         offset=(0.0,) * len(self.band_order), codec=codec)
        return NativeRead(pixels=pixels, valid=valid, radiometry=rad, provenance=prov)
