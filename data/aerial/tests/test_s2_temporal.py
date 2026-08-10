"""The `s2_temporal` slot: index trajectories over an S2IN-v1 stack.

    python -m pytest data/aerial/tests/test_s2_temporal.py -v

This is the only slot that is deploy-reproducible from the model's own input,
so it is the one G-DEPLOY has the most to rule on. Everything here is
computed on synthetic reflectance cubes with a known answer, because the
failure mode that matters - snow and water sharing the same index formula -
is a silent one: NDSI and MNDWI are both (green - swir)/(green + swir), and
a rule that does not separate them by near-infrared will call every lake a
snowfield.
"""
from __future__ import annotations

import numpy as np
import pytest

from data.aerial.corpus.s2_temporal import (
    FACT_FAMILIES, SNOW_NDSI_T, mndwi, ndsi, ndvi, s2_temporal_slot,
    stack_trajectories,
)
from data.aerial.corpus.s2in_v1 import BANDS, N_FRAMES

H = W = 8
SCALE = 10000.0


def cube(**reflectance) -> np.ndarray:
    """One frame: a dict of band -> reflectance in [0, 1] becomes DN."""
    frame = np.zeros((len(BANDS), H, W), dtype=np.uint16)
    for band, value in reflectance.items():
        frame[BANDS.index(band)] = np.uint16(value * SCALE)
    return frame


VEGETATION = dict(B02=0.03, B03=0.06, B04=0.04, B08=0.35, B11=0.18, B12=0.08)
BARE_SOIL = dict(B02=0.11, B03=0.14, B04=0.20, B08=0.26, B11=0.32, B12=0.26)
SNOW = dict(B02=0.85, B03=0.88, B04=0.86, B08=0.60, B11=0.06, B12=0.04)
WATER = dict(B02=0.06, B03=0.07, B04=0.04, B08=0.02, B11=0.01, B12=0.01)


def stack(frames, scl=4):
    bands = np.zeros((N_FRAMES, len(BANDS), H, W), dtype=np.uint16)
    planes = np.full((N_FRAMES, H, W), scl, dtype=np.uint8)
    valid = np.zeros(N_FRAMES, dtype=bool)
    for index, frame in enumerate(frames):
        bands[index] = frame
        valid[index] = True
    return bands, planes, valid


def manifest(days, roles=None) -> dict:
    roles = roles or ["near_date"] * len(days)
    frames = []
    for lag, role in zip(days, roles):
        frames.append({"role": role, "valid": True, "scene_id": f"s{lag}",
                       "scene_datetime": "2021-07-01", "doy": 182,
                       "days_from_reference": lag, "cloud_fraction": 0.0,
                       "valid_fraction": 1.0})
    while len(frames) < N_FRAMES:
        frames.append({"role": "near_date", "valid": False,
                       "days_from_reference": None, "doy": None})
    return {"frames": frames, "target_reference_date": "2021-07-01",
            "target_reference_date_source": "acquisition_metadata",
            "target_reference_date_precision": "day", "bands": list(BANDS)}


# --------------------------------------------------------------------------
# indices
# --------------------------------------------------------------------------
def test_vegetation_has_high_ndvi():
    assert ndvi(cube(**VEGETATION)).mean() > 0.6


def test_water_has_negative_ndvi():
    assert ndvi(cube(**WATER)).mean() < 0.0


def test_snow_and_water_share_the_index_formula():
    """The trap this module exists to avoid: NDSI and MNDWI are the same
    arithmetic, so both snow and water score high on it."""
    assert ndsi(cube(**SNOW)).mean() > SNOW_NDSI_T
    assert mndwi(cube(**WATER)).mean() > SNOW_NDSI_T


def test_the_near_infrared_test_separates_snow_from_water():
    from data.aerial.corpus.s2_temporal import snow_mask, water_mask

    assert snow_mask(cube(**SNOW)).mean() == pytest.approx(1.0)
    assert snow_mask(cube(**WATER)).mean() == pytest.approx(0.0)
    assert water_mask(cube(**WATER)).mean() == pytest.approx(1.0)
    assert water_mask(cube(**SNOW)).mean() == pytest.approx(0.0)


def test_vegetation_is_neither_snow_nor_water():
    from data.aerial.corpus.s2_temporal import snow_mask, water_mask

    assert snow_mask(cube(**VEGETATION)).mean() == 0.0
    assert water_mask(cube(**VEGETATION)).mean() == 0.0


# --------------------------------------------------------------------------
# trajectories
# --------------------------------------------------------------------------
def test_trajectories_cover_only_the_valid_frames():
    bands, scl, valid = stack([cube(**VEGETATION), cube(**BARE_SOIL)])
    got = stack_trajectories(bands, scl, valid, manifest([0, 5]))
    assert len(got["ndvi"]) == 2


def test_a_masked_frame_contributes_nothing():
    bands, scl, valid = stack([cube(**VEGETATION)])
    got = stack_trajectories(bands, scl, valid, manifest([0]))
    assert len(got["ndvi"]) == 1
    assert got["n_valid_frames"] == 1


def test_cloudy_pixels_are_excluded_from_a_frames_statistics():
    bands, scl, valid = stack([cube(**VEGETATION)])
    scl[0, :4, :] = 9                    # half the frame is CLOUD_HIGH
    got = stack_trajectories(bands, scl, valid, manifest([0]))
    assert got["clear_fraction"][0] == pytest.approx(0.5)


def test_a_fully_cloudy_frame_yields_a_null_index_not_a_zero():
    bands, scl, valid = stack([cube(**VEGETATION)])
    scl[0] = 9
    got = stack_trajectories(bands, scl, valid, manifest([0]))
    assert got["ndvi"][0] is None


def test_the_reference_frame_is_the_smallest_absolute_lag():
    bands, scl, valid = stack([cube(**BARE_SOIL), cube(**VEGETATION)])
    got = stack_trajectories(bands, scl, valid, manifest([-40, 2]))
    assert got["reference_index"] == 1


# --------------------------------------------------------------------------
# fact families
# --------------------------------------------------------------------------
def test_the_family_list_is_declared_once():
    assert "snow_at_window" in FACT_FAMILIES
    assert "water_present" in FACT_FAMILIES


def test_a_snowy_reference_frame_proposes_snow():
    bands, scl, valid = stack([cube(**SNOW)])
    made = s2_temporal_slot(bands, scl, valid, manifest([0]))
    assert made["interpretation"]["snow_at_window"] is True
    assert made["confidence"]["value"] > 0.5


def test_a_summer_reference_frame_does_not_propose_snow():
    bands, scl, valid = stack([cube(**VEGETATION)])
    made = s2_temporal_slot(bands, scl, valid, manifest([0]))
    assert made["interpretation"]["snow_at_window"] is not True


def test_a_lake_proposes_water_and_not_snow():
    bands, scl, valid = stack([cube(**WATER)])
    made = s2_temporal_slot(bands, scl, valid, manifest([0]))
    assert made["interpretation"]["water_present"] is True
    assert made["interpretation"]["snow_at_window"] is not True


def test_a_leaf_off_reference_against_a_green_year_proposes_leaf_off():
    frames = [cube(**BARE_SOIL)] + [cube(**VEGETATION)] * 3
    bands, scl, valid = stack(frames)
    made = s2_temporal_slot(bands, scl, valid,
                            manifest([0, 120, -120, 60],
                                     ["near_date", "anchor_07", "anchor_01",
                                      "anchor_04"]))
    assert made["interpretation"]["leaf_off_at_window"] is True


def test_a_green_reference_in_a_green_year_does_not_propose_leaf_off():
    frames = [cube(**VEGETATION)] * 4
    bands, scl, valid = stack(frames)
    made = s2_temporal_slot(bands, scl, valid, manifest([0, 120, -120, 60]))
    assert made["interpretation"]["leaf_off_at_window"] is not True


def test_one_frame_alone_cannot_support_a_seasonal_claim():
    """Leaf-off is a statement about the reference *relative to the year*;
    with a single frame there is no year to be relative to."""
    bands, scl, valid = stack([cube(**BARE_SOIL)])
    made = s2_temporal_slot(bands, scl, valid, manifest([0]))
    assert made["interpretation"]["leaf_off_at_window"] is None


def test_an_all_masked_stack_is_an_honest_gap():
    bands = np.zeros((N_FRAMES, len(BANDS), H, W), dtype=np.uint16)
    scl = np.zeros((N_FRAMES, H, W), dtype=np.uint8)
    valid = np.zeros(N_FRAMES, dtype=bool)
    made = s2_temporal_slot(bands, scl, valid, manifest([]))
    assert made["measurement"] is None
    assert made["missing_reason"]


def test_the_slot_declares_the_stack_as_its_deploy_requirement():
    bands, scl, valid = stack([cube(**VEGETATION)])
    made = s2_temporal_slot(bands, scl, valid, manifest([0]))
    assert made["deploy"]["requires"] == ["s2_stack"]
    assert made["evidence_class"] == "s2_evidence"


def test_the_slot_is_not_firewalled():
    bands, scl, valid = stack([cube(**VEGETATION)])
    assert "firewall" not in s2_temporal_slot(bands, scl, valid, manifest([0]))


def test_confidence_starts_uncalibrated_and_says_so():
    """G-DEPLOY approves an estimator AND a calibrated confidence; before
    P-S2 has fitted the map, the slot must not pretend otherwise."""
    bands, scl, valid = stack([cube(**SNOW)])
    made = s2_temporal_slot(bands, scl, valid, manifest([0]))
    assert made["confidence"]["calibration"] == "uncalibrated"
