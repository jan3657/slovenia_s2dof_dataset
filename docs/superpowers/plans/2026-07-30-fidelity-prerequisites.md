# Fidelity Prerequisites Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make footprint/alpha band handling and acquisition-date precision correct across every raster and discovery driver, before any source is admitted or any crop is cut.

**Architecture:** Two new small modules, each the single authority for one decision that is currently made inconsistently or wrongly in several places. `drivers/raster/footprint.py` decides what an extra band means; `acquisition.py` decides how much a date may be trusted and what season, if any, follows. Existing drivers are rewired to call them. No driver keeps its own copy of either rule.

**Tech Stack:** Python 3.11, numpy 2.3, rasterio 1.4, pytest 9.1.

## Global Constraints

- Parent spec is `Sd35l_aerial_dataset_v1.3.md`. §4: native GSD ≤ 1.0 m, no lower bound, never upsample. §8: all seasons represented, quotas within each geographic block; limited snow permitted, labelled. §9: reject missing pixels and source borders.
- Phase 0 design §9: acquisition dates must never be fabricated. A precision that is not evidenced must be downgraded, never invented.
- **Band identity is never inferred from band count.** The product's declared `bands` in `registry.yaml` is the authority.
- **A date that is not trustworthy yields `season = "unknown"`.** Never a guessed season, and never winter.
- `MIN_VALID_FRACTION = 0.5` (inclusive) in `grid/resample.py` is unchanged; a crop below it is rejected, never padded.
- Baseline before this plan: **383 tests passing** (`python -m pytest data/aerial -q`).
- Do not weaken, delete or loosen an existing test to make new code pass. If an existing test encodes a rule this plan deliberately changes, re-point it and say so in the commit message.
- One commit per task. Full suite green before each commit.

### Measured facts this plan is built on (2026-07-30, this environment)

| Fact | Evidence |
|---|---|
| SI GURS DOF `image/tiff` returns 4 bands; band 4 takes values in `{0, 255}` | live probe; band 4 is a data-footprint mask, not NIR and not a constant alpha |
| swisstopo `ch.swisstopo.swissimage-dop10` items report `datetime` = `YYYY-01-01T00:00:00Z` | 600 items sampled across 6 pages: **100%** report 1 January, `start_datetime`/`end_datetime` both `None` |
| NAIP PC items report real flight dates | e.g. `2023-08-30T16:00:00Z`; month histogram 64% Jun–Aug |
| NZ `nz-imagery` items carry the collection's flying-season range, not a per-tile date | collection intervals e.g. `2022-11-25 -> 2023-01-22` |

---

## File Structure

| File | Responsibility |
|---|---|
| `data/aerial/drivers/raster/footprint.py` | **Create.** The single rule for what an extra band means, and how a footprint/alpha channel becomes a `valid` mask. |
| `data/aerial/acquisition.py` | **Create.** Date trust (sentinel detection, precision downgrade) and hemisphere-aware season derivation, including `"unknown"`. |
| `data/aerial/drivers/raster/wms_getmap.py` | **Modify.** Replace its inline extra-band branch with a call to `footprint.split_footprint`. |
| `data/aerial/drivers/raster/cog.py` | **Modify.** Apply `split_footprint`, and additionally honour rasterio's dataset mask. |
| `data/aerial/drivers/discovery/stac.py` | **Modify.** `stac_item_to_tile` passes its parsed date through `acquisition.trust_date`. |
| `data/aerial/tests/test_footprint.py` | **Create.** |
| `data/aerial/tests/test_acquisition.py` | **Create.** |

---

## Task dependency and parallelism

Task 1 and Task 2 touch disjoint files except that neither depends on the other. **They are parallel-safe.** Task 3 depends on both being merged.

---

### Task 1: `footprint.py` — one rule for what an extra band means

**Files:**
- Create: `data/aerial/drivers/raster/footprint.py`
- Create: `data/aerial/tests/test_footprint.py`
- Modify: `data/aerial/drivers/raster/wms_getmap.py`
- Modify: `data/aerial/drivers/raster/cog.py`

**Interfaces:**
- Consumes: nothing.
- Produces:
  - `FootprintBandError(ValueError)`
  - `split_footprint(pixels: np.ndarray, declared_bands: Sequence[str]) -> tuple[np.ndarray, np.ndarray]` returning `(pixels_without_footprint, valid_bool_HW)`.

- [ ] **Step 1: Write the failing test**

`data/aerial/tests/test_footprint.py`:

```python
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
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_footprint.py -v`

Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.drivers.raster.footprint'`

- [ ] **Step 3: Write the implementation**

`data/aerial/drivers/raster/footprint.py`:

```python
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
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_footprint.py -v`

Expected: PASS, 7 passed.

- [ ] **Step 5: Rewire `wms_getmap.py` to the shared rule**

In `data/aerial/drivers/raster/wms_getmap.py`, replace the inline branch:

```python
        declared = len(self.band_order)
        got = pixels.shape[2]
        valid = np.ones(pixels.shape[:2], bool)
        if got == declared + 1:
            valid &= pixels[:, :, -1] > 0
            pixels = pixels[:, :, :declared]
        elif got != declared:
            raise ValueError(
                f"WMS response band count {got} matches neither the declared "
                f"band_order {self.band_order} nor that plus one footprint/alpha "
                f"channel; refusing to guess band identity")
        if nodata is not None:
            valid &= ~np.all(pixels == nodata, axis=2)
```

with:

```python
        pixels, valid = split_footprint(pixels, self.band_order)
        if nodata is not None:
            valid &= ~np.all(pixels == nodata, axis=2)
```

and add the import `from data.aerial.drivers.raster.footprint import split_footprint`.

Note: `test_unexplained_band_count_is_refused` in `data/aerial/tests/test_raster_wms.py` matches on `"band count"`, which `FootprintBandError` still says, and `FootprintBandError` is a `ValueError`, so that test keeps passing unchanged. Verify this rather than assume it.

- [ ] **Step 6: Rewire `cog.py` and honour the dataset mask**

Read `data/aerial/drivers/raster/cog.py` first. Apply `split_footprint(pixels, band_order)` where it currently builds `valid`, and additionally AND in rasterio's own per-dataset mask, which is how a COG expresses internal nodata that no band value encodes:

```python
        pixels, valid = split_footprint(pixels, self.band_order)
        # A COG's internal mask is authoritative about absent data even when no
        # band value encodes it; reading pixels without it silently ingests
        # padding at tile edges as real ground.
        window_mask = src.dataset_mask(window=window)
        if window_mask is not None:
            valid &= window_mask.astype(bool)
        if nodata is not None:
            valid &= ~np.all(pixels == nodata, axis=2)
```

`CogRaster.__init__` must gain the same `band_order: tuple[str, ...] = ("R", "G", "B")` parameter that `WmsGetMapRaster` has, defaulting the same way, and pass it to `Radiometry.band_order` instead of any positional slice.

- [ ] **Step 7: Run the full suite**

Run: `python -m pytest data/aerial -q`

Expected: 390 passed (383 baseline + 7 new). If any existing COG or WMS test fails, read it: if it asserted a positional band name, re-point it to the declared order and say so in the commit message. Do not loosen it.

- [ ] **Step 8: Commit**

```bash
git add data/aerial/drivers/raster/footprint.py data/aerial/tests/test_footprint.py \
        data/aerial/drivers/raster/wms_getmap.py data/aerial/drivers/raster/cog.py
git commit -m "aerial/drivers: one rule for what an extra raster band means

Band identity was inferred from band count in two drivers independently.
A 4-band response became 'RGBN' by position, so SI GURS DOF's {0,255}
data-footprint mask was recorded as near-infrared, and a crop over its
zero region would have been ingested as black ground instead of rejected.

split_footprint() is now the single authority: the product's declared
bands are the truth, exactly one extra band is the footprint/alpha
channel and drives the valid mask, and any other count raises. The COG
driver additionally honours rasterio's dataset mask, which is how a COG
expresses absent data that no band value encodes - without it, tile-edge
padding ingests as real ground."
```

---

### Task 2: `acquisition.py` — date trust and honest seasons

**Files:**
- Create: `data/aerial/acquisition.py`
- Create: `data/aerial/tests/test_acquisition.py`

**Interfaces:**
- Consumes: `ACQUISITION_PRECISIONS` from `data/aerial/types.py`.
- Produces:
  - `SEASONS = ("winter", "spring", "summer", "autumn", "unknown")`
  - `is_sentinel_datetime(dt: datetime) -> bool`
  - `trust_date(start: date | None, end: date | None, precision: str, *, was_midnight_jan1: bool = False) -> tuple[date | None, date | None, str]`
  - `season_for(start: date | None, end: date | None, precision: str, *, latitude: float) -> str`

- [ ] **Step 1: Write the failing test**

`data/aerial/tests/test_acquisition.py`:

```python
"""Date trust and honest season derivation.

    python -m pytest data/aerial/tests/test_acquisition.py -v
"""
from __future__ import annotations

from datetime import date, datetime, timezone

from data.aerial.acquisition import (
    SEASONS, is_sentinel_datetime, season_for, trust_date,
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
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_acquisition.py -v`

Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.acquisition'`

- [ ] **Step 3: Write the implementation**

`data/aerial/acquisition.py`:

```python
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
    """
    if was_midnight_jan1 and precision == "day" and start is not None:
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
    first = _season_of(start, latitude)
    last = _season_of(end, latitude)
    if first != last:
        return "unknown"
    return first
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_acquisition.py -v`

Expected: PASS, 17 passed.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`

Expected: 400 passed (383 baseline + 7 from Task 1 + 17 here, minus overlap if Task 1 has not merged yet — run the suite and record the real number).

- [ ] **Step 6: Commit**

```bash
git add data/aerial/acquisition.py data/aerial/tests/test_acquisition.py
git commit -m "aerial: date trust and honest seasons, with unknown as a real label

swisstopo reports every swissimage-dop10 item as YYYY-01-01T00:00:00Z with
no start/end - 600 of 600 items sampled across six pages. Read literally
that labels 41,291 km2 of Swiss summer imagery as January winter, which is
manufacturing a season the data does not contain. nz-imagery items carry
the collection's flying-season range rather than a per-tile date.

acquisition.py makes both cases honest. is_sentinel_datetime spots the
1-January-midnight placeholder; trust_date only ever downgrades precision;
season_for is hemisphere-aware and returns 'unknown' for year precision,
missing dates and any range crossing a season boundary. 'unknown' is a
first-class label that quotas count and the dataset card reports - never a
guessed season, and never winter."
```

---

### Task 3: Wire date trust into STAC discovery

**Depends on Task 2.**

**Files:**
- Modify: `data/aerial/drivers/discovery/stac.py`
- Modify: `data/aerial/tests/test_discovery.py`

**Interfaces:**
- Consumes: `trust_date`, `is_sentinel_datetime` from `data/aerial/acquisition.py`; `stac_item_to_tile` and `_parse_date_field` as they already exist.
- Produces: `stac_item_to_tile` unchanged in signature, but a sentinel `datetime` now yields `acquired_precision == "year"` spanning the whole year.

- [ ] **Step 1: Write the failing test**

Append to `data/aerial/tests/test_discovery.py`:

```python
# ── sentinel acquisition dates (swisstopo) ───────────────────────────────────
def test_stac_sentinel_datetime_is_recorded_as_year_precision():
    """Measured live: every ch.swisstopo.swissimage-dop10 item reports
    YYYY-01-01T00:00:00Z. Recording that as day precision would put Swiss
    summer imagery in a January winter bucket."""
    from data.aerial.drivers.discovery.stac import stac_item_to_tile
    item = {
        "id": "swissimage-dop10_2017_2517-1139",
        "bbox": [7.0, 46.0, 7.01, 46.01],
        "properties": {"datetime": "2017-01-01T00:00:00Z", "gsd": 0.1},
        "assets": {"image": {"href": "https://example.invalid/x.tif"}},
    }
    tile = stac_item_to_tile(item, "ch_swisstopo", "swissimage_dop10", "image")
    assert tile.acquired_precision == "year"
    assert tile.acquired_start.isoformat() == "2017-01-01"
    assert tile.acquired_end.isoformat() == "2017-12-31"


def test_stac_real_flight_datetime_keeps_day_precision():
    from data.aerial.drivers.discovery.stac import stac_item_to_tile
    item = {
        "id": "ia_m_4109340_ne_15_030_20230830",
        "bbox": [-93.0, 41.5, -92.99, 41.51],
        "properties": {"datetime": "2023-08-30T16:00:00Z", "gsd": 0.3},
        "assets": {"image": {"href": "https://example.invalid/y.tif"}},
    }
    tile = stac_item_to_tile(item, "us_naip", "naip_pc", "image")
    assert tile.acquired_precision == "day"
    assert tile.acquired_start.isoformat() == "2023-08-30"
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_discovery.py -k sentinel -v`

Expected: FAIL — `assert 'day' == 'year'`

- [ ] **Step 3: Write the implementation**

In `data/aerial/drivers/discovery/stac.py`, make `_parse_date_field` additionally report whether the parsed timestamp was the sentinel, and have `stac_item_to_tile` route the result through `trust_date`.

Change `_parse_date_field`'s day-precision return to carry the flag. The minimal edit that keeps the existing three-tuple contract for its other callers is a module-level helper:

```python
from data.aerial.acquisition import is_sentinel_datetime, trust_date


def _was_sentinel(s: str | None) -> bool:
    """True when a STAC date string is the 1-January-midnight placeholder.
    Parsed separately from _parse_date_field so that function keeps its
    (start, end, precision) contract for every other caller."""
    if not s or _YEAR_RE.match(s) or _YEAR_MONTH_RE.match(s):
        return False
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return False
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc)
    return is_sentinel_datetime(dt)
```

Then in `stac_item_to_tile`, immediately after `start`, `end` and `precision` are settled:

```python
    start, end, precision = trust_date(
        start, end, precision,
        was_midnight_jan1=_was_sentinel(props.get("datetime")))
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_discovery.py -v`

Expected: PASS. All pre-existing discovery tests must still pass — none of them uses a 1-January-midnight timestamp, but verify rather than assume.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`

Expected: 402 passed.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/drivers/discovery/stac.py data/aerial/tests/test_discovery.py
git commit -m "aerial/drivers: route STAC dates through the trust layer

A STAC item whose datetime is the 1-January-midnight placeholder now yields
year precision spanning the whole year, instead of a fabricated 1 January
day precision. Measured on swisstopo: 600 of 600 items sampled. Real flight
timestamps such as NAIP's 2023-08-30T16:00:00Z keep day precision.

_parse_date_field keeps its (start, end, precision) contract; sentinel
detection is a separate helper so no other caller changes."
```

---

## Self-Review

**Spec coverage.** Parent §8 (seasons, never fabricated) → Tasks 2 and 3. Parent §9 (reject missing pixels and source borders) → Task 1, via the footprint mask and the COG dataset mask. Phase 0 design §9 (never fabricate acquisition precision) → Tasks 2 and 3. The user's two named prerequisites — alpha/footprint handling, acquisition-date precision — are Task 1 and Tasks 2+3 respectively.

**Placeholder scan.** No TBD, no "add error handling", every code step carries real code, every test step carries real assertions and its exact command and expected failure.

**Type consistency.** `split_footprint` returns `(np.ndarray, np.ndarray)` and is called with that shape in both drivers. `trust_date` returns `(date | None, date | None, str)` matching `_parse_date_field`'s three-tuple so `stac_item_to_tile`'s locals need no reshaping. `season_for` returns a member of `SEASONS`, asserted exhaustively over all 12 months in both hemispheres. `FootprintBandError` subclasses `ValueError` so the existing WMS test's `pytest.raises(ValueError, match="band count")` keeps passing.
