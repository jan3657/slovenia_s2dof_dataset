"""Driver protocol and NotImplementedDriver tests.

    python -m pytest data/aerial/tests/test_drivers_base.py -v
"""
from __future__ import annotations

import pytest

from data.aerial.drivers.base import DriverNotImplementedError, NotImplementedDriver
from data.aerial.drivers.registry import get_driver


def test_not_implemented_driver_raises_on_get():
    d = NotImplementedDriver(name="mrf", axis="raster")
    with pytest.raises(DriverNotImplementedError, match="mrf"):
        d.read_native(None, transport=None)


def test_not_implemented_driver_names_its_axis():
    d = NotImplementedDriver(name="static_manifest", axis="discovery")
    with pytest.raises(DriverNotImplementedError, match="discovery"):
        d.search((0, 0, 1, 1))


def test_registry_returns_a_real_driver_for_implemented_names():
    from data.aerial.drivers.transport.https import HttpsTransport
    assert isinstance(get_driver("transport", "https"), HttpsTransport)


def test_registry_returns_not_implemented_for_declared_only_names():
    d = get_driver("raster", "mrf")
    assert isinstance(d, NotImplementedDriver)


def test_registry_rejects_a_name_that_is_not_in_the_schema_enum():
    with pytest.raises(KeyError, match="magic"):
        get_driver("raster", "magic")


def test_registry_passes_kwargs_through():
    from data.aerial.drivers.transport.s3 import S3Transport
    d = get_driver("transport", "s3", auth="requester_pays")
    assert isinstance(d, S3Transport)
    assert d.auth == "requester_pays"


def test_registry_returns_a_real_driver_for_implemented_raster_names():
    d = get_driver("raster", "cog")
    assert d.name == "cog"


def test_registry_returns_a_real_driver_for_implemented_discovery_names():
    d = get_driver("discovery", "stac")
    assert d.name == "stac"


# ── building drivers FROM the registry, so declared bands cannot be lost ──────
def test_raster_for_route_passes_the_products_declared_bands():
    """The mirror of the NIR-mislabel bug. split_footprint eats exactly one
    band beyond the declared list, so a genuine RGBN product read through the
    default ("R","G","B") would have its N band silently consumed as a
    footprint mask. Declared bands must reach the driver."""
    from data.aerial.drivers.registry import raster_for_route
    from data.aerial.sources.schema import AccessRoute, Product

    product = Product(
        id="naip_analytic", geometry="ortho",
        native_gsd_m={"min": 0.6, "max": 0.6}, bands=["R", "G", "B", "N"],
        bit_depth=8, compression={"codec": "deflate", "lossy": False},
        licence="us_naip_pd_attrib@2026-07-29",
        acquisition={"level": "asset", "precision": "day", "provenance": "stac_datetime"},
        training_suitability={"rating": "good", "reasons": ["x"]},
        access_routes=[AccessRoute(
            id="s3_cog", rendered=False, verification="pending", delivered_gsd_m=0.6,
            discovery={"driver": "stac", "endpoint": "https://example.invalid"},
            transport={"driver": "https", "auth": "none"},
            raster={"driver": "cog"})],
    )
    driver = raster_for_route(product, product.access_routes[0])
    assert driver.band_order == ("R", "G", "B", "N")


def test_raster_for_route_carries_rgb_for_an_rgb_product():
    from data.aerial.drivers.registry import raster_for_route
    from data.aerial.sources.schema import AccessRoute, Product

    product = Product(
        id="dof050", geometry="ortho",
        native_gsd_m={"min": 0.5, "max": 0.5}, bands=["R", "G", "B"],
        bit_depth=8, compression={"codec": "jpeg", "quality": 90, "lossy": True},
        licence="si_gurs_ccby40@2026-07-29",
        acquisition={"level": "tile", "precision": "day", "provenance": "ttn5_formula"},
        training_suitability={"rating": "preferred", "reasons": ["x"]},
        access_routes=[AccessRoute(
            id="gurs_wms", rendered=True, verification="pending", delivered_gsd_m=0.5,
            discovery={"driver": "ogc_wms_caps", "endpoint": "https://example.invalid"},
            transport={"driver": "https", "auth": "none"},
            raster={"driver": "wms_getmap"})],
    )
    driver = raster_for_route(product, product.access_routes[0])
    assert driver.band_order == ("R", "G", "B")


def test_raster_for_route_forwards_the_declared_request_ceiling():
    """`raster_for_route` forwards route-level raster options as kwargs, so a
    ceiling declared in registry.yaml must arrive at the driver without the
    caller restating it. it_fvg's 1024 m crops depend on exactly this."""
    from data.aerial.drivers.registry import raster_for_route
    from data.aerial.sources.schema import AccessRoute, Product

    product = Product(
        id="trueorto_1720", geometry="true_ortho",
        native_gsd_m={"min": 0.2, "max": 0.2}, bands=["R", "G", "B"],
        bit_depth=8, compression={"codec": "ecw", "lossy": True},
        licence="it_iodl20@2026-07-30",
        acquisition={"level": "product", "precision": "range",
                     "provenance": "layer_identifier"},
        training_suitability={"rating": "good", "reasons": ["x"]},
        access_routes=[AccessRoute(
            id="irdat_wms", rendered=True, verification="pending", delivered_gsd_m=0.2,
            discovery={"driver": "ogc_wms_caps", "endpoint": "https://example.invalid"},
            transport={"driver": "https", "auth": "none"},
            raster={"driver": "wms_getmap", "max_request_px": 4096})],
    )
    driver = raster_for_route(product, product.access_routes[0], layer="L")
    assert driver.max_request_px == 4096
    assert driver.layer == "L"
