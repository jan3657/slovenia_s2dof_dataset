"""Driver protocols for the three composable axes (design §5.2).

Discovery, transport and raster decode are independent. STAC is a discovery
driver; it says nothing about how bytes move or how they are decoded.
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable

from data.aerial.types import NativeRead, NativeRequest, SourceTile


class DriverNotImplementedError(NotImplementedError):
    pass


@runtime_checkable
class TransportDriver(Protocol):
    name: str

    def get(self, href: str, *, byte_range: tuple[int, int] | None = None,
            timeout: float = 60.0) -> bytes: ...

    def open_path(self, href: str) -> str: ...


@runtime_checkable
class RasterDriver(Protocol):
    name: str

    def read_native(self, req: NativeRequest, *, transport: TransportDriver) -> NativeRead: ...


@runtime_checkable
class DiscoveryDriver(Protocol):
    name: str

    def search(self, aoi_wgs84: tuple[float, float, float, float], *,
               vintage: tuple[int, int] | None = None, limit: int = 50) -> list[SourceTile]: ...


class NotImplementedDriver:
    """Placeholder for a driver name that is valid in the schema but has no
    Phase 0 implementation. Declaring it is legal; using it is not."""

    def __init__(self, name: str, axis: str) -> None:
        self.name = name
        self.axis = axis

    def _fail(self):
        raise DriverNotImplementedError(
            f"{self.axis} driver {self.name!r} is declared in the registry but not "
            f"implemented in Phase 0; no product may depend on it")

    def get(self, *a, **kw):        self._fail()
    def open_path(self, *a, **kw):  self._fail()
    def read_native(self, *a, **kw): self._fail()
    def search(self, *a, **kw):     self._fail()
