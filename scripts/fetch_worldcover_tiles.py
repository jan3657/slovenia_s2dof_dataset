"""Mirror the ESA WorldCover tiles the corpus footprints need (Task 14).

Run from the repository root:

    python scripts/fetch_worldcover_tiles.py --plan    # derive + size, no bytes
    python scripts/fetch_worldcover_tiles.py           # fetch (resumable)
    python scripts/fetch_worldcover_tiles.py --check   # verify, exit 1 on drift

Writes, under data/aerial/corpus/worldcover/:

    ESA_WorldCover_10m_2021_v200_<TILE>_Map.tif   one file per needed tile
    SOURCES.lock.json    url, sha256, bytes AND the grid of every tile, plus
                         the tiles the bucket does not publish and why

The licence (CC BY 4.0) is already archived under data/aerial/sources/licences/
as `esa_worldcover_ccby40@2026-07-29` and `esa_worldcover` is already declared
in registry.yaml under `stratification_sources`; both are re-verified here
rather than re-fetched, so this script cannot silently mirror a source the
registry does not carry.

WHY A MIRROR AT ALL
-------------------
Refinement is what fills agriculture (22%), forest (18%) and mountain (4%) -
44% of the design mix - and it decides each drawn cell from a 10 m WorldCover
window. Read remotely that is one `/vsis3` open per DISTINCT 3 degree tile.
Per tile the read path is healthy: 150 scattered reads from one open handle ran
at 21.3 reads/s with zero failures. The number of tiles is what collapses -
CONUS alone spans ~180 of them - and a national refinement pass sat at 38 s of
CPU with 73 threads and ZERO open sockets before it was killed. One tile is
~85 MB on the wire, so the whole set is ~15 GB against a 2 TB budget: it is
far cheaper to hold the tiles than to keep opening them.

This is exactly the shape `scripts/fetch_strata_layers.py` already gives the
two GHSL rasters, which is why stratification is an array lookup rather than a
network read, and the lock here records the same thing for the same reason:
the GRID, not just the bytes. A recompressed tile is harmless; a regridded one
silently re-labels every crop measured off it, and the proportions it measures
are what pick the quota unit.

WHY THE TILE LIST IS PADDED
---------------------------
The list is derived from the release-ready product footprints - the same
geometry `--national` draws over - but a footprint's own outline is not the
right boundary. A crop is 1024 m wide and is accepted on its CENTRE being
inside the footprint, so half a crop hangs outside it, and `read_cover_window`
then pads the window by two more pixels. A footprint that merely comes near a
3 degree seam therefore has crops on the far side of it. Padding by a crop's
half-width is what makes "the mirror holds every tile the pass will read" true
instead of nearly true.

WHAT IS NOT MIRRORED
--------------------
WorldCover ships LAND only, so a tile list derived from geometry necessarily
names some tiles that are entirely ocean and 404 forever. Those are RECORDED in
the lock under `absent`, with the HTTP status, and the reader
(`label_cover.LocalFirstTileOpener`) sheds a cell over one under its own
counter. Dropping them silently would leave a run unable to tell "we never
fetched this" from "there is nothing to fetch", which is the shape of the five
silent-starvation bugs this workstream has already closed.

The tiles themselves are gitignored, like the GHSL rasters. The lockfile is
what git tracks.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import time
from dataclasses import dataclass
from pathlib import Path

# Run as `python scripts/fetch_worldcover_tiles.py`, so sys.path[0] is scripts/
# and the repo root is not importable. Every output path below is relative to
# the repo root as well, which is why the cwd is checked rather than guessed.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from data.aerial.corpus.label_cover import (           # noqa: E402
    DEFAULT_WORLDCOVER_VERSION, TILE_DEG, WORLDCOVER_DEG_PER_PIXEL,
    WORLDCOVER_LICENCE_REF, WORLDCOVER_TILES_DIR, WORLDCOVER_VERSIONS,
    WORLDCOVER_LOCKFILE_NAME as LOCKFILE_NAME, worldcover_tile_name,
)

TILES_DIR = WORLDCOVER_TILES_DIR
LICENCE_ROOT = Path("data/aerial/sources/licences")

#: The anonymous HTTPS face of `s3://esa-worldcover`. HTTPS rather than
#: `/vsis3` deliberately: this is ONE large sequential GET per tile, which is
#: the access pattern the site proxy handles well and the GHSL fetch already
#: relies on. The pattern that collapses is many small ranged reads across many
#: open handles, which is precisely what this mirror exists to stop doing.
TILE_HOST = "https://esa-worldcover.s3.eu-central-1.amazonaws.com"

#: What a WorldCover tile is documented to be, asserted after the download
#: rather than trusted: 3 degrees at 1/12000 degree, EPSG:4326, uint8 classes.
EXPECTED_PIXEL_DEG = WORLDCOVER_DEG_PER_PIXEL
EXPECTED_SIDE_PX = int(round(TILE_DEG / WORLDCOVER_DEG_PER_PIXEL))
EXPECTED_DTYPE = "uint8"

#: How far outside a footprint a crop drawn on it can be read from. Half a
#: crop, because `footprint_index.candidate_cells` accepts a cell on its CENTRE
#: falling inside, plus the two-pixel pad `read_cover_window` puts around the
#: window: 512 m + 19 m = 531 m of ground.
#:
#: The buffer is applied in DEGREES, isotropically, which is the pessimal axis
#: in longitude - one degree of longitude is 111.32 km x cos(lat), so the
#: degree budget a fixed ground distance needs GROWS towards the poles. The
#: corpus reaches 53.9 N (Niedersachsen) and 52.6 S (New Zealand), where
#: cos(lat) ~ 0.59 and 531 m costs 0.0081 degrees. 0.02 is that with ~2.5x
#: margin, and it is cheap to be generous: a tile only enters the list if the
#: buffered footprint actually reaches it, and a tile within 2 km of ground the
#: corpus draws on is a tile with land in it anyway.
TILE_PAD_DEG = 0.02


class TileNotPublished(RuntimeError):
    """The bucket has no such tile. WorldCover ships land only."""

    def __init__(self, message: str, *, status: int) -> None:
        super().__init__(message)
        self.status = status


# --- which tiles ------------------------------------------------------------
def tiles_for_footprints(footprints, *, pad_deg: float = TILE_PAD_DEG
                         ) -> tuple[str, ...]:
    """Every WorldCover tile a drawn crop on any of `footprints` can be read
    from, sorted and deduplicated.

    `footprints` are shapely geometries in lon/lat. A tile is included when the
    footprint, buffered by `pad_deg`, INTERSECTS it - not when the footprint's
    bounding box does. The distinction is worth the intersection test: NAIP's
    per-zone clips and New Zealand's two islands have bounding boxes full of
    ocean, and a box-derived list would mirror tens of gigabytes of it.
    """
    from shapely.geometry import box

    tiles: set[str] = set()
    for footprint in footprints:
        padded = footprint.buffer(pad_deg) if pad_deg else footprint
        west, south, east, north = padded.bounds
        lat = math.floor(south / TILE_DEG) * TILE_DEG
        while lat < north:
            lon = math.floor(west / TILE_DEG) * TILE_DEG
            while lon < east:
                if padded.intersects(box(lon, lat, lon + TILE_DEG,
                                         lat + TILE_DEG)):
                    tiles.add(worldcover_tile_name(lon + TILE_DEG / 2.0,
                                                   lat + TILE_DEG / 2.0))
                lon += TILE_DEG
            lat += TILE_DEG
    return tuple(sorted(tiles))


def national_footprints() -> list:
    """The release-ready product footprints `--national` draws over.

    Taken from `smoke_build.national_plans` rather than re-derived, so the
    mirror cannot cover different ground from the discovery that reads it: a
    footprint added, split per UTM zone or re-filtered there changes this list
    with no edit here.
    """
    import smoke_build as sb
    from data.aerial.probe.runner import ProbeStore
    from data.aerial.sources.loader import load_registry

    plans = sb.national_plans(sb.build_plans(),
                              load_registry(sb.REGISTRY_PATH),
                              ProbeStore(sb.PROBES_PATH))
    return [plan.footprint for plan in plans]


def tile_filename(tile: str, version: str = DEFAULT_WORLDCOVER_VERSION) -> str:
    if version not in WORLDCOVER_VERSIONS:
        raise ValueError(f"unknown WorldCover version {version!r}; "
                         f"registry declares {sorted(WORLDCOVER_VERSIONS)}")
    ver, year = WORLDCOVER_VERSIONS[version]
    return f"ESA_WorldCover_10m_{year}_{ver}_{tile}_Map.tif"


def tile_url(tile: str, version: str = DEFAULT_WORLDCOVER_VERSION) -> str:
    ver, year = WORLDCOVER_VERSIONS[version]
    return f"{TILE_HOST}/{ver}/{year}/map/{tile_filename(tile, version)}"


# --- the lock ---------------------------------------------------------------
def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class TileLock:
    """The identity of one mirrored tile: its bytes AND its grid."""

    url: str
    sha256: str
    bytes: int
    width: int
    height: int
    crs: str
    transform: tuple[float, float, float, float, float, float]
    dtype: str
    nodata: float | None

    @classmethod
    def of(cls, path: Path, url: str) -> "TileLock":
        import rasterio

        path = Path(path)
        with rasterio.open(path) as src:
            return cls(url=url, sha256=_sha256(path),
                       bytes=path.stat().st_size,
                       width=src.width, height=src.height,
                       crs=str(src.crs), transform=tuple(src.transform)[:6],
                       dtype=src.dtypes[0], nodata=src.nodata)

    def to_json(self) -> dict:
        return {"url": self.url, "sha256": self.sha256, "bytes": self.bytes,
                "width": self.width, "height": self.height, "crs": self.crs,
                "transform": list(self.transform), "dtype": self.dtype,
                "nodata": self.nodata}

    @classmethod
    def from_json(cls, payload: dict) -> "TileLock":
        # transform comes back from JSON as a list; the tuple is what makes two
        # locks compare equal, so the conversion is not cosmetic.
        return cls(url=payload["url"], sha256=payload["sha256"],
                   bytes=int(payload["bytes"]),
                   width=payload["width"], height=payload["height"],
                   crs=payload["crs"],
                   transform=tuple(float(v) for v in payload["transform"]),
                   dtype=payload["dtype"], nodata=payload["nodata"])


def verify_lock(lock: TileLock, path: Path) -> list[str]:
    """Human-readable problems with `path` against `lock`; empty when clean.

    Grid first, checksum last, exactly as `fetch_strata_layers.verify_lock`
    does it: a republished tile changes both, and only the grid line says
    whether every proportion measured off it has to be measured again.
    """
    import rasterio

    path = Path(path)
    if not path.exists():
        return [f"{path} is missing; run without --check to fetch it"]
    problems = []
    try:
        with rasterio.open(path) as src:
            actual = {"width": src.width, "height": src.height,
                      "crs": str(src.crs),
                      "transform": tuple(src.transform)[:6],
                      "dtype": src.dtypes[0], "nodata": src.nodata}
    except Exception as exc:                                   # noqa: BLE001
        # A truncated tile is the NORMAL outcome of an interrupted transfer and
        # is unopenable, not merely different. Reported as a problem so the
        # fetch re-downloads it, rather than raised, which would make one bad
        # file stop a resumable job dead.
        return [f"{path.name} is not readable as a raster: {exc}"]
    for field, value in actual.items():
        expected = getattr(lock, field)
        if value != expected:
            problems.append(f"{path.name} {field} changed: {value} != {expected}")
    size = path.stat().st_size
    if size != lock.bytes:
        problems.append(f"{path.name} size changed: {size} != {lock.bytes}")
    digest = _sha256(path)
    if digest != lock.sha256:
        problems.append(f"{path.name} sha256 changed: {digest} != {lock.sha256}")
    return problems


def assert_worldcover_grid(locks: dict[str, TileLock]) -> None:
    """Refuse anything that is not a WorldCover tile.

    A reprojected, resampled or truncated file - or an HTML error page saved
    under a .tif name - would make every class proportion measured off it
    wrong, and the proportions are what choose the quota unit. That is a stop,
    not a difference to absorb.
    """
    for tile, lock in locks.items():
        pixel = (lock.transform[0], -lock.transform[4])
        if "4326" not in lock.crs:
            raise SystemExit(f"{tile} crs is {lock.crs}, expected EPSG:4326")
        if not all(math.isclose(v, EXPECTED_PIXEL_DEG, rel_tol=1e-9)
                   for v in pixel):
            raise SystemExit(f"{tile} pixel is {pixel} degrees, expected "
                             f"{EXPECTED_PIXEL_DEG} (1/12000)")
        if lock.dtype != EXPECTED_DTYPE:
            raise SystemExit(f"{tile} dtype is {lock.dtype}, expected "
                             f"{EXPECTED_DTYPE}; WorldCover codes are the "
                             f"small integers in WORLDCOVER_CLASSES")


def read_lock(path: Path) -> dict:
    path = Path(path)
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def write_lock(path: Path, payload: dict) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


# --- fetching ---------------------------------------------------------------
def fetch_tiles(tiles, *, root: Path, version: str = DEFAULT_WORLDCOVER_VERSION,
                locked: dict | None = None, download,
                lock_path: Path | None = None, log=lambda *a: None) -> dict:
    """Mirror `tiles` into `root`, skipping what is already there and verified.

    RESUMABLE, because several hundred x 85 MB will be interrupted. A tile is
    skipped only when the lock has an entry for it AND the file on disk still
    matches that entry byte for byte - skipping on the filename alone would
    make a truncated download, which is the normal outcome of an interrupted
    transfer, permanent. A tile already recorded as absent upstream is not
    asked for again.

    The lock is rewritten after EVERY tile, not once at the end: a lock written
    at the end means an interrupted fetch resumes from zero, because nothing on
    disk is verifiable without it.

    `download(url, dest)` does the transfer and raises `TileNotPublished` on a
    404; it is injected so no unit test reaches the network.
    """
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    lock_path = (root / LOCKFILE_NAME) if lock_path is None else Path(lock_path)
    locked = {} if locked is None else locked
    # The lock keys tiles by NAME, not by (name, version), because one mirror
    # serves one version - `label_cover` turns a key into a path by basename
    # and would happily read a v100 file for a v200 key. Two versions in one
    # directory is therefore refused rather than half-supported.
    held = locked.get("version")
    if held and held != version and (locked.get("tiles") or locked.get("absent")):
        raise SystemExit(
            f"{lock_path} holds WorldCover {held} and this run asks for "
            f"{version}; one mirror serves one version. Point --version at "
            f"{held}, or mirror the other version into a different directory.")

    out = {"version": version,
           "tiles": dict(locked.get("tiles") or {}),
           "absent": dict(locked.get("absent") or {})}
    for tile in tiles:
        url = tile_url(tile, version)
        path = root / tile_filename(tile, version)
        if tile in out["absent"]:
            log(f"{tile}: absent upstream, recorded")
            continue
        entry = out["tiles"].get(tile)
        if entry is not None and not verify_lock(TileLock.from_json(entry), path):
            log(f"{tile}: present and verified")
            continue
        try:
            download(url, path)
        except TileNotPublished as exc:
            # A fact about the tile, not a failure of the run: WorldCover ships
            # land only. Written down so that the reader can shed a cell over
            # it without a network round trip, and so that a later run can tell
            # "never fetched" from "nothing to fetch".
            out["tiles"].pop(tile, None)
            path.unlink(missing_ok=True)
            out["absent"][tile] = {"url": url, "http_status": exc.status,
                                   "reason": str(exc)}
            log(f"{tile}: not published ({exc.status})")
        else:
            lock = TileLock.of(path, url)
            assert_worldcover_grid({tile: lock})
            out["tiles"][tile] = lock.to_json()
            log(f"{tile}: {lock.bytes} bytes")
        write_lock(lock_path, out)
    return out


def check_tiles(tiles, *, root: Path,
                version: str = DEFAULT_WORLDCOVER_VERSION,
                locked: dict | None = None) -> list[str]:
    """Problems with the mirror, as human-readable lines; empty when clean.

    A required tile the lock has never heard of is the first thing reported.
    That is the silent-starvation guard on this file: such a tile is not an
    error anywhere - the refiner falls back to the remote path and the run
    merely gets slower - so unless it is NAMED here, a mirror built over the
    wrong footprints is indistinguishable from a sluggish endpoint.
    """
    root = Path(root)
    locked = {} if locked is None else locked
    tiles_lock = locked.get("tiles") or {}
    absent = locked.get("absent") or {}
    problems: list[str] = []
    for tile in tiles:
        if tile in absent:
            continue
        entry = tiles_lock.get(tile)
        if entry is None:
            problems.append(
                f"{tile} is needed by the footprints but is not in the "
                f"lockfile; every cell over it would be read remotely")
            continue
        problems += verify_lock(TileLock.from_json(entry),
                                root / tile_filename(tile, version))
    return problems


def _download(url: str, dest: Path) -> None:
    """Stream `url` to `dest`. A tile is ~85 MB - never into memory.

    Downloaded to a `.part` beside the target and renamed on success, so an
    interrupted transfer cannot leave a file that LOOKS complete. `fetch_tiles`
    re-verifies anyway; this just keeps a half-tile from ever being visible.
    """
    import certifi
    import requests

    part = dest.with_suffix(dest.suffix + ".part")
    with requests.get(url, timeout=600, verify=certifi.where(),
                      stream=True) as resp:
        if resp.status_code == 404:
            raise TileNotPublished(f"{url} returned 404", status=404)
        resp.raise_for_status()
        with open(part, "wb") as handle:
            for chunk in resp.iter_content(chunk_size=1 << 20):
                handle.write(chunk)
    part.replace(dest)


def _head_bytes(url: str) -> int | None:
    """Content-Length, or None when the bucket does not publish the tile."""
    import certifi
    import requests

    resp = requests.head(url, timeout=120, verify=certifi.where())
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    return int(resp.headers["Content-Length"])


def assert_licence_archived() -> None:
    """The CC BY 4.0 snapshot the registry names must be on disk and intact.

    Re-verified rather than re-fetched: `esa_worldcover_ccby40@2026-07-29` was
    archived when the stratification source was declared, and mirroring 15 GB
    of a source whose licence text had gone missing under us is exactly the
    provenance hole the LicenceStore exists to close.
    """
    text = LICENCE_ROOT / f"{WORLDCOVER_LICENCE_REF}.txt"
    meta = LICENCE_ROOT / f"{WORLDCOVER_LICENCE_REF}.json"
    if not text.exists() or not meta.exists():
        raise SystemExit(
            f"the licence snapshot {WORLDCOVER_LICENCE_REF} is not archived "
            f"under {LICENCE_ROOT}; WorldCover is CC BY 4.0 and the mirror "
            f"must not exist without it")
    recorded = json.loads(meta.read_text(encoding="utf-8"))["sha256"]
    digest = hashlib.sha256(text.read_bytes()).hexdigest()
    if digest != recorded:
        raise SystemExit(f"{text} sha256 {digest} != {recorded} in {meta}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true",
                        help="verify the mirror against the lockfile only")
    parser.add_argument("--plan", action="store_true",
                        help="derive the tile list and size it with HEAD "
                             "requests; download nothing")
    parser.add_argument("--version", default=DEFAULT_WORLDCOVER_VERSION,
                        choices=sorted(WORLDCOVER_VERSIONS))
    args = parser.parse_args(argv)
    if Path.cwd().resolve() != _REPO_ROOT:
        raise SystemExit(f"run from the repository root ({_REPO_ROOT}); the "
                         f"output paths are relative to it")

    tiles = tiles_for_footprints(national_footprints())
    lock_path = TILES_DIR / LOCKFILE_NAME
    locked = read_lock(lock_path)
    print(f"{len(tiles)} tile(s) needed by the release-ready footprints")

    if args.check:
        assert_licence_archived()
        problems = check_tiles(tiles, root=TILES_DIR, version=args.version,
                               locked=locked)
        if problems:
            for problem in problems:
                print(problem, file=sys.stderr)
            return 1
        held = len(locked.get("tiles") or {})
        absent = len(locked.get("absent") or {})
        print(f"worldcover mirror unchanged: {held} tile(s) on disk, "
              f"{absent} not published upstream")
        return 0

    if args.plan:
        total = 0
        missing = []
        for tile in tiles:
            size = _head_bytes(tile_url(tile, args.version))
            if size is None:
                missing.append(tile)
            else:
                total += size
        print(f"{len(tiles) - len(missing)} published, {len(missing)} not "
              f"published ({', '.join(missing) or 'none'})")
        print(f"{total} bytes total ({total / 1e9:.1f} GB)")
        return 0

    assert_licence_archived()
    TILES_DIR.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    done = {"n": 0}

    def log(message: str) -> None:
        done["n"] += 1
        print(f"  [{done['n']}/{len(tiles)}] {message}", flush=True)

    out = fetch_tiles(tiles, root=TILES_DIR, version=args.version,
                      locked=locked, download=_download, lock_path=lock_path,
                      log=log)
    held = out["tiles"]
    total = sum(entry["bytes"] for entry in held.values())
    print(f"{len(held)} tile(s), {total} bytes ({total / 1e9:.1f} GB), "
          f"{len(out['absent'])} not published upstream, "
          f"in {time.monotonic() - t0:.0f} s")
    print(f"lock: {lock_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
