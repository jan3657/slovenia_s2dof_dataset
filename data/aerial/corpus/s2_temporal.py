"""The `s2_temporal` slot: what an S2IN-v1 stack says about the scene.

This is the only slot in the inventory that is **deploy-reproducible from the
model's own input** — every other one needs a lookup keyed on geolocation.
That makes it the slot G-DEPLOY has the most to rule on, and the one where a
silent error would be most expensive.

The silent error to avoid is arithmetic, not conceptual. NDSI and MNDWI are
the *same formula* — (green − swir) / (green + swir) — so snow and open water
both score high on it. What separates them is the near infrared: snow stays
bright at B08, water is nearly black there. Every mask below therefore pairs
its index test with a NIR test, and the test file proves both directions
(snow is not water, water is not snow) rather than only the happy one.

Estimators here are S2IN-v1 §8 preference-order 1: computable from the stack
itself. None of them consults Dynamic World, which is why they can be
D1-eligible at all — `dw_lookup` is false in D1.

**Confidences ship uncalibrated.** They are monotone functions of the
evidence, not probabilities, and they say so in `confidence.calibration`.
`deploy_profile.renderable_into_caption_deploy` refuses an uncalibrated
confidence whatever its value, so nothing here can reach `caption_deploy`
until P-S2 has fitted a calibration map and G-DEPLOY has approved the pair.
That is the intended default: before measurement, silence.
"""
from __future__ import annotations

import numpy as np

from data.aerial.corpus.s2in_v1 import BANDS, SCL_CLOUD, SCL_NODATA

REFLECTANCE_SCALE = 10000.0

# Sentinel-2 snow: the standard NDSI test plus the NIR floor that keeps water
# out. Water: MNDWI positive with a NIR ceiling that keeps snow out.
SNOW_NDSI_T = 0.42
SNOW_NIR_MIN = 0.11
WATER_MNDWI_T = 0.0
WATER_NIR_MAX = 0.10

SNOW_FRACTION_T = 0.15
WATER_FRACTION_T = 0.05

# leaf-off is the reference frame sitting well below the year's green peak
LEAF_OFF_NDVI_DROP = 0.25
LEAF_OFF_MIN_PEAK = 0.45
VEGETATION_NDVI_T = 0.35

FACT_FAMILIES = (
    "snow_at_window",
    "water_present",
    "leaf_off_at_window",
    "vegetated_at_window",
)

MISSING_NO_VALID_FRAME = "no_valid_s2_frame"


def _band(frame: np.ndarray, name: str) -> np.ndarray:
    return frame[BANDS.index(name)].astype(np.float32) / REFLECTANCE_SCALE


def _normalised(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    denominator = a + b
    return np.divide(a - b, denominator, out=np.zeros_like(a),
                     where=np.abs(denominator) > 1e-6)


def ndvi(frame: np.ndarray) -> np.ndarray:
    return _normalised(_band(frame, "B08"), _band(frame, "B04"))


def ndsi(frame: np.ndarray) -> np.ndarray:
    return _normalised(_band(frame, "B03"), _band(frame, "B11"))


def mndwi(frame: np.ndarray) -> np.ndarray:
    """Identical arithmetic to `ndsi`; kept as a separate name because the
    two mean different things and conflating them is exactly the bug."""
    return ndsi(frame)


def snow_mask(frame: np.ndarray) -> np.ndarray:
    return ((ndsi(frame) > SNOW_NDSI_T)
            & (_band(frame, "B08") > SNOW_NIR_MIN)).astype(np.float32)


def water_mask(frame: np.ndarray) -> np.ndarray:
    return ((mndwi(frame) > WATER_MNDWI_T)
            & (_band(frame, "B08") < WATER_NIR_MAX)).astype(np.float32)


def _clear(scl: np.ndarray) -> np.ndarray:
    return ~(np.isin(scl, list(SCL_CLOUD)) | np.isin(scl, list(SCL_NODATA)))


def _mean_where(values: np.ndarray, mask: np.ndarray):
    if not mask.any():
        return None
    return round(float(values[mask].mean()), 4)


def stack_trajectories(bands: np.ndarray, scl: np.ndarray,
                       frame_valid: np.ndarray, manifest) -> dict:
    """Per-frame index summaries over clear pixels only.

    A frame whose crop window is entirely cloud yields `None` rather than a
    zero: an index averaged over cloud tops is a measurement of the cloud.
    """
    frames = manifest.get("frames") or []
    out = {"ndvi": [], "ndsi": [], "mndwi": [], "snow_fraction": [],
           "water_fraction": [], "clear_fraction": [],
           "days_from_reference": [], "doy": [], "role": []}
    reference_index, reference_lag = None, None
    position = 0
    for index, valid in enumerate(frame_valid):
        if not valid:
            continue
        record = frames[index] if index < len(frames) else {}
        clear = _clear(scl[index])
        frame = bands[index]
        out["clear_fraction"].append(round(float(clear.mean()), 4))
        out["ndvi"].append(_mean_where(ndvi(frame), clear))
        out["ndsi"].append(_mean_where(ndsi(frame), clear))
        out["mndwi"].append(_mean_where(mndwi(frame), clear))
        out["snow_fraction"].append(_mean_where(snow_mask(frame), clear))
        out["water_fraction"].append(_mean_where(water_mask(frame), clear))
        lag = record.get("days_from_reference")
        out["days_from_reference"].append(lag)
        out["doy"].append(record.get("doy"))
        out["role"].append(record.get("role"))
        if lag is not None and (reference_lag is None
                                or abs(lag) < abs(reference_lag)):
            reference_lag, reference_index = lag, position
        position += 1
    out["n_valid_frames"] = position
    out["reference_index"] = reference_index
    return out


def _at(series, index):
    if index is None or index >= len(series):
        return None
    return series[index]


def _interpret(trajectories: dict) -> tuple[dict, float]:
    reference = trajectories["reference_index"]
    snow = _at(trajectories["snow_fraction"], reference)
    water = _at(trajectories["water_fraction"], reference)
    green = _at(trajectories["ndvi"], reference)
    peaks = [v for v in trajectories["ndvi"] if v is not None]

    interpretation = {family: None for family in FACT_FAMILIES}
    confidences = []

    if snow is not None:
        interpretation["snow_at_window"] = snow >= SNOW_FRACTION_T
        confidences.append(min(1.0, snow / max(SNOW_FRACTION_T, 1e-6))
                           if snow >= SNOW_FRACTION_T else 0.0)
    if water is not None:
        interpretation["water_present"] = water >= WATER_FRACTION_T
        confidences.append(min(1.0, water / max(WATER_FRACTION_T, 1e-6))
                           if water >= WATER_FRACTION_T else 0.0)
    if green is not None:
        interpretation["vegetated_at_window"] = green >= VEGETATION_NDVI_T

    # leaf-off is a claim about the reference *relative to the year*: with one
    # frame there is no year for it to be relative to, so the fact stays null
    if green is not None and len(peaks) >= 2:
        peak = max(peaks)
        if peak >= LEAF_OFF_MIN_PEAK:
            interpretation["leaf_off_at_window"] = \
                (peak - green) >= LEAF_OFF_NDVI_DROP
            confidences.append(min(1.0, (peak - green) / LEAF_OFF_NDVI_DROP))

    positive = [c for c in confidences if c > 0]
    return interpretation, (max(positive) if positive else 0.0)


def s2_temporal_slot(bands: np.ndarray, scl: np.ndarray,
                     frame_valid: np.ndarray, manifest) -> dict:
    from data.aerial.corpus.ccr_v3 import slot

    source = {"product": "sentinel2_l2a", "version": "S2IN-v1",
              "epoch": str(manifest.get("target_reference_date")),
              "snapshot": "earth_search"}
    deploy = {"reproducible": True, "requires": ["s2_stack"]}

    if not np.asarray(frame_valid).any():
        return slot(measurement=None, interpretation=None, source=source,
                    method="s2_indices@v1", evidence_class="s2_evidence",
                    deploy=deploy, missing_reason=MISSING_NO_VALID_FRAME)

    trajectories = stack_trajectories(bands, scl, frame_valid, manifest)
    interpretation, confidence = _interpret(trajectories)
    return slot(
        measurement=trajectories, interpretation=interpretation,
        source=source, method="s2_indices@v1", evidence_class="s2_evidence",
        deploy=deploy,
        confidence={"value": round(float(confidence), 4),
                    "calibration": "uncalibrated"},
        epoch_lag={"crop_window": [manifest.get("target_reference_date"),
                                   manifest.get("target_reference_date")],
                   "lag_class": "overlapping"})
