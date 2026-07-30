"""ESA WorldCover land-cover proportions and the transition entropy that
parent §7's >=30% quota is computed from. Measured, never inferred.

No test here touches the network: every raster is synthesised in memory.

    python -m pytest data/aerial/tests/test_corpus_label_cover.py -v
"""
from __future__ import annotations

import numpy as np
import pytest
import rasterio.windows
from affine import Affine
from rasterio.transform import from_origin

from data.aerial.corpus.label_cover import (
    MIN_COVERED_FRACTION, TRANSITION_ENTROPY_BITS, WORLDCOVER_CLASSES,
    CoverLabel, cover_label, read_cover_window, shannon_entropy_bits,
    worldcover_key, worldcover_keys_for_bbox, worldcover_tile_name,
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


def test_a_crop_spanning_two_worldcover_tiles_is_refused_not_guessed():
    def opener(key: str):  # pragma: no cover - must never be called
        raise AssertionError("a multi-tile crop must be refused before opening")

    with pytest.raises(NotImplementedError, match="WorldCover tiles"):
        read_cover_window((14.999, 46.0, 15.001, 46.002), "EPSG:4326",
                          version="v200-2021", open_dataset=opener)
