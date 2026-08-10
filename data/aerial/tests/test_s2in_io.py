"""S2IN-v1 geometry and admissibility - the parts that must not need a network.

    python -m pytest data/aerial/tests/test_s2in_io.py -v

The window a stack is read into, and the rule that decides whether a scene is
admissible over that window, are the two places where a quiet mistake would
propagate into every deploy measurement. Both are pure functions here; the
HTTP reads that surround them are exercised by the opt-in live test at the
bottom.
"""
from __future__ import annotations

import os

import numpy as np
import pytest

from data.aerial.corpus.s2in_io import (
    S2_GRID_GSD_M, S2_GRID_PX, admissibility_from_scl, crop_window,
)


CROP = {"crop_id": "c", "bbox": [500000.0, 100000.0, 501024.0, 101024.0],
        "crs": "EPSG:3794", "centroid_lonlat": [14.5, 46.0]}


# --------------------------------------------------------------------------
# window geometry
# --------------------------------------------------------------------------
def test_the_window_is_a_square_of_ten_metre_pixels():
    window = crop_window(CROP)
    assert (window.width, window.height) == (S2_GRID_PX, S2_GRID_PX)
    assert window.transform.a == S2_GRID_GSD_M
    assert window.transform.e == -S2_GRID_GSD_M


def test_the_window_is_centred_on_the_crop():
    window = crop_window(CROP)
    cx = window.transform.c + window.width * S2_GRID_GSD_M / 2
    cy = window.transform.f - window.height * S2_GRID_GSD_M / 2
    assert cx == pytest.approx(500512.0)
    assert cy == pytest.approx(100512.0)


def test_the_window_covers_the_whole_crop_with_context_to_spare():
    """1024 m of crop inside 1280 m of window: the consumer sees the crop and
    a little of what surrounds it, which is what a 10 m sensor would give a
    real request."""
    window = crop_window(CROP)
    span = window.width * S2_GRID_GSD_M
    assert span == 1280
    left = window.transform.c
    right = left + span
    assert left < CROP["bbox"][0] and right > CROP["bbox"][2]


def test_the_window_keeps_the_crop_crs():
    assert crop_window(CROP).crs == "EPSG:3794"


def test_a_crop_without_a_bbox_is_refused_rather_than_guessed():
    with pytest.raises(ValueError, match="bbox"):
        crop_window({"crop_id": "c", "crs": "EPSG:3794"})


# --------------------------------------------------------------------------
# admissibility, measured over the crop window
# --------------------------------------------------------------------------
def clear(n: int = S2_GRID_PX) -> np.ndarray:
    return np.full((n, n), 4, dtype=np.uint8)


def test_a_clear_scene_reports_no_cloud_and_full_validity():
    got = admissibility_from_scl(clear())
    assert got["cloud_fraction"] == 0.0
    assert got["valid_fraction"] == 1.0


def test_cloud_classes_count_as_cloud():
    scl = clear()
    scl[:64, :] = 9                       # CLOUD_HIGH over half the window
    assert admissibility_from_scl(scl)["cloud_fraction"] == pytest.approx(0.5)


def test_cloud_shadow_and_thin_cirrus_count_as_cloud():
    for code in (3, 10):
        scl = clear()
        scl[:32, :] = code
        assert admissibility_from_scl(scl)["cloud_fraction"] == \
            pytest.approx(0.25)


def test_snow_is_not_cloud():
    """SCL 11 is snow/ice. Counting it as cloud would make every winter
    anchor inadmissible in exactly the crops where snow is the fact worth
    measuring."""
    scl = clear()
    scl[:] = 11
    assert admissibility_from_scl(scl)["cloud_fraction"] == 0.0


def test_nodata_is_measured_separately_from_cloud():
    """A footprint that falls off the edge of a granule is not a cloudy
    footprint; conflating them would retire perfectly clear scenes."""
    scl = clear()
    scl[:64, :] = 0
    got = admissibility_from_scl(scl)
    assert got["cloud_fraction"] == 0.0
    assert got["valid_fraction"] == pytest.approx(0.5)


def test_cloud_fraction_is_taken_over_observed_pixels_only():
    scl = clear()
    scl[:64, :] = 0                       # half nodata
    scl[64:96, :] = 9                     # half of the rest cloudy
    got = admissibility_from_scl(scl)
    assert got["cloud_fraction"] == pytest.approx(0.5)
    assert got["valid_fraction"] == pytest.approx(0.25)


def test_an_entirely_empty_window_is_not_admissible():
    assert admissibility_from_scl(np.zeros((8, 8), dtype=np.uint8)) is None


def test_an_empty_array_is_not_admissible():
    assert admissibility_from_scl(np.zeros((0, 0), dtype=np.uint8)) is None


# --------------------------------------------------------------------------
# STAC pagination
# --------------------------------------------------------------------------
# the `next` link Earth Search actually returns, verbatim
EARTH_SEARCH_NEXT = {
    "links": [
        {"rel": "next", "method": "POST", "merge": False,
         "href": "https://earth-search.aws.element84.com/v1/search",
         "body": {"collections": ["sentinel-2-l2a"], "limit": 100,
                  "datetime": "2022-05-18T00:00:00Z/2024-08-16T00:00:00Z",
                  "next": "2023-12-06T10:07:45.950000Z,S2A_33TVM,sentinel-2-l2a"}},
        {"rel": "root", "href": "https://earth-search.aws.element84.com/v1"},
    ]
}


def test_the_next_page_body_is_taken_whole_rather_than_by_cursor_name():
    """The cursor key is `next`, not `token`. Reading it by name silently
    truncated every search to its first 100 items, which turned a two-year
    window into one narrow slice and masked all four seasonal anchors."""
    from data.aerial.corpus.s2in_io import _next_body

    got = _next_body(EARTH_SEARCH_NEXT, {"limit": 100})
    assert got is not None
    assert got["next"].startswith("2023-12-06")


def test_a_response_without_a_next_link_ends_the_walk():
    from data.aerial.corpus.s2in_io import _next_body

    assert _next_body({"links": [{"rel": "self"}]}, {}) is None


def test_a_merging_next_link_keeps_the_original_body():
    from data.aerial.corpus.s2in_io import _next_body

    payload = {"links": [{"rel": "next", "merge": True,
                          "body": {"token": "abc"}}]}
    got = _next_body(payload, {"collections": ["sentinel-2-l2a"]})
    assert got == {"collections": ["sentinel-2-l2a"], "token": "abc"}


# --------------------------------------------------------------------------
# a partly-read frame is not a frame
# --------------------------------------------------------------------------
def test_a_frame_that_read_every_band_is_complete():
    from data.aerial.corpus.s2in_io import frame_is_complete

    assert frame_is_complete([])


def test_a_frame_missing_an_index_band_is_not_complete():
    """A failed B08 read ships as zeros, and zeros are not a measurement:
    NDVI over them is -1 everywhere and would read as open water. S2IN-v1
    says a missing frame is explicit, so the frame is masked instead."""
    from data.aerial.corpus.s2in_io import frame_is_complete

    assert not frame_is_complete(["B08: HTTPError"])


def test_a_frame_missing_any_band_is_not_complete():
    """Even a band no current estimator uses: the stored evidence is the
    superset, and a stack with a silently zeroed B12 would poison whatever
    ablation later switches that band on."""
    from data.aerial.corpus.s2in_io import frame_is_complete

    assert not frame_is_complete(["B12: timeout"])


def test_a_frame_missing_its_scl_is_not_complete():
    from data.aerial.corpus.s2in_io import frame_is_complete

    assert not frame_is_complete(["SCL: HTTPError"])


# --------------------------------------------------------------------------
# live: opt-in, because it costs network
# --------------------------------------------------------------------------
live = pytest.mark.skipif(
    os.environ.get("S2IN_LIVE") != "1",
    reason="set S2IN_LIVE=1 to run the tests that reach Earth Search")


@live
def test_the_asset_keys_this_module_expects_exist_on_a_live_item():
    from data.aerial.corpus.s2in_io import search_scenes
    from data.aerial.corpus.s2in_v1 import ASSET_KEYS

    found = search_scenes((14.5, 46.0, 14.55, 46.05), "2021-06-01",
                          "2021-07-01", limit=5)
    assert found
    for key in ASSET_KEYS.values():
        assert key in found[0].assets, f"asset {key!r} missing"
