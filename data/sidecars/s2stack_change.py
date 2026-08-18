"""§5.6 change representation: per-frame agreement with the near-date
burst reference composite, derived from Sentinel-2 only. Not an
HR-registration signal, not a displacement field.

`change_conf_cond` formula (recorded in the stack manifest): harmonise DN
by the per-frame BOA offset, build the per-pixel median composite over
valid burst frames, then per frame
    d = mean over the four 10 m bands of |x - ref| / (x + ref + 2000)
    conf = round(255 * (1 - min(1, 4 d)))
Invalid frames score 0. `change_suspect` flags crops where more than 2%
of the central-footprint pixels hold a mean burst disagreement
(1 - conf/255) above 0.5 — stable scenes measure ~0% there while normal
atmospheric variation keeps the mean well below the pixel threshold.
"""
from __future__ import annotations

import numpy as np

# 128 m margin at 10 m GSD is 12.8 px; the central footprint is rows/cols
# 13..114 inclusive (102 px, fully inside the 1024 m target).
_CORE = slice(13, 115)
_EPS = 2000.0
_GAIN = 4.0
SUSPECT_PIXEL_DISAGREEMENT = 0.5
SUSPECT_AREA_FRACTION = 0.02


def change_conf(stack10: np.ndarray, frame_valid: np.ndarray,
                burst: np.ndarray, boa_add_offset: np.ndarray) -> np.ndarray:
    """uint8 [10,128,128] agreement of each frame with the burst composite.

    stack10: uint16 [10,4,128,128] DN as delivered; frame_valid/burst:
    bool [10]; boa_add_offset: int16 [10] (added before comparing, so
    mixed processing baselines are compared in one radiometry).
    """
    n, _, h, w = stack10.shape
    conf = np.zeros((n, h, w), np.uint8)
    ref_frames = frame_valid & burst
    if not ref_frames.any():
        return conf
    harmonised = (stack10.astype(np.float32)
                  + boa_add_offset.astype(np.float32)[:, None, None, None])
    reference = np.median(harmonised[ref_frames], axis=0)
    for i in range(n):
        if not frame_valid[i]:
            continue
        x = harmonised[i]
        d = (np.abs(x - reference) / (x + reference + _EPS)).mean(axis=0)
        conf[i] = np.rint(255.0 * (1.0 - np.minimum(1.0, _GAIN * d))
                          ).astype(np.uint8)
    return conf


def change_suspect(conf: np.ndarray, burst_valid: np.ndarray) -> bool:
    """Per-crop flag from near-date burst frames only (§5.6)."""
    if not burst_valid.any():
        return False
    core = conf[burst_valid][:, _CORE, _CORE].astype(np.float32)
    per_pixel = (1.0 - core / 255.0).mean(axis=0)
    changed_area = float((per_pixel > SUSPECT_PIXEL_DISAGREEMENT).mean())
    return bool(changed_area > SUSPECT_AREA_FRACTION)
