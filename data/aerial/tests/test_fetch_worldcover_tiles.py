"""The WorldCover tile mirror: which tiles, and what the lock has to say.

Refinement is what fills agriculture, forest and mountain - 44% of the design
mix - and it decides each cell from a 10 m WorldCover window. Read remotely
that is one `/vsis3` open per DISTINCT 3 degree tile, several hundred of them
through one institutional proxy, and a national pass wedges: 38 s of CPU, 73
threads, zero open sockets, killed after seven minutes. Read locally it is an
array lookup, exactly as the two GHSL strata rasters already are.

These tests cover the two halves that can go wrong without saying so:

  * the DERIVED TILE LIST. Too few tiles is silent starvation - a cell over a
    tile nobody fetched. The seam is the case that bites: a 3 degree grid cuts
    every footprint here, and a crop is 1024 m wide, so a footprint that merely
    comes NEAR a seam still has crops on the far side of it.
  * the LOCK. Bytes and grid, the same argument `fetch_strata_layers` makes:
    a recompression is harmless, a regrid re-labels the corpus.

Nothing here touches the network. The downloader is injected.
"""
import json

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from scripts import fetch_worldcover_tiles as fwt


def _tile_raster(path, *, width=4, height=4, west=15.0, north=48.0,
                 step=fwt.EXPECTED_PIXEL_DEG, value=40, dtype="uint8"):
    with rasterio.open(path, "w", driver="GTiff", width=width, height=height,
                       count=1, dtype=dtype, crs="EPSG:4326", nodata=0,
                       transform=from_origin(west, north, step, step)) as dst:
        dst.write(np.full((height, width), value, dtype=dtype), 1)
    return path


# --- which tiles a footprint needs ------------------------------------------
def test_a_footprint_well_inside_one_tile_needs_exactly_that_tile():
    assert fwt.tiles_for_footprints([box(16.0, 46.0, 16.5, 46.5)]) == ("N45E015",)


def test_a_footprint_straddling_a_tile_seam_needs_BOTH_tiles():
    """The seam case. The 15 degree E seam runs straight through Slovenia and
    the 3 degree grid cuts every other footprint in the corpus; a footprint
    that lies on one is not covered by either tile alone."""
    assert fwt.tiles_for_footprints([box(14.9, 45.5, 15.1, 45.6)]) == (
        "N45E012", "N45E015")


def test_a_footprint_over_a_tile_CORNER_needs_all_four():
    assert fwt.tiles_for_footprints([box(14.9, 44.9, 15.1, 45.1)]) == (
        "N42E012", "N42E015", "N45E012", "N45E015")


def test_tiles_are_named_from_their_south_west_corner_across_zero():
    """Negative lon/lat floor DOWN, so the tile holding (-0.5, -0.5) is
    S03W003 and not S00W000. A tile named from the wrong corner is a tile that
    does not exist in the bucket, i.e. a silently unfetchable cell."""
    assert fwt.tiles_for_footprints([box(-0.5, -0.5, 0.5, 0.5)]) == (
        "N00E000", "N00W003", "S03E000", "S03W003")


def test_a_footprint_stopping_JUST_short_of_a_seam_still_takes_the_next_tile():
    """A crop is 1024 m wide and is accepted on its CENTRE being inside the
    footprint, so half a crop - plus the two-pixel pad `read_cover_window`
    adds - lands outside. A tile list derived from the bare footprint would
    miss the tile those crops are actually read from, and every one of them
    would fall back to the remote path this task exists to stop using.
    """
    near = box(14.0, 45.5, 14.999, 45.6)          # 111 m short of the seam
    assert "N45E015" in fwt.tiles_for_footprints([near])
    far = box(14.0, 45.5, 14.5, 45.6)             # 39 km short of it
    assert fwt.tiles_for_footprints([far]) == ("N45E012",)


def test_the_tile_list_is_the_union_over_footprints_deduplicated_and_sorted():
    tiles = fwt.tiles_for_footprints([box(16.0, 46.0, 16.5, 46.5),
                                      box(16.1, 46.1, 16.6, 46.6),
                                      box(7.0, 52.0, 7.5, 52.5)])
    assert tiles == ("N45E015", "N51E006")


def test_a_footprint_whose_bounds_touch_but_do_not_cover_a_tile_is_not_padded_into_the_world():
    """The pad is a crop's half-width, not a licence to mirror the globe: the
    real Slovenian footprint's bounds take the two tiles the 15 degree seam
    cuts it into, and nothing else."""
    assert fwt.tiles_for_footprints([box(13.37, 45.42, 16.52, 46.86)]) == (
        "N45E012", "N45E015")


# --- keys, urls, filenames ---------------------------------------------------
def test_a_tiles_url_filename_and_worldcover_key_agree():
    """The file on disk is named exactly as the object's key ends, which is
    what lets the refiner turn a key into a path with no table in between."""
    from data.aerial.corpus.label_cover import worldcover_key

    name = fwt.tile_filename("N45E015", "v200-2021")
    assert fwt.tile_url("N45E015", "v200-2021").endswith(name)
    assert worldcover_key(16.0, 46.0).endswith("/" + name)


def test_an_unknown_version_is_refused_rather_than_guessed():
    with pytest.raises(ValueError):
        fwt.tile_filename("N45E015", "v999-1999")


# --- the lock ---------------------------------------------------------------
def test_the_lock_records_the_grid_and_notices_a_regrid(tmp_path):
    tif = _tile_raster(tmp_path / "a.tif")
    lock = fwt.TileLock.of(tif, url="https://example.invalid/a.tif")
    assert fwt.verify_lock(lock, tif) == []

    _tile_raster(tif, width=5)
    problems = fwt.verify_lock(lock, tif)
    assert problems and "width" in problems[0]


def test_the_lock_notices_a_recompression_that_leaves_the_grid_alone(tmp_path):
    tif = _tile_raster(tmp_path / "a.tif", value=40)
    lock = fwt.TileLock.of(tif, url="https://example.invalid/a.tif")
    _tile_raster(tif, value=10)
    problems = fwt.verify_lock(lock, tif)
    assert problems and "sha256" in problems[-1]


def test_the_lock_notices_a_missing_tile(tmp_path):
    tif = _tile_raster(tmp_path / "a.tif")
    lock = fwt.TileLock.of(tif, url="https://example.invalid/a.tif")
    tif.unlink()
    problems = fwt.verify_lock(lock, tif)
    assert problems and "missing" in problems[0]


def test_a_tile_lock_round_trips_through_json(tmp_path):
    tif = _tile_raster(tmp_path / "a.tif")
    lock = fwt.TileLock.of(tif, url="https://example.invalid/a.tif")
    assert fwt.TileLock.from_json(json.loads(json.dumps(lock.to_json()))) == lock


def test_a_tile_that_is_not_the_worldcover_grid_is_refused(tmp_path):
    """WorldCover is 1/12000 degree in EPSG:4326. A tile that is not - a
    reprojection, a resampled copy, an HTML error page saved as .tif - would
    make every proportion measured off it wrong, and proportions are what pick
    the quota unit."""
    tif = _tile_raster(tmp_path / "a.tif", step=0.01)
    lock = fwt.TileLock.of(tif, url="https://example.invalid/a.tif")
    with pytest.raises(SystemExit):
        fwt.assert_worldcover_grid({"N45E015": lock})


# --- fetching: resumable, and honest about what does not exist --------------
class _Recorder:
    """An injected downloader. `absent` names tiles the bucket does not
    publish, which is most of the ocean."""

    def __init__(self, absent=(), value=40):
        self.absent = set(absent)
        self.value = value
        self.calls = []

    def __call__(self, url, dest):
        self.calls.append(url)
        tile = url.rsplit("_", 2)[-2]
        if tile in self.absent:
            raise fwt.TileNotPublished(f"{url} is 404", status=404)
        _tile_raster(dest, value=self.value)


def test_fetching_writes_a_lock_entry_per_tile(tmp_path):
    download = _Recorder()
    lock = fwt.fetch_tiles(("N45E015", "N45E012"), root=tmp_path,
                           version="v200-2021", locked={}, download=download)
    assert sorted(lock["tiles"]) == ["N45E012", "N45E015"]
    assert lock["tiles"]["N45E015"]["sha256"]
    assert lock["absent"] == {}
    assert len(download.calls) == 2


def test_a_tile_already_present_and_verified_is_not_downloaded_again(tmp_path):
    """Resumable. Several hundred x 85 MB WILL be interrupted."""
    first = fwt.fetch_tiles(("N45E015",), root=tmp_path, version="v200-2021",
                            locked={}, download=_Recorder())
    again = _Recorder()
    second = fwt.fetch_tiles(("N45E015", "N45E012"), root=tmp_path,
                             version="v200-2021", locked=first, download=again)
    assert len(again.calls) == 1, "the tile already on disk was re-fetched"
    assert second["tiles"]["N45E015"] == first["tiles"]["N45E015"]


def test_a_tile_present_but_CORRUPT_is_fetched_again(tmp_path):
    """Skipping on the filename alone would make a truncated download - the
    normal outcome of an interrupted transfer - permanent."""
    first = fwt.fetch_tiles(("N45E015",), root=tmp_path, version="v200-2021",
                            locked={}, download=_Recorder())
    (tmp_path / fwt.tile_filename("N45E015", "v200-2021")).write_bytes(b"truncated")
    again = _Recorder()
    fwt.fetch_tiles(("N45E015",), root=tmp_path, version="v200-2021",
                    locked=first, download=again)
    assert len(again.calls) == 1


def test_a_tile_the_bucket_does_not_publish_is_RECORDED_not_dropped(tmp_path):
    """WorldCover ships land only, so a derived tile over open ocean 404s.
    That is a fact about the tile, not a failure - but it must be written down,
    because the alternative is a run that reads a tile remotely forever, or one
    that cannot tell "we never fetched this" from "there is nothing to fetch".
    """
    download = _Recorder(absent=["S51E177"])
    lock = fwt.fetch_tiles(("N45E015", "S51E177"), root=tmp_path,
                           version="v200-2021", locked={}, download=download)
    assert sorted(lock["tiles"]) == ["N45E015"]
    assert lock["absent"]["S51E177"]["http_status"] == 404
    assert lock["absent"]["S51E177"]["url"].endswith("S51E177_Map.tif")


def test_a_tile_already_known_absent_is_not_asked_for_again(tmp_path):
    first = fwt.fetch_tiles(("S51E177",), root=tmp_path, version="v200-2021",
                            locked={}, download=_Recorder(absent=["S51E177"]))
    again = _Recorder(absent=["S51E177"])
    fwt.fetch_tiles(("S51E177",), root=tmp_path, version="v200-2021",
                    locked=first, download=again)
    assert again.calls == []


def test_the_lock_is_written_after_every_tile_so_an_interruption_keeps_progress(tmp_path):
    """Not cosmetic: a lock written only at the end means an interrupted fetch
    of 176 tiles resumes from zero, because nothing on disk is verifiable."""
    seen = []

    def download(url, dest):
        seen.append(json.loads((tmp_path / fwt.LOCKFILE_NAME).read_text())
                    if (tmp_path / fwt.LOCKFILE_NAME).exists() else {})
        _tile_raster(dest)

    fwt.fetch_tiles(("N45E012", "N45E015"), root=tmp_path,
                    version="v200-2021", locked={}, download=download,
                    lock_path=tmp_path / fwt.LOCKFILE_NAME)
    assert seen[0] == {}
    assert sorted(seen[1].get("tiles", {})) == ["N45E012"]


def test_mirroring_a_SECOND_version_into_one_directory_is_refused(tmp_path):
    """The lock keys tiles by name, and the reader turns a key into a path by
    basename, so a v100 file sitting beside a v200 lock would be read for a
    v200 key. One mirror, one version."""
    lock = fwt.fetch_tiles(("N45E015",), root=tmp_path, version="v200-2021",
                           locked={}, download=_Recorder())
    with pytest.raises(SystemExit):
        fwt.fetch_tiles(("N45E015",), root=tmp_path, version="v100-2020",
                        locked=lock, download=_Recorder())


def test_check_passes_on_a_clean_mirror_and_fails_on_drift(tmp_path):
    lock = fwt.fetch_tiles(("N45E015",), root=tmp_path, version="v200-2021",
                           locked={}, download=_Recorder())
    assert fwt.check_tiles(("N45E015",), root=tmp_path, locked=lock) == []
    _tile_raster(tmp_path / fwt.tile_filename("N45E015", "v200-2021"), value=10)
    assert fwt.check_tiles(("N45E015",), root=tmp_path, locked=lock)


def test_check_names_a_required_tile_the_lock_has_never_heard_of(tmp_path):
    """The silent-starvation guard on this file. A tile the footprints need and
    the lock does not mention is a tile every cell over it will read remotely -
    reported here rather than discovered as a slow national pass."""
    lock = fwt.fetch_tiles(("N45E015",), root=tmp_path, version="v200-2021",
                           locked={}, download=_Recorder())
    problems = fwt.check_tiles(("N45E015", "N48E006"), root=tmp_path, locked=lock)
    assert problems and "N48E006" in problems[0]
