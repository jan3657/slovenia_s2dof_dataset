"""Name -> driver instance, for all three axes (design §5.2)."""
from __future__ import annotations

from data.aerial.drivers.base import NotImplementedDriver
from data.aerial.sources.schema import (
    DISCOVERY_DRIVERS, IMPLEMENTED_DRIVERS, RASTER_DRIVERS, TRANSPORT_DRIVERS,
)

_VALID = {"discovery": DISCOVERY_DRIVERS,
          "transport": TRANSPORT_DRIVERS,
          "raster": RASTER_DRIVERS}


def get_driver(axis: str, name: str, **kw):
    if axis not in _VALID:
        raise KeyError(f"unknown driver axis {axis!r}")
    if name not in _VALID[axis]:
        raise KeyError(f"{name!r} is not a valid {axis} driver name")
    if name not in IMPLEMENTED_DRIVERS[axis]:
        return NotImplementedDriver(name=name, axis=axis)

    if axis == "transport":
        if name == "https":
            from data.aerial.drivers.transport.https import HttpsTransport
            return HttpsTransport(**kw)
        from data.aerial.drivers.transport.s3 import S3Transport
        return S3Transport(**kw)

    if axis == "raster":
        if name == "cog":
            from data.aerial.drivers.raster.cog import CogRaster
            return CogRaster(**kw)
        if name == "wms_getmap":
            from data.aerial.drivers.raster.wms_getmap import WmsGetMapRaster
            return WmsGetMapRaster(**kw)
        if name == "geotiff":
            from data.aerial.drivers.raster.geotiff_file import GeoTiffFileRaster
            return GeoTiffFileRaster(**kw)
        if name == "wcs_subset":
            from data.aerial.drivers.raster.wcs_subset import WcsSubsetRaster
            return WcsSubsetRaster(**kw)
        from data.aerial.drivers.raster.wmts_tile import WmtsTileRaster
        return WmtsTileRaster(**kw)

    if name == "stac":
        from data.aerial.drivers.discovery.stac import StacDiscovery
        return StacDiscovery(**kw)
    if name == "stac_items":
        from data.aerial.drivers.discovery.stac_items import StacItemsDiscovery
        return StacItemsDiscovery(**kw)
    if name == "stac_static":
        from data.aerial.drivers.discovery.stac_static import StacStaticDiscovery
        return StacStaticDiscovery(**kw)
    if name == "wfs_feature":
        from data.aerial.drivers.discovery.wfs_feature import WfsFeatureDiscovery
        return WfsFeatureDiscovery(**kw)
    if name == "s3_prefix_listing":
        from data.aerial.drivers.discovery.s3_prefix import S3PrefixDiscovery
        return S3PrefixDiscovery(**kw)
    if name == "tile_index":
        from data.aerial.drivers.discovery.tile_index import TileIndexDiscovery
        return TileIndexDiscovery(**kw)
    from data.aerial.drivers.discovery.ogc_caps import OgcCapsDiscovery
    return OgcCapsDiscovery(kind=name, **kw)


def raster_for_route(product, route, **kw):
    """Build a route's raster driver with the PRODUCT's declared bands.

    This is the only sanctioned way to construct a raster driver for ingest.
    `split_footprint` consumes exactly one band beyond the declared list, so a
    driver built without the declaration silently mislabels: an RGB product
    whose response carries a footprint channel would gain a fabricated "N"
    band (the original bug), and a genuine RGBN product read through the
    default ("R","G","B") would have its real N band eaten as a footprint
    mask (its mirror). Threading `product.bands` through removes both by
    construction rather than by remembering to pass a keyword.

    Route-level raster options declared in the registry (e.g. a WMTS `level`)
    are forwarded; explicit **kw wins over both.
    """
    opts = dict(route.raster.model_dump(exclude_none=True))
    opts.pop("driver", None)
    # Measured, recorded - and until 2026-08-07 dropped here, so no route could
    # ever use an overview however well it measured. Only `cog` knows what to
    # do with it; every other driver would reject the keyword.
    fidelity = opts.pop("overview_fidelity", None)
    if route.raster.driver == "cog" and fidelity is not None:
        opts["overview_fidelity"] = fidelity
    opts["band_order"] = tuple(product.bands)
    opts.update(kw)
    return get_driver("raster", route.raster.driver, **opts)
