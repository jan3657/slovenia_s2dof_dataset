"""Whole-file GeoTIFF reads, including POST-bodied fetches.

`cog` reads a window out of a remote file with byte ranges. Some services
do not offer that: they hand back an entire sheet, addressed by a JSON POST
body, with `Transfer-Encoding: chunked`, no `Content-Length`, and a `Range`
request header that is ignored outright. Measured 2026-07-30, Slovenia's
`POST https://ipi.eprostor.gov.si/jv-api/v1/download-dof` with body
`{"bbox": [...], "nomenkla": "D0642"}` returns 113,247,476 bytes in ~10 s
and behaves exactly that way.

Two consequences the COG path does not have:

* The whole file is in hand, so `source_file_sha256` can be recorded - the
  re-fetch record parent §6 requires, and something a range read can never
  supply. `last_fetch` additionally exposes byte count and wall time so a
  probe can measure throughput without paying for a second download.
* Band identity is never inferred from band count. The declared
  `band_order` comes from the registry and is handed to
  `drivers/raster/footprint.split_footprint`, the one place that rule
  lives: exactly one band beyond the declaration is read as the trailing
  footprint/alpha channel and drives `valid`; any other count is refused.
  It exists because SI GURS's fourth band takes only {0, 255} and is a real
  data-footprint mask - a coverage channel that a fixed
  ("R","G","B","N") tuple would label NIR, in a project with a real NIR
  branch. On the sheet measured, 7.7e-6 of the pixels are outside the flown
  area, so this is not a theoretical hole, and a crop over that region is
  rejected rather than ingested as black ground.
"""
from __future__ import annotations

import hashlib
import time

import certifi
import numpy as np
import requests

from data.aerial.drivers import http_session
from rasterio.io import MemoryFile
from rasterio.windows import from_bounds

from data.aerial.drivers.raster.footprint import split_footprint
from data.aerial.types import NativeRead, NativeRequest, Provenance, Radiometry, SourceTile


def build_post_body(tile: SourceTile, post_body_keys: dict[str, str]) -> dict:
    """JSON body for a POST-addressed fetch: ``{json_key: tile_attribute}``.

    Every value comes off the SourceTile the discovery driver produced, so
    the body cannot drift from the tile being read. Tuples become lists
    because a tuple is not a JSON array.
    """
    body: dict = {}
    for json_key, attr in post_body_keys.items():
        if not hasattr(tile, attr):
            raise AttributeError(
                f"SourceTile has no attribute {attr!r} to place in POST body key "
                f"{json_key!r}")
        value = getattr(tile, attr)
        body[json_key] = list(value) if isinstance(value, tuple) else value
    return body


class GeoTiffFileRaster:
    name = "geotiff"

    def __init__(self, band_order: tuple[str, ...] = ("R", "G", "B"),
                 http_method: str = "GET", post_body_keys: dict[str, str] | None = None,
                 timeout: float = 300.0, max_bytes: int = 512 * 1024 * 1024) -> None:
        """`band_order` is the product's DECLARED band order, from the registry.

        Same signature shape as `CogRaster`, `WmsGetMapRaster` and
        `WmtsTileRaster` so `registry.raster_for_route` can thread the
        product's declared bands in without a special case.
        """
        if http_method not in ("GET", "POST"):
            raise ValueError(f"http_method must be GET or POST, got {http_method!r}")
        if http_method == "POST" and not post_body_keys:
            raise ValueError("http_method='POST' requires post_body_keys")
        self.band_order = tuple(band_order)
        self.http_method = http_method
        self.post_body_keys = dict(post_body_keys or {})
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.last_fetch: dict = {}

    def _fetch(self, tile: SourceTile, transport) -> bytes:
        t0 = time.monotonic()
        if self.http_method == "GET":
            blob = transport.get(tile.href, timeout=self.timeout)
        else:
            # HttpsTransport is GET-only and cannot carry a JSON body, so
            # this issues its own request - the same exception StacDiscovery
            # already makes - while still pinning the CA bundle explicitly
            # (design §5.8). Streamed with a hard cap, because the response
            # is chunked and declares no Content-Length, so the size cannot
            # be checked before reading.
            body = build_post_body(tile, self.post_body_keys)
            chunks: list[bytes] = []
            total = 0
            with http_session.session().post(tile.href, json=body, timeout=self.timeout,
                               verify=certifi.where(), stream=True) as resp:
                resp.raise_for_status()
                for chunk in resp.iter_content(chunk_size=1 << 20):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > self.max_bytes:
                        raise ValueError(
                            f"response from {tile.href} exceeds max_bytes "
                            f"({self.max_bytes}); refusing to buffer it")
                    chunks.append(chunk)
            blob = b"".join(chunks)
        elapsed = time.monotonic() - t0
        self.last_fetch = {"href": tile.href, "bytes": len(blob), "seconds": elapsed,
                           "sha256": hashlib.sha256(blob).hexdigest()}
        return blob

    def read_native(self, req: NativeRequest, *, transport) -> NativeRead:
        blob = self._fetch(req.tile, transport)
        digest = self.last_fetch["sha256"]
        with MemoryFile(blob) as mem, mem.open() as src:
            window = from_bounds(*req.bbox_native, transform=src.transform)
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
            route_id="geotiff", tile_id=req.tile.tile_id,
            native_window=(col_off, row_off, win_w, win_h), level=req.level,
            transform=transform, crs=crs,
            source_file_sha256=digest, licence_ref="", route_rendered=False,
            delivered_gsd_m=req.delivered_gsd_m)
        rad = Radiometry(dtype=str(pixels.dtype), bit_depth=8 * pixels.dtype.itemsize,
                         nodata=nodata, band_order=self.band_order, colour_space="sRGB",
                         scale=(1.0,) * len(self.band_order),
                         offset=(0.0,) * len(self.band_order), codec=codec)
        return NativeRead(pixels=pixels, valid=valid, radiometry=rad, provenance=prov)
