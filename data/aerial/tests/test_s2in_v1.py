"""S2IN-v1 frame selection and reference-date resolution.

    python -m pytest data/aerial/tests/test_s2in_v1.py -v

The network lives behind an injected admissibility probe, so every rule in
`spec_s2in_v1.md` §1 and §4 is exercised here without a single HTTP request:
the T=10 shape, the 6 near-date frames alternating around the reference, the
4 DOY-defined seasonal anchors, scene de-duplication across the two rules,
explicit masked-empty slots, and the mandatory reference date with its
source and precision.
"""
from __future__ import annotations

from datetime import date

import pytest

from data.aerial.corpus.s2in_v1 import (
    ANCHOR_DOYS, ANCHOR_MAX_LAG_DAYS, N_FRAMES, NEAR_DATE_MAX_LAG_DAYS,
    S2IN_VERSION, Scene, select_frames, resolve_reference_date,
)


def scenes(*days: str, cloudy: tuple[str, ...] = ()) -> list[Scene]:
    return [Scene(scene_id=f"S2_{d}", datetime=date.fromisoformat(d),
                  tile="33TWM", orbit=22,
                  metadata_cloud=0.9 if d in cloudy else 0.05)
            for d in days]


def admits_all(scene: Scene):
    return {"cloud_fraction": 0.0, "valid_fraction": 1.0}


def admits_none(scene: Scene):
    return None


def admits_except(*blocked: str):
    def probe(scene: Scene):
        if scene.datetime.isoformat() in blocked:
            return None
        return {"cloud_fraction": 0.1, "valid_fraction": 0.9}
    return probe


# --------------------------------------------------------------------------
# reference date (§4)
# --------------------------------------------------------------------------
def test_a_user_supplied_reference_wins_and_is_recorded_as_such():
    got = resolve_reference_date({"acquired_start": "2019-01-01",
                                  "acquired_end": "2019-12-31",
                                  "acquired_precision": "range"},
                                 supplied=date(2021, 6, 1))
    assert got.date == date(2021, 6, 1)
    assert got.source == "user"
    assert got.precision == "day"


def test_a_day_precision_acquisition_resolves_to_that_day():
    got = resolve_reference_date({"acquired_start": "2019-05-04",
                                  "acquired_end": "2019-05-04",
                                  "acquired_precision": "day"})
    assert got.date == date(2019, 5, 4)
    assert got.source == "acquisition_metadata"
    assert got.precision == "day"


def test_a_range_precision_acquisition_resolves_to_the_window_midpoint():
    got = resolve_reference_date({"acquired_start": "2018-01-01",
                                  "acquired_end": "2021-12-31",
                                  "acquired_precision": "range"})
    assert got.date == date(2020, 1, 1)
    assert got.precision == "range"
    assert got.window == (date(2018, 1, 1), date(2021, 12, 31))


def test_a_month_precision_acquisition_keeps_its_precision():
    got = resolve_reference_date({"acquired_start": "2019-05-01",
                                  "acquired_end": "2019-05-31",
                                  "acquired_precision": "month"})
    assert got.precision == "month"
    assert got.date == date(2019, 5, 16)


def test_an_unusable_acquisition_falls_back_to_the_system_default():
    got = resolve_reference_date({"acquired_precision": "unknown"},
                                 system_default=date(2024, 7, 1))
    assert got.date == date(2024, 7, 1)
    assert got.source == "system_default"


def test_a_reference_date_is_mandatory_and_its_absence_is_an_error():
    """§4: there is exactly one stack-selection distribution; an 'absent
    reference' mode does not exist."""
    with pytest.raises(ValueError, match="reference"):
        resolve_reference_date({"acquired_precision": "unknown"})


# --------------------------------------------------------------------------
# frame set shape (§1)
# --------------------------------------------------------------------------
def test_a_stack_always_has_ten_slots():
    stack = select_frames(scenes("2020-01-01"), date(2020, 1, 1), admits_all)
    assert len(stack.frames) == N_FRAMES


def test_a_slot_with_no_admissible_scene_is_masked_and_empty():
    stack = select_frames([], date(2020, 6, 1), admits_all)
    assert all(not f.valid for f in stack.frames)
    assert all(f.scene_id is None for f in stack.frames)


def test_frames_are_ordered_chronologically():
    pool = scenes("2020-01-14", "2020-04-16", "2020-07-15", "2020-10-15",
                  "2020-06-01", "2020-06-06", "2020-05-27")
    stack = select_frames(pool, date(2020, 6, 1), admits_all)
    dates = [f.datetime for f in stack.frames if f.valid]
    assert dates == sorted(dates)


def test_a_scene_is_never_used_twice():
    pool = scenes("2020-07-15")
    stack = select_frames(pool, date(2020, 7, 15), admits_all)
    used = [f.scene_id for f in stack.frames if f.valid]
    assert used == ["S2_2020-07-15"]


def test_the_stack_records_the_contract_it_was_built_under():
    stack = select_frames(scenes("2020-06-01"), date(2020, 6, 1), admits_all)
    assert stack.manifest["s2in_version"] == S2IN_VERSION
    assert stack.manifest["causality_mode"] == "bidirectional"


# --------------------------------------------------------------------------
# the seasonal anchors (§1)
# --------------------------------------------------------------------------
def test_the_four_anchors_are_doy_defined_not_season_named():
    assert ANCHOR_DOYS == ((1, 15), (4, 15), (7, 15), (10, 15))


def test_each_anchor_takes_the_scene_closest_to_its_day_of_year():
    pool = scenes("2020-01-10", "2020-01-25", "2020-04-14", "2020-07-16",
                  "2020-10-20")
    stack = select_frames(pool, date(2020, 6, 1), admits_all)
    anchored = {f.datetime.isoformat() for f in stack.frames
                if f.valid and f.role.startswith("anchor")}
    assert anchored == {"2020-01-10", "2020-04-14", "2020-07-16",
                        "2020-10-20"}


def test_an_anchor_beyond_the_lag_limit_stays_empty():
    """An anchor is a seasonal observation; a July scene standing in for
    January would be a different measurement wearing the same label."""
    far = (date(2020, 1, 15).toordinal() + ANCHOR_MAX_LAG_DAYS + 10)
    pool = scenes(date.fromordinal(far).isoformat())
    stack = select_frames(pool, date(2020, 6, 1), admits_all)
    january = [f for f in stack.frames if f.role == "anchor_01"]
    assert january and not january[0].valid


def test_anchors_are_taken_from_the_reference_year():
    pool = scenes("2019-07-15", "2020-07-14")
    stack = select_frames(pool, date(2020, 6, 1), admits_all)
    july = [f for f in stack.frames if f.role == "anchor_07"]
    assert july[0].datetime == date(2020, 7, 14)


# --------------------------------------------------------------------------
# the near-date burst (§1)
# --------------------------------------------------------------------------
def test_the_burst_alternates_around_the_reference_date():
    # the four anchor dates are supplied too, so the anchors are satisfied by
    # their own scenes and the burst is measured on what is left
    pool = scenes("2020-01-14", "2020-04-16", "2020-07-15", "2020-10-15",
                  "2020-05-27", "2020-05-22", "2020-05-17",
                  "2020-06-06", "2020-06-11", "2020-06-16")
    stack = select_frames(pool, date(2020, 6, 1), admits_all)
    burst = sorted((abs((f.datetime - date(2020, 6, 1)).days)
                    for f in stack.frames if f.valid and f.role == "near_date"))
    assert burst == [5, 5, 10, 10, 15, 15]


def test_a_one_sided_burst_fills_from_the_side_that_has_scenes():
    """Pre-reference-only supply is normal near the end of an archive; the
    stack fills rather than shipping four masked slots."""
    pool = scenes("2020-04-16",
                  "2020-05-27", "2020-05-22", "2020-05-17", "2020-05-12",
                  "2020-05-07", "2020-05-02")
    stack = select_frames(pool, date(2020, 6, 1), admits_all)
    burst = [f for f in stack.frames if f.valid and f.role == "near_date"]
    assert len(burst) == 6


def test_a_scene_the_anchor_took_is_not_reused_by_the_burst():
    """§1: a scene selected by both rules occupies one slot, and the
    near-date rule then takes the next-closest admissible scene."""
    pool = scenes("2020-07-15", "2020-07-16", "2020-07-17")
    stack = select_frames(pool, date(2020, 7, 15), admits_all)
    used = [f.scene_id for f in stack.frames if f.valid]
    assert len(used) == len(set(used)) == 3
    anchor = [f for f in stack.frames if f.role == "anchor_07"][0]
    assert anchor.scene_id == "S2_2020-07-15"


def test_a_scene_beyond_the_near_date_lag_limit_is_not_taken():
    far = date.fromordinal(date(2020, 6, 1).toordinal()
                           + NEAR_DATE_MAX_LAG_DAYS + 5)
    stack = select_frames(scenes(far.isoformat()), date(2020, 6, 1),
                          admits_all)
    assert not any(f.valid for f in stack.frames)


# --------------------------------------------------------------------------
# cloud admissibility is measured over the crop, not read off the tile
# --------------------------------------------------------------------------
def test_an_inadmissible_scene_is_skipped_for_the_next_one():
    pool = scenes("2020-06-02", "2020-06-07")
    stack = select_frames(pool, date(2020, 6, 1), admits_except("2020-06-02"))
    used = [f.scene_id for f in stack.frames if f.valid]
    assert used == ["S2_2020-06-07"]


def test_no_admissible_scene_yields_an_all_masked_stack():
    stack = select_frames(scenes("2020-06-02"), date(2020, 6, 1), admits_none)
    assert not any(f.valid for f in stack.frames)


def test_admissibility_is_probed_lazily_in_proximity_order():
    """The probe reads SCL over the crop window, which is the expensive part
    of building a stack; a selector that probed the whole archive would cost
    two orders of magnitude more than one that stops when the slots fill."""
    probed: list[str] = []

    def probe(scene: Scene):
        probed.append(scene.scene_id)
        return {"cloud_fraction": 0.0, "valid_fraction": 1.0}

    pool = scenes(*[f"2020-06-{d:02d}" for d in range(1, 29)])
    select_frames(pool, date(2020, 6, 14), probe)
    assert len(probed) < len(pool)


def test_the_manifest_records_the_declared_cloud_threshold():
    stack = select_frames(scenes("2020-06-01"), date(2020, 6, 1), admits_all,
                          cloud_threshold=0.2)
    assert stack.manifest["cloud_threshold"] == 0.2


# --------------------------------------------------------------------------
# per-frame features (§3)
# --------------------------------------------------------------------------
def test_a_valid_frame_carries_its_scene_datetime_doy_and_lag():
    stack = select_frames(scenes("2020-06-06"), date(2020, 6, 1), admits_all)
    frame = [f for f in stack.frames if f.valid][0]
    assert frame.datetime == date(2020, 6, 6)
    assert frame.doy == 158
    assert frame.days_from_reference == 5


def test_a_frame_before_the_reference_has_a_negative_lag():
    stack = select_frames(scenes("2020-05-27"), date(2020, 6, 1), admits_all)
    assert [f for f in stack.frames if f.valid][0].days_from_reference == -5


def test_a_masked_frame_carries_no_fabricated_timing():
    stack = select_frames([], date(2020, 6, 1), admits_all)
    frame = stack.frames[0]
    assert frame.datetime is None and frame.doy is None
    assert frame.days_from_reference is None
