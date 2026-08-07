"""ESA WorldCover land-cover proportions and the transition entropy that
parent §7's >=30% quota is computed from. Measured, never inferred.

No test here touches the network: every raster is synthesised in memory.

    python -m pytest data/aerial/tests/test_corpus_label_cover.py -v
"""
from __future__ import annotations

import threading
import time

import numpy as np
import pytest
import rasterio.windows
from affine import Affine
from rasterio.transform import from_origin

from data.aerial.corpus.label_cover import (
    COVER_READ_TIMEOUT_S, COVER_STALL_LIMIT, MIN_COVERED_FRACTION,
    TRANSITION_ENTROPY_BITS, WORLDCOVER_CLASSES, WORLDCOVER_REGION,
    CoverLabel, CoverReadTimeout, cover_label, label_crops, read_cover_window,
    shannon_entropy_bits, worldcover_gdal_env, worldcover_key,
    worldcover_keys_for_bbox, worldcover_tile_name,
)

DEG = 1.0 / 12000.0
# A 240 x 240 window at (15.0 E, 46.02 N) spans lon 15.0-15.02, lat 46.0-46.02.
# CROP sits comfortably inside it, so every cell the crop needs exists.
CROP = (15.004, 46.004, 15.016, 46.016)


def _window(codes_2d: np.ndarray, west: float = 15.0, north: float = 46.02):
    """A WorldCover-shaped window: EPSG:4326, 1/12000 degree cells."""
    return codes_2d.astype(np.uint8), from_origin(west, north, DEG, DEG)


def _uniform_window(code: int, *, n: int = 240):
    return _window(np.full((n, n), code, dtype=np.uint8))


# -- tile naming ---------------------------------------------------------
def test_tile_name_uses_the_south_west_corner_on_a_three_degree_grid():
    assert worldcover_tile_name(16.4, 46.1) == "N45E015"


def test_tile_name_in_the_southern_and_western_hemispheres():
    assert worldcover_tile_name(-60.5, -0.5) == "S03W063"


def test_key_matches_the_published_layout():
    assert worldcover_key(6.5, 0.5, "v200-2021") == (
        "v200/2021/map/ESA_WorldCover_10m_2021_v200_N00E006_Map.tif")


def test_v100_key_uses_the_2020_year():
    assert worldcover_key(15.5, 46.5, "v100-2020") == (
        "v100/2020/map/ESA_WorldCover_10m_2020_v100_N45E015_Map.tif")


def test_unknown_version_is_refused():
    with pytest.raises(ValueError, match="unknown WorldCover version"):
        worldcover_key(15.5, 46.5, "v300-2099")


def test_a_bbox_straddling_a_tile_boundary_needs_both_tiles():
    keys = worldcover_keys_for_bbox((14.99, 46.0, 15.01, 46.02), "v200-2021")
    assert len(keys) == 2
    assert any("N45E012" in k for k in keys)
    assert any("N45E015" in k for k in keys)


# -- entropy -------------------------------------------------------------
def test_single_class_has_zero_entropy():
    assert shannon_entropy_bits({"tree_cover": 1.0}) == pytest.approx(0.0)


def test_balanced_two_class_is_exactly_one_bit():
    assert shannon_entropy_bits(
        {"tree_cover": 0.5, "cropland": 0.5}) == pytest.approx(1.0)


def test_ninety_ten_is_below_the_transition_threshold():
    h = shannon_entropy_bits({"tree_cover": 0.9, "cropland": 0.1})
    assert h == pytest.approx(0.4689955935, rel=1e-9)
    assert h < TRANSITION_ENTROPY_BITS


def test_zero_proportions_do_not_contribute():
    assert shannon_entropy_bits(
        {"tree_cover": 0.5, "cropland": 0.5, "built_up": 0.0}
    ) == pytest.approx(1.0)


# -- proportions ---------------------------------------------------------
def test_uniform_forest_crop_is_all_tree_cover():
    codes, transform = _uniform_window(10)
    label = cover_label("crop_a", codes, transform, crop_crs="EPSG:4326",
                        crop_bbox=CROP, version="v200-2021", keys=("k",))
    assert label.proportion("tree_cover") == pytest.approx(1.0)
    assert label.entropy_bits == pytest.approx(0.0)
    assert label.is_transition is False
    assert label.usable is True
    assert label.covered_fraction == pytest.approx(1.0, abs=1e-6)


def test_half_and_half_crop_is_a_transition():
    n = 240
    arr = np.full((n, n), 10, dtype=np.uint8)
    arr[:, n // 2:] = 40
    codes, transform = _window(arr)
    label = cover_label("crop_b", codes, transform, crop_crs="EPSG:4326",
                        crop_bbox=CROP, version="v200-2021", keys=("k",))
    assert label.proportion("tree_cover") == pytest.approx(0.5, abs=0.005)
    assert label.proportion("cropland") == pytest.approx(0.5, abs=0.005)
    assert label.entropy_bits == pytest.approx(1.0, abs=0.001)
    assert label.is_transition is True


def test_proportions_sum_to_one_and_are_sorted():
    n = 240
    arr = np.full((n, n), 50, dtype=np.uint8)
    arr[:40] = 10
    arr[40:60] = 80
    codes, transform = _window(arr)
    label = cover_label("crop_c", codes, transform, crop_crs="EPSG:4326",
                        crop_bbox=CROP, version="v200-2021", keys=("k",))
    assert sum(p for _, p in label.proportions) == pytest.approx(1.0)
    assert [name for name, _ in label.proportions] == sorted(
        name for name, _ in label.proportions)
    assert label.proportion("permanent_water") == pytest.approx(0.0833, abs=0.005)


def test_group_proportion_sums_named_classes():
    n = 240
    arr = np.full((n, n), 10, dtype=np.uint8)
    arr[:, n // 2:] = 20
    codes, transform = _window(arr)
    label = cover_label("crop_d", codes, transform, crop_crs="EPSG:4326",
                        crop_bbox=CROP, version="v200-2021", keys=("k",))
    assert label.group_proportion(("tree_cover", "shrubland")) == pytest.approx(1.0)
    assert label.group_proportion(("built_up",)) == pytest.approx(0.0)


def test_a_window_that_does_not_cover_the_crop_is_unusable():
    """A crop whose WorldCover tile is missing must not be silently labelled
    from the fragment that happens to exist."""
    codes, transform = _uniform_window(10, n=20)
    label = cover_label("crop_e", codes, transform, crop_crs="EPSG:4326",
                        crop_bbox=CROP, version="v200-2021", keys=("k",))
    assert label.usable is False
    assert label.covered_fraction < MIN_COVERED_FRACTION


def test_unmapped_class_codes_are_excluded_from_the_covered_area():
    n = 240
    arr = np.full((n, n), 10, dtype=np.uint8)
    arr[:120] = 0  # WorldCover no-data over the northern half of the crop
    codes, transform = _window(arr)
    label = cover_label("crop_f", codes, transform, crop_crs="EPSG:4326",
                        crop_bbox=CROP, version="v200-2021", keys=("k",))
    assert label.covered_fraction == pytest.approx(0.5, abs=0.01)
    assert label.usable is False
    assert label.proportion("tree_cover") == pytest.approx(1.0)


def test_a_projected_crop_selects_only_the_cells_inside_its_own_square():
    """The crop is a 1024 m square in EPSG:32633. Cells outside it must not
    count even though they sit inside the window, which is why membership is
    tested by transforming cell centres into the crop's CRS."""
    n = 400
    arr = np.full((n, n), 10, dtype=np.uint8)
    arr[:, 300:] = 40  # cropland east of lon 15.005, outside the crop
    codes, transform = _window(arr, west=14.98, north=46.07)
    label = cover_label("crop_g", codes, transform, crop_crs="EPSG:32633",
                        crop_bbox=(499_000.0, 5_100_000.0, 500_024.0, 5_101_024.0),
                        version="v200-2021", keys=("k",))
    assert label.proportion("tree_cover") == pytest.approx(1.0)
    assert label.proportion("cropland") == pytest.approx(0.0)
    assert label.covered_fraction == pytest.approx(0.994, abs=0.01)
    assert label.usable is True


def test_cos_lat_weighting_is_not_a_pixel_count():
    """Two half-crops of equal PIXEL count but different latitude have
    different ground area. Counting pixels would report 50/50; measuring area
    must not."""
    n = 240
    arr = np.full((n, n), 10, dtype=np.uint8)
    arr[120:] = 40  # southern half of the window
    codes, transform = _window(arr, west=15.0, north=70.02)
    crop = (15.004, 70.004, 15.016, 70.016)
    label = cover_label("crop_i", codes, transform, crop_crs="EPSG:4326",
                        crop_bbox=crop, version="v200-2021", keys=("k",))
    north_half, south_half = label.proportion("tree_cover"), label.proportion("cropland")
    assert north_half + south_half == pytest.approx(1.0)
    # The southern (cropland) half is at lower latitude, so its cells cover
    # more ground: it must come out strictly the larger share.
    assert south_half > north_half
    assert south_half == pytest.approx(0.5, abs=0.001)


def test_every_class_code_has_a_name():
    assert set(WORLDCOVER_CLASSES) == {10, 20, 30, 40, 50, 60, 70, 80, 90, 95, 100}
    assert len(set(WORLDCOVER_CLASSES.values())) == 11


def test_cover_label_is_frozen():
    codes, transform = _uniform_window(10)
    label = cover_label("crop_h", codes, transform, crop_crs="EPSG:4326",
                        crop_bbox=CROP, version="v200-2021", keys=("k",))
    assert isinstance(label, CoverLabel)
    with pytest.raises(Exception):
        label.entropy_bits = 3.0


# -- the live path, with the transport injected --------------------------
class _FakeDataset:
    """Stands in for an open rasterio dataset. Its presence is the point:
    `read_cover_window` must reach its raster only through the injected
    opener, so a unit test can exercise the live path without a network."""

    def __init__(self, codes: np.ndarray, transform: Affine):
        self.codes = codes
        self.transform = transform
        self.reads: list[tuple[int, int, int, int]] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, band: int, window):
        r0 = int(window.row_off)
        c0 = int(window.col_off)
        self.reads.append((r0, c0, int(window.height), int(window.width)))
        return self.codes[r0:r0 + int(window.height), c0:c0 + int(window.width)]

    def window_transform(self, window):
        return rasterio.windows.transform(window, self.transform)


def test_read_cover_window_uses_only_the_injected_opener():
    codes = np.full((3600, 3600), 10, dtype=np.uint8)
    codes[:, 1800:] = 40
    transform = from_origin(15.0, 46.3, DEG, DEG)
    opened: list[str] = []
    ds = _FakeDataset(codes, transform)

    def opener(key: str):
        opened.append(key)
        return ds

    window, win_transform, keys = read_cover_window(
        CROP, "EPSG:4326", version="v200-2021", open_dataset=opener)
    assert opened == list(keys)
    assert keys == ("v200/2021/map/ESA_WorldCover_10m_2021_v200_N45E015_Map.tif",)
    # The window is a small neighbourhood of the crop, not the whole tile.
    assert window.shape[0] < 200 and window.shape[1] < 200
    label = cover_label("crop_live", window, win_transform, crop_crs="EPSG:4326",
                        crop_bbox=CROP, version="v200-2021", keys=keys)
    assert label.usable is True
    assert label.proportion("tree_cover") == pytest.approx(1.0)


# -- the multi-tile mosaic (V2.3 §4.4) ------------------------------------
#
# 0.31% of crops sit on a 3-degree tile seam (9 of 2,907 on the measured
# subsample) and used to be refused with NotImplementedError. The WorldCover
# grid is global and fixed - 1/12000-degree cells, tile origins at whole
# multiples of 3 degrees - so a window crossing a seam is the same array read
# piecewise from each tile.

class _Tile:
    """A synthetic WorldCover tile of one uniform class code.

    Generates each requested window instead of holding the 36000 x 36000
    array a real tile decodes to; what the mosaic needs from a dataset is its
    transform, its pixel extent and a windowed read, and those are exact here.
    """

    def __init__(self, code: int, transform: Affine,
                 width: int = 36000, height: int = 36000):
        self.code = code
        self.transform = transform
        self.width = width
        self.height = height

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, band: int, window):
        assert window.col_off >= 0 and window.row_off >= 0
        assert window.col_off + window.width <= self.width
        assert window.row_off + window.height <= self.height
        return np.full((int(window.height), int(window.width)), self.code,
                       dtype=np.uint8)


def _mosaic_opener(codes_by_tile: dict):
    """key -> synthetic tile on the real WorldCover grid; a tile not in the
    mapping raises `WorldCoverTileAbsent`, the same refusal
    `LocalFirstTileOpener` gives for a tile the bucket does not publish."""
    from data.aerial.corpus.label_cover import (
        WorldCoverTileAbsent, tile_name_of_key,
    )

    opened: list[str] = []

    def opener(key: str):
        tile = tile_name_of_key(key)
        opened.append(tile)
        if tile not in codes_by_tile:
            raise WorldCoverTileAbsent(f"tile {tile} is not published")
        lat_sw = int(tile[1:3]) * (1 if tile[0] == "N" else -1)
        lon_sw = int(tile[4:7]) * (1 if tile[3] == "E" else -1)
        return _Tile(codes_by_tile[tile],
                     from_origin(lon_sw, lat_sw + 3, DEG, DEG))

    opener.opened = opened
    return opener


def test_a_crop_on_a_vertical_seam_is_mosaicked_from_both_tiles():
    """Two tiles east-west of the lon 15 seam, half the crop in each."""
    opener = _mosaic_opener({"N45E012": 10, "N45E015": 40})
    bbox = (14.994, 46.004, 15.006, 46.016)
    codes, transform, keys = read_cover_window(bbox, "EPSG:4326",
                                               version="v200-2021",
                                               open_dataset=opener)
    assert len(keys) == 2
    assert sorted(opener.opened) == ["N45E012", "N45E015"]
    label = cover_label("seam_v", codes, transform, crop_crs="EPSG:4326",
                        crop_bbox=bbox, version="v200-2021", keys=keys)
    assert label.usable is True
    assert label.covered_fraction == pytest.approx(1.0, abs=1e-6)
    assert label.proportion("tree_cover") == pytest.approx(0.5, abs=0.01)
    assert label.proportion("cropland") == pytest.approx(0.5, abs=0.01)


def test_a_crop_on_a_horizontal_seam_is_mosaicked_from_both_tiles():
    """Two tiles north-south of the lat 45 seam."""
    opener = _mosaic_opener({"N42E015": 10, "N45E015": 40})
    bbox = (15.004, 44.994, 15.016, 45.006)
    codes, transform, keys = read_cover_window(bbox, "EPSG:4326",
                                               version="v200-2021",
                                               open_dataset=opener)
    assert len(keys) == 2
    label = cover_label("seam_h", codes, transform, crop_crs="EPSG:4326",
                        crop_bbox=bbox, version="v200-2021", keys=keys)
    assert label.usable is True
    assert label.covered_fraction == pytest.approx(1.0, abs=1e-6)
    # The two halves differ only by cos(lat) across 0.012 degrees.
    assert label.proportion("tree_cover") == pytest.approx(0.5, abs=0.01)
    assert label.proportion("cropland") == pytest.approx(0.5, abs=0.01)


def test_a_crop_on_a_tile_corner_is_mosaicked_from_all_four_tiles():
    opener = _mosaic_opener({"N42E012": 10, "N42E015": 40,
                             "N45E012": 50, "N45E015": 80})
    bbox = (14.994, 44.994, 15.006, 45.006)
    codes, transform, keys = read_cover_window(bbox, "EPSG:4326",
                                               version="v200-2021",
                                               open_dataset=opener)
    assert len(keys) == 4
    label = cover_label("corner", codes, transform, crop_crs="EPSG:4326",
                        crop_bbox=bbox, version="v200-2021", keys=keys)
    assert label.usable is True
    assert label.covered_fraction == pytest.approx(1.0, abs=1e-6)
    for name in ("tree_cover", "cropland", "built_up", "permanent_water"):
        assert label.proportion(name) == pytest.approx(0.25, abs=0.01)


def test_a_missing_tile_is_a_missing_portion_not_a_guess():
    """One of the two tiles is not published. The half that exists is read;
    the other half stays no-data, so `covered_fraction` says exactly how much
    ground the label is standing on and `usable` refuses the fragment."""
    opener = _mosaic_opener({"N45E012": 10})
    bbox = (14.994, 46.004, 15.006, 46.016)
    codes, transform, keys = read_cover_window(bbox, "EPSG:4326",
                                               version="v200-2021",
                                               open_dataset=opener)
    assert len(keys) == 2
    label = cover_label("partial", codes, transform, crop_crs="EPSG:4326",
                        crop_bbox=bbox, version="v200-2021", keys=keys)
    assert label.covered_fraction == pytest.approx(0.5, abs=0.01)
    assert label.usable is False
    # ...and the labelled half is labelled from what was actually read.
    assert label.proportion("tree_cover") == pytest.approx(1.0)


def test_a_window_whose_every_tile_is_absent_raises_like_the_single_tile_path():
    from data.aerial.corpus.label_cover import WorldCoverTileAbsent

    opener = _mosaic_opener({})
    with pytest.raises(WorldCoverTileAbsent):
        read_cover_window((14.994, 46.004, 15.006, 46.016), "EPSG:4326",
                          version="v200-2021", open_dataset=opener)


def test_a_transport_error_on_one_tile_still_fails_the_crop():
    """Only `WorldCoverTileAbsent` is a missing portion. Anything else is
    evidence about the endpoint and must propagate, not fade into a low
    covered_fraction."""
    good = _mosaic_opener({"N45E012": 10, "N45E015": 40})

    def opener(key: str):
        if "N45E015" in key:
            raise OSError("bucket said no")
        return good(key)

    with pytest.raises(OSError, match="bucket said no"):
        read_cover_window((14.994, 46.004, 15.006, 46.016), "EPSG:4326",
                          version="v200-2021", open_dataset=opener)


def test_a_two_tile_crop_now_gets_a_label_through_label_crops():
    """The stage-level path: what used to be a counted failure is a label."""
    opener = _mosaic_opener({"N45E012": 10, "N45E015": 40})
    crops = [_Crop("crop_seam", bbox=(14.994, 46.004, 15.006, 46.016))]
    report = label_crops(crops, open_dataset=opener, version="v200-2021",
                         timeout_s=None)
    assert report.failures == {}
    assert report.labels["crop_seam"].usable is True


# One of the 9 real seam crops the 2,907-crop subsample measured
# (round-2 T2). Reads the true tiles off the local mirror, so it runs only
# where `scripts/fetch_worldcover_tiles.py` has put them (or
# AERIAL_WORLDCOVER_DIR points at a mirror that has).
_REAL_SEAM_CROP = "naip_pc__epsg26915__458_4866"
_REAL_SEAM_TILES = ("N42W096", "N45W096")


def _mirror_has(tiles) -> bool:
    from data.aerial.corpus.label_cover import worldcover_tiles_dir

    root = worldcover_tiles_dir()
    return all(any(root.glob(f"*_{t}_Map.tif")) for t in tiles)


@pytest.mark.skipif(not _mirror_has(_REAL_SEAM_TILES),
                    reason=f"local WorldCover mirror lacks {_REAL_SEAM_TILES}")
def test_a_real_seam_crop_from_the_measured_nine_labels_off_the_mirror():
    from data.aerial.corpus.label_cover import LocalFirstTileOpener
    from data.aerial.corpus.lattice import cell_bbox, crop_cell_from_id

    _, cell = crop_cell_from_id(_REAL_SEAM_CROP)
    bbox = cell_bbox(cell)
    opener = LocalFirstTileOpener(remote_opener=_never)
    codes, transform, keys = read_cover_window(bbox, cell.crs,
                                               open_dataset=opener)
    assert len(keys) == 2
    assert sorted(tile.rsplit("_", 2)[-2] for tile in keys) == \
        sorted(_REAL_SEAM_TILES)
    label = cover_label(_REAL_SEAM_CROP, codes, transform, crop_crs=cell.crs,
                        crop_bbox=bbox, keys=keys)
    assert label.usable is True
    assert label.covered_fraction == pytest.approx(1.0, abs=0.01)
    assert sum(p for _, p in label.proportions) == pytest.approx(1.0)


# ── a stalled window read must not stall the stage ───────────────────────────
#
# Measured 2026-08-01: the full-scale rehearsal got through fetch and then sat
# in LABELLING for 5 h 24 m on 21 min of CPU, 63 threads, 10 sockets in
# CLOSE-WAIT. The stage reads one WorldCover window per crop over /vsis3 - a
# GDAL network path with no default timeout - in a SERIAL loop, so one wedged
# read is the whole stage. The same fixtures as above; still no network.

class _Crop:
    """The three fields `label_crops` needs off a CropCandidate."""

    def __init__(self, crop_id: str, bbox=CROP, crs: str = "EPSG:4326"):
        self.crop_id = crop_id
        self.bbox = bbox
        self.crs = crs


class _Opener:
    """An injected transport whose chosen calls block the way libcurl does.

    `stall_on` is a set of 0-based call indices. A stalled call parks until the
    test releases it, which is exactly what the deadline has to survive: the
    read cannot be cancelled, only abandoned.
    """

    def __init__(self, codes: np.ndarray, transform: Affine, *, stall_on=(),
                 raise_on=()):
        self.codes = codes
        self.transform = transform
        self.stall_on = set(stall_on)
        self.raise_on = set(raise_on)
        self.calls = 0
        self.release = threading.Event()
        self._lock = threading.Lock()

    def __call__(self, key: str):
        with self._lock:
            index = self.calls
            self.calls += 1
        if index in self.stall_on:
            self.release.wait(30)
        elif index in self.raise_on:
            raise OSError("bucket said no")
        return _FakeDataset(self.codes, self.transform)


def _opener(**kw) -> _Opener:
    codes = np.full((3600, 3600), 10, dtype=np.uint8)
    return _Opener(codes, from_origin(15.0, 46.3, DEG, DEG), **kw)


def test_the_cover_read_budget_is_finite_by_default():
    """The default has to be the bound. A guard that only fires when a caller
    remembers to ask for it is the bug this exists for."""
    assert 0 < COVER_READ_TIMEOUT_S < 3600
    assert COVER_STALL_LIMIT >= 1


def test_the_worldcover_env_carries_the_shared_gdal_network_timeouts():
    """The stage built its own `rasterio.Env` and never received the timeouts
    the transport layer already established, so /vsis3 reads were unbounded.
    The values must come from the one shared home, not a fourth copy."""
    from data.aerial.drivers.transport.gdal_net import gdal_network_env

    env = worldcover_gdal_env()
    assert env["AWS_NO_SIGN_REQUEST"] == "YES"
    assert env["AWS_DEFAULT_REGION"] == WORLDCOVER_REGION
    assert env["GDAL_DISABLE_READDIR_ON_OPEN"] == "EMPTY_DIR"
    for key, value in gdal_network_env().items():
        assert env[key] == value
    assert int(env["GDAL_HTTP_TIMEOUT"]) > 0
    assert int(env["GDAL_HTTP_CONNECTTIMEOUT"]) > 0


def test_a_stalled_window_read_gives_up_within_its_budget():
    opener = _opener(stall_on=(0,))
    try:
        t0 = time.monotonic()
        with pytest.raises(CoverReadTimeout):
            read_cover_window(CROP, "EPSG:4326", version="v200-2021",
                              open_dataset=opener, timeout_s=0.2)
        assert time.monotonic() - t0 < 10.0
    finally:
        opener.release.set()


def test_a_healthy_read_is_unaffected_by_the_deadline():
    opener = _opener()
    codes, transform, keys = read_cover_window(
        CROP, "EPSG:4326", version="v200-2021", open_dataset=opener,
        timeout_s=COVER_READ_TIMEOUT_S)
    label = cover_label("crop_ok", codes, transform, crop_crs="EPSG:4326",
                        crop_bbox=CROP, version="v200-2021", keys=keys)
    assert label.usable is True
    assert opener.calls == 1


def test_a_stalled_crop_is_a_failure_and_the_stage_keeps_going():
    opener = _opener(stall_on=(1,))
    crops = [_Crop("crop_1"), _Crop("crop_2"), _Crop("crop_3")]
    try:
        t0 = time.monotonic()
        report = label_crops(crops, open_dataset=opener, version="v200-2021",
                             timeout_s=0.2)
        assert time.monotonic() - t0 < 10.0
    finally:
        opener.release.set()

    assert sorted(report.labels) == ["crop_1", "crop_3"]
    assert list(report.failures) == ["crop_2"]
    assert report.timeouts == 1
    assert report.abandoned == 0
    assert "CoverReadTimeout" in report.failures["crop_2"]


def test_a_crop_whose_read_timed_out_is_absent_not_defaulted():
    """`label_cover.MIN_COVERED_FRACTION` already refuses to label a crop from
    the fragment of a window that happens to exist. A crop with NO window must
    not do better than one with a partial window: it gets no entry at all, so
    every downstream stage drops it instead of shipping a default label."""
    opener = _opener(stall_on=(0,))
    try:
        report = label_crops([_Crop("crop_1")], open_dataset=opener,
                             version="v200-2021", timeout_s=0.2)
    finally:
        opener.release.set()

    assert report.labels == {}
    assert "crop_1" not in report.labels
    assert "crop_1" in report.failures


def test_the_stage_stops_attempting_once_the_endpoint_is_clearly_gone():
    """Every abandoned read leaves a parked thread behind - it cannot be
    cancelled. At 250 000 crops a dead bucket would cost one thread and one
    full budget EACH, which is the 5-hour wedge again in slow motion. After
    `stall_limit` consecutive stalls the rest are shed untried."""
    opener = _opener(stall_on=range(50))
    crops = [_Crop(f"crop_{i}") for i in range(12)]
    try:
        report = label_crops(crops, open_dataset=opener, version="v200-2021",
                             timeout_s=0.2, stall_limit=2)
    finally:
        opener.release.set()

    assert report.labels == {}
    assert len(report.failures) == 12
    assert report.timeouts == 2
    assert report.abandoned == 10
    # Two reads attempted, ten never opened - so two parked threads, not twelve.
    assert opener.calls == 2


def test_a_read_that_fails_fast_does_not_count_towards_the_stall_budget():
    """A bucket that answers with an error is answering. Only a stall - a read
    that never comes back - is evidence that the endpoint is gone."""
    opener = _opener(raise_on=(0, 1, 2))
    crops = [_Crop(f"crop_{i}") for i in range(4)]
    report = label_crops(crops, open_dataset=opener, version="v200-2021",
                         timeout_s=0.2, stall_limit=2)

    assert len(report.failures) == 3
    assert report.timeouts == 0
    assert report.abandoned == 0
    assert list(report.labels) == ["crop_3"]
    assert "OSError" in report.failures["crop_0"]


# --- the local tile mirror (Task 14) ----------------------------------------
#
# Reading WorldCover remotely is one /vsis3 open per DISTINCT 3 degree tile.
# One tile is healthy (150 scattered reads at 21.3 reads/s, measured); several
# hundred through one institutional proxy is a wedge - 38 s CPU, 73 threads,
# zero open sockets, killed after seven minutes. `fetch_worldcover_tiles.py`
# mirrors the tiles the footprints need; this is the reader side of that.
def _local_tile(root, key: str, *, code: int = 40, west: float = 15.99,
                north: float = 46.01, n: int = 240):
    """A real GeoTIFF at the WorldCover pixel size, named as the key ends."""
    path = root / key.rsplit("/", 1)[-1]
    with rasterio.open(path, "w", driver="GTiff", width=n, height=n, count=1,
                       dtype="uint8", crs="EPSG:4326",
                       transform=from_origin(west, north, DEG, DEG)) as dst:
        dst.write(np.full((n, n), code, dtype="uint8"), 1)
    return path


def _never(key):
    raise AssertionError(f"went to the network for {key}")


def test_a_tile_on_disk_is_read_WITHOUT_touching_the_network(tmp_path):
    """THE LOAD-BEARING TEST. Remove the local-tile preference from
    `LocalFirstTileOpener` and this fails on the injected remote opener, which
    is the whole point of the mirror: the tiles the corpus needs are read as
    files, not as several hundred proxied /vsis3 opens.
    """
    from data.aerial.corpus.label_cover import LocalFirstTileOpener

    key = worldcover_key(16.0, 46.0)
    _local_tile(tmp_path, key, code=10)
    opener = LocalFirstTileOpener(tmp_path, remote_opener=_never)
    with opener(key) as ds:
        assert int(ds.read(1).max()) == 10
    assert opener.report()["local"] == 1
    assert opener.report()["remote"] == 0
    assert opener.report()["missing_tiles"] == {}


def test_a_tile_NOT_on_disk_falls_back_to_remote_and_is_COUNTED(tmp_path):
    """Requirement 3. The remote path still works - it is bounded by
    `read_cover_window`'s deadline - but a tile the mirror does not have is a
    named, counted fact in the report, never an unexplained slow run."""
    from data.aerial.corpus.label_cover import LocalFirstTileOpener

    key = worldcover_key(16.0, 46.0)
    opened = []
    opener = LocalFirstTileOpener(tmp_path, remote_opener=opened.append)
    opener(key)
    opener(key)
    assert opened == [key, key]
    report = opener.report()
    assert report["remote"] == 2 and report["local"] == 0
    assert report["missing_tiles"] == {"N45E015": 2}


def test_a_tile_the_bucket_does_not_publish_is_shed_under_its_OWN_reason(tmp_path):
    """A derived tile over open ocean does not exist upstream; the lock records
    that. Asking the network for it would buy a 404 per cell and, worse, three
    in a row would shed the whole pass as if the endpoint had died. So it
    raises a distinct exception, counted separately, before any byte moves."""
    from data.aerial.corpus.label_cover import (
        LocalFirstTileOpener, WorldCoverTileAbsent,
    )

    key = worldcover_key(178.0, -50.0)                    # S51E177, all ocean
    opener = LocalFirstTileOpener(tmp_path, remote_opener=_never,
                                  absent=("S51E177",))
    with pytest.raises(WorldCoverTileAbsent):
        opener(key)
    assert opener.report()["absent_tiles"] == {"S51E177": 1}
    assert opener.report()["remote"] == 0


def test_the_opener_counts_are_safe_under_the_threads_the_refiner_uses(tmp_path):
    """The refinement pass reads on 16 threads. A counter that lost updates
    would under-report exactly the thing this is here to report."""
    from concurrent.futures import ThreadPoolExecutor

    from data.aerial.corpus.label_cover import LocalFirstTileOpener

    key = worldcover_key(16.0, 46.0)
    _local_tile(tmp_path, key)
    opener = LocalFirstTileOpener(tmp_path, remote_opener=_never)
    with ThreadPoolExecutor(max_workers=8) as pool:
        for ds in pool.map(opener, [key] * 200):
            ds.close()
    assert opener.report()["local"] == 200


def test_a_real_window_read_off_a_local_tile_labels_the_crop(tmp_path):
    """End to end through the module's own read path: `read_cover_window` with
    the local opener produces the same shape of label the remote path does."""
    from data.aerial.corpus.label_cover import LocalFirstTileOpener

    key = worldcover_key(16.0, 46.0)
    _local_tile(tmp_path, key, code=10, n=600)
    opener = LocalFirstTileOpener(tmp_path, remote_opener=_never)
    bbox = (16.000, 45.995, 16.009, 46.004)
    codes, transform, keys = read_cover_window(bbox, "EPSG:4326",
                                               open_dataset=opener)
    label = cover_label("c", codes, transform, crop_crs="EPSG:4326",
                        crop_bbox=bbox, keys=keys)
    assert label.usable and label.proportion("tree_cover") == 1.0
    assert opener.report()["local"] == 1


def test_the_absent_set_is_read_from_the_lockfile(tmp_path):
    """The reader learns which tiles do not exist from the same lock the
    fetcher writes, so the two cannot drift apart."""
    import json

    from data.aerial.corpus.label_cover import absent_tiles_from_lock

    (tmp_path / "SOURCES.lock.json").write_text(json.dumps(
        {"tiles": {"N45E015": {}}, "absent": {"S51E177": {"http_status": 404}}}))
    assert absent_tiles_from_lock(tmp_path) == frozenset({"S51E177"})
    assert absent_tiles_from_lock(tmp_path / "nowhere") == frozenset()
