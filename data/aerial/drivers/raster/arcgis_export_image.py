"""ArcGIS ImageServer `exportImage`, with the mixed-rights mosaic filtered.

WHY THIS DRIVER EXISTS AT ALL, AND WHY THE WMS ROUTE IS REFUSED
---------------------------------------------------------------
The same Queensland service also publishes an OGC WMS 1.3.0 endpoint, verified
answering 200 anonymously on 2026-08-03. It is NOT used, and the reason is the
whole point of this route: a WMS `GetMap` has no way to carry a mosaic rule, so
it composes the WHOLE mosaic - including the Planet Labs scene that is all
rights reserved. `exportImage` is the only anonymous route on this service that
can express "State of Queensland aerial only", so it is the only one this
project may use. That is a ROUTE property and it is recorded as one.

See `drivers.arcgis_mosaic` for the clause, the measurement behind it, and why
it is enforced at three independent points. This driver is the third of them:
on the pixel path there is no catalogue row left to re-check, so the guard has
to be on the request, and `assert_request_filtered` runs on the exact parameter
dict that is about to be sent.

THE BLANK RESPONSE IS THE NORMAL SHAPE OF A REFUSAL
----------------------------------------------------
Filtered, over ground only the Planet mosaic covers, the service answers HTTP
200 with a well-formed GeoTIFF of the requested size in which every pixel is
zero. Measured 2026-08-03 at Winton and Boulia: unfiltered mean 135.29 / 130.88,
filtered mean 0.000, std 0.000. That is a refusal rendered as an image - the
same failure mode `es_pnoa` and `it_fvg` have with a reversed axis order, except
dark instead of white - so it is refused here on pixel statistics rather than
left for QC to maybe notice. A constant response cannot be aerial photography.

REQUEST CEILING
---------------
The service publishes `maxImageWidth: 7680` and `maxImageHeight: 4100`. The cap
is ASYMMETRIC, so the smaller of the two is the only safe per-axis ceiling and
is what the route declares; a 1024 m crop at this route's 0.4 m delivered GSD
is 2560 px and needs no split, but the ceiling is declared anyway so nothing
above it can ever be sent unsplit. The splitting arithmetic is `wms_getmap`'s -
imported rather than reimplemented, because its integer-shared window
boundaries are what make a seam exact rather than approximately exact.
"""
from __future__ import annotations

import numpy as np
from rasterio.io import MemoryFile

from data.aerial.drivers.arcgis_mosaic import (
    assert_request_filtered, open_aerial_mosaic_rule,
)
from data.aerial.drivers.raster.footprint import split_footprint
from data.aerial.drivers.raster.wms_getmap import (
    _sub_bbox, raise_for_service_exception, tile_request_grid,
)
from data.aerial.types import NativeRead, NativeRequest, Provenance, Radiometry

#: Below this per-band standard deviation the response carries no image
#: content. Deliberately looser than a bare `== 0` test: the refusal measured
#: live is exactly zero everywhere, but a service that renders its refusal as
#: any flat colour is the same refusal and must be caught the same way. Real
#: aerial photography over 2560 px has a per-band std in the tens.
MIN_BAND_STD = 1e-6


class ArcgisExportError(ValueError):
    """The service answered, but not with usable imagery."""


class ArcgisBlankExportError(ArcgisExportError):
    """A well-formed image carrying no imagery.

    On this route it is what the licence filter looks like from the pixel side:
    ground that only the all-rights-reserved Planet mosaic covers renders as a
    uniform raster once the open-aerial clause is applied. It is an honest
    "nothing this product may publish is here", and it must reach the caller as
    a refusal rather than as 2560 px of black ground.
    """


class ArcgisExportImageRaster:
    name = "arcgis_export_image"

    def __init__(self, band_order: tuple[str, ...] = ("R", "G", "B"),
                 image_format: str = "tiff",
                 max_request_px: int | None = None,
                 timeout: float = 300.0) -> None:
        """Same signature shape as `WmsGetMapRaster` so `raster_for_route` can
        thread the product's declared bands in without a special case.

        There is deliberately no `mosaic_rule` or `where` parameter. The only
        mosaic rule this driver can send is the open-aerial one, because a
        parameter that could send a different one is a parameter through which
        all-rights-reserved pixels eventually arrive.
        """
        self.band_order = tuple(band_order)
        self.image_format = image_format
        self.max_request_px = None if max_request_px is None else int(max_request_px)
        self.timeout = float(timeout)
        self.request_count = 0
        self.last_request_count = 0

    def build_params(self, bbox, width: int, height: int, crs: str) -> dict:
        """The `exportImage` query parameters for one window.

        The mosaic rule is not a caller's choice and is not defaulted - it is
        built here, from `open_aerial_mosaic_rule()`, on every single request.
        """
        epsg = int(str(crs).split(":")[-1])
        params = {
            "bbox": ",".join(f"{v:.6f}" for v in bbox),
            "bboxSR": epsg,
            "imageSR": epsg,
            "size": f"{int(width)},{int(height)}",
            "format": self.image_format,
            "mosaicRule": open_aerial_mosaic_rule(),
            "f": "image",
        }
        # The guard, on the object that is about to be sent rather than on a
        # copy of it or on the intention behind it.
        assert_request_filtered(params)
        return params

    def _fetch_window(self, href: str, bbox, width: int, height: int, crs: str,
                      *, transport):
        params = self.build_params(bbox, width, height, crs)
        url = href.rstrip("/") + "/exportImage?" + _urlencode(params)
        blob = transport.get(url, timeout=self.timeout)
        raise_for_service_exception(blob, url)
        with MemoryFile(blob) as mem, mem.open() as src:
            pixels = np.transpose(src.read(), (1, 2, 0))
            nodata = src.nodata
            if src.crs is not None:
                out_crs = str(src.crs)
                t = src.transform
                transform = (t.a, t.b, t.c, t.d, t.e, t.f)
            else:
                out_crs, transform = None, None
        _raise_for_blank_export(pixels, url)
        if (pixels.shape[0], pixels.shape[1]) != (height, width):
            raise ArcgisExportError(
                f"exportImage to {url} returned {pixels.shape[1]}x"
                f"{pixels.shape[0]} but {width}x{height} was requested; it "
                f"cannot be placed without inventing a resampling")
        return pixels, nodata, out_crs, transform

    def read_native(self, req: NativeRequest, *, transport) -> NativeRead:
        xmin, ymin, xmax, ymax = req.bbox_native
        width = int(round((xmax - xmin) / req.delivered_gsd_m))
        height = int(round((ymax - ymin) / req.delivered_gsd_m))
        crs = req.tile.tile_crs

        if self.max_request_px is None:
            windows = [(0, 0, width, height)]
        else:
            windows = tile_request_grid(width, height, self.max_request_px)

        raw = None
        nodata = ref_crs = ref_transform = None
        for win in windows:
            c0, r0, c1, r1 = win
            sub = _sub_bbox(req.bbox_native, width, height, win)
            pixels, sub_nodata, sub_crs, sub_transform = self._fetch_window(
                req.tile.href, sub, c1 - c0, r1 - r0, crs, transport=transport)
            if len(windows) == 1:
                raw, nodata, ref_crs, ref_transform = (
                    pixels, sub_nodata, sub_crs, sub_transform)
                break
            if raw is None:
                raw = np.empty((height, width, pixels.shape[2]), pixels.dtype)
                nodata, ref_crs, ref_transform = sub_nodata, sub_crs, sub_transform
            raw[r0:r1, c0:c1, :] = pixels
        self.last_request_count = len(windows)
        self.request_count += len(windows)

        if ref_crs is None or ref_transform is None:
            out_crs = crs
            transform = (req.delivered_gsd_m, 0.0, xmin,
                         0.0, -req.delivered_gsd_m, ymax)
        else:
            out_crs, transform = ref_crs, ref_transform

        pixels, valid = split_footprint(raw, self.band_order)
        if nodata is not None:
            valid &= ~np.all(pixels == nodata, axis=2)
        # An all-zero pixel is what this service renders where the open-aerial
        # filter excluded everything. A whole blank response has already been
        # refused above; this catches the partial case - a crop that straddles
        # the edge of a flown project area - so the untouched part is marked
        # absent rather than ingested as black ground.
        valid &= ~np.all(pixels == 0, axis=2)

        prov = Provenance(
            source_id=req.tile.source_id, product_id=req.tile.product_id,
            route_id="arcgis_export_image", tile_id=req.tile.tile_id,
            native_window=(0, 0, width, height), level=None,
            transform=transform, crs=out_crs, source_file_sha256=None,
            licence_ref="", route_rendered=True,
            delivered_gsd_m=req.delivered_gsd_m)
        rad = Radiometry(
            dtype=str(pixels.dtype), bit_depth=8 * pixels.dtype.itemsize,
            nodata=nodata, band_order=self.band_order, colour_space="sRGB",
            scale=(1.0,) * len(self.band_order),
            offset=(0.0,) * len(self.band_order), codec="arcgis_export_image")
        return NativeRead(pixels=pixels, valid=valid, radiometry=rad,
                          provenance=prov)


def _raise_for_blank_export(pixels: np.ndarray, url: str) -> None:
    """Refuse a response in which every band is constant.

    Checked on the RAW response, before the footprint fold, for the same
    reason `wms_getmap.raise_for_blank_response` is: folding an alpha channel
    away first would discard the evidence that the response is blank.
    """
    stds = [float(pixels[:, :, i].std()) for i in range(pixels.shape[2])]
    if all(s < MIN_BAND_STD for s in stds):
        means = [float(pixels[:, :, i].mean()) for i in range(pixels.shape[2])]
        raise ArcgisBlankExportError(
            f"exportImage to {url} returned a constant image - per-band std "
            f"{stds}, mean {means}. With the open-aerial mosaic filter applied "
            f"this is what ground carrying ONLY the all-rights-reserved Planet "
            f"scene renders as (measured 2026-08-03 at Winton and Boulia: "
            f"unfiltered mean 135.29, filtered 0.000). It is a refusal, not "
            f"imagery, and must not be ingested as black ground.")


def _urlencode(params: dict) -> str:
    from urllib.parse import urlencode

    return urlencode(params)
