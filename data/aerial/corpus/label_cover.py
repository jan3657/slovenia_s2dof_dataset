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
`python -m data.aerial.corpus.label_cover`. `worldcover_gdal_env` is the one
exception only in appearance - it is configuration for the caller's transport,
opens nothing itself, and is here so that no caller has to reinvent it. See
the liveness note by `COVER_READ_TIMEOUT_S` for what happened when one did.
"""
from __future__ import annotations

import math
import threading
from dataclasses import dataclass, field
from typing import Callable, Iterable, Mapping, Sequence

import numpy as np
from affine import Affine
from rasterio.warp import transform as warp_transform

from data.aerial.corpus.proximity import EARTH_RADIUS_M
from data.aerial.drivers.transport.gdal_net import gdal_network_env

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

# --- liveness (measured 2026-08-01) -----------------------------------------
# The full-scale rehearsal got through fetch at 88% yield and then sat in THIS
# stage for 5 h 24 m on 21 min of CPU, with 63 threads and 10 sockets in
# CLOSE-WAIT. One WorldCover window per crop over /vsis3, read in a serial
# loop: one stalled read is the whole stage, because there is no other worker
# to make progress.
#
# `worldcover_gdal_env` closes the immediate hole - that Env was built without
# any of the timeouts the transport layer already establishes. It is not the
# guarantee, though: the 2026-07-31 fetch wedge happened with those same
# options verified bound and still not firing, because the threads were parked
# below libcurl. The guarantee is the wall-clock deadline below, on the result
# side, which is the only side that can hold one.
#
# 120 s is sized from the READ, not picked. A WorldCover window for a 1 km crop
# is ~250 x 250 uint8 - about 60 kB, plus the COG's header and directory - and
# the 2026-07-31 run labelled 235 crops in 9.7 s, a mean of 0.041 s each. 120 s
# is ~3000x that mean; it still leaves room for a full 30 s connect and a retry
# on a cold, slow endpoint, and it sits below GDAL's own 300 s per-request
# ceiling so that this deadline is what actually fires on a stall.
COVER_READ_TIMEOUT_S = 120.0

# Consecutive stalls after which the stage stops attempting reads at all.
# Every abandoned read leaves a parked thread behind - it cannot be cancelled,
# only left - so without this a dead bucket would cost 250 000 threads and
# 250 000 budgets, which is the same wedge in slow motion. Small for the same
# reason `fetch.DEFAULT_HOST_FAILURE_LIMIT` is: there is exactly one endpoint
# here, so a run of stalls is evidence about the endpoint, not about the crops.
COVER_STALL_LIMIT = 3

_LONLAT_CRS = ("EPSG:4326", "OGC:CRS84", "CRS84")
_M_PER_DEG = math.pi * EARTH_RADIUS_M / 180.0
_CELL_NS_M = _M_PER_DEG * WORLDCOVER_DEG_PER_PIXEL


class CoverReadTimeout(TimeoutError):
    """A WorldCover window read that outlived its wall-clock budget.

    The read is NOT cancelled - nothing below libcurl can be - so the thread it
    is parked on is abandoned. The exception says the stage gave up waiting.
    """


def worldcover_gdal_env() -> dict[str, str]:
    """GDAL config for the anonymous /vsis3 reads this module's live path does.

    The bucket facts are here because this module owns them (bucket, region,
    key layout). The timeouts are NOT here - they come from
    `transport.gdal_net`, the one home, because a fourth copy of them is how
    this stage came to be missing the fix in the first place.

    `GDAL_DISABLE_READDIR_ON_OPEN=EMPTY_DIR` is not a timeout but belongs to
    the same liveness argument: without it GDAL lists the prefix on every open,
    which on a bucket this size is a network round trip per crop for nothing.
    """
    return {"AWS_NO_SIGN_REQUEST": "YES",
            "AWS_DEFAULT_REGION": WORLDCOVER_REGION,
            "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
            **gdal_network_env()}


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
                      timeout_s: float | None = COVER_READ_TIMEOUT_S,
                      ) -> tuple[np.ndarray, Affine, tuple[str, ...]]:
    """Live path, bounded. `open_dataset(key)` must return an open rasterio
    dataset for the WorldCover object; the caller owns the transport (see
    `python -m data.aerial.corpus.label_cover`). Kept behind an injected
    callable so that no unit test can reach the network.

    The read runs on its own DAEMON thread and this call waits on that thread
    rather than doing the work inline; when `timeout_s` expires it raises
    `CoverReadTimeout` and leaves the thread where it is. Be exact about what
    that is: the read is not cancelled and nothing here pretends otherwise -
    an open, a window read, or a name lookup wedged inside libcurl cannot be
    interrupted from Python. What the deadline buys is that the CALLER comes
    back, which is the whole difference between losing a crop and losing a run.
    Daemon, because a non-daemon thread stuck in libcurl would hold the
    interpreter open at exit and turn a partial run into no run at all.

    The bound is on by default and applies to every call site, including
    `_main`: a guard that has to be asked for is the bug this exists for.
    `timeout_s=None` runs the read inline, unbounded, and is for tests that
    need to demonstrate that.
    """
    if timeout_s is None:
        return _read_cover_window(crop_bbox, crop_crs, version=version,
                                  open_dataset=open_dataset)

    box: dict = {}
    done = threading.Event()

    def body() -> None:
        try:
            box["window"] = _read_cover_window(crop_bbox, crop_crs, version=version,
                                               open_dataset=open_dataset)
        except BaseException as exc:              # noqa: BLE001 - re-raised below
            box["error"] = exc
        finally:
            done.set()

    threading.Thread(target=body, name="cover-window", daemon=True).start()
    if not done.wait(timeout_s):
        raise CoverReadTimeout(
            f"WorldCover window for a crop in {crop_crs} exceeded its "
            f"{timeout_s}s budget; the read cannot be cancelled, so its thread "
            f"is abandoned")
    if "error" in box:
        raise box["error"]
    return box["window"]


def _read_cover_window(crop_bbox: tuple[float, float, float, float], crop_crs: str,
                       *, version: str = DEFAULT_WORLDCOVER_VERSION,
                       open_dataset: Callable[[str], object],
                       ) -> tuple[np.ndarray, Affine, tuple[str, ...]]:
    """The read itself. Every network wait in this stage is below this call."""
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


@dataclass(frozen=True)
class CoverLabelReport:
    """What the stage labelled and what it lost.

    `failures` is keyed by crop_id and is deliberately the ONLY record of a
    crop that has no label: there is no entry in `labels` for it, empty or
    otherwise. `timeouts` and `abandoned` separate "this endpoint stalled" from
    "we had already stopped asking", the way `fetch`'s `host_timeouts` and
    `host_circuit_open` do - a report that merged them could not tell a dead
    bucket from a handful of awkward crops.
    """
    labels: dict[str, CoverLabel] = field(default_factory=dict)
    failures: dict[str, str] = field(default_factory=dict)
    timeouts: int = 0
    abandoned: int = 0


def label_crops(crops: Iterable, *, open_dataset: Callable[[str], object],
                version: str = DEFAULT_WORLDCOVER_VERSION,
                timeout_s: float | None = COVER_READ_TIMEOUT_S,
                stall_limit: int = COVER_STALL_LIMIT) -> CoverLabelReport:
    """One cover label per crop, and the stage finishes whatever the endpoint
    does. Each item needs `crop_id`, `bbox` and `crs`.

    A crop whose window cannot be read within `timeout_s` is recorded in
    `failures` and the loop moves on. Losing one crop's cover label is vastly
    better than losing the run - and it costs that crop nothing it was not
    already going to lose: a crop with no label is absent from `labels`, so
    `scene_labels` never sees it, the allocator never sees it and nothing
    ships it. That is the same treatment `MIN_COVERED_FRACTION` gives a crop
    whose window is only partly there. A crop with no measured cover must not
    do BETTER than one with a partial measurement.

    After `stall_limit` consecutive stalls the remaining crops are shed untried
    (`abandoned`), because each abandoned read costs a parked thread that will
    never come back. A read that fails FAST does not count towards it: a bucket
    answering with an error is a bucket that is answering, and only silence is
    evidence that it has gone. `stall_limit=0` disables the shedding.
    """
    labels: dict[str, CoverLabel] = {}
    failures: dict[str, str] = {}
    timeouts = 0
    abandoned = 0
    consecutive_stalls = 0
    for crop in crops:
        if stall_limit and consecutive_stalls >= stall_limit:
            failures[crop.crop_id] = (
                f"CoverReadAbandoned: shed untried after {stall_limit} "
                f"consecutive reads exceeded their {timeout_s}s budget")
            abandoned += 1
            continue
        try:
            codes, transform, keys = read_cover_window(
                crop.bbox, crop.crs, version=version, open_dataset=open_dataset,
                timeout_s=timeout_s)
        except CoverReadTimeout as exc:
            timeouts += 1
            consecutive_stalls += 1
            failures[crop.crop_id] = f"{type(exc).__name__}: {exc}"
            continue
        except Exception as exc:                          # noqa: BLE001
            consecutive_stalls = 0
            failures[crop.crop_id] = f"{type(exc).__name__}: {exc}"
            continue
        consecutive_stalls = 0
        labels[crop.crop_id] = cover_label(
            crop.crop_id, codes, transform, crop_crs=crop.crs,
            crop_bbox=crop.bbox, version=version, keys=keys)
    return CoverLabelReport(labels=labels, failures=failures,
                            timeouts=timeouts, abandoned=abandoned)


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
