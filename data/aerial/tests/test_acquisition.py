"""Date trust and honest season derivation.

    python -m pytest data/aerial/tests/test_acquisition.py -v
"""
from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from data.aerial.acquisition import (
    SEASONS, is_sentinel_datetime, merge_acquisition, season_for, trust_date,
)


# --- sentinel detection -------------------------------------------------------
def test_midnight_first_of_january_is_a_sentinel():
    """Measured: every swisstopo swissimage-dop10 item reports
    YYYY-01-01T00:00:00Z with no start/end. 600 of 600 sampled. Aerial survey
    aircraft do not fly at midnight on New Year's Day; this is a year-precision
    value wearing a day-precision costume."""
    assert is_sentinel_datetime(datetime(2017, 1, 1, tzinfo=timezone.utc)) is True


def test_a_real_flight_timestamp_is_not_a_sentinel():
    assert is_sentinel_datetime(datetime(2023, 8, 30, 16, 0, tzinfo=timezone.utc)) is False


def test_first_of_january_at_a_real_time_is_not_a_sentinel():
    assert is_sentinel_datetime(datetime(2017, 1, 1, 11, 30, tzinfo=timezone.utc)) is False


def test_midnight_on_another_day_is_not_a_sentinel():
    assert is_sentinel_datetime(datetime(2017, 6, 14, tzinfo=timezone.utc)) is False


# --- precision downgrade ------------------------------------------------------
def test_sentinel_day_precision_is_downgraded_to_year_spanning_the_year():
    start, end, prec = trust_date(date(2017, 1, 1), date(2017, 1, 1), "day",
                                  was_midnight_jan1=True)
    assert prec == "year"
    assert (start, end) == (date(2017, 1, 1), date(2017, 12, 31))


def test_a_real_day_is_left_alone():
    start, end, prec = trust_date(date(2023, 8, 30), date(2023, 8, 30), "day")
    assert (start, end, prec) == (date(2023, 8, 30), date(2023, 8, 30), "day")


def test_downgrade_never_upgrades():
    start, end, prec = trust_date(date(2020, 1, 1), date(2020, 12, 31), "year",
                                  was_midnight_jan1=True)
    assert prec == "year"


# --- season derivation --------------------------------------------------------
def test_northern_summer():
    assert season_for(date(2023, 7, 15), date(2023, 7, 15), "day", latitude=46.0) == "summer"


def test_northern_winter():
    assert season_for(date(2023, 1, 20), date(2023, 1, 20), "day", latitude=46.0) == "winter"


def test_southern_hemisphere_january_is_summer_not_winter():
    """The seasonality inversion the southern block exists for: NZ flies
    Oct-Apr, which is calendar winter in the north and austral summer."""
    assert season_for(date(2023, 1, 20), date(2023, 1, 20), "day", latitude=-41.0) == "summer"


def test_southern_hemisphere_july_is_winter():
    assert season_for(date(2023, 7, 15), date(2023, 7, 15), "day", latitude=-41.0) == "winter"


def test_year_precision_yields_unknown_never_a_guess():
    """This is the swisstopo case. A year tells you nothing about season, and
    the one thing we must never do is manufacture winter coverage."""
    assert season_for(date(2017, 1, 1), date(2017, 12, 31), "year", latitude=46.9) == "unknown"


def test_range_spanning_two_seasons_yields_unknown():
    """The NZ case: collection flying-season ranges cross a season boundary."""
    assert season_for(date(2022, 11, 25), date(2023, 1, 22), "range", latitude=-41.0) == "unknown"


def test_range_inside_one_season_resolves_to_that_season():
    assert season_for(date(2023, 7, 1), date(2023, 7, 20), "range", latitude=46.0) == "summer"


def test_month_precision_resolves():
    assert season_for(date(2023, 4, 1), date(2023, 4, 30), "month", latitude=46.0) == "spring"


def test_missing_dates_yield_unknown():
    assert season_for(None, None, "year", latitude=46.0) == "unknown"


def test_every_result_is_a_declared_season():
    for lat in (46.0, -41.0):
        for d in (date(2023, m, 15) for m in range(1, 13)):
            assert season_for(d, d, "day", latitude=lat) in SEASONS


# --- fabricated-winter guards -------------------------------------------------
def test_range_longer_than_a_season_is_unknown_even_if_endpoints_agree():
    """A span of more than one season cannot BE one season, however its
    endpoints happen to fall. Without this, a start/end pair a whole year
    apart whose endpoints share a season reports that season."""
    assert season_for(date(2019, 1, 1), date(2021, 1, 1), "range", latitude=46.5) == "unknown"


def test_range_of_exactly_one_day_still_resolves():
    assert season_for(date(2023, 7, 5), date(2023, 7, 5), "range", latitude=46.5) == "summer"


def test_sentinel_pair_in_a_range_is_downgraded_to_year():
    start, end, prec = trust_date(date(2019, 1, 1), date(2019, 1, 1), "range",
                                  was_midnight_jan1=True)
    assert prec == "year"
    assert (start, end) == (date(2019, 1, 1), date(2019, 12, 31))


# --- one crop, several tiles, several flights ---------------------------------
def test_merged_acquisition_of_agreeing_tiles_keeps_their_precision():
    """A crop assembled from tiles flown on the same day is a day-precision
    crop. Widening agreeing tiles would throw away real precision."""
    one = (date(2023, 5, 4), date(2023, 5, 4), "day")
    assert merge_acquisition([one, one, one]) == one


def test_merged_acquisition_of_disagreeing_tiles_widens_to_a_range():
    """Adjacent tiles can come from different flights. The crop's date is then
    the SPAN the contributing tiles cover, at `range` precision - never the
    first tile's date, which would be a fabricated precision (parent §9)."""
    got = merge_acquisition([(date(2023, 5, 4), date(2023, 5, 4), "day"),
                             (date(2021, 8, 30), date(2021, 8, 30), "day")])
    assert got == (date(2021, 8, 30), date(2023, 5, 4), "range")


def test_a_widened_range_across_seasons_reports_no_season():
    """The widening is not cosmetic: `season_for` must see the real span and
    refuse to name a season, so parent §8's season quotas cannot be filled
    with a date no tile actually reported."""
    start, end, precision = merge_acquisition(
        [(date(2023, 5, 4), date(2023, 5, 4), "day"),
         (date(2021, 8, 30), date(2021, 8, 30), "day")])
    assert season_for(start, end, precision, latitude=46.0) == "unknown"


def test_one_undated_tile_makes_the_whole_crop_undated():
    """A tile with no date bounds nothing. Keeping the other tiles' dates
    would claim the crop was flown then, when up to half its pixels were not."""
    assert merge_acquisition([(date(2023, 5, 4), date(2023, 5, 4), "day"),
                              (None, None, "range")]) == (None, None, "range")


def test_merged_acquisition_of_one_tile_is_that_tile():
    one = (date(2019, 1, 1), date(2019, 12, 31), "year")
    assert merge_acquisition([one]) == one


def test_merged_acquisition_ignores_the_order_it_is_given():
    a = (date(2023, 5, 4), date(2023, 5, 6), "range")
    b = (date(2021, 8, 30), date(2021, 8, 30), "day")
    assert merge_acquisition([a, b]) == merge_acquisition([b, a])


def test_merged_acquisition_refuses_an_empty_list():
    with pytest.raises(ValueError, match="no acquisitions"):
        merge_acquisition([])
