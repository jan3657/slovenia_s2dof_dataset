"""ESA WorldCover land-cover proportions per crop, and the transition entropy
parent §7's >=30% quota is computed from (design D5).

WorldCover is 10 m, CC-BY-4.0, anonymous on `s3://esa-worldcover`, and is
already declared in `data/aerial/sources/registry.yaml` as a stratification
source (`esa_worldcover_ccby40@2026-07-29`, versions v100-2020 and v200-2021).
Key layout re-verified by bucket listing 2026-07-30:

    v200/2021/map/ESA_WorldCover_10m_2021_v200_N00E006_Map.tif

3 degree x 3 degree tiles named by their SOUTH-WEST corner.

This is the MEASURED half of design D5's two-source rule: RemoteCLIP proposes
a scene family, and these proportions are what may veto it. Parent §7's >=30%
transition quota is enforced against `entropy_bits`, so the proportions behind
it have to be measured rather than inferred from a scene label.

Proportions are areas, not pixel counts. A WorldCover cell is 1/12000 degree
square, so its ground area is proportional to cos(lat); at 70 N a cell is 34%
of the area of one at the equator. Counting pixels would bias every
proportion in mountainous northern crops.

The crop is a square in ITS OWN projected CRS. Cell centres are transformed
into that CRS and tested against the crop bbox. Reprojecting the crop bbox to
lon/lat and taking the envelope instead would include a wedge of ground
outside the crop wherever the grid is rotated against the meridian.

No unit test in this package touches the network: the live read is behind an
injected `open_dataset` callable, and the S3 transport lives only in
`python -m data.aerial.corpus.label_cover`.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Mapping, Sequence

import numpy as np
from affine import Affine
from rasterio.warp import transform as warp_transform

from data.aerial.corpus.proximity import EARTH_RADIUS_M

WORLDCOVER_CLASSES: dict[int, str] = {
    10: "tree_cover",
    20: "shrubland",
    30: "grassland",
    40: "cropland",
    50: "built_up",
    60: "bare_sparse_vegetation",
    70: "snow_and_ice",
    80: "permanent_water",
    90: "herbaceous_wetland",
    95: "mangroves",
    100: "moss_and_lichen",
}

# (version directory, year) for each version the registry declares.
WORLDCOVER_VERSIONS: dict[str, tuple[str, str]] = {
    "v100-2020": ("v100", "2020"),
    "v200-2021": ("v200", "2021"),
}
DEFAULT_WORLDCOVER_VERSION = "v200-2021"
WORLDCOVER_BUCKET = "esa-worldcover"
WORLDCOVER_REGION = "eu-central-1"
WORLDCOVER_LICENCE_REF = "esa_worldcover_ccby40@2026-07-29"

WORLDCOVER_DEG_PER_PIXEL = 1.0 / 12000.0
TILE_DEG = 3.0

# Decision S4: 1.0 bit is exactly a balanced two-class crop. A single-class
# crop scores 0; a 90/10 crop scores 0.469. Recorded in the dataset card as the
# operationalised threshold behind parent §7's transition quota.
TRANSITION_ENTROPY_BITS = 1.0

# A crop whose WorldCover window is incomplete (missing tile, no-data) must not
# be labelled from the fragment that happens to exist.
MIN_COVERED_FRACTION = 0.95

_LONLAT_CRS = ("EPSG:4326", "OGC:CRS84", "CRS84")
_M_PER_DEG = math.pi * EARTH_RADIUS_M / 180.0
_CELL_NS_M = _M_PER_DEG * WORLDCOVER_DEG_PER_PIXEL


def worldcover_tile_name(lon: float, lat: float) -> str:
    lat_sw = int(math.floor(lat / TILE_DEG) * TILE_DEG)
    lon_sw = int(math.floor(lon / TILE_DEG) * TILE_DEG)
    ns = "N" if lat_sw >= 0 else "S"
    ew = "E" if lon_sw >= 0 else "W"
    return f"{ns}{abs(lat_sw):02d}{ew}{abs(lon_sw):03d}"


def worldcover_key(lon: float, lat: float,
                   version: str = DEFAULT_WORLDCOVER_VERSION) -> str:
    if version not in WORLDCOVER_VERSIONS:
        raise ValueError(f"unknown WorldCover version {version!r}; "
                         f"registry declares {sorted(WORLDCOVER_VERSIONS)}")
    ver, year = WORLDCOVER_VERSIONS[version]
    tile = worldcover_tile_name(lon, lat)
    return f"{ver}/{year}/map/ESA_WorldCover_10m_{year}_{ver}_{tile}_Map.tif"


def worldcover_keys_for_bbox(lonlat_bbox: tuple[float, float, float, float],
                             version: str = DEFAULT_WORLDCOVER_VERSION
                             ) -> tuple[str, ...]:
    """Every tile a crop's lon/lat envelope touches. A crop on a 3 degree
    boundary needs two tiles, or four at a corner."""
    west, south, east, north = lonlat_bbox
    keys: list[str] = []
    lat = math.floor(south / TILE_DEG) * TILE_DEG
    while lat <= north:
        lon = math.floor(west / TILE_DEG) * TILE_DEG
        while lon <= east:
            key = worldcover_key(lon + TILE_DEG / 2.0, lat + TILE_DEG / 2.0, version)
            if key not in keys:
                keys.append(key)
            lon += TILE_DEG
        lat += TILE_DEG
    return tuple(keys)


def shannon_entropy_bits(proportions: Mapping[str, float]) -> float:
    h = 0.0
    for p in proportions.values():
        if p > 0.0:
            h -= p * math.log2(p)
    return h


@dataclass(frozen=True)
class CoverLabel:
    crop_id: str
    proportions: tuple[tuple[str, float], ...]
    entropy_bits: float
    is_transition: bool
    covered_fraction: float
    worldcover_version: str
    worldcover_keys: tuple[str, ...]
    usable: bool

    def proportion(self, name: str) -> float:
        for key, value in self.proportions:
            if key == name:
                return value
        return 0.0

    def group_proportion(self, names: Sequence[str]) -> float:
        return sum(self.proportion(n) for n in names)

    def as_dict(self) -> dict[str, float]:
        return {k: v for k, v in self.proportions}


def _is_lonlat(crs: str) -> bool:
    return crs.upper() in _LONLAT_CRS


def cover_label(crop_id: str, codes: np.ndarray, transform: Affine, *,
                crop_crs: str, crop_bbox: tuple[float, float, float, float],
                version: str = DEFAULT_WORLDCOVER_VERSION,
                keys: Sequence[str] = ()) -> CoverLabel:
    """Area-weighted class proportions of `crop_bbox` (in `crop_crs`) read off
    a WorldCover window `codes` whose geotransform is `transform` in
    EPSG:4326."""
    if codes.ndim != 2:
        raise ValueError(f"codes must be 2-D, got {codes.shape}")
    if version not in WORLDCOVER_VERSIONS:
        raise ValueError(f"unknown WorldCover version {version!r}; "
                         f"registry declares {sorted(WORLDCOVER_VERSIONS)}")
    rows, cols = codes.shape
    col_idx = np.arange(cols) + 0.5
    row_idx = np.arange(rows) + 0.5
    lons = transform.c + transform.a * col_idx
    lats = transform.f + transform.e * row_idx
    lon_grid, lat_grid = np.meshgrid(lons, lats)

    if _is_lonlat(crop_crs):
        xs = lon_grid
        ys = lat_grid
    else:
        xs_l, ys_l = warp_transform("EPSG:4326", crop_crs,
                                    lon_grid.ravel().tolist(),
                                    lat_grid.ravel().tolist())
        xs = np.asarray(xs_l).reshape(codes.shape)
        ys = np.asarray(ys_l).reshape(codes.shape)

    west, south, east, north = crop_bbox
    inside = (xs >= west) & (xs < east) & (ys >= south) & (ys < north)

    # Cell ground area varies as cos(lat); a cell is 9.28 m north-south.
    cell_area = (_CELL_NS_M ** 2) * np.cos(np.radians(lat_grid))
    crop_area = _crop_area_m2(crop_bbox, crop_crs)

    counted: dict[str, float] = {}
    covered_area = 0.0
    for code, name in WORLDCOVER_CLASSES.items():
        mask = inside & (codes == code)
        if not mask.any():
            continue
        area = float(cell_area[mask].sum())
        counted[name] = area
        covered_area += area

    if covered_area > 0.0:
        proportions = {k: v / covered_area for k, v in counted.items()}
    else:
        proportions = {}
    entropy = shannon_entropy_bits(proportions)
    covered_fraction = covered_area / crop_area if crop_area > 0 else 0.0
    usable = covered_fraction >= MIN_COVERED_FRACTION
    return CoverLabel(
        crop_id=crop_id,
        proportions=tuple(sorted(proportions.items())),
        entropy_bits=entropy,
        is_transition=entropy >= TRANSITION_ENTROPY_BITS,
        covered_fraction=covered_fraction,
        worldcover_version=version,
        worldcover_keys=tuple(keys),
        usable=usable,
    )


def _crop_area_m2(bbox: tuple[float, float, float, float], crs: str) -> float:
    west, south, east, north = bbox
    if _is_lonlat(crs):
        mid_lat = (south + north) / 2.0
        return ((east - west) * _M_PER_DEG * math.cos(math.radians(mid_lat))
                * (north - south) * _M_PER_DEG)
    return (east - west) * (north - south)


def read_cover_window(crop_bbox: tuple[float, float, float, float], crop_crs: str,
                      *, version: str = DEFAULT_WORLDCOVER_VERSION,
                      open_dataset: Callable[[str], object],
                      ) -> tuple[np.ndarray, Affine, tuple[str, ...]]:
    """Live path. `open_dataset(key)` must return an open rasterio dataset for
    the WorldCover object; the caller owns the transport (see
    `python -m data.aerial.corpus.label_cover`). Kept behind an injected
    callable so that no unit test can reach the network.
    """
    import rasterio.windows

    west, south, east, north = crop_bbox
    corners_x = [west, east, east, west]
    corners_y = [south, south, north, north]
    if _is_lonlat(crop_crs):
        lons, lats = corners_x, corners_y
    else:
        lons, lats = warp_transform(crop_crs, "EPSG:4326", corners_x, corners_y)
    pad = 2 * WORLDCOVER_DEG_PER_PIXEL
    envelope = (min(lons) - pad, min(lats) - pad, max(lons) + pad, max(lats) + pad)
    keys = worldcover_keys_for_bbox(envelope, version)
    if len(keys) != 1:
        raise NotImplementedError(
            f"crop spans {len(keys)} WorldCover tiles {keys}; mosaic the window "
            f"before calling cover_label")
    with open_dataset(keys[0]) as ds:  # type: ignore[union-attr]
        win = rasterio.windows.from_bounds(*envelope, transform=ds.transform)
        win = win.round_offsets().round_lengths()
        codes = ds.read(1, window=win)
        transform = ds.window_transform(win)
    return codes, transform, keys


def _main(argv: Sequence[str] | None = None) -> int:
    """Explicitly-marked integration path: reads one real WorldCover window
    from the anonymous bucket and prints the resulting label.

        python -m data.aerial.corpus.label_cover --lon 15.5 --lat 46.05
    """
    import argparse

    import boto3
    import rasterio
    from botocore import UNSIGNED
    from botocore.config import Config

    parser = argparse.ArgumentParser()
    parser.add_argument("--lon", type=float, required=True)
    parser.add_argument("--lat", type=float, required=True)
    parser.add_argument("--version", default=DEFAULT_WORLDCOVER_VERSION)
    args = parser.parse_args(argv)

    client = boto3.client("s3", region_name=WORLDCOVER_REGION,
                          config=Config(signature_version=UNSIGNED))
    half = 512.0 / _M_PER_DEG
    bbox = (args.lon - half, args.lat - half, args.lon + half, args.lat + half)

    def opener(key: str):
        body = client.get_object(Bucket=WORLDCOVER_BUCKET, Key=key)["Body"].read()
        return rasterio.MemoryFile(body).open()

    codes, transform, keys = read_cover_window(
        bbox, "EPSG:4326", version=args.version, open_dataset=opener)
    label = cover_label("cli", codes, transform, crop_crs="EPSG:4326",
                        crop_bbox=bbox, version=args.version, keys=keys)
    print(keys[0])
    print(label)
    return 0


if __name__ == "__main__":  # pragma: no cover - integration entry point
    raise SystemExit(_main())
