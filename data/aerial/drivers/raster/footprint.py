"""What an extra raster band means. One rule, one place.

Band identity is never inferred from band count. Before this module,
WmsGetMapRaster sliced a fixed ("R","G","B","N") tuple by the response's band
count, so any 4-band response was recorded as carrying near-infrared. SI GURS
DOF returns exactly that shape over image/tiff and its 4th band is a
data-footprint mask taking values in {0, 255} - a coverage channel landing in
a NIR slot, in a project with a real NIR branch. Worse, a crop over that
band's zero region would have been ingested as black ground rather than
rejected.

The product's declared band list (registry.yaml `bands`) is the authority.
Exactly one band beyond it is read as the footprint/alpha channel it is;
anything else raises rather than being guessed at.
"""
from __future__ import annotations

from typing import Sequence

import numpy as np


class FootprintBandError(ValueError):
    pass


def split_footprint(pixels: np.ndarray, declared_bands: Sequence[str]
                    ) -> tuple[np.ndarray, np.ndarray]:
    """Split a decoded array into (pixels, valid) using the declared bands.

    `pixels` is (H, W, C). Returns pixels with the footprint band removed (if
    one was present) and a bool (H, W) mask where True means "real data here".
    Zero in the footprint band means absent data, which is a rejection, not a
    dark pixel.
    """
    if pixels.ndim != 3:
        raise FootprintBandError(f"pixels must be (H, W, C), got {pixels.shape}")
    declared = len(declared_bands)
    got = pixels.shape[2]
    if got == declared:
        return pixels, np.ones(pixels.shape[:2], bool)
    if got == declared + 1:
        valid = pixels[:, :, -1] > 0
        return pixels[:, :, :declared], valid
    raise FootprintBandError(
        f"band count {got} matches neither the declared bands "
        f"{tuple(declared_bands)} nor that plus one footprint/alpha channel; "
        f"refusing to guess band identity")
