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
        from data.aerial.drivers.raster.wmts_tile import WmtsTileRaster
        return WmtsTileRaster(**kw)

    if name == "stac":
        from data.aerial.drivers.discovery.stac import StacDiscovery
        return StacDiscovery(**kw)
    if name == "s3_prefix_listing":
        from data.aerial.drivers.discovery.s3_prefix import S3PrefixDiscovery
        return S3PrefixDiscovery(**kw)
    from data.aerial.drivers.discovery.ogc_caps import OgcCapsDiscovery
    return OgcCapsDiscovery(kind=name, **kw)
