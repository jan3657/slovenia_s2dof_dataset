"""Driver protocol and NotImplementedDriver tests.

    python -m pytest data/aerial/tests/test_drivers_base.py -v
"""
from __future__ import annotations

import pytest

from data.aerial.drivers.base import DriverNotImplementedError, NotImplementedDriver
from data.aerial.drivers.registry import get_driver


def test_not_implemented_driver_raises_on_get():
    d = NotImplementedDriver(name="geotiff", axis="raster")
    with pytest.raises(DriverNotImplementedError, match="geotiff"):
        d.read_native(None, transport=None)


def test_not_implemented_driver_names_its_axis():
    d = NotImplementedDriver(name="static_manifest", axis="discovery")
    with pytest.raises(DriverNotImplementedError, match="discovery"):
        d.search((0, 0, 1, 1))


def test_registry_returns_a_real_driver_for_implemented_names():
    from data.aerial.drivers.transport.https import HttpsTransport
    assert isinstance(get_driver("transport", "https"), HttpsTransport)


def test_registry_returns_not_implemented_for_declared_only_names():
    d = get_driver("raster", "geotiff")
    assert isinstance(d, NotImplementedDriver)


def test_registry_rejects_a_name_that_is_not_in_the_schema_enum():
    with pytest.raises(KeyError, match="magic"):
        get_driver("raster", "magic")


def test_registry_passes_kwargs_through():
    from data.aerial.drivers.transport.s3 import S3Transport
    d = get_driver("transport", "s3", auth="requester_pays")
    assert isinstance(d, S3Transport)
    assert d.auth == "requester_pays"


@pytest.mark.xfail(reason="CogRaster lands in Task 10", raises=ModuleNotFoundError)
def test_registry_returns_a_real_driver_for_implemented_raster_names():
    d = get_driver("raster", "cog")
    assert d.name == "cog"


@pytest.mark.xfail(reason="StacDiscovery lands in Task 11", raises=ModuleNotFoundError)
def test_registry_returns_a_real_driver_for_implemented_discovery_names():
    d = get_driver("discovery", "stac")
    assert d.name == "stac"
