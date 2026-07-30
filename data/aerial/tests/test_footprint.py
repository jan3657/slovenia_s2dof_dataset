"""The single rule for what an extra raster band means.

    python -m pytest data/aerial/tests/test_footprint.py -v
"""
from __future__ import annotations

import numpy as np
import pytest

from data.aerial.drivers.raster.footprint import FootprintBandError, split_footprint

RGB = ("R", "G", "B")


def _stack(*bands):
    return np.stack(bands, axis=2)


def test_matching_band_count_passes_through_all_valid():
    px = _stack(*[np.full((4, 4), v, np.uint8) for v in (10, 20, 30)])
    out, valid = split_footprint(px, RGB)
    assert out.shape == (4, 4, 3)
    assert valid.dtype == np.bool_
    assert valid.all()


def test_one_extra_band_becomes_the_valid_mask_and_is_dropped():
    mask = np.full((4, 4), 255, np.uint8)
    mask[0, :] = 0
    px = _stack(np.full((4, 4), 10, np.uint8), np.full((4, 4), 20, np.uint8),
                np.full((4, 4), 30, np.uint8), mask)
    out, valid = split_footprint(px, RGB)
    assert out.shape == (4, 4, 3)
    assert not valid[0, :].any()
    assert valid[1:, :].all()


def test_footprint_zero_is_invalid_not_black_ground():
    """The failure this exists to prevent: a hole read as real black pixels."""
    mask = np.zeros((4, 4), np.uint8)
    px = _stack(*[np.zeros((4, 4), np.uint8)] * 3, mask)
    _, valid = split_footprint(px, RGB)
    assert valid.sum() == 0


def test_two_extra_bands_is_refused():
    px = np.zeros((4, 4, 5), np.uint8)
    with pytest.raises(FootprintBandError, match="band count"):
        split_footprint(px, RGB)


def test_too_few_bands_is_refused():
    px = np.zeros((4, 4, 2), np.uint8)
    with pytest.raises(FootprintBandError, match="band count"):
        split_footprint(px, RGB)


def test_declared_four_band_product_keeps_all_four():
    """A genuine RGBN product must NOT have its N band eaten as a footprint."""
    px = np.zeros((4, 4, 4), np.uint8)
    out, valid = split_footprint(px, ("R", "G", "B", "N"))
    assert out.shape == (4, 4, 4)
    assert valid.all()


def test_non_2d_output_mask_shape_matches_pixels():
    px = np.zeros((7, 5, 4), np.uint8)
    out, valid = split_footprint(px, RGB)
    assert valid.shape == (7, 5)
    assert out.shape == (7, 5, 3)
