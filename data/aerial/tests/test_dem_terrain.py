"""GLO-30 terrain statistics and the terrain slot.

    python -m pytest data/aerial/tests/test_dem_terrain.py -v

Slope is the one enrichment measurement whose correctness can be checked
against arithmetic rather than against a map: a plane of known gradient must
come back with that gradient, in degrees, whatever the grid spacing.
"""
from __future__ import annotations

import math
import os

import numpy as np
import pytest

from data.aerial.corpus.dem_terrain import (
    DEM_GSD_M, TERRAIN_BINS, dem_window, slope_degrees, terrain_bin,
    terrain_measurement,
)


def ramp(rise_per_metre: float, size: int = 40,
         spacing: float = DEM_GSD_M) -> np.ndarray:
    """A plane sloping in +x by `rise_per_metre` metres of rise per metre."""
    x = np.arange(size) * spacing
    return np.tile(x * rise_per_metre, (size, 1)).astype(np.float32)


# --------------------------------------------------------------------------
# slope
# --------------------------------------------------------------------------
def test_a_flat_surface_has_zero_slope():
    assert slope_degrees(np.zeros((20, 20), np.float32),
                         DEM_GSD_M).max() == pytest.approx(0.0)


def test_a_forty_five_degree_ramp_measures_forty_five_degrees():
    slope = slope_degrees(ramp(1.0), DEM_GSD_M)
    assert slope[2:-2, 2:-2].mean() == pytest.approx(45.0, abs=0.01)


def test_a_ten_percent_ramp_measures_its_arctangent():
    slope = slope_degrees(ramp(0.10), DEM_GSD_M)
    assert slope[2:-2, 2:-2].mean() == pytest.approx(
        math.degrees(math.atan(0.10)), abs=0.01)


def test_slope_does_not_depend_on_the_axis_it_runs_along():
    across = slope_degrees(ramp(0.25), DEM_GSD_M)[2:-2, 2:-2].mean()
    down = slope_degrees(ramp(0.25).T, DEM_GSD_M)[2:-2, 2:-2].mean()
    assert across == pytest.approx(down, abs=1e-6)


def test_slope_accounts_for_the_grid_spacing():
    """The same array on a 10 m grid is three times as steep as on a 30 m
    one; a slope routine that ignored spacing would return the same number."""
    steep = slope_degrees(np.tile(np.arange(20) * 3.0, (20, 1)), 10.0)
    gentle = slope_degrees(np.tile(np.arange(20) * 3.0, (20, 1)), 30.0)
    assert steep[2:-2, 2:-2].mean() > gentle[2:-2, 2:-2].mean()


# --------------------------------------------------------------------------
# binning
# --------------------------------------------------------------------------
def test_the_bins_are_ordered_and_named():
    assert [name for name, _ in TERRAIN_BINS] == ["flat", "rolling", "hilly",
                                                  "steep"]


def test_a_gentle_slope_is_flat():
    assert terrain_bin(0.5) == "flat"


def test_a_very_steep_slope_is_steep():
    assert terrain_bin(40.0) == "steep"


def test_every_bin_is_reachable():
    reached = {terrain_bin(s) for s in np.arange(0, 45, 0.25)}
    assert reached == {name for name, _ in TERRAIN_BINS}


def test_a_null_slope_has_no_bin():
    assert terrain_bin(None) is None
    assert terrain_bin(float("nan")) is None


# --------------------------------------------------------------------------
# the measurement dict
# --------------------------------------------------------------------------
def test_the_measurement_reports_percentiles_and_relief():
    got = terrain_measurement(ramp(0.10), DEM_GSD_M)
    assert got["slope_p50_deg"] == pytest.approx(
        math.degrees(math.atan(0.10)), abs=0.5)
    assert got["relief_m"] > 0
    assert got["slope_p90_deg"] >= got["slope_p50_deg"]


def test_the_measurement_survives_an_all_nodata_window():
    got = terrain_measurement(np.full((10, 10), np.nan, np.float32),
                              DEM_GSD_M)
    assert got["slope_p50_deg"] is None
    assert got["valid_fraction"] == 0.0


def test_the_measurement_reports_partial_coverage():
    tile = ramp(0.05)
    tile[:20] = np.nan
    got = terrain_measurement(tile, DEM_GSD_M)
    assert 0.0 < got["valid_fraction"] < 1.0
    assert got["slope_p50_deg"] is not None


# --------------------------------------------------------------------------
# window
# --------------------------------------------------------------------------
CROP = {"crop_id": "c", "bbox": [500000.0, 100000.0, 501024.0, 101024.0],
        "crs": "EPSG:3794"}


def test_the_dem_window_is_thirty_metre_pixels_centred_on_the_crop():
    window = dem_window(CROP)
    assert window.transform.a == DEM_GSD_M
    centre_x = window.transform.c + window.width * DEM_GSD_M / 2
    assert centre_x == pytest.approx(500512.0)


def test_the_dem_window_reaches_past_the_crop_so_gradients_are_interior():
    """A slope computed at the very edge of the crop would use a replicated
    row; the window is wider so every crop pixel has real neighbours."""
    window = dem_window(CROP)
    assert window.width * DEM_GSD_M > 1024


# --------------------------------------------------------------------------
# live
# --------------------------------------------------------------------------
live = pytest.mark.skipif(os.environ.get("DEM_LIVE") != "1",
                          reason="set DEM_LIVE=1 to reach the GLO-30 mirror")


@live
def test_a_known_alpine_crop_reads_as_steep_and_a_polder_as_flat():
    from data.aerial.corpus.dem_terrain import read_terrain

    alpine = read_terrain({"crop_id": "alps", "crs": "EPSG:2056",
                           "bbox": [2630000, 1150000, 2631024, 1151024]})
    polder = read_terrain({"crop_id": "polder", "crs": "EPSG:28992",
                           "bbox": [110000, 480000, 111024, 481024]})
    assert alpine["interpretation"]["terrain_bin"] == "steep"
    assert polder["interpretation"]["terrain_bin"] == "flat"
