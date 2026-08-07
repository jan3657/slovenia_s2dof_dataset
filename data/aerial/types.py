"""Core value types for the aerial source registry.

Every driver, probe and gate speaks in these. They are frozen: a read that has
been produced is a fact, and later stages annotate rather than mutate.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import numpy as np

ACQUISITION_PRECISIONS = ("day", "month", "season", "year", "range")


@dataclass(frozen=True)
class GridSpec:
    crs: str
    transform: tuple[float, float, float, float, float, float]
    width: int
    height: int
    gsd_m: float


@dataclass(frozen=True)
class SourceTile:
    source_id: str
    product_id: str
    tile_id: str
    bbox: tuple[float, float, float, float]
    tile_crs: str
    native_gsd_m: float
    acquired_start: date | None
    acquired_end: date | None
    acquired_precision: str
    href: str

    def __post_init__(self) -> None:
        if self.acquired_precision not in ACQUISITION_PRECISIONS:
            raise ValueError(
                f"acquired_precision {self.acquired_precision!r} not in {ACQUISITION_PRECISIONS}")


@dataclass(frozen=True)
class Radiometry:
    dtype: str
    bit_depth: int
    nodata: float | None
    band_order: tuple[str, ...]
    colour_space: str
    scale: tuple[float, ...]
    offset: tuple[float, ...]
    codec: str


@dataclass(frozen=True)
class Provenance:
    source_id: str
    product_id: str
    route_id: str
    tile_id: str
    native_window: tuple[int, int, int, int]
    level: int | None
    transform: tuple[float, float, float, float, float, float]
    crs: str
    source_file_sha256: str | None
    licence_ref: str
    route_rendered: bool
    delivered_gsd_m: float


@dataclass(frozen=True)
class NativeRequest:
    tile: SourceTile
    bbox_native: tuple[float, float, float, float]
    delivered_gsd_m: float
    level: int | None = None
    # What the corpus wants, as opposed to what the tile holds. Needed so a
    # driver can decide whether a coarser overview would still satisfy the
    # target; None means "do not choose one", which keeps every existing caller
    # reading full resolution.
    target_gsd_m: float | None = None

    def __post_init__(self) -> None:
        if self.delivered_gsd_m <= 0:
            raise ValueError("delivered_gsd_m must be positive")


@dataclass(frozen=True)
class NativeRead:
    pixels: np.ndarray
    valid: np.ndarray
    radiometry: Radiometry
    provenance: Provenance

    def __post_init__(self) -> None:
        if self.pixels.ndim != 3:
            raise ValueError(f"pixels must be (H, W, C), got {self.pixels.shape}")
        if self.valid.dtype != np.bool_:
            raise ValueError("valid mask must be bool")
        if self.valid.shape != self.pixels.shape[:2]:
            raise ValueError(
                f"valid mask {self.valid.shape} does not match pixels {self.pixels.shape[:2]}")
        if self.pixels.shape[2] != len(self.radiometry.band_order):
            raise ValueError(
                f"pixels have {self.pixels.shape[2]} bands but "
                f"band_order declares {len(self.radiometry.band_order)}")


@dataclass(frozen=True)
class TargetRead:
    pixels: np.ndarray
    valid: np.ndarray
    grid: GridSpec
    provenances: tuple[Provenance, ...]

    def __post_init__(self) -> None:
        if self.pixels.ndim != 3:
            raise ValueError(f"pixels must be (H, W, C), got {self.pixels.shape}")
        if self.valid.shape != self.pixels.shape[:2]:
            raise ValueError("valid mask does not match pixels")
        if self.pixels.shape[:2] != (self.grid.height, self.grid.width):
            raise ValueError(
                f"pixels {self.pixels.shape[:2]} do not match grid "
                f"{(self.grid.height, self.grid.width)}")
