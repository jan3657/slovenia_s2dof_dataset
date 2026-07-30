"""How much an acquisition date may be trusted, and what season follows.

Phase 0 design §9 forbids fabricating acquisition precision. Two live sources
force the issue:

  * swisstopo `ch.swisstopo.swissimage-dop10` reports `datetime` as
    `YYYY-01-01T00:00:00Z` with no start/end. 600 of 600 items sampled across
    six pages report 1 January. Read literally that labels 41,291 km2 of Swiss
    *summer* imagery as January winter - manufacturing a season that does not
    exist in the data.
  * `nz-imagery` items carry the collection's flying-season range
    (e.g. 2022-11-25 -> 2023-01-22), not a per-tile date.

The rule: a date good enough for a season yields a season; anything else
yields "unknown". Never a guess, and never winter.
"""
from __future__ import annotations

from datetime import date, datetime

SEASONS = ("winter", "spring", "summer", "autumn", "unknown")

# Meteorological seasons by month, northern hemisphere.
_NORTHERN_BY_MONTH = {
    12: "winter", 1: "winter", 2: "winter",
    3: "spring", 4: "spring", 5: "spring",
    6: "summer", 7: "summer", 8: "summer",
    9: "autumn", 10: "autumn", 11: "autumn",
}
_OPPOSITE = {"winter": "summer", "summer": "winter",
             "spring": "autumn", "autumn": "spring"}

# A meteorological season is 90-92 days; anything longer spans more than one.
_MAX_SEASON_SPAN_DAYS = 92


def is_sentinel_datetime(dt: datetime) -> bool:
    """True when a timestamp is the 1-January-midnight placeholder that some
    providers emit for year-precision data. Survey aircraft do not fly at
    00:00:00 on 1 January, so this value is metadata, not a measurement."""
    return (dt.month == 1 and dt.day == 1
            and dt.hour == 0 and dt.minute == 0 and dt.second == 0)


def trust_date(start: date | None, end: date | None, precision: str, *,
               was_midnight_jan1: bool = False) -> tuple[date | None, date | None, str]:
    """Downgrade a precision that the underlying value does not support.

    Only ever downgrades. `was_midnight_jan1` is the caller's report that the
    source timestamp was the sentinel; the caller knows the time-of-day, which
    a `date` has already discarded.

    Both "day" and "range" precisions are downgraded. A sentinel reaching us
    through start_datetime/end_datetime rather than datetime arrives as a
    "range" whose endpoints are both 1 January - and two endpoints in the same
    season otherwise report that season, which for 1 January is winter. That is
    precisely the fabricated winter coverage this module exists to prevent.
    """
    if was_midnight_jan1 and precision in ("day", "range") and start is not None:
        year = start.year
        return date(year, 1, 1), date(year, 12, 31), "year"
    return start, end, precision


def _season_of(d: date, latitude: float) -> str:
    northern = _NORTHERN_BY_MONTH[d.month]
    if latitude < 0:
        return _OPPOSITE[northern]
    return northern


def season_for(start: date | None, end: date | None, precision: str, *,
               latitude: float) -> str:
    """The season a crop may honestly claim, or "unknown".

    "unknown" is returned for year and multi-season-range precision, for
    missing dates, and for any range whose endpoints fall in different
    seasons. It is a first-class label, not a failure: parent §8 quotas count
    it separately and the dataset card reports it.
    """
    if start is None or end is None:
        return "unknown"
    if precision in ("year",):
        return "unknown"
    # A span longer than a season cannot BE a season, however its endpoints
    # happen to fall. Without this, a range spanning whole years whose two
    # endpoints share a season would report that season.
    if (end - start).days > _MAX_SEASON_SPAN_DAYS:
        return "unknown"
    first = _season_of(start, latitude)
    last = _season_of(end, latitude)
    if first != last:
        return "unknown"
    return first
