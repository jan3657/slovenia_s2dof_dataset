"""Download, verify and lock the two GHSL strata rasters (national discovery Task 1).

Run from the repository root:

    python scripts/fetch_strata_layers.py           # build
    python scripts/fetch_strata_layers.py --check   # verify only, exit 1 on drift

Writes, under data/aerial/corpus/strata/:

    built_s_1km.tif      GHS-BUILT-S 2020, built-up surface m2 per 1 km cell
    smod_1km.tif         GHS-SMOD 2020, the degree-of-urbanisation class
    SOURCES.lock.json    url, sha256 AND the grid of each raster

and, under data/aerial/sources/licences/, the JRC copyright text with its
sha256 sidecar, in the same shape LicenceStore already expects.

WHY THE LOCK RECORDS THE GRID, NOT JUST THE BYTES
-------------------------------------------------
Every quota decision in the national pool is a lookup into these two rasters:
how much built-up surface a candidate cell has, and which settlement class it
falls in. The two are read as one grid - same size, same origin, same pixel -
so a cell index means the same thing in both. If JRC republishes with a
different origin or a different width, a sha256 would say "changed" and stop
there, when the thing that matters is WHICH property moved: a recompression is
harmless, a shifted origin silently re-stratifies the whole pool. So the lock
carries width, height, crs, transform, dtype and nodata, and `verify_lock`
reports the grid mismatch before it reports the checksum.

The rasters themselves are derived-but-large (180 MB) and are not committed;
the lockfile is, exactly as the boundary layers do it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path

import certifi
import rasterio
import requests

# Run as `python scripts/fetch_strata_layers.py`, so sys.path[0] is scripts/
# and the repo root is not importable. Every output path below is relative to
# the repo root as well, which is why the cwd is checked rather than guessed.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

STRATA_DIR = Path("data/aerial/corpus/strata")
LICENCE_ROOT = Path("data/aerial/sources/licences")
LOCKFILE_NAME = "SOURCES.lock.json"
BUILT_S_FILENAME = "built_s_1km.tif"
SMOD_FILENAME = "smod_1km.tif"
RETRIEVED_ON = "2026-08-02"

BUILT_S_URL = ("https://jeodpp.jrc.ec.europa.eu/ftp/jrc-opendata/GHSL/"
               "GHS_BUILT_S_GLOBE_R2023A/GHS_BUILT_S_E2020_GLOBE_R2023A_54009_1000/"
               "V1-0/GHS_BUILT_S_E2020_GLOBE_R2023A_54009_1000_V1_0.zip")
SMOD_URL = ("https://jeodpp.jrc.ec.europa.eu/ftp/jrc-opendata/GHSL/"
            "GHS_SMOD_GLOBE_R2023A/GHS_SMOD_E2020_GLOBE_R2023A_54009_1000/"
            "V2-0/GHS_SMOD_E2020_GLOBE_R2023A_54009_1000_V2_0.zip")
LICENCE_URL = ("https://jeodpp.jrc.ec.europa.eu/ftp/jrc-opendata/GHSL/"
               "GHS_SMOD_GLOBE_R2023A/copyright.txt")
LICENCE_SNAPSHOT_ID = f"eu_jrc_ghsl_ccby40@{RETRIEVED_ON}"

# Layer id -> (url, filename in STRATA_DIR). The ids are the lockfile keys.
LAYERS = {
    "ghsl_built_s_2020": (BUILT_S_URL, BUILT_S_FILENAME),
    "ghsl_smod_2020": (SMOD_URL, SMOD_FILENAME),
}

# What the R2023A 1 km global products are documented to be, asserted after the
# download rather than trusted. Both are the same Mollweide grid, which is the
# whole reason a single cell index can address both.
EXPECTED_WIDTH = 36082
EXPECTED_HEIGHT = 18000
EXPECTED_PIXEL_M = 1000.0
# BUILT-S is uint32 m2 and uses the top of the range as NoData (JRC-documented);
# SMOD is a small signed class code and uses -200. Recorded because a stratum
# built over unmasked NoData would read as the most built-up land on Earth.
EXPECTED_NODATA = {
    "ghsl_built_s_2020": 4294967295.0,
    "ghsl_smod_2020": -200.0,
}


def strata_paths() -> tuple[Path, Path]:
    """(built_s, smod), in that order - the pair every stratifier opens."""
    return STRATA_DIR / BUILT_S_FILENAME, STRATA_DIR / SMOD_FILENAME


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class RasterLock:
    """The identity of one strata raster: its bytes AND its grid."""

    url: str
    sha256: str
    width: int
    height: int
    crs: str
    transform: tuple[float, float, float, float, float, float]
    dtype: str
    nodata: float | None

    @classmethod
    def of(cls, path: Path, url: str) -> "RasterLock":
        with rasterio.open(path) as src:
            return cls(url=url, sha256=_sha256(Path(path)),
                       width=src.width, height=src.height,
                       crs=str(src.crs), transform=tuple(src.transform)[:6],
                       dtype=src.dtypes[0], nodata=src.nodata)

    def to_json(self) -> dict:
        return {"url": self.url, "sha256": self.sha256, "width": self.width,
                "height": self.height, "crs": self.crs,
                "transform": list(self.transform), "dtype": self.dtype,
                "nodata": self.nodata}

    @classmethod
    def from_json(cls, payload: dict) -> "RasterLock":
        # transform comes back from JSON as a list; the tuple is what makes two
        # locks compare equal, so the conversion is not cosmetic.
        return cls(url=payload["url"], sha256=payload["sha256"],
                   width=payload["width"], height=payload["height"],
                   crs=payload["crs"],
                   transform=tuple(float(v) for v in payload["transform"]),
                   dtype=payload["dtype"], nodata=payload["nodata"])


def verify_lock(lock: RasterLock, path: Path) -> list[str]:
    """Human-readable problems with `path` against `lock`; empty when clean.

    Grid first, checksum last: a republished raster changes both, and only the
    grid line says whether the pool has to be rebuilt.
    """
    path = Path(path)
    if not path.exists():
        return [f"{path} is missing; run without --check to fetch it"]
    problems = []
    with rasterio.open(path) as src:
        actual = {"width": src.width, "height": src.height, "crs": str(src.crs),
                  "transform": tuple(src.transform)[:6], "dtype": src.dtypes[0],
                  "nodata": src.nodata}
    for field, value in actual.items():
        expected = getattr(lock, field)
        if value != expected:
            problems.append(f"{path.name} {field} changed: {value} != {expected}")
    digest = _sha256(path)
    if digest != lock.sha256:
        problems.append(f"{path.name} sha256 changed: {digest} != {lock.sha256}")
    return problems


def _download(url: str, dest: Path) -> None:
    """Stream `url` to `dest`. BUILT-S is 146 MB - never into memory."""
    with requests.get(url, timeout=600, verify=certifi.where(),
                      stream=True) as resp:
        resp.raise_for_status()
        with open(dest, "wb") as handle:
            for chunk in resp.iter_content(chunk_size=1 << 20):
                handle.write(chunk)


def _get(url: str) -> bytes:
    resp = requests.get(url, timeout=600, verify=certifi.where())
    resp.raise_for_status()
    return resp.content


def extract_single_tif(zip_path: Path, dest: Path) -> None:
    """Extract the one .tif in `zip_path` to `dest`.

    The archive also carries the .tfw, the metadata .xml and a quicklook; if it
    ever carries two rasters, which one we meant is a question for a person.
    """
    with zipfile.ZipFile(zip_path) as archive:
        names = [n for n in archive.namelist() if n.lower().endswith(".tif")]
        if len(names) != 1:
            raise SystemExit(f"expected exactly one .tif in {zip_path.name}, "
                             f"found {names}")
        with archive.open(names[0]) as src, open(dest, "wb") as out:
            shutil.copyfileobj(src, out, length=1 << 20)


def assert_expected_grid(locks: dict[str, RasterLock]) -> None:
    """Refuse anything that is not the 1 km Mollweide grid we designed against.

    Downstream every cell index is shared between the two rasters, so an
    upstream regrid is not a difference to absorb - it is a stop.
    """
    for layer_id, lock in locks.items():
        pixel = (lock.transform[0], -lock.transform[4])
        if (lock.width, lock.height) != (EXPECTED_WIDTH, EXPECTED_HEIGHT):
            raise SystemExit(f"{layer_id} is {lock.width}x{lock.height}, expected "
                             f"{EXPECTED_WIDTH}x{EXPECTED_HEIGHT}; the stratifier "
                             f"was designed against the 1 km global grid")
        if "54009" not in lock.crs:
            raise SystemExit(f"{layer_id} crs is {lock.crs}, expected Mollweide "
                             f"ESRI:54009")
        if pixel != (EXPECTED_PIXEL_M, EXPECTED_PIXEL_M):
            raise SystemExit(f"{layer_id} pixel is {pixel} m, expected "
                             f"{EXPECTED_PIXEL_M} m")
        if lock.nodata != EXPECTED_NODATA[layer_id]:
            raise SystemExit(f"{layer_id} nodata is {lock.nodata}, expected "
                             f"{EXPECTED_NODATA[layer_id]}; an unmasked NoData "
                             f"cell would read as the most built-up land on Earth")
    transforms = {layer_id: lock.transform for layer_id, lock in locks.items()}
    if len(set(transforms.values())) != 1:
        raise SystemExit(f"the two rasters are not cell-aligned: {transforms}")


def archive_licence(snapshot_id: str, url: str, text: str) -> str:
    LICENCE_ROOT.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    (LICENCE_ROOT / f"{snapshot_id}.txt").write_text(text, encoding="utf-8")
    (LICENCE_ROOT / f"{snapshot_id}.json").write_text(
        json.dumps({"snapshot_id": snapshot_id, "source_url": url,
                    "retrieved_on": RETRIEVED_ON, "sha256": digest},
                   indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return digest


def _check(lock_path: Path) -> int:
    if not lock_path.exists():
        print("no SOURCES.lock.json; run without --check first", file=sys.stderr)
        return 1
    locked = json.loads(lock_path.read_text())
    problems = []
    for layer_id, (_, filename) in LAYERS.items():
        if layer_id not in locked:
            problems.append(f"{layer_id} is not in the lockfile")
            continue
        problems += verify_lock(RasterLock.from_json(locked[layer_id]),
                                STRATA_DIR / filename)
    if problems:
        for problem in problems:
            print(problem, file=sys.stderr)
        return 1
    print(f"strata rasters unchanged: {', '.join(sorted(LAYERS))}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true",
                        help="verify the rasters against the lockfile only")
    args = parser.parse_args(argv)
    if Path.cwd().resolve() != _REPO_ROOT:
        raise SystemExit(f"run from the repository root ({_REPO_ROOT}); the "
                         f"output paths are relative to it")
    STRATA_DIR.mkdir(parents=True, exist_ok=True)
    lock_path = STRATA_DIR / LOCKFILE_NAME

    if args.check:
        return _check(lock_path)

    locks = {}
    for layer_id, (url, filename) in LAYERS.items():
        zip_path = STRATA_DIR / f"_{layer_id}.zip"
        print(f"{layer_id}: downloading {url.rsplit('/', 1)[-1]}")
        _download(url, zip_path)
        extract_single_tif(zip_path, STRATA_DIR / filename)
        zip_path.unlink()
        locks[layer_id] = RasterLock.of(STRATA_DIR / filename, url)
    assert_expected_grid(locks)

    lock_path.write_text(json.dumps(
        {layer_id: lock.to_json() for layer_id, lock in sorted(locks.items())},
        indent=2, sort_keys=True) + "\n", encoding="utf-8")

    licence_sha = archive_licence(LICENCE_SNAPSHOT_ID, LICENCE_URL,
                                  _get(LICENCE_URL).decode("utf-8"))
    for layer_id, lock in sorted(locks.items()):
        print(f"{layer_id}: {lock.width}x{lock.height} {lock.crs} {lock.dtype} "
              f"nodata={lock.nodata}")
        print(f"  sha256 {lock.sha256}")
    print("paste into registry.yaml:")
    print(f"  {LICENCE_SNAPSHOT_ID.split('@')[0]}.text_sha256: {licence_sha}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
