"""WMS GetMap raster driver.

Server-rendered output. `route_rendered` is set on every read so rendered
crops can be ablated later (design §8.5) - the flag is metadata, not a
demotion.
"""
from __future__ import annotations

from urllib.parse import urlencode

import numpy as np
from rasterio.crs import CRS
from rasterio.io import MemoryFile

from data.aerial.types import NativeRead, NativeRequest, Provenance, Radiometry

class WmsGetMapRaster:
    name = "wms_getmap"

    def __init__(self, layer: str = "", version: str = "1.3.0",
                 image_format: str = "image/tiff",
                 band_order: tuple[str, ...] = ("R", "G", "B")) -> None:
        """`band_order` is the product's DECLARED band order, from the registry.

        Band identity is never inferred from position. An earlier version
        sliced a fixed ("R","G","B","N") tuple by the response's band count,
        so any 4-band response was labelled as carrying NIR. SI GURS DOF
        returns exactly that shape over image/tiff, and its 4th band is a
        data-footprint mask taking only {0, 255} - a coverage channel landing
        in a NIR slot, in a project with a real NIR branch. One extra band is
        now read as the footprint/alpha channel it is and drives `valid`;
        any other mismatch is refused rather than guessed at.
        """
        self.layer = layer
        self.version = version
        self.image_format = image_format
        self.band_order = tuple(band_order)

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

    def read_native(self, req: NativeRequest, *, transport) -> NativeRead:
        xmin, ymin, xmax, ymax = req.bbox_native
        width = int(round((xmax - xmin) / req.delivered_gsd_m))
        height = int(round((ymax - ymin) / req.delivered_gsd_m))
        url = self.build_getmap_url(req.tile.href, self.layer, req.bbox_native,
                                    width, height, req.tile.tile_crs, self.version,
                                    self.image_format)
        blob = transport.get(url)
        with MemoryFile(blob) as mem, mem.open() as src:
            arr = src.read()
            pixels = np.transpose(arr, (1, 2, 0))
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
                crs = req.tile.tile_crs
                transform = (req.delivered_gsd_m, 0.0, xmin, 0.0, -req.delivered_gsd_m, ymax)
        declared = len(self.band_order)
        got = pixels.shape[2]
        valid = np.ones(pixels.shape[:2], bool)
        if got == declared + 1:
            # Trailing footprint/alpha channel: zero means "no data here", which
            # is a rejection, not black ground.
            valid &= pixels[:, :, -1] > 0
            pixels = pixels[:, :, :declared]
        elif got != declared:
            raise ValueError(
                f"WMS response band count {got} matches neither the declared "
                f"band_order {self.band_order} nor that plus one footprint/alpha "
                f"channel; refusing to guess band identity")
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
